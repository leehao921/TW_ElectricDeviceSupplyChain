#!/usr/bin/env python3
"""Read helpers for the fundamentals store in Postgres ``tw_electronics``.

Use these instead of re-fetching from TWSE / MOPS. Data dictionary and
coverage rules: docs/fundamentals_data.md.

    from scripts.fundamentals_db import load_valuation, load_monthly_revenue
    val = load_valuation(["2330", "2454"], start="2020-01-01")
    rev = load_monthly_revenue(["2330"])          # 含 available_date (point-in-time)

CLI (coverage report):
    python scripts/fundamentals_db.py
"""
from __future__ import annotations

import os
import sys

import pandas as pd

PG_NEWS_DSN = os.environ.get(
    "PG_NEWS_DSN", "postgresql://knowledge:knowledge@localhost:5433/tw_electronics")


def _where(date_col: str, tickers=None, start=None, end=None) -> tuple[str, list]:
    conds, params = [], []
    if tickers:
        conds.append("ticker = ANY(%s)")
        params.append(list(tickers))
    if start:
        conds.append(f"{date_col} >= %s")
        params.append(start)
    if end:
        conds.append(f"{date_col} <= %s")
        params.append(end)
    return (" WHERE " + " AND ".join(conds) if conds else ""), params


def _read(sql: str, params: list, date_cols: list[str]) -> pd.DataFrame:
    import psycopg2
    with psycopg2.connect(PG_NEWS_DSN) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        df = pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
    for c in date_cols:
        df[c] = pd.to_datetime(df[c]).astype("datetime64[ns]")
    for c in df.columns:
        if c not in date_cols and c not in ("ticker", "market", "source"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def load_valuation(tickers=None, start=None, end=None) -> pd.DataFrame:
    """日頻估值: ticker, trade_date, market, pe, pb, dividend_yield(%)。pe NaN = 虧損。"""
    where, params = _where("trade_date", tickers, start, end)
    return _read("SELECT ticker, trade_date, market, pe, pb, dividend_yield "
                 f"FROM valuation_daily{where} ORDER BY ticker, trade_date",
                 params, ["trade_date"])


def load_monthly_revenue(tickers=None, start=None, end=None) -> pd.DataFrame:
    """月營收: ticker, report_month, monthly_revenue(元), yoy_pct, mom_pct, market, available_date。

    available_date = 次月 11 日; 回測請以 available_date <= 交易日 做 as-of join。
    """
    where, params = _where("report_month", tickers, start, end)
    return _read("SELECT ticker, report_month, monthly_revenue, yoy_pct, mom_pct, market, "
                 f"available_date FROM monthly_revenue{where} ORDER BY ticker, report_month",
                 params, ["report_month", "available_date"])


def main() -> int:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from ingestion.fundamentals_coverage import main as coverage_main
    return coverage_main()


if __name__ == "__main__":
    sys.exit(main())
