#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""priced_in_watch.py — 已反映年數燈 (plan docs/plans/2026-12-07-priced-in-years-light.md).

用戶 2026-12-04「如何從本益比分析出今年的價格已經反映到 2027」、12-07「每天推播，
並且作為 regime 分析的依據」。

  implied_eps = 價格 ÷ fair_pe (個股 = 自身近四季本益比歷史中位; 指數 = inputs 指定)
  years_ahead = implied_eps 落在 EPS 預估路徑上第幾年 (當年 = 0, 對數內插/外推)
  燈: <0.5 🟢 / 0.5–1.0 🟡 已反映次年大半 / ≥1.0 🔴 已反映次年全年以上

輸入 (人工每月): data/priced_in_inputs.json (EPS 預估 + 來源 + updated)
輸出: claude:inbox topic=priced-in、data/priced_in_state.json、Redis h:agent:priced_in
      market_regime.get_regime() 帶 priced_in → banner() 指數 🔴 時加估值警示行

CLI:
    python scripts/priced_in_watch.py            # 計算 + 推播
    python scripts/priced_in_watch.py --dry-run  # 只印
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import statistics
import subprocess
import sys
import time as _time
from pathlib import Path

TZ_TPE = dt.timezone(dt.timedelta(hours=8))
REPO = Path(__file__).resolve().parents[1]
INPUTS_PATH = REPO / "data" / "priced_in_inputs.json"
STATE_PATH = REPO / "data" / "priced_in_state.json"
EVENTS_PATH = REPO / "data" / "eps_revision_events.jsonl"   # satellite_paper 策略 A
PE_DIR = REPO / "data" / "pe_history"
BWIBBU_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU"
INBOX_STREAM = "claude:inbox"
REDIS_KEY = "h:agent:priced_in"
TOPIC = "priced-in"
STALE_DAYS = 45
YEARS_CAP = 9.9
HIST_START_YEAR = 2012


# ------------------------------------------------------------------ #
# Pure
# ------------------------------------------------------------------ #
def years_ahead(implied: float, eps: dict, base_year: int):
    """implied EPS 在預估路徑上的位置 (年)。缺當年或次年預估 → None。"""
    eps = {int(k): float(v) for k, v in eps.items() if v}
    if base_year not in eps or base_year + 1 not in eps or implied <= 0:
        return None
    pts = [(y - base_year, eps[y]) for y in sorted(eps) if y >= base_year]
    for (x0, e0), (x1, e1) in zip(pts, pts[1:]):
        if e0 < implied <= e1:
            return round(x0 + (x1 - x0) * math.log(implied / e0) / math.log(e1 / e0), 2)
    (x0, e0), (x1, e1) = (pts[0], pts[1]) if implied <= pts[0][1] else (pts[-2], pts[-1])
    if e1 <= e0:
        return YEARS_CAP if implied > e0 else -1.0   # 下滑路徑: 低於當年 = 地板
    x = x0 + (x1 - x0) * math.log(implied / e0) / math.log(e1 / e0)
    return round(max(min(x, YEARS_CAP), -1.0), 2)


def light(y) -> str:
    if y is None:
        return "⚪"
    if y >= 1.0:
        return "🔴"
    return "🟡" if y >= 0.5 else "🟢"


def fair_pe(values) -> float | None:
    v = [x for x in values if x]
    return round(statistics.median(v), 1) if v else None


def _roc_date(s: str) -> str:
    y, rest = s.split("年")
    m, d = rest.replace("日", "").split("月")
    return "%04d-%02d-%02d" % (int(y) + 1911, int(m), int(d))


def _num(x):
    try:
        v = float(str(x).replace(",", ""))
    except ValueError:
        return None
    return v or None


def parse_bwibbu(j: dict) -> list:
    """TWSE BWIBBU (個股月查詢) → [(iso_date, pe, pb)]；新舊欄位順序皆可。"""
    f = j.get("fields") or []
    if "本益比" not in f:
        return []
    ipe, ipb = f.index("本益比"), f.index("股價淨值比")
    return [(_roc_date(r[0]), _num(r[ipe]), _num(r[ipb])) for r in j.get("data") or []]


def inputs_stale(updated, today: dt.date) -> bool:
    if not updated:
        return True
    return (today - dt.date.fromisoformat(updated)).days > STALE_DAYS


def evaluate(name: str, price: float, fpe, eps: dict, base_year: int, **extra) -> dict:
    implied = round(price / fpe, 1) if fpe else None
    y = years_ahead(implied, eps, base_year) if implied else None
    nxt = (eps or {}).get(base_year + 1) or (eps or {}).get(str(base_year + 1))
    extra.setdefault("ladder", price_ladder(fpe, eps, base_year))
    return dict(name=name, price=price, fair_pe=fpe, implied_eps=implied,
                fwd_pe=round(price / float(nxt), 2) if nxt else None,
                years_ahead=y, light=light(y), **extra)


