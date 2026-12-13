#!/usr/bin/env python3
"""Data layer for the periodic-embedding factor study.

Sources
  - 價格 + 三大法人: trading-timescaledb `institutional_stock` (read-only)
  - 本益比 / 淨值比 / 殖利率: TWSE BWIBBU_d (全市場單日查詢), 快取於 data/periodic_embed/bwibbu/
  - 月營收: MOPS t21sc03 彙總表 (上市, 國內 + KY), 快取於 data/periodic_embed/revenue/

Point-in-time 規則
  - 估值: 當日收盤後公布 → 當日特徵只預測「之後」的報酬 (label 從 t 收盤起算)
  - 月營收: 法定次月 10 日前公告 → 一律視為次月 11 日起可用

用法
  python scripts/research/periodic_embed_data.py fetch            # 補抓快取 (可續跑)
  python scripts/research/periodic_embed_data.py build --universe top30
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
CACHE = REPO / "data" / "periodic_embed"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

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
def _num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except ValueError:
        return None


def parse_bwibbu_day(j: dict) -> dict:
    """TWSE BWIBBU_d 單日全市場 → {code: {pe, pb, yld}}。虧損股本益比為 None。"""
    f = j.get("fields") or []
    if "本益比" not in f:
        return {}
    ic, ipe, ipb, iy = (f.index(k) for k in ("證券代號", "本益比", "股價淨值比", "殖利率(%)"))
    return {str(r[ic]).strip(): {"pe": _num(r[ipe]), "pb": _num(r[ipb]), "yld": _num(r[iy])}
            for r in j.get("data") or []}


_REV_ROW = re.compile(
    r"<tr[^>]*>\s*<td[^>]*>(\d{4})</td>\s*<td[^>]*>[^<]*</td>"
    r"\s*<td[^>]*>\s*(-?[\d,]+)\s*</td>\s*<td[^>]*>\s*(-?[\d,]+)\s*</td>"
    r"\s*<td[^>]*>\s*(-?[\d,]+)\s*</td>",
    re.S | re.I,
)


def _growth(cur: float, base: float) -> float:
    return cur / base - 1.0 if base and base > 0 else float("nan")


def parse_revenue_page(html: str) -> dict:
    """MOPS 月營收彙總頁 → {ticker: {rev, mom, yoy}} (千元; 成長率由水準值自算)。"""
    out = {}
    for m in _REV_ROW.finditer(html):
        cur, prev, ly = (float(g.replace(",", "")) for g in m.groups()[1:])
        out[m.group(1)] = {"rev": cur, "mom": _growth(cur, prev), "yoy": _growth(cur, ly)}
    return out


def revenue_available_date(year: int, month: int) -> dt.date:
    """月營收可用日: 次月 11 日 (法定 10 日前公告, 保守多留一天)。"""
    y, m = (year + 1, 1) if month == 12 else (year, month + 1)
    return dt.date(y, m, 11)


def attach_revenue_pit(panel: pd.DataFrame, rev: pd.DataFrame) -> pd.DataFrame:
    """把月營收欄位以 as-of (可用日 <= 交易日) 併入日頻 panel。"""
    rev = rev.copy()
    rev["avail"] = pd.to_datetime(
        [revenue_available_date(y, m) for y, m in zip(rev["year"], rev["month"])]
    ).astype("datetime64[ns]")
    rev = rev.drop(columns=["year", "month"]).sort_values("avail")
    left = panel.copy()
    left["date"] = left["date"].astype("datetime64[ns]")
    out = pd.merge_asof(left.sort_values("date"), rev, left_on="date", right_on="avail",
                        by="symbol", direction="backward")
    return out.drop(columns=["avail"])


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


# --------------------------------------------------------------------------- #
# Fetch (network; cached, resumable)
# --------------------------------------------------------------------------- #
def _get(url: str, referer: str | None = None, tries: int = 4):
    import requests
    h = {"User-Agent": UA, "Accept-Language": "zh-TW,zh;q=0.9"}
    if referer:
        h["Referer"] = referer
    for i in range(tries):
        try:
            r = requests.get(url, headers=h, timeout=30)
            if r.status_code == 200:
                return r
            if r.status_code == 404:
                return None
        except requests.RequestException as e:
            sys.stderr.write(f"  retry {i + 1}: {e}\n")
        time.sleep(5 * (i + 1))
    raise RuntimeError(f"fetch failed: {url}")


def _connect():
    import psycopg2
    return psycopg2.connect(**DB_CONFIG)


def trading_dates() -> list:
    with _connect() as c:
        return pd.read_sql("select distinct date from institutional_stock where symbol='2330' "
                           "order by 1", c)["date"].tolist()


def fetch_valuation(sleep: float = 3.0) -> None:
    d = CACHE / "bwibbu"
    d.mkdir(parents=True, exist_ok=True)
    todo = [x for x in trading_dates() if not (d / f"{x:%Y%m%d}.json").exists()]
    print(f"[valuation] {len(todo)} dates to fetch", flush=True)
    for i, x in enumerate(todo):
        r = _get("https://www.twse.com.tw/exchangeReport/BWIBBU_d?response=json"
                 f"&date={x:%Y%m%d}&selectType=ALL")
        rows = parse_bwibbu_day(r.json()) if r is not None else {}
        if rows:
            (d / f"{x:%Y%m%d}.json").write_text(json.dumps(rows))
        else:
            sys.stderr.write(f"  [valuation] {x} empty\n")
        if i % 25 == 0:
            print(f"[valuation] {i}/{len(todo)} {x} rows={len(rows)}", flush=True)
        time.sleep(sleep)


def fetch_revenue(start=(2023, 11), sleep: float = 2.0) -> None:
    d = CACHE / "revenue"
    d.mkdir(parents=True, exist_ok=True)
    today = dt.date.today()
    y, m = start
    while (y, m) < (today.year, today.month):
        f = d / f"{y}{m:02d}.json"
        # 當月公告期內 (次月 15 日前) 的頁面仍會增補, 不快取
        final = today > revenue_available_date(y, m) + dt.timedelta(days=5)
        if not f.exists():
            rows = {}
            for suffix in (0, 1):                      # 0 = 國內公司, 1 = 國外 (KY)
                r = _get(f"https://mopsov.twse.com.tw/nas/t21/sii/t21sc03_{y - 1911}_{m}_{suffix}.html",
                         referer="https://mops.twse.com.tw/mops/web/t05st10_ifrs")
                if r is not None:
                    r.encoding = "big5"
                    rows.update(parse_revenue_page(r.text))
                time.sleep(sleep)
            print(f"[revenue] {y}-{m:02d} rows={len(rows)}", flush=True)
            if rows and final:
                f.write_text(json.dumps(rows))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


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
    rows, keep = [], set(symbols)
    for f in sorted((CACHE / "bwibbu").glob("*.json")):
        for code, v in json.loads(f.read_text()).items():
            if code in keep:
                rows.append((f.stem, code, v["pe"], v["pb"], v["yld"]))
    df = pd.DataFrame(rows, columns=["date", "symbol", "pe", "pb", "yld"])
    df["date"] = pd.to_datetime(df["date"]).astype("datetime64[ns]")
    return df


def load_revenue(symbols: list) -> pd.DataFrame:
    rows, keep = [], set(symbols)
    for f in sorted((CACHE / "revenue").glob("*.json")):
        y, m = int(f.stem[:4]), int(f.stem[4:])
        for code, v in json.loads(f.read_text()).items():
            if code in keep:
                rows.append((code, y, m, v["yoy"], v["mom"]))
    df = pd.DataFrame(rows, columns=["symbol", "year", "month", "rev_yoy", "rev_mom"])
    base = df[["symbol", "year", "month", "rev_yoy"]].rename(columns={"rev_yoy": "rev_yoy_base"})
    base["year"] += 1                                   # 去年同月的 YoY = 今年的基期
    return df.merge(base, on=["symbol", "year", "month"], how="left")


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
    ap.add_argument("cmd", choices=["fetch", "build"])
    ap.add_argument("--universe", default="top30", choices=["top30", "top100"])
    a = ap.parse_args()
    if a.cmd == "fetch":
        fetch_revenue()
        fetch_valuation()
        return 0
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
