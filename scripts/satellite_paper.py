#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""satellite_paper.py — 衛星部位紙上交易帳本 + 收割進回補池 (plan docs/plans/2026-12-09-satellite-paper-ledger.md).

用戶 2026-12-09「定期定額之外透過中長期交易提升報酬」「根據收割來增加報酬」
「收割後等適合的時候再加碼，股利也是先保存，等低點時才進場」。

策略 (虛擬資金 1,000,000, 每筆 100,000, 最多 8 檔, 收盤訊號收盤成交):
  A  EPS 上修 + 技術: FactSet 次年 EPS 中位上修後 10 日內站上 MA20 進場;
     出場 = 收割 (已反映年數 🔴 且跌破 MA20) / 停損 −12% / 60 交易日
  B  處置解除 × 外資買超 (L1, VALIDATED): signal-scan 新名單進場; 10 交易日 / −12%
收割: 實現獲利 → 回補池 (等待版, rebuy_pool 燈才買 00891); 本金回衛星現金。
影子: 同一筆獲利/股利「立刻買 00891」(core_now_units) — 用實際數字裁決等待是否值得。
基準: 起始日同額全買 00891, 股利再投入。

CLI:
    python scripts/satellite_paper.py            # 每交易日 18:05 (signal-scan 17:50 後)
    python scripts/satellite_paper.py --dry-run  # 不寫 state、不推播
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import rebuy_pool  # noqa: E402

STATE_PATH = REPO / "data" / "satellite_paper.json"
EVENTS_PATH = REPO / "data" / "eps_revision_events.jsonl"
SCAN_STATE = REPO / "data" / "signal_scan_state.json"
PRICED_IN_STATE = REPO / "data" / "priced_in_state.json"
TZ_TPE = dt.timezone(dt.timedelta(hours=8))
TOPIC = "satellite-paper"

UNIT = 100_000
MAX_POS = 8
BUY_COST = 0.001425
SELL_COST = 0.001425 + 0.003
STOP = -0.12
HOLD = {"A": 60, "B": 10}
A_WINDOW = 10                                        # 上修後幾個交易日內可進場


# ------------------------------------------------------------------ #
# Pure ledger
# ------------------------------------------------------------------ #
def new_state(start: str, capital: float, px891: float) -> dict:
    return {"start": start, "capital": capital, "cash": capital, "positions": {},
            "closed": [], "skipped": [], "pool": 0.0, "pool_state": {"used": []},
            "core_wait_units": 0.0, "core_now_units": 0.0,
            "bench_units": capital / px891, "seen": [], "last_run": None, "seq": 0}


def buy(st: dict, strategy: str, symbol: str, px: float, date: str):
    if any(p["symbol"] == symbol for p in st["positions"].values()):
        return None
    why = None
    if len(st["positions"]) >= MAX_POS:
        why = "max_positions"
    elif st["cash"] < UNIT:
        why = "cash"
    if why:
        st["skipped"].append({"date": date, "strategy": strategy, "symbol": symbol, "why": why})
        return None
    shares = math.floor(UNIT / (px * (1 + BUY_COST)))
    cost = shares * px * (1 + BUY_COST)
    st["seq"] += 1
    pid = "%s-%s-%d" % (strategy, symbol, st["seq"])
    st["positions"][pid] = {"strategy": strategy, "symbol": symbol, "entry_date": date,
                            "entry_px": px, "shares": shares, "cost": cost}
    st["cash"] -= cost
    return pid


def exit_reason(pos: dict, px: float, bars: int, light, above_ma20) -> str | None:
    if px <= pos["entry_px"] * (1 + STOP):
        return "stop"
    if pos["strategy"] == "A" and light == "🔴" and above_ma20 is False:
        return "harvest"
    if bars >= HOLD[pos["strategy"]]:
        return "time"
    return None


def sell(st: dict, pid: str, px: float, date: str, reason: str, px891: float) -> dict:
    p = st["positions"].pop(pid)
    proceeds = p["shares"] * px * (1 - SELL_COST)
    pnl = proceeds - p["cost"]
    if pnl > 0:                                      # 收割: 獲利進池, 本金回衛星
        st["cash"] += p["cost"]
        st["pool"] += pnl
        st["core_now_units"] += pnl / px891          # 影子: 立刻買 00891
    else:
        st["cash"] += proceeds
    tr = dict(p, exit_date=date, exit_px=px, pnl=round(pnl, 2), reason=reason,
              ret=round(pnl / p["cost"], 4))
    st["closed"].append(tr)
    return tr