EST_STALE_DAYS = 60


def format_message(rows: list, as_of: str, stale: bool, diffs=None) -> str:
    lines = ["📐 已反映年數燈 %s (價格÷歷史中位本益比 → 落在 EPS 預估路徑第幾年)" % as_of]
    for r in rows:
        y = "—" if r["years_ahead"] is None else "%+.2f 年" % r["years_ahead"]
        pct = ""
        if r.get("pe_pctl") is not None:
            pct = " | 近四季 PE %.1f (第 %d 百分位, n=%d)" % (r["trail_pe"], r["pe_pctl"], r["n_hist"])
        if r.get("confidence") == "low":
            pct += " ⚠️低信心預估"
        if (r.get("est_age") or 0) > EST_STALE_DAYS:
            pct += " ⚠️預估 %d 天前" % r["est_age"]
        lad = r.get("ladder")
        lad_t = " | 價值/中/滿 %s" % "/".join("{:,}".format(x) for x in lad) if lad else ""
        lines.append("%s %s: 價 %s ÷ %s 倍 = 需 EPS %s → %s | 次年 PE %s%s%s | 技術 %s" % (
            r["light"], r["name"], "{:,.0f}".format(r["price"]), r["fair_pe"],
            r["implied_eps"], y, r["fwd_pe"], lad_t, pct, tech_text(r.get("tech"))))
    lines.append("🟢 <0.5 / 🟡 0.5–1 已反映次年大半 / 🔴 ≥1 已反映次年全年以上 → 收割槓桿層 (配合 euphoria_top)")
    lines.append("回測 (analysis/value_tech_backtest_20261209.md): 個股/ETF 用估值擇時賣出或延後投入皆輸買進持有"
                 " → 燈號用於槓桿層收割、回撤控管與新資金選標的, 核心持股不因紅燈賣")
    if diffs:
        lines.append("🔄 EPS 共識更新 (FactSet): " + "; ".join(diffs))
    if stale:
        lines.append("⚠️ 指數 EPS 輸入過期 (>%d 天) — 請更新 data/priced_in_inputs.json" % STALE_DAYS)
    return "\n".join(lines)


def price_ladder(fpe, eps: dict, base_year: int):
    """(價值線, 中線, 滿價線) = fair_pe × (當年 EPS, 兩年幾何平均, 次年 EPS)；缺年 → None。"""
    e = {int(k): float(v) for k, v in (eps or {}).items() if v}
    if not fpe or base_year not in e or base_year + 1 not in e:
        return None
    a, b = e[base_year], e[base_year + 1]
    return tuple(int(round(fpe * x)) for x in (a, math.sqrt(a * b), b))


def tech_status(closes: list):
    """收盤序列 (舊→新, ≥40) → 站上 MA20 / MA20 上彎 (vs 5 日前) / 近 20 日低點高於前 20 日。"""
    if len(closes) < 40:
        return None
    ma = lambda k: sum(closes[len(closes) - k - 20:len(closes) - k]) / 20   # noqa: E731
    return {"above_ma20": closes[-1] > ma(0), "ma20_up": ma(0) > ma(5),
            "higher_low": min(closes[-20:]) > min(closes[-40:-20])}


def tech_text(st) -> str:
    if not st:
        return "—"
    t = ("站上MA20" if st["above_ma20"] else "MA20下") + ("↑" if st["ma20_up"] else "↓")
    return t + (" 低點墊高" if st["higher_low"] else "")


MIN_ANALYSTS = 5


def parse_factset(html: str):
    """鉅亨「Factset 最新調查」文章 → {"eps": {年: 中位數}, "n_analysts": n}；失敗 None。"""
    import re
    i = html.find("<table")
    if i < 0:
        return None
    rows = re.findall(r"<tr.*?</tr>", html[i:html.find("</table>", i)], re.S)
    cells = [[re.sub(r"<[^>]+>", "", c).strip()
              for c in re.findall(r"<t[dh][^>]*>.*?</t[dh]>", r, re.S)] for r in rows]
    if not cells or "預估值" not in cells[0][0]:
        return None
    years = [re.match(r"(\d{4})", h).group(1) for h in cells[0][1:]]
    med = next((r for r in cells[1:] if r and r[0] == "中位數"), None)
    if not med:
        return None
    eps = {}
    for y, v in zip(years, med[1:]):
        num = _num(re.sub(r"\(.*\)", "", v))
        if num:
            eps[y] = num
    m = re.search(r"共(\d+)位分析師", html)
    return {"eps": eps, "n_analysts": int(m.group(1)) if m else None} if eps else None


