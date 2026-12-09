#!/usr/bin/env python3
"""discord_forward.py — claude:inbox → Discord webhook forwarder.

單一整合點:所有 routine 已寫 claude:inbox,本 forwarder 消費 stream 轉發
Discord(與 Grafana alerting 同一 Incoming Webhook,見 database/.env)。

Cursor: Redis key discord:forward:last_id。首跑初始化為當前最新 ID(不回灌
歷史),之後每輪 XRANGE (last_id, +]。逐筆送出成功才前移 → at-least-once。
Topic blocklist 擋高頻噪音(wakegate 每 ~15 分鐘價位 ping)。

launchd: com.lulala.discord-forward 常駐 `--daemon`(KeepAlive):XREAD BLOCK
~5s 即時轉發;一次性模式(無參數)仍可用。
路由:route_topic → trading / reports / system 三頻道,各自
DISCORD_WEBHOOK_URL_{TRADING,REPORTS,SYSTEM},未設則 fallback DISCORD_WEBHOOK_URL。
健康:Redis hash discord:forward:health;連續失敗 ≥3 或 >5 分鐘 → macOS 通知
(osascript,不經 Discord)。分段進度 discord:forward:partial 斷點續送。
Plans: docs/plans/2026-07-30-discord-push.md, docs/plans/2026-10-06-discord-forward-realtime.md
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

CURSOR_KEY = "discord:forward:last_id"
PARTIAL_KEY = "discord:forward:partial"   # "<entry_id>:<chunks_sent>" 斷點續送
HEALTH_KEY = "discord:forward:health"
DEAD_KEY = "discord:forward:dead"         # 永久拒收的 chunk (JSON list)
DEAD_MAX = 1000                          # dead-letter list 保留筆數
PERMANENT_STATUSES = {400, 401, 403, 404, 413}   # 重送也不會成功;429/5xx 不在內
DEAD_NOTIFY_INTERVAL_S = 600.0           # dead-letter 通知節流 (刪掉的 webhook ≠ 通知風暴)
STREAM_KEY = "claude:inbox"
TOPIC_BLOCKLIST = {"wakegate"}          # 高頻價位 ping,會洗版
REPO_ROOT = Path(__file__).resolve().parents[1]
DATABASE_ENV = REPO_ROOT.parent / "database" / ".env"
CHUNK_LIMIT = 1900                       # Discord content 上限 2000,留頁碼餘裕
MAX_PER_RUN = 25                         # 一輪 XRANGE 撈取 entry 上限
MAX_MSGS_PER_RUN = 25                    # 一輪送出訊息上限 (webhook ~30/min)
MAX_REPORT_CHUNKS = 15                   # 全文切段上限,超過改「見附件」提示
POST_SLEEP = 2.0
MOBILE_W = 40                            # 手機 code block 一行約 40 等寬字 (CJK=2)
HR_MOBILE = "━" * 10
RATE_MAX_PER_MIN = 25                    # daemon 滑動視窗:每 60s 最多送出訊息數
BLOCK_MS = 5000                          # daemon XREAD BLOCK
BACKOFF_BASE_S = 5.0
BACKOFF_MAX_S = 60.0
ALERT_STREAK = 3                         # 連續失敗幾次發 macOS 通知
ALERT_PERSIST_S = 300.0                  # 或失敗持續超過 5 分鐘
CLASSES = ("trading", "reports", "system")

log = logging.getLogger("discord_forward")
SEVERITY_EMOJI = {"WARN": "⚠️ ", "WARNING": "⚠️ ", "ALERT": "🚨 ", "CRITICAL": "🚨 "}


# ------------------------------------------------------------------ #
# Pure
# ------------------------------------------------------------------ #
def parse_env_file(text: str) -> dict:
    """極簡 .env 解析:KEY=VALUE,略過註解/空行,去除包覆引號。"""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def should_forward(fields: dict, blocklist=None) -> bool:
    if not (fields.get("msg") or "").strip():
        return False
    topic = fields.get("topic", "")
    return topic not in (TOPIC_BLOCKLIST if blocklist is None else blocklist)


def format_entry(fields: dict) -> str:
    topic = fields.get("topic") or "inbox"
    emoji = SEVERITY_EMOJI.get((fields.get("severity") or "").upper(), "")
    # producer 常用字面 \n 當換行 (redis-cli 不解譯 escape) → 轉真換行
    msg = fields.get("msg", "").replace("\\n", "\n")
    return "**[%s]** %s%s" % (topic, emoji, msg)


def chunk_message(text: str, limit: int = CHUNK_LIMIT) -> list:
    """切段:優先在換行斷,無換行硬切;多段時加 (i/n) 頁碼。"""
    if len(text) <= limit:
        return [text]
    parts, rest = [], text
    while rest:
        if len(rest) <= limit:
            parts.append(rest)
            break
        cut = rest.rfind("\n", 1, limit)
        if cut <= 0:
            cut = limit
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    n = len(parts)
    return ["(%d/%d) %s" % (i + 1, n, p) for i, p in enumerate(parts)]


def _disp_width_char(ch: str) -> int:
    """CJK 全形字在 monospace 下佔 2 格。"""
    import unicodedata
    return 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1


def _disp_width(s: str) -> int:
    return sum(_disp_width_char(ch) for ch in s)


def _pad(s: str, width: int) -> str:
    return s + " " * (width - _disp_width(s))


def _is_table_line(ln: str) -> bool:
    ln = ln.strip()
    return ln.startswith("|") and ln.endswith("|") and ln.count("|") >= 3


def _is_separator_cells(cells) -> bool:
    return all(c.strip() and set(c.strip()) <= set(":-") for c in cells)


def _render_table(lines) -> str:
    """markdown 表格行 → 等寬 ASCII 對齊 (CJK=2 計寬),包 code fence。"""
    rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in lines]
    ncol = max(len(r) for r in rows)
    for r in rows:
        r.extend([""] * (ncol - len(r)))
    sep_idx = {i for i, r in enumerate(rows) if _is_separator_cells(r)}
    widths = [0] * ncol
    for i, r in enumerate(rows):
        if i in sep_idx:
            continue
        for j, c in enumerate(r):
            widths[j] = max(widths[j], _disp_width(c))
    if sum(w + 3 for w in widths) + 1 > MOBILE_W:
        return _render_cards([r for i, r in enumerate(rows) if i not in sep_idx])
    out = []
    for i, r in enumerate(rows):
        if i in sep_idx:
            out.append("+" + "+".join("-" * (w + 2) for w in widths) + "+")
        else:
            out.append("| " + " | ".join(_pad(r[j], widths[j]) for j in range(ncol)) + " |")
    return "```\n" + "\n".join(out) + "\n```"


def _render_cards(rows) -> str:
    """寬表格 → 手機卡片: 每列 **首欄** + 「▸ 表頭：值」(空值略過),不進 code block。"""
    header, data = rows[0], rows[1:]
    cards = []
    for r in data:
        lines = ["**%s**" % r[0].strip("*")] if r[0] else []
        lines += ["▸ %s：%s" % (header[j], c) for j, c in enumerate(r) if j and c]
        cards.append("\n".join(lines))
    return "\n\n".join(cards)


def convert_tables(text: str) -> str:
    """Discord 訊息不渲染 markdown 表格 → 轉 code block 等寬排版。非表格行原樣。"""
    lines = text.split("\n")
    out, block = [], []
    for ln in lines + [""]:                  # 哨兵行沖出最後一個 block
        if _is_table_line(ln):
            block.append(ln)
            continue
        if block:
            if len(block) >= 2:
                out.append(_render_table(block))
            else:
                out.extend(block)            # 孤行不是表格
            block = []
        out.append(ln)
    return "\n".join(out[:-1])               # 去掉哨兵


_HEADING = re.compile(r"^(#{1,6}) (.*)$")


def _wrap_code_line(ln: str, limit: int = MOBILE_W) -> list:
    """code block 內過寬的行在空白處斷開,續行縮排 2 格;無空白可斷則原樣。"""
    out = []
    while _disp_width(ln) > limit:
        cut, w = -1, 0
        for i, ch in enumerate(ln):
            w += _disp_width_char(ch)
            if w > limit:
                break
            if ch == " " and ln[:i].strip():
                cut = i
        if cut <= 0:
            break
        out.append(ln[:cut].rstrip())
        ln = "  " + ln[cut:].strip()
    out.append(ln)
    return out


def mobile_format(text: str) -> str:
    """手機排版: code block 外 → hr 改短線、標題降一級 (Discord 只有 #/##/###);
    code block 內 → 過寬行斷行。只改排版,不改內容。"""
    out, in_code = [], False
    for ln in text.split("\n"):
        if ln.strip().startswith("```"):
            in_code = not in_code
            out.append(ln)
            continue
        if in_code:
            out.extend(_wrap_code_line(ln))
            continue
        if ln.strip() in ("---", "***", "___"):
            out.append(HR_MOBILE)
            continue
        m = _HEADING.match(ln)
        if m:
            level, title = len(m.group(1)), m.group(2).strip()
            out.append("#" * (level + 1) + " " + title if level <= 2 else "**%s**" % title.strip("*"))
            continue
        out.append(ln)
    return "\n".join(out)


def rebalance_fences(chunks) -> list:
    """切段後每段的 ``` 必須成對:段尾未閉合→補閉合,下一段開頭補開啟。"""
    out, carry = [], False
    for c in chunks:
        if carry:
            m = re.match(r"^\(\d+/\d+\) ", c)
            cut = m.end() if m else 0
            c = c[:cut] + "```\n" + c[cut:]
        if c.count("```") % 2 == 1:
            c += "\n```"
            carry = True
        else:
            carry = False
        out.append(c)
    return out


def resolve_report_path(raw, repo_root: Path = REPO_ROOT):
    """report_path 解析:相對路徑以 repo root 為基準;resolve 後必須落在
    repo 內且為 .md,否則 None(stream 內容不可指到任意檔案)。"""
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = repo_root / p
    p = p.resolve()
    if p.suffix != ".md":
        return None
    try:
        p.relative_to(repo_root)
    except ValueError:
        return None
    return p


def build_report_messages(fields: dict, report_text,
                          limit: int = CHUNK_LIMIT,
                          max_report_chunks: int = MAX_REPORT_CHUNKS) -> list:
    """組出一個 entry 要送的訊息序列(內容字串 list)。

    有報告全文時:摘要切段 → 全文切段。
    去重:msg 已包含於全文(bb-followthrough msg==全文)→ 跳過全文段。
    全文段數超過 cap → 截斷並補一則提示(完整檔留在 analysis/)。
    """
    summary = chunk_message(mobile_format(convert_tables(format_entry(fields))), limit)
    if not report_text:
        return summary
    if (fields.get("msg") or "").strip() in report_text:
        return summary
    body = rebalance_fences(chunk_message(mobile_format(convert_tables(report_text)), limit))
    if len(body) > max_report_chunks:
        body = body[:max_report_chunks] + ["(報告全文過長，其餘截斷 — 完整檔在 analysis/)"]
    return summary + body


# ------------------------------------------------------------------ #
# Routing (pure) — 三頻道
# ------------------------------------------------------------------ #
# trading = 即時交易警報(需要分鐘級反應);盤後日報即使來自交易系統也歸 reports。
TRADING_TOPICS = {
    "gex-regime", "position-watch", "placer_rejects",
    "loop_nag", "execution_agent", "armed_met", "arm_drift", "loop_anchor_harvest",
    "loop_breakout_cover", "loop_trade_lock", "margin_guard", "margin-guard",
    "margin_alert", "margin-alert", "div-buy", "coordination", "iv-snapshot", "event-window",
}
# trail_daemon 不在交易頻道 (2026-10-16: 24h 268 則淹沒 #guyu) → 落到 system (#guli)
TRADING_PREFIXES = ("margin_guard", "margin-guard", "loop_")
# loop_* 中屬於 session 監管 (infra) 的,歸 system
SYSTEM_OVERRIDES = {"loop_autostart", "loop_down", "loop_heartbeat"}
REPORT_TOPICS = {
    "account-daily", "buy-list", "daily-review", "daily_review", "routine-synthesis",
    "bb-squeeze", "bb-followthrough", "ma-touch", "pb-lights", "disposition-alert",
    "disposition-track", "ddr-price", "brent-watch", "etf-00891", "etf-smart-money",
    "memory-cycle", "txf-levels", "signal-scan", "signal-ledger", "foreign-structure",
    "warrant-flow", "margin-vix", "geo-composite", "news-pulse", "sector-treemap",
    "sf-pairs", "dashboard", "gex-physics", "priced-in", "satellite-paper",
}
REPORT_PREFIXES = ("daily-review", "daily_review", "account-", "weekly-", "weekly_")


def route_topic(fields: dict) -> str:
    """entry → "trading" | "reports" | "system"。
    優先序:trading 名單 > 帶 report_path 或報告名單 > system(其餘)。"""
    topic = (fields.get("topic") or "").strip()
    if topic and topic not in SYSTEM_OVERRIDES and (
            topic in TRADING_TOPICS or topic.startswith(TRADING_PREFIXES)):
        return "trading"
    if (fields.get("report_path") or "").strip():
        return "reports"
    if topic in REPORT_TOPICS or topic.startswith(REPORT_PREFIXES):
        return "reports"
    return "system"


# ------------------------------------------------------------------ #
# I/O
# ------------------------------------------------------------------ #
def resolve_webhook_urls(environ=None, env_file: Path = DATABASE_ENV) -> dict:
    """每個 class 的 webhook:env → database/.env 的 DISCORD_WEBHOOK_URL_<CLASS>,
    未設則 fallback DISCORD_WEBHOOK_URL。任一 class 無 URL → RuntimeError。"""
    environ = os.environ if environ is None else environ
    file_env = {}
    if env_file is not None and Path(env_file).exists():
        file_env = parse_env_file(Path(env_file).read_text(encoding="utf-8"))

    def lookup(key):
        return (environ.get(key, "").strip() or file_env.get(key, "").strip())

    base = lookup("DISCORD_WEBHOOK_URL")
    urls = {}
    for cls in CLASSES:
        url = lookup("DISCORD_WEBHOOK_URL_" + cls.upper()) or base
        if not url:
            raise RuntimeError("DISCORD_WEBHOOK_URL(_%s) not set (env or %s)"
                               % (cls.upper(), env_file))
        urls[cls] = url
    return urls


def resolve_webhook_url() -> str:
    """相容舊介面:預設(system fallback)頻道。"""
    return resolve_webhook_urls()["system"]


CLASS_BOT = {"trading": "GUYU", "reports": "LULU", "system": "GULI"}


def resolve_targets(environ=None, env_file: Path = DATABASE_ENV) -> dict:
    """每 class: DISCORD_BOT_TOKEN_<BOT> + DISCORD_CHANNEL_ID_<CLASS> 皆有 → BotTarget
    (fallback = 該 class webhook);否則 webhook URL。"""
    environ = os.environ if environ is None else environ
    file_env = {}
    if env_file is not None and Path(env_file).exists():
        file_env = parse_env_file(Path(env_file).read_text(encoding="utf-8"))

    def lookup(key):
        return (environ.get(key, "").strip() or file_env.get(key, "").strip())

    urls = resolve_webhook_urls(environ, env_file)
    targets = {}
    for cls in CLASSES:
        tok = lookup("DISCORD_BOT_TOKEN_" + CLASS_BOT[cls])
        cid = lookup("DISCORD_CHANNEL_ID_" + cls.upper())
        targets[cls] = BotTarget(tok, cid, urls[cls]) if tok and cid else urls[cls]
    return targets


def _as_urls(urls) -> dict:
    return {c: urls for c in CLASSES} if isinstance(urls, str) else urls


class PermanentPostError(Exception):
    """Discord 永久拒收 (400/401/403/404/413):重送同內容不會成功。"""

    def __init__(self, status: int, body: str = ""):
        self.status = int(status)
        self.body = (body or "")[:500]
        super().__init__("HTTP %d: %s" % (self.status, self.body))


class BotTarget(NamedTuple):
    """以 bot 身分發到 channel;401/403 (token 被 reset/權限被拔) 時改走 fallback webhook。"""
    token: str
    channel_id: str
    fallback_url: str = ""

    def __repr__(self) -> str:   # 不讓 token 進 log
        return "BotTarget(channel_id=%s, fallback=%s)" % (self.channel_id, bool(self.fallback_url))


BOT_AUTH_FAIL = {401, 403}


def _post_once(target, content: str):
    import requests
    if isinstance(target, BotTarget):
        return requests.post(
            "https://discord.com/api/v10/channels/%s/messages" % target.channel_id,
            json={"content": content, "allowed_mentions": {"parse": []}},
            headers={"Authorization": "Bot " + target.token,
                     "User-Agent": "DiscordBot (tmf-discord-forward, 1.0)"},
            timeout=15)
    return requests.post(target, json={"content": content}, timeout=15)


def post_discord(target, content: str) -> None:
    """POST 一則 (webhook URL 或 BotTarget);429 依 retry_after 退避重試一次;
    永久 4xx → PermanentPostError;5xx/網路錯誤照舊 raise(由 daemon 退避重試)。
    BotTarget 遇 401/403 且有 fallback_url → 該則改走 webhook。"""
    for attempt in range(2):
        r = _post_once(target, content)
        if r.status_code == 429 and attempt == 0:
            time.sleep(float(r.json().get("retry_after", 2)) + 0.5)
            continue
        if (isinstance(target, BotTarget) and r.status_code in BOT_AUTH_FAIL
                and target.fallback_url):
            log.warning("bot post HTTP %d on channel %s — falling back to webhook",
                        r.status_code, target.channel_id)
            return post_discord(target.fallback_url, content)
        if r.status_code in PERMANENT_STATUSES:
            raise PermanentPostError(r.status_code, getattr(r, "text", "") or "")
        r.raise_for_status()
        return


def load_report(raw):
    """report_path → 報告全文;任何失敗回 None,
    forwarder fallback 只送摘要,cursor 照常前移不卡死。"""
    try:
        p = resolve_report_path(raw)
        if p is None or not p.exists():
            return None
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


class RateLimiter:
    """滑動視窗:window 秒內最多 max_events 則;滿了就 sleep 到最舊一筆滑出。"""

    def __init__(self, max_events: int = RATE_MAX_PER_MIN, window: float = 60.0,
                 clock=time.monotonic, sleep=time.sleep):
        self.max_events, self.window = max_events, window
        self.clock, self.sleep = clock, sleep
        self.events = deque()

    def acquire(self) -> None:
        while True:
            now = self.clock()
            while self.events and now - self.events[0] >= self.window:
                self.events.popleft()
            if len(self.events) < self.max_events:
                self.events.append(now)
                return
            self.sleep(self.window - (now - self.events[0]))


def _read_partial(r, entry_id: str):
    """→ (已送段數, partial key 是否存在)。別的 entry 的殘留視為 0。"""
    raw = r.get(PARTIAL_KEY)
    if not raw:
        return 0, False
    pid, _, n = raw.rpartition(":")
    if pid != entry_id:
        return 0, True                        # 別的 entry 的殘留 → 忽略(完成時清掉)
    try:
        return max(0, int(n)), True
    except ValueError:
        return 0, True


class DeadLetterNotifier:
    """dead-letter 的本機通知:每 entry 至多一則,且 min_interval 內只發一則。"""

    def __init__(self, clock=time.time, notify=None,
                 min_interval: float = DEAD_NOTIFY_INTERVAL_S):
        self.clock, self._notify, self.min_interval = clock, notify, min_interval
        self.last_ts = None

    def entry_dead(self, entry_id: str, topic, status: int, body: str) -> None:
        now = self.clock()
        if self.last_ts is not None and now - self.last_ts < self.min_interval:
            log.warning("dead-letter notification throttled (%s)", entry_id)
            return
        self.last_ts = now
        (self._notify or macos_notify)(
            "discord-forward",
            "Discord 永久拒收 HTTP %d — entry %s [%s] 已移至 %s: %s"
            % (status, entry_id, topic, DEAD_KEY, body[:120]))


DEAD_NOTIFIER = DeadLetterNotifier()


def _dead_letter(r, entry_id, chunk, fields, err) -> None:
    rec = {"entry_id": entry_id, "chunk": chunk, "status": err.status, "body": err.body,
           "topic": fields.get("topic"),
           "ts": datetime.now().astimezone().isoformat(timespec="seconds")}
    r.rpush(DEAD_KEY, json.dumps(rec, ensure_ascii=False))
    r.ltrim(DEAD_KEY, -DEAD_MAX, -1)
    log.error("DEAD-LETTER %s chunk %d topic=%s HTTP %d: %s",
              entry_id, chunk, fields.get("topic"), err.status, err.body)


DEDUPE_KEY = "discord:forward:dedupe"
DEDUPE_WINDOW_S = 3600
DEDUPE_KEEP_S = 86400
# 這些 topic 以「數字不計」的樣板去重 (同一提醒只換數字反覆發);其餘 topic 需訊息完全相同
TEMPLATE_DEDUPE_TOPICS = {"trail_daemon", "trail-daemon", "placer_rejects",
                          "collector_health_watchdog", "loop_execution_agent"}
_NUM = re.compile(r"[-+]?\d[\d,.]*")


def dedupe_signature(fields: dict):
    """去重簽章;報告 (report_path) 不去重 → None。iv-snapshot/gex-regime 這類固定樣板只換數字的
    topic 不可忽略數字 (否則每則都被當重複)。"""
    if (fields.get("report_path") or "").strip():
        return None
    import hashlib
    topic = fields.get("topic") or ""
    msg = fields.get("msg") or ""
    if topic in TEMPLATE_DEDUPE_TOPICS:
        msg = _NUM.sub("#", msg)
    msg = re.sub(r"\s+", " ", msg).strip()
    return "%s:%s" % (topic, hashlib.sha1(msg.encode("utf-8")).hexdigest()[:16])


def _dedupe_check(r, sig, now: float):
    """→ (送出?, 先前被抑制次數)。窗口內重複 → 抑制計數+1。Redis 失敗 → 照送。"""
    if not sig:
        return True, 0
    try:
        raw = r.hget(DEDUPE_KEY, sig)
        st = json.loads(raw) if raw else None
        if st and now - float(st["sent_ts"]) < DEDUPE_WINDOW_S:
            st["suppressed"] = int(st.get("suppressed", 0)) + 1
            r.hset(DEDUPE_KEY, sig, json.dumps(st))
            return False, st["suppressed"]
        return True, int(st.get("suppressed", 0)) if st else 0
    except Exception as e:  # noqa: BLE001
        log.warning("dedupe check failed (sending anyway): %s", e)
        return True, 0


def _dedupe_record(r, sig, now: float) -> None:
    if not sig:
        return
    try:
        r.hset(DEDUPE_KEY, sig, json.dumps({"sent_ts": now, "suppressed": 0}))
        stale = [f for f, v in (r.hgetall(DEDUPE_KEY) or {}).items()
                 if now - float(json.loads(v).get("sent_ts", 0)) > DEDUPE_KEEP_S]
        if stale:
            r.hdel(DEDUPE_KEY, *stale)
    except Exception as e:  # noqa: BLE001
        log.warning("dedupe record failed: %s", e)


def forward_entries(r, entries, urls, *, budget=None, limiter=None,
                    post=None, sleep=None, verbose=False, dead_notifier=None) -> int:
    """逐 entry:過濾→路由→組訊息→(斷點續送)→送出→前移 cursor→清 partial。
    budget(訊息數)用於一次性模式:超出的 entry 整個留給下輪(首個例外)。
    送出失敗直接 raise:partial 已記下送到第幾段,cursor 停在上一 entry。
    回傳送出的 entry 數。"""
    post = post or post_discord
    sleep = sleep or time.sleep
    dead_notifier = dead_notifier or DEAD_NOTIFIER
    urls = _as_urls(urls)
    sent = 0
    for entry_id, fields in entries:
        dirty = False
        if should_forward(fields):
            cls = route_topic(fields)
            msgs = build_report_messages(fields, load_report(fields.get("report_path")))
            skip, dirty = _read_partial(r, entry_id)
            sig = dedupe_signature(fields)
            now_ts = time.time()
            if not skip:
                go, n_dup = _dedupe_check(r, sig, now_ts)
                if not go:
                    log.info("suppressed %s topic=%s sig=%s (dup #%d)", entry_id, fields.get("topic"), sig, n_dup)
                    r.set(CURSOR_KEY, entry_id)
                    continue
                if n_dup:
                    head, sep, rest = msgs[0].partition("\n")
                    msgs[0] = "%s (過去 60 分重複 %d 次)%s%s" % (head, n_dup, sep, rest)
            dirty = dirty or len(msgs) > 1
            remaining = msgs[skip:]
            if budget is not None:
                if len(remaining) > budget and sent:
                    break                    # 留下輪;cursor 停在上一 entry
                budget -= len(remaining)
            if skip:
                log.info("resume %s at chunk %d/%d", entry_id, skip + 1, len(msgs))
            notified = False
            for i, content in enumerate(remaining, start=skip):
                if limiter is not None:
                    limiter.acquire()
                try:
                    try:
                        post(urls[cls], content)
                    except PermanentPostError as e:
                        log.warning("HTTP %d on %s chunk %d — retrying once",
                                    e.status, entry_id, i)
                        sleep(POST_SLEEP)
                        post(urls[cls], content)
                except PermanentPostError as e:
                    # 永久拒收:進 dead-letter,進度越過此 chunk,不卡住佇列
                    _dead_letter(r, entry_id, i, fields, e)
                    if not notified:
                        dead_notifier.entry_dead(entry_id, fields.get("topic"),
                                                 e.status, e.body)
                        notified = True
                if len(msgs) > 1:
                    r.set(PARTIAL_KEY, "%s:%d" % (entry_id, i + 1))
                sleep(POST_SLEEP)
            sent += 1
            _dedupe_record(r, sig, now_ts)
            log.info("sent %s topic=%s class=%s msgs=%d",
                    entry_id, fields.get("topic"), cls, len(remaining))
        r.set(CURSOR_KEY, entry_id)   # 送出(或略過)成功才前移
        if dirty:
            r.delete(PARTIAL_KEY)     # cursor 已前移後才清;中間 crash 也只留無害殘留
    return sent


def _init_cursor(r) -> str:
    entries = r.xrevrange(STREAM_KEY, "+", "-", count=1)
    init = entries[0][0] if entries else "0-0"
    r.set(CURSOR_KEY, init)
    log.info("cursor initialized at %s (歷史不回灌)", init)
    return init


def run_once(r, url, verbose: bool = False) -> int:
    """一次性模式:讀 cursor 之後的新訊息並送出。url 可為單一字串或 class→url dict。
    以送出訊息數為預算,超出的 entry 整個留給下輪(entry 級原子性)。
    回傳送出的 entry 數。"""
    last_id = r.get(CURSOR_KEY)
    if last_id is None:
        _init_cursor(r)
        return 0
    entries = r.xrange(STREAM_KEY, "(" + last_id, "+", count=MAX_PER_RUN)
    return forward_entries(r, entries, url, budget=MAX_MSGS_PER_RUN, verbose=verbose)


# ------------------------------------------------------------------ #
# Health / alerting (never through Discord)
# ------------------------------------------------------------------ #
def _iso(ts) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else ""


def macos_notify(title: str, msg: str) -> None:
    """本機通知中心(不需網路;Discord 可能正是壞掉的那一端)。"""
    try:
        subprocess.run(["osascript",
                        "-e", "on run argv",
                        "-e", 'display notification (item 2 of argv) with title '
                              '(item 1 of argv) sound name "Basso"',
                        "-e", "end run", title, msg[:200]],
                       capture_output=True, timeout=10)
    except Exception as e:  # noqa: BLE001
        log.error("osascript notification failed: %s", e)


class ForwardHealth:
    """連續失敗追蹤;每個 streak 只通知一次(streak≥3 或持續 >5 分鐘),恢復即清除。"""

    def __init__(self, clock=time.time, notify=macos_notify,
                 streak_alert: int = ALERT_STREAK, persist_alert_s: float = ALERT_PERSIST_S):
        self.clock, self.notify = clock, notify
        self.streak_alert, self.persist_alert_s = streak_alert, persist_alert_s
        self.fail_streak = 0
        self.first_fail_ts = None
        self.alerted = False
        self.last_ok_ts = None
        self.last_err = ""
        self.last_err_ts = None

    def record_ok(self) -> None:
        if self.fail_streak:
            log.info("recovered after %d consecutive failure(s)", self.fail_streak)
        self.fail_streak, self.first_fail_ts, self.alerted = 0, None, False
        self.last_ok_ts = self.clock()

    def record_fail(self, err) -> bool:
        now = self.clock()
        self.fail_streak += 1
        if self.first_fail_ts is None:
            self.first_fail_ts = now
        self.last_err = ("%s: %s" % (type(err).__name__, err))[:300]
        self.last_err_ts = now
        log.warning("delivery failure #%d: %s", self.fail_streak, self.last_err)
        if not self.alerted and (self.fail_streak >= self.streak_alert
                                 or now - self.first_fail_ts > self.persist_alert_s):
            self.alerted = True
            msg = "discord-forward 連續失敗 %d 次 (%ds): %s" % (
                self.fail_streak, int(now - self.first_fail_ts), self.last_err)
            log.error("ALERT (macOS notification): %s", msg)
            self.notify("discord-forward", msg)
            return True
        return False

    def snapshot(self) -> dict:
        return {
            "status": "failing" if self.fail_streak else "ok",
            "fail_streak": str(self.fail_streak),
            "last_ok_ts": _iso(self.last_ok_ts),
            "last_err": self.last_err,
            "last_err_ts": _iso(self.last_err_ts),
            "heartbeat_ts": _iso(self.clock()),
        }

    def write(self, r) -> None:
        r.hset(HEALTH_KEY, mapping=self.snapshot())


# ------------------------------------------------------------------ #
# Daemon
# ------------------------------------------------------------------ #
def daemon_step(r, urls, *, block_ms: int = BLOCK_MS, limiter=None,
                post=None, sleep=None) -> int:
    """一輪:XREAD BLOCK 等新 entry → 轉發。錯誤往上丟給 run_daemon 處理。"""
    last_id = r.get(CURSOR_KEY)
    if last_id is None:
        _init_cursor(r)
        return 0
    res = r.xread({STREAM_KEY: last_id}, count=MAX_PER_RUN, block=block_ms)
    entries = res[0][1] if res else []
    if not entries:
        return 0
    return forward_entries(r, entries, urls, limiter=limiter, post=post, sleep=sleep)


def make_redis(block_ms: int = BLOCK_MS):
    import redis
    return redis.Redis(host=os.environ.get("REDIS_HOST", "localhost"),
                       port=int(os.environ.get("REDIS_PORT", "6379")),
                       decode_responses=True,
                       socket_timeout=block_ms / 1000.0 + 10,
                       socket_connect_timeout=5)


def run_daemon(make_r, urls, *, health=None, limiter=None, block_ms: int = BLOCK_MS,
               post=None, sleep=time.sleep, should_stop=lambda: False,
               max_iterations=None) -> None:
    """常駐迴圈。任何 Redis/網路錯誤都不會讓它結束:記錄、退避、cursor 不動。"""
    health = health or ForwardHealth()
    limiter = limiter or RateLimiter(sleep=sleep)
    r, it = None, 0
    log.info("daemon started (XREAD BLOCK %dms, %d msgs/min)", block_ms, limiter.max_events)
    while not should_stop() and (max_iterations is None or it < max_iterations):
        it += 1
        try:
            if r is None:
                r = make_r()
            daemon_step(r, urls, block_ms=block_ms, limiter=limiter, post=post, sleep=sleep)
            health.record_ok()
            failed = False
        except Exception as e:  # noqa: BLE001 — 守護程序不可被任何錯誤殺死
            health.record_fail(e)
            failed = True
        if r is not None:
            try:
                health.write(r)
            except Exception as e:  # noqa: BLE001
                log.debug("health write failed: %s", e)
        if failed:
            sleep(min(BACKOFF_BASE_S * 2 ** (health.fail_streak - 1), BACKOFF_MAX_S))
    log.info("daemon stopped")


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stdout, force=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="送一則測試訊息後結束")
    ap.add_argument("--daemon", action="store_true",
                    help="常駐:XREAD BLOCK 即時轉發 (launchd KeepAlive)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    setup_logging(args.verbose)

    urls = resolve_targets()
    if args.test:
        post_discord(urls["system"],
                     "**[discord-forward]** ✅ 推送系統測試 — claude:inbox → Discord 通道已就緒")
        log.info("test message sent")
        return 0

    if args.daemon:
        stop = {"flag": False}

        def _term(signum, frame):
            log.info("signal %d received, stopping", signum)
            stop["flag"] = True
        signal.signal(signal.SIGTERM, _term)
        signal.signal(signal.SIGINT, _term)
        log.info("routing: %s", ", ".join(
            "%s=%s" % (c, "bot:%s" % t.channel_id if isinstance(t, BotTarget) else "webhook")
            for c, t in urls.items()))
        run_daemon(make_redis, urls, should_stop=lambda: stop["flag"])
        return 0

    sent = run_once(make_redis(), urls, verbose=args.verbose)
    if sent or args.verbose:
        log.info("forwarded %d message(s)", sent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
