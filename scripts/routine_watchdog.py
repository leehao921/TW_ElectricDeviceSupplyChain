"""routine_watchdog.py — self-heal missed daily launchd routines.

launchd StartCalendarInterval jobs do NOT catch up a run missed while the Mac was
asleep/off (e.g. the 2026-07-07 18:27 reboot that skipped bb-squeeze/bb-followthrough).
This watchdog polls the shared ``claude:inbox`` stream — where every TW daily routine
already publishes a ``topic`` — and, for any routine that hasn't fired on a trading day:

  * within its same-day usefulness window → re-runs it via ``launchctl kickstart -k``
    (launchd supplies the job's identical env/args — no command duplication here);
  * past that window (data would be stale) → pushes a one-shot alert to the inbox.

Detection reuses ``inbox_view.parse_id_ts``; scheduling mirrors the machine's standard
``RunAtLoad=true + StartInterval`` polling agents (system-watchdog, agent-thresholds).

Run:
    python scripts/routine_watchdog.py                 # real poll (launchd)
    python scripts/routine_watchdog.py --dry-run       # decide + print, no side effects
    python scripts/routine_watchdog.py --dry-run --pretend-missed bb-squeeze --now 2026-07-08T18:30

Exit code is always 0 (a watchdog must not flap launchd's KeepAlive/last-exit state).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path

import redis

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from inbox_view import parse_id_ts  # noqa: E402  (reuse stream-id → datetime)

INBOX_STREAM = "claude:inbox"
ALERT_TOPIC = "routine-watchdog"
DEFAULT_STATE = REPO / "data" / "routine_watchdog_state.json"
DEFAULT_HOLIDAYS = REPO / "data" / "tw_market_holidays.txt"

GRACE = timedelta(minutes=2)       # wait this long after sched before acting
COOLDOWN = timedelta(minutes=30)   # min gap between kickstarts of the same job
INBOX_SCAN = 400                   # entries to pull from the stream tail


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #
@dataclass
class Check:
    topic: str
    label: str          # launchd label to kickstart
    key: str            # unique state key (topic, or topic:slot)
    sched: time         # scheduled fire time
    window_end: time    # last wall-clock time an auto-rerun is still useful
    slot: str | None = None   # ma-touch: substring that must appear in the msg


# One row per launchd job. ma-touch is one topic across 3 slots → expanded below.
_REGISTRY = [
    # topic, label-suffix, sched, window_end
    ("pb-lights", "pb-lights", time(8, 35), time(13, 30)),
    # disposition-alert 僅在持股/BB 交集時推 → 非心跳, 不列管; 由每次必推的 track 證明執行
    ("disposition-track", "disposition-daily", time(8, 35), time(13, 30)),
    ("ddr-price", "ddr-price", time(8, 20), time(13, 30)),
    ("brent-watch", "brent-watch", time(8, 25), time(13, 30)),
    ("etf-00891", "etf-00891-watch", time(8, 30), time(13, 30)),
    ("memory-cycle", "memory-cycle", time(8, 40), time(13, 30)),
    ("buy-list", "buy-list-daily", time(8, 50), time(13, 30)),
    ("bb-squeeze", "bb-squeeze", time(14, 30), time(23, 59)),
    ("bb-followthrough", "bb-followthrough", time(15, 30), time(23, 59)),
    ("etf-smart-money", "etf-smart-money", time(19, 30), time(23, 59)),
    ("routine-synthesis", "daily-synthesis", time(15, 50), time(23, 59)),
    ("foreign-structure", "foreign-structure", time(17, 10), time(23, 59)),
    ("warrant-flow", "warrant-flow", time(17, 40), time(23, 59)),
    ("margin-vix", "margin-vix", time(18, 10), time(23, 59)),
    ("geo-composite", "geo-composite", time(18, 20), time(23, 59)),
    ("txf-levels", "txf-level-map", time(8, 40), time(13, 30)),
    ("signal-scan", "signal-scan", time(17, 50), time(23, 59)),
    ("position-watch", "position-watch", time(15, 10), time(23, 59)),
    ("priced-in", "priced-in", time(15, 40), time(23, 59)),
    ("satellite-paper", "satellite-paper", time(18, 5), time(23, 59)),
    ("news-pulse", "news-pulse", time(20, 35), time(23, 59)),
    ("db-backup", "db-backup", time(21, 30), time(23, 59)),
    ("fundamentals-sync", "fundamentals-sync", time(18, 40), time(23, 59)),
]

# ma-touch: shared topic, 3 intraday slots, only useful while the session is open.
_MA_TOUCH_SLOTS = [
    ("preopen", "ma-touch-preopen", time(9, 30)),
    ("noon", "ma-touch-noon", time(12, 0)),
    ("close", "ma-touch-close", time(13, 20)),
]
_MA_TOUCH_WINDOW_END = time(13, 35)


def build_checks() -> list[Check]:
    checks: list[Check] = []
    for topic, suffix, sched, wend in _REGISTRY:
        checks.append(Check(topic=topic, label=f"com.lulala.{suffix}", key=topic,
                            sched=sched, window_end=wend))
    for slot, suffix, sched in _MA_TOUCH_SLOTS:
        checks.append(Check(topic="ma-touch", label=f"com.lulala.{suffix}",
                            key=f"ma-touch:{slot}", sched=sched,
                            window_end=_MA_TOUCH_WINDOW_END, slot=slot))
    return checks


# --------------------------------------------------------------------------- #
# Pure logic
# --------------------------------------------------------------------------- #
def is_trading_day(now: datetime, holidays: set[str]) -> bool:
    """Mon–Fri and not a listed TW market holiday (YYYY-MM-DD)."""
    if now.weekday() >= 5:            # 5=Sat, 6=Sun
        return False
    return now.date().isoformat() not in holidays


def fired_today(entries, topic: str, since: time, now: datetime,
                slot: str | None = None) -> bool:
    """True if an inbox entry for ``topic`` (and ``slot`` token, if given) exists on
    ``now``'s date at or after ``since``.

    ``entries`` is an XREVRANGE-style list of ``(id_str, {field: value})``.
    """
    today = now.date()
    for entry_id, fields in entries:
        if fields.get("topic") != topic:
            continue
        if slot is not None and f"({slot})" not in (fields.get("msg") or ""):
            continue
        ts = parse_id_ts(entry_id)
        if ts.date() == today and ts.time() >= since:
            return True
    return False


def decide(check: Check, now: datetime, *, fired: bool,
           last_kick: datetime | None) -> str:
    """Return NONE | KICKSTART | ALERT for one check (trading-day already confirmed)."""
    if fired:
        return "NONE"
    if now < datetime.combine(now.date(), check.sched) + GRACE:
        return "NONE"                                    # not due yet
    if now.time() <= check.window_end:
        if last_kick is None or (now - last_kick) >= COOLDOWN:
            return "KICKSTART"
        return "NONE"                                    # kicked recently, let it land
    return "ALERT"                                       # past window → stale


# --------------------------------------------------------------------------- #
# IO
# --------------------------------------------------------------------------- #
def make_redis_client() -> redis.Redis:
    return redis.Redis(
        host=os.environ.get("REDIS_HOST", "localhost"),
        port=int(os.environ.get("REDIS_PORT", "6379")),
        decode_responses=True,
    )


def fetch_inbox_entries(client) -> list:
    """Newest-first list of (id, fields) from the inbox stream tail."""
    return client.xrevrange(INBOX_STREAM, max="+", min="-", count=INBOX_SCAN)


def load_holidays(path: Path) -> set[str]:
    if not path.exists():
        return set()
    out = set()
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(line)
    return out


def load_state(path: Path) -> dict:
    if not path.exists():
        return {"last_kick": {}, "alerted": {}}
    try:
        d = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        d = {}
    d.setdefault("last_kick", {})
    d.setdefault("alerted", {})
    return d


def save_state(state: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False))


# --------------------------------------------------------------------------- #
# Host health — macOS ~49.7-day TCP timer stall (2026-10-03)
# --------------------------------------------------------------------------- #
# After ~2^32 ms of uptime macOS stops expiring TIME_WAIT; on 10/03 (50.5 days up)
# 29k sockets exhausted the 16,384 ephemeral ports and every new connection failed —
# Redis, TWSE, GitHub, and the options-iv container crash-looped. Only a reboot clears it.
UPTIME_WARN_DAYS = 45.0
TIME_WAIT_WARN = 10_000


def host_health(uptime_days: float, time_wait: int) -> list[str]:
    msgs = []
    if uptime_days >= UPTIME_WARN_DAYS:
        msgs.append(f"🚨 Mac 已開機 {uptime_days:.0f} 天 — macOS 約 49.7 天後 TCP TIME_WAIT 不再過期、"
                    f"臨時埠會耗盡 (2026-10-03 事故), 請於休市時重開機")
    if time_wait >= TIME_WAIT_WARN:
        msgs.append(f"🚨 TIME_WAIT {time_wait:,} 筆 (臨時埠共 16,384) — 連線即將/已經耗盡, 需重開機")
    return msgs


def _uptime_days() -> float:
    out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True).stdout
    boot = int(out.split("sec =")[1].split(",")[0])
    return (datetime.now().timestamp() - boot) / 86400


def _time_wait_count() -> int:
    out = subprocess.run(["netstat", "-an", "-p", "tcp"], capture_output=True, text=True).stdout
    return sum(1 for line in out.splitlines() if line.rstrip().endswith("TIME_WAIT"))


def check_host(state: dict, now: datetime, dry_run: bool) -> bool:
    """Once a day: alert via inbox, else a local macOS notification (no TCP needed —
    when ports are exhausted the inbox is unreachable too). Returns True if state changed."""
    try:
        msgs = host_health(_uptime_days(), _time_wait_count())
    except Exception as e:  # noqa: BLE001
        print(f"[error] host health probe failed: {e}", file=sys.stderr)
        return False
    today = now.date().isoformat()
    if not msgs or state.get("host_alerted") == today:
        return False
    for m in msgs:
        print(m + ("  [dry-run]" if dry_run else ""))
    if dry_run:
        return False
    msg = "\n".join(msgs)
    try:
        make_redis_client().xadd(INBOX_STREAM, {
            "ts": now.astimezone().isoformat(), "from": "routine_watchdog", "topic": ALERT_TOPIC,
            "tags": "watchdog,host,alert", "as_of": today, "msg": msg})
    except Exception:  # noqa: BLE001
        notify_local(msgs[0])
    state["host_alerted"] = today
    return True


# --------------------------------------------------------------------------- #
# Infra health. 2026-12-12: the Redis primary sat at maxmemory evicting keys, the
# Docker replica restart-looped 224x, tmf-redis-bar-sync 39,370x (futures_ohlcv
# stale for 10 weeks) and the Docker VM disk hit 100% — with no alert anywhere.
REDIS_MEM_WARN = 0.85
VM_DISK_WARN_PCT = 85.0
RESTART_DELTA_WARN = 5          # restarts between two watchdog runs (30 min)
DOCKER = "/usr/local/bin/docker"
VM_DISK_PROBE_CONTAINER = "trading-timescaledb"   # /etc/hosts sits on the VM disk


def infra_health(cur: dict, prev: dict) -> list[str]:
    msgs = []
    used, cap = cur.get("redis_used", 0), cur.get("redis_max", 0)
    if cap and used / cap >= REDIS_MEM_WARN:
        msgs.append(f"🚨 Redis 記憶體 {used / cap:.0%} ({used / 2**30:.1f}/{cap / 2**30:.0f}GB)"
                    f" — 逼近 maxmemory 會開始淘汰 key, 查哪類 key 在長")
    evicted = cur.get("evicted", 0) - prev.get("evicted", cur.get("evicted", 0))
    if evicted > 0:
        msgs.append(f"🚨 Redis 自上次巡檢淘汰了 {evicted:,} 個 key — 資料正在被丟棄")
    disk = cur.get("vm_disk_pct", 0.0)
    if disk >= VM_DISK_WARN_PCT:
        msgs.append(f"🚨 Docker VM 磁碟 {disk:.0f}% — 滿了會讓 VM 內所有容器寫入失敗")
    before = prev.get("restarts", {})
    loops = sorted((n - before[name], name) for name, n in cur.get("restarts", {}).items()
                   if name in before and n - before[name] >= RESTART_DELTA_WARN)
    if loops:
        msgs.append("🚨 容器重啟循環: " + ", ".join(f"{name} +{d}" for d, name in reversed(loops)))
    return msgs


def probe_infra() -> dict:
    info = make_redis_client().info()
    df = subprocess.run([DOCKER, "exec", VM_DISK_PROBE_CONTAINER, "df", "-P", "/etc/hosts"],
                        capture_output=True, text=True, timeout=20).stdout
    ids = subprocess.run([DOCKER, "ps", "-aq"], capture_output=True, text=True,
                         timeout=20).stdout.split()
    out = subprocess.run([DOCKER, "inspect", "--format", "{{.Name}} {{.RestartCount}}", *ids],
                         capture_output=True, text=True, timeout=30).stdout if ids else ""
    restarts = {}
    for line in out.splitlines():
        name, _, count = line.strip().lstrip("/").rpartition(" ")
        if name and count.isdigit():
            restarts[name] = int(count)
    return {"redis_used": int(info["used_memory"]), "redis_max": int(info.get("maxmemory", 0)),
            "evicted": int(info.get("evicted_keys", 0)),
            "vm_disk_pct": float(df.splitlines()[-1].split()[4].rstrip("%")),
            "restarts": restarts}


def _send_alert(msgs: list[str], now: datetime, tags: str) -> None:
    try:
        make_redis_client().xadd(INBOX_STREAM, {
            "ts": now.astimezone().isoformat(), "from": "routine_watchdog", "topic": ALERT_TOPIC,
            "tags": tags, "as_of": now.date().isoformat(), "msg": "\n".join(msgs)})
    except Exception:  # noqa: BLE001
        notify_local(msgs[0])


def check_infra(state: dict, now: datetime, dry_run: bool) -> bool:
    """Every run: compare with the previous snapshot; alert at most once a day.
    Returns True if state changed."""
    try:
        cur = probe_infra()
    except Exception as e:  # noqa: BLE001
        print(f"[error] infra probe failed: {e}", file=sys.stderr)
        return False
    msgs = infra_health(cur, state.get("infra_prev", {}))
    for m in msgs:
        print(m + ("  [dry-run]" if dry_run else ""))
    if dry_run:
        return False
    state["infra_prev"] = cur
    today = now.date().isoformat()
    if msgs and state.get("infra_alerted") != today:
        _send_alert(msgs, now, "watchdog,infra,alert")
        state["infra_alerted"] = today
    return True


def notify_local(msg: str, title: str = "routine-watchdog") -> None:
    """macOS 通知中心 — 不依賴 TCP / Redis / Discord。"""
    subprocess.run(["osascript", "-e", "on run argv",
                    "-e", 'display notification (item 2 of argv) with title (item 1 of argv) '
                          'sound name "Basso"',
                    "-e", "end run", title, msg[:200]], capture_output=True, timeout=10)


# --------------------------------------------------------------------------- #
# Discord forwarder heartbeat (2026-10-06)
# --------------------------------------------------------------------------- #
# The forwarder daemon writes discord:forward:health.heartbeat_ts every loop (~5 s).
# Its alert path must NOT be the inbox: inbox entries are delivered BY the forwarder.
FORWARDER_HEALTH_KEY = "discord:forward:health"
FORWARDER_STALE = timedelta(minutes=10)


def forwarder_stale(health: dict, now: datetime,
                    max_age: timedelta = FORWARDER_STALE) -> str | None:
    """Reason string if the forwarder heartbeat is missing/older than max_age, else None."""
    raw = (health or {}).get("heartbeat_ts")
    if not raw:
        return "discord-forward 無 heartbeat (discord:forward:health 缺) — daemon 未執行?"
    try:
        hb = datetime.fromisoformat(raw)
    except ValueError:
        return f"discord-forward heartbeat 無法解析: {raw!r}"
    ref = now if now.tzinfo else now.astimezone()
    if hb.tzinfo is None:
        hb = hb.astimezone()
    age = ref - hb
    if age <= max_age:
        return None
    detail = f" status={health.get('status')} last_err={health.get('last_err', '')[:80]}"
    return f"discord-forward heartbeat 停 {int(age.total_seconds() // 60)} 分鐘 ({raw}).{detail}"


def check_forwarder(client, state: dict, now: datetime, dry_run: bool,
                    notify=notify_local) -> bool:
    """Stale heartbeat → ONE local notification per stale heartbeat value; fresh clears.
    Returns True if state changed."""
    try:
        health = client.hgetall(FORWARDER_HEALTH_KEY)
    except Exception as e:  # noqa: BLE001 — Redis down: host check / forwarder itself alert
        print(f"[error] forwarder health unreadable: {e}", file=sys.stderr)
        return False
    reason = forwarder_stale(health, now)
    if reason is None:
        return state.pop("forwarder_alerted", None) is not None and not dry_run
    marker = (health or {}).get("heartbeat_ts") or "missing"
    if state.get("forwarder_alerted") == marker:
        return False
    print(f"FORWARDER {reason}" + ("  [dry-run]" if dry_run else ""))
    if dry_run:
        return False
    notify(reason)
    state["forwarder_alerted"] = marker
    return True


def kickstart(label: str) -> bool:
    """launchctl kickstart -k gui/<uid>/<label> — force launchd to run the job now."""
    target = f"gui/{os.getuid()}/{label}"
    r = subprocess.run(["launchctl", "kickstart", "-k", target],
                       capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        print(f"[error] kickstart {label} failed: {r.stderr.strip()}", file=sys.stderr)
        return False
    return True


def push_alert(client, *, key: str, label: str, now: datetime) -> None:
    client.xadd(INBOX_STREAM, {
        "ts": now.astimezone().isoformat(),
        "from": "routine_watchdog",
        "topic": ALERT_TOPIC,
        "tags": "watchdog,missed-routine,alert",
        "as_of": now.date().isoformat(),
        "msg": (f"⚠️ 例行任務今日未執行且已過補跑視窗: **{key}** "
                f"({label})。資料已可能過期,建議手動確認。"),
    })


# --------------------------------------------------------------------------- #
# Orchestrator
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="decide + print only; no kickstart, no alert, no state write")
    ap.add_argument("--now", default=None, help="override clock (ISO) for testing")
    ap.add_argument("--pretend-missed", action="append", default=[],
                    help="treat this topic/key as not-fired (repeatable)")
    ap.add_argument("--state", default=str(DEFAULT_STATE))
    ap.add_argument("--holidays", default=str(DEFAULT_HOLIDAYS))
    args = ap.parse_args(argv)

    now = datetime.fromisoformat(args.now) if args.now else datetime.now()
    state_path = Path(args.state)
    holidays = load_holidays(Path(args.holidays))
    pretend = set(args.pretend_missed)

    host_state = load_state(state_path)
    host_changed = check_host(host_state, now, args.dry_run)
    if check_forwarder(make_redis_client(), host_state, now, args.dry_run):
        host_changed = True
    if check_infra(host_state, now, args.dry_run):
        host_changed = True
    if host_changed:
        save_state(host_state, state_path)

    if not is_trading_day(now, holidays):
        print(f"[skip] {now.date()} is not a trading day — nothing to do.")
        return 0

    client = make_redis_client()
    try:
        entries = fetch_inbox_entries(client)
    except Exception as e:  # inbox unreachable → can't judge; don't guess
        print(f"[error] inbox unreachable: {e}", file=sys.stderr)
        return 0

    state = load_state(state_path)
    last_kick = state["last_kick"]
    alerted = state["alerted"]
    today = now.date().isoformat()
    changed = False
    n_kick = n_alert = 0

    for chk in build_checks():
        if chk.key in pretend or chk.topic in pretend:
            fired = False
        else:
            fired = fired_today(entries, chk.topic, chk.sched, now, slot=chk.slot)

        lk_raw = last_kick.get(chk.key)
        lk = datetime.fromisoformat(lk_raw) if lk_raw else None
        # cooldown only applies within the same day
        if lk and lk.date() != now.date():
            lk = None

        action = decide(chk, now, fired=fired, last_kick=lk)

        if action == "NONE":
            continue
        if action == "KICKSTART":
            print(f"KICKSTART {chk.key} → {chk.label}"
                  + ("  [dry-run]" if args.dry_run else ""))
            n_kick += 1
            if not args.dry_run:
                if kickstart(chk.label):
                    last_kick[chk.key] = now.isoformat()
                    changed = True
        elif action == "ALERT":
            if alerted.get(chk.key) == today:
                continue                       # already alerted today
            print(f"ALERT {chk.key} (missed, past window)"
                  + ("  [dry-run]" if args.dry_run else ""))
            n_alert += 1
            if not args.dry_run:
                push_alert(client, key=chk.key, label=chk.label, now=now)
                alerted[chk.key] = today
                changed = True

    print(f"[poll] {now:%Y-%m-%d %H:%M} trading_day=True checks={len(build_checks())} "
          f"kickstart={n_kick} alert={n_alert}"
          + ("  [dry-run]" if args.dry_run else ""))
    if changed and not args.dry_run:
        save_state(state, state_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