def revision_events(code: str, old: dict, new: dict, date: str) -> list:
    """FactSet 中位數變動 → 事件 (satellite_paper 策略 A 讀 data/eps_revision_events.jsonl)。"""
    return [{"date": date, "code": code, "year": y, "old": old[y], "new": v}
            for y, v in new.items() if y in (old or {}) and old[y] != v]


def merge_consensus(inputs: dict, code: str, got: dict, date: str, url: str) -> list:
    """FactSet 中位數寫入 inputs (manual=True 的不動)；回傳變動描述。"""
    spec = inputs.setdefault("stocks", {}).setdefault(code, {})
    if spec.get("manual"):
        return []
    old = dict(spec.get("eps") or {})
    diffs = ["%s %s: %s→%s" % (spec.get("name", code), y, old.get(y), v)
             for y, v in got["eps"].items() if old.get(y) != v and y in old]
    spec["eps"] = dict(got["eps"])
    n = got.get("n_analysts")
    spec["source"] = "FactSet 中位 (%s 位分析師) via 鉅亨 %s %s" % (n, date, url)
    spec["consensus_date"] = date
    if n is not None and n < MIN_ANALYSTS:
        spec["confidence"] = "low"
    else:
        spec.pop("confidence", None)
    return diffs


# ------------------------------------------------------------------ #
# I/O
# ------------------------------------------------------------------ #
def update_consensus(inputs: dict, record: bool = True) -> list:
    """news_items 每檔最新 FactSet 文章 (tmf-news-collector 20:05 已收) → 抓頁面解析。"""
    import requests
    sys.path.insert(0, str(REPO / "scripts"))
    import psycopg2
    from position_watch import DB
    diffs = []
    with psycopg2.connect(**DB) as c, c.cursor() as cur:
        for code, spec in (inputs.get("stocks") or {}).items():
            # 只有「EPS 預估」類文章附逐年表 (「目標價」類沒有)
            cur.execute("select announce_date, url from news_items where title ilike %s "
                        "and title ilike %s and title like %s "
                        "order by announce_date desc limit 1",
                        ("%factset%", "%EPS%", "%%(%s-TW)%%" % code))
            r = cur.fetchone()
            if not r or spec.get("manual") or spec.get("consensus_date") == r[0].isoformat():
                continue
            html = None
            for _ in range(3):
                try:
                    html = requests.get(r[1], timeout=30,
                                        headers={"User-Agent": "Mozilla/5.0"}).text
                    break
                except Exception as e:               # noqa: BLE001
                    print("[warn] factset fetch %s: %s" % (code, e), file=sys.stderr)
                    _time.sleep(5)
            if html is None:
                continue
            got = parse_factset(html)
            if got:
                evs = revision_events(code, dict(spec.get("eps") or {}), got["eps"],
                                      r[0].isoformat())
                diffs += merge_consensus(inputs, code, got, r[0].isoformat(), r[1])
                if evs and record and not spec.get("manual"):
                    with EVENTS_PATH.open("a", encoding="utf-8") as f:
                        for e in evs:
                            f.write(json.dumps(e, ensure_ascii=False) + "\n")
            _time.sleep(1.0)
    return diffs
def _fetch_month(code: str, yyyymm01: str) -> list:
    import requests
    for _ in range(3):
        try:
            r = requests.get(BWIBBU_URL, params={"date": yyyymm01, "stockNo": code,
                                                 "response": "json"}, timeout=15)
            return parse_bwibbu(r.json())
        except Exception:                            # noqa: BLE001
            _time.sleep(10)
    return []


def pe_history(code: str, today: dt.date) -> list:
    """快取 data/pe_history/<code>.json: 2012 起每季 1 個月 + 當月 (每次刷新)。"""
    path = PE_DIR / ("%s.json" % code)
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {"months": {}}
    months = cache["months"]
    want = ["%d%02d01" % (y, m) for y in range(HIST_START_YEAR, today.year + 1)
            for m in (1, 4, 7, 10) if (y, m) <= (today.year, today.month)]
    want.append(today.strftime("%Y%m01"))
    for k in want:
        if k in months and k != today.strftime("%Y%m01"):
            continue
        months[k] = _fetch_month(code, k)
        _time.sleep(3.2)                             # TWSE rate limit
    PE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    rows = {d: (pe, pb) for v in months.values() for d, pe, pb in v}
    return sorted((d, pe, pb) for d, (pe, pb) in rows.items())


def _db():
    sys.path.insert(0, str(REPO / "scripts"))
    import psycopg2
    from position_watch import DB
    return psycopg2.connect(**DB)