def deploy_pool(st: dict, lit, px891: float) -> float:
    if st["pool"] <= 0:                              # 空池不消耗批次
        return 0.0
    frac = rebuy_pool.deploy_fraction(st["pool_state"], lit)
    amt = st["pool"] * frac
    if amt > 0:
        st["core_wait_units"] += amt / px891
        st["pool"] -= amt
    return amt


def apply_dividend(st: dict, dps: float, px891: float) -> None:
    st["pool"] += st["core_wait_units"] * dps                     # 等待版: 股利先保存
    st["core_now_units"] += st["core_now_units"] * dps / px891    # 立刻版: 再投入
    st["bench_units"] += st["bench_units"] * dps / px891


def equity(st: dict, prices: dict, px891: float) -> dict:
    pos = sum(p["shares"] * prices.get(p["symbol"], p["entry_px"])
              for p in st["positions"].values())
    return {"wait": st["cash"] + pos + st["pool"] + st["core_wait_units"] * px891,
            "now": st["cash"] + pos + st["core_now_units"] * px891,
            "bench": st["bench_units"] * px891}


def revision_candidates(events: list, base_year: int) -> dict:
    """次年 EPS 中位上修事件 → {code: 最近上修日}。"""
    out = {}
    for e in events:
        if str(e.get("year")) == str(base_year + 1) and e["new"] > (e.get("old") or 0):
            out[e["code"]] = max(out.get(e["code"], ""), e["date"])
    return out


def is_month_report(today: str, last_run) -> bool:
    return bool(last_run) and today[:7] != last_run[:7]


# ------------------------------------------------------------------ #
# I/O
# ------------------------------------------------------------------ #
def _db():
    import psycopg2
    from position_watch import DB
    return psycopg2.connect(**DB)


def closes(cur, symbol: str, n: int = 80) -> list:
    """(date, close) 舊→新, stock_daily_ohlcv。"""
    cur.execute("select (ts at time zone 'Asia/Taipei')::date, close from stock_daily_ohlcv "
                "where symbol=%s order by ts desc limit %s", (symbol, n))
    return [(r[0].isoformat(), float(r[1])) for r in cur.fetchall()[::-1]]


def bars_since(series: list, date: str) -> int:
    return sum(1 for d, _ in series if d > date)


def above_ma20(series: list):
    if len(series) < 20:
        return None
    return series[-1][1] > sum(c for _, c in series[-20:]) / 20


def etf891():
    """(最新收盤, 距 ATH %, {ex_date: dps})。"""
    import yfinance as yf
    t = yf.Ticker("00891.TW")
    c = t.history(period="max", auto_adjust=False)["Close"].dropna()
    divs = {d.date().isoformat(): float(v) for d, v in t.dividends.items()}
    px = float(c.iloc[-1])
    return px, (px / float(c.max()) - 1) * 100, divs


def lights_by_code() -> dict:
    try:
        st = json.loads(PRICED_IN_STATE.read_text(encoding="utf-8"))
        return {r["key"]: r["light"] for r in st["rows"]}
    except (OSError, ValueError, KeyError):
        return {}


