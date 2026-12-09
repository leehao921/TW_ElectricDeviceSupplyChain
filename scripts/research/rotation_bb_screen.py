#!/usr/bin/env python3
"""rotation_bb_screen.py — 產業輪動 × 布林狀態 交叉篩選 (研究用, 非交易指令).

產業層: 抗跌度 (距 60 日高中位數)、近 5 日反彈、站上 MA20 比例、動能廣度與 20 日變化、外資 20D。
個股層: 位於輪動前段產業 + 站上上揚 MA20 (葛蘭碧 B3 型) + 布林帶寬低分位 (壓縮) + 外資 20D 買超。

依據與限制:
- 動能廣度 IC +0.27 (t 1.6) = 儀表級; 產業 ETF 輪動回測輸買進持有 (sector_etf_2020plus_20261209)
- BB Buy 單獨 WEAK (T+20 對 0050 超額中位 -7.1%); B3 vs B2 +8.7pt 仍屬觀察 (signal_registry L2/L2a)

CLI: python scripts/research/rotation_bb_screen.py [--as-of YYYY-MM-DD] [--out analysis/...md]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import sector_breadth as sb  # noqa: E402

MIN_TURNOVER = 0.5e8


def stock_panel(close, high, low, vol, flow, as_of):
    c = close.loc[:as_of]
    ma20 = c.rolling(20).mean()
    sd = c.rolling(20).std(ddof=0)
    bbw = (4 * sd / ma20)
    bbw_pct = bbw.rolling(120, min_periods=60).rank(pct=True)
    pctb = (c - (ma20 - 2 * sd)) / (4 * sd)
    above = c > ma20
    rising = ma20 > ma20.shift(5)
    b3 = (above & rising).rolling(5).sum() == 5
    turn = (c * vol.loc[:as_of]).rolling(20).mean()
    f = flow.reindex(c.index).fillna(0)
    d = c.index[-1]
    df = pd.DataFrame({
        "close": c.iloc[-1],
        "dd60": c.iloc[-1] / high.loc[:as_of].rolling(60).max().iloc[-1] - 1,
        "ret5": c.iloc[-1] / c.iloc[-6] - 1,
        "ret20": c.iloc[-1] / c.iloc[-21] - 1,
        "above_ma20": above.iloc[-1],
        "ma20_up": rising.iloc[-1],
        "b3": b3.iloc[-1],
        "pctb": pctb.iloc[-1],
        "bbw_pct": bbw_pct.iloc[-1],
        "f5": f.iloc[-5:].sum() / 1e8,
        "f20": f.iloc[-20:].sum() / 1e8,
        "turn20": turn.iloc[-1],
    })
    return d, df


def sector_table(df, breadth_now, breadth_prev):
    g = df.groupby("sector")
    t = pd.DataFrame({
        "n": g.size(),
        "dd60_med": g["dd60"].median(),
        "ret5_med": g["ret5"].median(),
        "above_ma20": g["above_ma20"].mean(),
        "f20": g["f20"].sum(),
    })
    t["breadth"] = breadth_now.reindex(t.index)
    t["breadth_chg"] = (breadth_now - breadth_prev).reindex(t.index)
    t = t[t["n"] >= 10]
    rank = lambda s: s.rank(pct=True)  # noqa: E731
    t["score"] = (rank(t["dd60_med"]) + rank(t["ret5_med"]) + rank(t["above_ma20"])
                  + rank(t["breadth_chg"].fillna(0)) + rank(t["f20"])) / 5
    return t.sort_values("score", ascending=False)


def candidates(df, top_sectors, disp):
    m = (df["sector"].isin(top_sectors) & df["b3"] & (df["f20"] > 0)
         & (df["turn20"] >= MIN_TURNOVER) & ~df.index.isin(disp))
    out = df[m].copy()
    out["squeeze"] = out["bbw_pct"] <= 0.30
    out["rs"] = out["dd60"].rank(pct=True)
    return out.sort_values(["squeeze", "rs"], ascending=False)


def _load(as_of):
    import psycopg2
    import smart_money_analysis as sm
    import strong_pullback as sp
    conn = psycopg2.connect(**sp.DB)
    try:
        panel = sp.load_panel(conn, "2025-06-01")
        fl = pd.read_sql("select date, symbol, foreign_net*close_price as f from institutional_stock "
                         "where date >= %s and date <= %s", conn, params=("2026-09-01", as_of))
    finally:
        conn.close()
    P = lambda k: pd.DataFrame({s: d[k] for s, d in panel.items()})  # noqa: E731
    fl["date"] = pd.to_datetime(fl["date"])
    flow = fl.pivot_table(index="date", columns="symbol", values="f", aggfunc="sum")
    return P("Close"), P("High"), P("Low"), P("Volume"), flow, sm.build_sector_map(), sm.build_name_map() \
        if hasattr(sm, "build_name_map") else {}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=None)
    a = ap.parse_args(argv)
    as_of = a.as_of or pd.Timestamp.today().strftime("%Y-%m-%d")
    close, high, low, vol, flow, smap, nmap = _load(as_of)
    d, df = stock_panel(close, high, low, vol, flow, as_of)
    df["sector"] = pd.Series(smap).reindex(df.index)
    df = df.dropna(subset=["sector", "dd60"])
    hist = pd.read_csv(sb.HISTORY, dtype={"date": str})
    hist = hist[hist["date"] <= d.strftime("%Y-%m-%d")]
    dates = sorted(hist["date"].unique())
    bnow = hist[hist["date"] == dates[-1]].set_index("sector")["breadth"]
    bprev = hist[hist["date"] == dates[max(0, len(dates) - 21)]].set_index("sector")["breadth"]
    st = sector_table(df, bnow, bprev)
    disp = set()
    dp = REPO / "data" / "disposition_current.json"
    if dp.exists():
        disp = set(json.loads(dp.read_text()).get("active", {}))
    cand = candidates(df, list(st.index[:3]), disp)
    if not nmap:
        nmap = {}
        for p in (REPO / "Pilot_Reports").rglob("*.md"):
            tk, _, nm = p.stem.partition("_")
            nmap[tk] = nm
    cand["name"] = [nmap.get(t, "") for t in cand.index]
    pd.set_option("display.width", 200)
    print(f"as_of {d.date()}  universe {len(df)}")
    print(st.assign(sector=[sb.SECTOR_ZH.get(s, s) for s in st.index]).round(3).to_string())
    cols = ["name", "sector", "close", "dd60", "ret20", "pctb", "bbw_pct", "squeeze", "f5", "f20"]
    print(cand[cols].assign(sector=cand["sector"].map(lambda s: sb.SECTOR_ZH.get(s, s))).round(3).head(30).to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