def close_history(code: str, n: int = 60):
    """stock_quote_daily → (最新日, 最新收盤, 收盤序列 舊→新)。"""
    with _db() as c, c.cursor() as cur:
        cur.execute("select date, close from stock_quote_daily where code=%s "
                    "order by date desc limit %s", (code, n))
        rows = cur.fetchall()[::-1]
    if not rows:
        return None, None, []
    return rows[-1][0].isoformat(), float(rows[-1][1]), [float(r[1]) for r in rows]


def index_history(n: int = 60):
    """當日收盤: TWSE FMTQIK; 歷史: asia_index_daily TWII (20:45 才進當日, 故補上 FMTQIK)。"""
    sys.path.insert(0, str(REPO / "scripts"))
    from market_regime import fetch_months
    rows = sorted(fetch_months(), key=lambda r: r["date"])
    d, px = rows[-1]["date"], float(rows[-1]["taiex"])
    try:
        with _db() as c, c.cursor() as cur:
            cur.execute("select (ts at time zone 'Asia/Taipei')::date, close from asia_index_daily "
                        "where symbol='TWII' order by ts desc limit %s", (n,))
            hist = [(r[0].isoformat(), float(r[1])) for r in cur.fetchall()[::-1]]
    except Exception:                                # noqa: BLE001
        hist = []
    closes = [c for dd, c in hist if dd < d] + [px]
    return d, px, closes


def build(inputs: dict, today: dt.date) -> tuple[list, str]:
    base = today.year
    rows, as_of = [], None
    idx = inputs.get("index") or {}
    if idx:
        d, px, closes = index_history()
        as_of = d
        rows.append(evaluate("加權指數", px, idx.get("fair_pe", 16.0), idx.get("eps", {}), base,
                             key="index", tech=tech_status(closes)))
    for code, spec in (inputs.get("stocks") or {}).items():
        hist = pe_history(code, today)
        pes = [pe for _, pe, _ in hist]
        d, px, closes = close_history(code)
        if px is None:
            continue
        as_of = as_of or d
        fpe = fair_pe(pes)
        trail = next((pe for _, pe, _ in reversed(hist) if pe), None)
        valid = [p for p in pes if p]
        pctl = round(100 * sum(p < trail for p in valid) / len(valid)) if trail and valid else None
        rows.append(evaluate("%s %s" % (code, spec.get("name", "")), px, fpe, spec.get("eps", {}),
                             base, key=code, trail_pe=trail, pe_pctl=pctl, n_hist=len(valid),
                             confidence=spec.get("confidence"), tech=tech_status(closes),
                             est_age=(today - dt.date.fromisoformat(spec["consensus_date"])).days
                             if spec.get("consensus_date") else None))
    return rows, as_of or today.isoformat()


def push(msg: str, as_of: str, state: dict) -> bool:
    fields = ["ts", dt.datetime.now(TZ_TPE).isoformat(), "from", "priced_in_watch",
              "topic", TOPIC, "tags", "valuation,regime", "as_of", as_of, "msg", msg,
              "report_path", str(STATE_PATH.relative_to(REPO))]
    r = subprocess.run(["redis-cli", "XADD", INBOX_STREAM, "*", *fields],
                       capture_output=True, text=True, timeout=10)
    idx = next((x for x in state["rows"] if x.get("key") == "index"), None)
    if idx:
        h = {k: "" if v is None else str(v) for k, v in idx.items()}
        h["as_of"] = as_of
        subprocess.run(["redis-cli", "HSET", REDIS_KEY, *[s for kv in h.items() for s in kv]],
                       capture_output=True, text=True, timeout=10)
    return r.returncode == 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="已反映年數燈")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-update", action="store_true", help="不抓 FactSet 共識")
    args = ap.parse_args(argv)
    today = dt.datetime.now(TZ_TPE).date()
    inputs = json.loads(INPUTS_PATH.read_text(encoding="utf-8"))
    diffs = [] if args.no_update else update_consensus(inputs, record=not args.dry_run)
    if not args.dry_run:
        INPUTS_PATH.write_text(json.dumps(inputs, ensure_ascii=False, indent=1), encoding="utf-8")
    rows, as_of = build(inputs, today)
    stale = inputs_stale(inputs.get("updated"), today)
    msg = format_message(rows, as_of, stale, diffs)
    print(msg)
    if args.dry_run:
        return 0
    state = {"as_of": as_of, "computed": today.isoformat(), "stale_inputs": stale, "rows": rows}
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = push(msg, as_of, state)
    print("[info] inbox push %s" % ("ok" if ok else "FAILED"), file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
