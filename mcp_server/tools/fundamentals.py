"""Fundamentals tools: daily valuation + monthly revenue from `tw_electronics`.

Tables are filled by `ingestion.collectors.valuation` / `mops_revenue`
(daily routine `scripts/fundamentals_sync.py`). See docs/fundamentals_data.md.
"""

from __future__ import annotations

import os
from typing import Any

PG_NEWS_DSN = os.environ.get(
    "PG_NEWS_DSN",
    "postgresql://knowledge:knowledge@localhost:5433/tw_electronics",
)


async def _connect():
    import asyncpg
    return await asyncpg.connect(PG_NEWS_DSN, timeout=5)


def _plain(rows) -> list[dict]:
    out = []
    for r in rows:
        d = dict(r)
        for k, v in d.items():
            if hasattr(v, "isoformat"):
                d[k] = v.isoformat()
            elif v is not None and not isinstance(v, (int, float, str)):
                d[k] = float(v)                      # Decimal → float
        out.append(d)
    return out


async def get_valuation_history(ticker: str, days: int = 30) -> list[dict[str, Any]]:
    """Daily P/E, P/B, dividend yield (%) for `ticker`, newest first. pe null = loss-making."""
    try:
        conn = await _connect()
    except Exception as e:
        return [{"error": f"fundamentals DB unreachable: {e}"}]
    try:
        rows = await conn.fetch(
            "SELECT trade_date, market, pe, pb, dividend_yield FROM valuation_daily "
            "WHERE ticker = $1 ORDER BY trade_date DESC LIMIT $2", ticker, int(days))
        return _plain(rows)
    finally:
        await conn.close()


async def get_monthly_revenue(ticker: str, months: int = 24) -> list[dict[str, Any]]:
    """Monthly revenue (NTD), YoY % and MoM % for `ticker`, newest first.

    `available_date` is when the figure became public (11th of the next month).
    """
    try:
        conn = await _connect()
    except Exception as e:
        return [{"error": f"fundamentals DB unreachable: {e}"}]
    try:
        rows = await conn.fetch(
            "SELECT report_month, monthly_revenue, yoy_pct, mom_pct, market, available_date "
            "FROM monthly_revenue WHERE ticker = $1 ORDER BY report_month DESC LIMIT $2",
            ticker, int(months))
        return _plain(rows)
    finally:
        await conn.close()


async def get_fundamentals_coverage() -> dict[str, Any]:
    """Date span, row counts and any gaps in the fundamentals store."""
    try:
        conn = await _connect()
    except Exception as e:
        return {"error": f"fundamentals DB unreachable: {e}"}
    try:
        val = await conn.fetch(
            "SELECT market, min(trade_date) AS first_date, max(trade_date) AS last_date, "
            "count(*) AS trading_days FROM valuation_fetch_log WHERE n_rows > 0 GROUP BY market")
        rev = await conn.fetchrow(
            "SELECT min(report_month) AS first_month, max(report_month) AS last_month, "
            "count(DISTINCT report_month) AS months, count(DISTINCT ticker) AS tickers "
            "FROM finmind_fundamentals")
        warn = await conn.fetchrow(
            "SELECT finished_at, error FROM ingest_runs WHERE job_name = 'fundamentals_coverage' "
            "AND finished_at > now() - interval '36 hours' ORDER BY finished_at DESC LIMIT 1")
        return {"valuation": _plain(val), "monthly_revenue": _plain([rev])[0],
                "latest_warning": _plain([warn])[0] if warn else None}
    finally:
        await conn.close()
