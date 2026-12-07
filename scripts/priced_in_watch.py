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
        return YEARS_CAP if implied > e0 else None
    x = x0 + (x1 - x0) * math.log(implied / e0) / math.log(e1 / e0)
    return round(min(x, YEARS_CAP), 2)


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
    return dict(name=name, price=price, fair_pe=fpe, implied_eps=implied,
                fwd_pe=round(price / float(nxt), 2) if nxt else None,
                years_ahead=y, light=light(y), **extra)


def format_message(rows: list, as_of: str, stale: bool) -> str:
    lines = ["📐 已反映年數燈 %s (價格÷歷史中位本益比 → 落在 EPS 預估路徑第幾年)" % as_of]
    for r in rows:
        y = "—" if r["years_ahead"] is None else "%+.2f 年" % r["years_ahead"]
        pct = ""
        if r.get("pe_pctl") is not None:
            pct = " | 近四季 PE %.1f (第 %d 百分位, n=%d)" % (r["trail_pe"], r["pe_pctl"], r["n_hist"])
        lines.append("%s %s: 價 %s ÷ %s 倍 = 需 EPS %s → %s | 次年 PE %s%s" % (
            r["light"], r["name"], "{:,.0f}".format(r["price"]), r["fair_pe"],
            r["implied_eps"], y, r["fwd_pe"], pct))
    lines.append("🟢 <0.5 / 🟡 0.5–1 已反映次年大半 / 🔴 ≥1 已反映次年全年以上 → 收割槓桿層 (配合 euphoria_top)")
    if stale:
        lines.append("⚠️ EPS 輸入過期 (>%d 天) — 請更新 data/priced_in_inputs.json" % STALE_DAYS)
    return "\n".join(lines)


# ------------------------------------------------------------------ #
# I/O
# ------------------------------------------------------------------ #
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


def latest_close(code: str):
    sys.path.insert(0, str(REPO / "scripts"))
    import psycopg2
    from position_watch import DB
    with psycopg2.connect(**DB) as c, c.cursor() as cur:
        cur.execute("select date, close from stock_quote_daily where code=%s "
                    "order by date desc limit 1", (code,))
        r = cur.fetchone()
    return (r[0].isoformat(), float(r[1])) if r else (None, None)


def index_close():
    sys.path.insert(0, str(REPO / "scripts"))
    from market_regime import fetch_months
    rows = sorted(fetch_months(), key=lambda r: r["date"])
    return rows[-1]["date"], float(rows[-1]["taiex"])


def build(inputs: dict, today: dt.date) -> tuple[list, str]:
    base = today.year
    rows, as_of = [], None
    idx = inputs.get("index") or {}
    if idx:
        d, px = index_close()
        as_of = d
        rows.append(evaluate("加權指數", px, idx.get("fair_pe", 16.0), idx.get("eps", {}), base,
                             key="index"))
    for code, spec in (inputs.get("stocks") or {}).items():
        hist = pe_history(code, today)
        pes = [pe for _, pe, _ in hist]
        d, px = latest_close(code)
        if px is None:
            continue
        as_of = as_of or d
        fpe = fair_pe(pes)
        trail = next((pe for _, pe, _ in reversed(hist) if pe), None)
        valid = [p for p in pes if p]
        pctl = round(100 * sum(p < trail for p in valid) / len(valid)) if trail and valid else None
        rows.append(evaluate("%s %s" % (code, spec.get("name", "")), px, fpe, spec.get("eps", {}),
                             base, key=code, trail_pe=trail, pe_pctl=pctl, n_hist=len(valid)))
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
    args = ap.parse_args(argv)
    today = dt.datetime.now(TZ_TPE).date()
    inputs = json.loads(INPUTS_PATH.read_text(encoding="utf-8"))
    rows, as_of = build(inputs, today)
    stale = inputs_stale(inputs.get("updated"), today)
    msg = format_message(rows, as_of, stale)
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
