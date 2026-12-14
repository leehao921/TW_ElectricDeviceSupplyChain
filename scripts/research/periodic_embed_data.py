#!/usr/bin/env python3
"""Data layer for the periodic-embedding factor study.

Sources (all read-only, nothing is fetched here)
  - 價格 + 三大法人: trading-timescaledb `institutional_stock`
  - 本益比 / 淨值比 / 殖利率: tw_electronics `valuation_daily`
  - 月營收: tw_electronics `monthly_revenue` (含 point-in-time 的 available_date)
  基本面兩張表由 scripts/fundamentals_sync.py 每日維護, 見 docs/fundamentals_data.md。

Point-in-time 規則
  - 估值: 當日收盤後公布 → 當日特徵只預測「之後」的報酬 (label 從 t 收盤起算)
  - 月營收: available_date (次月 11 日) <= 交易日才可用

用法
  python scripts/research/periodic_embed_data.py build --universe top30
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
CACHE = REPO / "data" / "periodic_embed"

DB_CONFIG = dict(
    host=os.environ.get("DB_HOST", "localhost"),
    port=int(os.environ.get("DB_PORT", "5432")),
    user=os.environ.get("DB_USER", "tmf"),
    password=os.environ.get("DB_PASSWORD", "tmf_dev_2026"),
    dbname=os.environ.get("DB_NAME", "tmf_market_data"),
)

# TAIEX 權重前 30 (同 scripts/ma_touch_alert.py 的巡檢名單)
TOP30 = ["2330", "2454", "2308", "2317", "3711", "2327", "2303", "2383", "2881", "3037",
         "2882", "2382", "2408", "2345", "2891", "1303", "7769", "2412", "3017", "2344",
         "2360", "2885", "6669", "2887", "8046", "2059", "2886", "4958", "3443", "2368"]

FEATURES = ["pe", "pb", "yld", "rev_yoy", "rev_mom", "rev_yoy_base",
            "mom20", "dev60", "foreign20"]
HORIZON = 20


# --------------------------------------------------------------------------- #
# Pure parsers / transforms (unit-tested)
# --------------------------------------------------------------------------- #
def attach_revenue_pit(panel: pd.DataFrame, rev: pd.DataFrame) -> pd.DataFrame:
    """把月營收欄位以 as-of (available_date <= 交易日) 併入日頻 panel。"""
    rev = rev.copy()
    rev["available_date"] = pd.to_datetime(rev["available_date"]).astype("datetime64[ns]")
    rev = rev.sort_values("available_date")
    left = panel.copy()
    left["date"] = left["date"].astype("datetime64[ns]")
    out = pd.merge_asof(left.sort_values("date"), rev, left_on="date",
                        right_on="available_date", by="symbol", direction="backward")
    return out.drop(columns=["available_date"])


def forward_excess_return(df: pd.DataFrame, horizon: int) -> pd.DataFrame:
    """y = 未來 horizon 日報酬 − 同日橫斷面等權平均。"""
    df = df.sort_values(["symbol", "date"]).copy()
    fwd = df.groupby("symbol")["close"].shift(-horizon) / df["close"] - 1.0
    df["y"] = fwd - fwd.groupby(df["date"]).transform("mean")
    return df


def walk_forward_folds(dates, min_train: int, test_size: int, horizon: int) -> list:
    """Expanding walk-forward; 訓練尾端留 horizon 日 purge 避免標籤重疊洩漏。"""
    dates = pd.DatetimeIndex(dates)
    folds, s = [], min_train
    while s + test_size <= len(dates):
        folds.append((dates[: s - horizon], dates[s: s + test_size]))
        s += test_size
    return folds


def _connect():
    import psycopg2
    return psycopg2.connect(**DB_CONFIG)


# --------------------------------------------------------------------------- #
# Panel build
# --------------------------------------------------------------------------- #
def top_by_mcap(n: int) -> list:
    with _connect() as c:
        df = pd.read_sql(
            "select code from stock_quote_daily where market='TWSE' and code ~ '^[1-9][0-9]{3}$' "
            "and date=(select max(date) from stock_quote_daily) "
            "order by close*shares desc nulls last limit %s", c, params=(n,))
    return df["code"].tolist()


def clean_close(df: pd.DataFrame, bad_dates: set, min_cover: float = 0.95) -> pd.DataFrame:
    """每檔選一個價格源, 不混接:
    stock_daily_ohlcv (分割還原) 覆蓋 >= min_cover 就全程用它; 否則用法人表收盤,
    並把法人表的壞日 (close_price 整日錯置) 以前一日收盤補上。"""
    df = df.sort_values(["symbol", "date"]).copy()
    cover = df["close_adj"].notna().groupby(df["symbol"]).transform("mean")
    inst = df["close_inst"].where(~df["date"].isin(bad_dates))
    df["close"] = np.where(cover >= min_cover, df["close_adj"], inst)
    df["close"] = df.groupby("symbol")["close"].ffill()
    return df.drop(columns=["close_inst", "close_adj"])


def corrupt_inst_dates(conn, min_mismatch: int = 100) -> set:
    """institutional_stock.close_price 與 stock_daily_ohlcv 大量不一致的日期 (整日錯置)。"""
    df = pd.read_sql(
        "select i.date from institutional_stock i join stock_daily_ohlcv o "
        "on o.symbol=i.symbol and o.ts::date=i.date "
        "where i.symbol ~ '^[0-9]{4}$' and i.close_price>0 "
        "and abs(i.close_price/o.close-1)>0.005 group by 1 having count(*) > %s",
        conn, params=(min_mismatch,))
    return set(pd.to_datetime(df["date"]).astype("datetime64[ns]"))


def load_prices(symbols: list) -> pd.DataFrame:
    with _connect() as c:
        df = pd.read_sql(
            "select i.date, i.symbol, i.close_price as close_inst, o.close as close_adj, "
            "i.foreign_net from institutional_stock i left join stock_daily_ohlcv o "
            "on o.symbol=i.symbol and o.ts::date=i.date "
            "where i.symbol = any(%s) and i.close_price > 0 order by i.symbol, i.date",
            c, params=(symbols,))
        bad = corrupt_inst_dates(c)
    df["date"] = pd.to_datetime(df["date"]).astype("datetime64[ns]")
    print(f"[prices] corrupt institutional_stock.close_price dates: "
          f"{sorted(d.strftime('%Y-%m-%d') for d in bad)}", file=sys.stderr)
    return clean_close(df, bad).dropna(subset=["close"])


def load_valuation(symbols: list) -> pd.DataFrame:
    from scripts.fundamentals_db import load_valuation as _load
    df = _load(symbols).rename(columns={"ticker": "symbol", "trade_date": "date",
                                        "dividend_yield": "yld"})
    return df[["date", "symbol", "pe", "pb", "yld"]]


def load_revenue(symbols: list) -> pd.DataFrame:
    from scripts.fundamentals_db import load_monthly_revenue as _load
    df = _load(symbols).rename(columns={"ticker": "symbol"})
    df["rev_yoy"], df["rev_mom"] = df["yoy_pct"] / 100.0, df["mom_pct"] / 100.0
    base = df[["symbol", "report_month", "rev_yoy"]].rename(columns={"rev_yoy": "rev_yoy_base"})
    base["report_month"] = base["report_month"] + pd.DateOffset(years=1)   # 去年同月的 YoY = 基期
    df = df.merge(base, on=["symbol", "report_month"], how="left")
    return df[["symbol", "available_date", "rev_yoy", "rev_mom", "rev_yoy_base"]]


def build_panel(symbols: list, horizon: int = HORIZON) -> pd.DataFrame:
    px = load_prices(symbols)
    g = px.groupby("symbol")
    ret = g["close"].pct_change()
    # 未還原價: 單日 |報酬| > 11% (超過漲跌幅限制) 視為減資/分割, 該檔前後視窗作廢
    px["bad"] = (ret.abs() > 0.11).astype(float)
    px["mom20"] = g["close"].pct_change(20)
    px["dev60"] = px["close"] / g["close"].transform(lambda s: s.rolling(60).mean()) - 1.0
    # 外資 20 日淨買強度: 淨買股數合計 ÷ (60 日平均 |單日淨買| × 20), 無單位、跨股可比
    fn = px["foreign_net"].astype(float)
    px["foreign20"] = (fn.groupby(px["symbol"]).transform(lambda s: s.rolling(20).sum())
                       / (fn.abs().groupby(px["symbol"]).transform(lambda s: s.rolling(60).mean()) * 20))
    px = forward_excess_return(px, horizon)
    g = px.groupby("symbol")
    tainted = (g["bad"].transform(lambda s: s.rolling(61, min_periods=1).sum()) > 0) | \
              (g["bad"].transform(lambda s: s[::-1].rolling(horizon + 1, min_periods=1).sum()[::-1]) > 0)
    px = px[~tainted].drop(columns=["bad"])
    px = px.merge(load_valuation(symbols), on=["date", "symbol"], how="left")
    px = attach_revenue_pit(px, load_revenue(symbols))
    return px.sort_values(["date", "symbol"]).reset_index(drop=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build"])
    ap.add_argument("--universe", default="top30", choices=["top30", "top100"])
    a = ap.parse_args()
    syms = TOP30 if a.universe == "top30" else top_by_mcap(100)
    p = build_panel(syms)
    out = CACHE / f"panel_{a.universe}.csv"
    p.to_csv(out, index=False)
    print(f"{out}: rows={len(p)} symbols={p['symbol'].nunique()} "
          f"{p['date'].min():%Y-%m-%d}..{p['date'].max():%Y-%m-%d}")
    print(p[FEATURES + ["y"]].describe().T[["count", "mean", "50%", "min", "max"]].round(3))
    return 0


if __name__ == "__main__":
    sys.exit(main())