def run(today: dt.date, dry: bool) -> str:
    px891, dd891, divs = etf891()
    tstr = today.isoformat()
    if STATE_PATH.exists():
        st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    else:
        st = new_state(tstr, 1_000_000, px891)
    month_report = is_month_report(tstr, st.get("last_run"))
    lines, prices, lights = [], {}, lights_by_code()
    with _db() as c, c.cursor() as cur:
        # 1. 出場
        for pid, p in list(st["positions"].items()):
            s = closes(cur, p["symbol"])
            if not s or s[-1][0] <= p["entry_date"]:
                continue
            px = s[-1][1]
            prices[p["symbol"]] = px
            why = exit_reason(p, px, bars_since(s, p["entry_date"]),
                              lights.get(p["symbol"]), above_ma20(s))
            if why:
                tr = sell(st, pid, px, tstr, why, px891)
                lines.append("%s 出場 %s %s %.1f→%.1f %+.1f%% (%s)%s" % (
                    "🌾" if why == "harvest" else "⏹", p["strategy"], p["symbol"], p["entry_px"],
                    px, tr["ret"] * 100, why, " → 獲利 %s 進回補池" % "{:,.0f}".format(tr["pnl"])
                    if tr["pnl"] > 0 else ""))
        # 2. 進場 B: signal-scan L1 新名單
        scan = json.loads(SCAN_STATE.read_text(encoding="utf-8")) if SCAN_STATE.exists() else {}
        for key, e in scan.get("tracked", {}).items():
            if e.get("family") != "L1_disp" or key in st["seen"] or e["enter_date"] < st["start"]:
                continue
            st["seen"].append(key)
            if buy(st, "B", e["symbol"], float(e["enter_close"]), e["enter_date"]):
                lines.append("🟢 進場 B (處置解除·外資買超) %s @%.2f" % (e["symbol"], e["enter_close"]))
        # 3. 進場 A: EPS 上修 + 站上 MA20
        events = [json.loads(x) for x in EVENTS_PATH.read_text(encoding="utf-8").splitlines()
                  if x.strip()] if EVENTS_PATH.exists() else []
        for code, d in revision_candidates(events, today.year).items():
            key = "A:%s:%s" % (code, d)
            if key in st["seen"] or d < st["start"]:
                continue
            s = closes(cur, code)
            if not s or bars_since(s, d) > A_WINDOW:
                st["seen"].append(key)
                continue
            if above_ma20(s):
                st["seen"].append(key)
                if buy(st, "A", code, s[-1][1], tstr):
                    lines.append("🟢 進場 A (EPS 上修 %s + 站上MA20) %s @%.2f" % (d, code, s[-1][1]))
        for p in st["positions"].values():
            s = closes(cur, p["symbol"], 1)
            if s:
                prices[p["symbol"]] = s[-1][1]
    # 4. 00891 股利 → 池 / 影子再投入
    if tstr in divs:
        apply_dividend(st, divs[tstr], px891)
        lines.append("💰 00891 除息 %.3f/單位 → 等待版進池、立刻版再投入" % divs[tstr])
    # 5. 回補燈
    lit = rebuy_pool.light(dd891, rebuy_pool.latest_iv())
    rebuy_pool.maybe_reset(st["pool_state"], dd891)
    amt = deploy_pool(st, lit, px891)
    if amt:
        lines.append("🎯 回補池動用 %s → 買 00891 %.0f 單位 @%.2f" % (
            "{:,.0f}".format(amt), amt / px891, px891))
    eq = equity(st, prices, px891)
    head = "🛰 衛星紙上帳本 %s | 權益 等待版 %s / 立刻版 %s / 00891 基準 %s (%+.1f%%) | 持股 %d 檔 · 回補池 %s · %s" % (
        tstr, "{:,.0f}".format(eq["wait"]), "{:,.0f}".format(eq["now"]),
        "{:,.0f}".format(eq["bench"]), (eq["wait"] / eq["bench"] - 1) * 100,
        len(st["positions"]), "{:,.0f}".format(st["pool"]), rebuy_pool.text(lit))
    if month_report:
        lines.append(month_card(st))
    st["last_run"] = tstr
    if not dry:
        STATE_PATH.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    return "\n".join([head] + (lines or ["(今日無進出場)"]))


def month_card(st: dict) -> str:
    out = ["📊 月成績單 (自 %s)" % st["start"]]
    for k in ("A", "B"):
        tr = [t for t in st["closed"] if t["strategy"] == k]
        if tr:
            out.append("策略 %s: %d 筆 · 勝率 %.0f%% · 平均 %+.2f%% · 收割 %d 筆" % (
                k, len(tr), 100 * sum(t["pnl"] > 0 for t in tr) / len(tr),
                100 * sum(t["ret"] for t in tr) / len(tr),
                sum(t["reason"] == "harvest" for t in tr)))
        else:
            out.append("策略 %s: 尚無已實現交易" % k)
    out.append("收割→00891: 等待版 %.0f 單位 (+池 %s) vs 立刻版 %.0f 單位 · 略過 %d 次" % (
        st["core_wait_units"], "{:,.0f}".format(st["pool"]), st["core_now_units"],
        len(st["skipped"])))
    out.append("升級真錢門檻: ≥6 個月 · ≥20 筆 · 權益 > 00891 基準")
    return "\n".join(out)


def push(msg: str, as_of: str) -> bool:
    fields = ["ts", dt.datetime.now(TZ_TPE).isoformat(), "from", "satellite_paper",
              "topic", TOPIC, "tags", "paper,satellite,harvest", "as_of", as_of, "msg", msg,
              "report_path", str(STATE_PATH.relative_to(REPO))]
    r = subprocess.run(["redis-cli", "XADD", "claude:inbox", "*", *fields],
                       capture_output=True, text=True, timeout=10)
    return r.returncode == 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="衛星紙上帳本")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    today = dt.datetime.now(TZ_TPE).date()
    msg = run(today, args.dry_run)
    print(msg)
    if args.dry_run:
        return 0
    ok = push(msg, today.isoformat())
    print("[info] inbox push %s" % ("ok" if ok else "FAILED"), file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
