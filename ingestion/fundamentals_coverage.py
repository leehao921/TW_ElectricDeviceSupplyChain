"""Completeness check for the fundamentals store.

``collect_stats`` reads the DB; ``assess`` is a pure function turning those
stats into human-readable warnings (empty list = healthy). Split so the
judgement is unit-testable without a database.

CLI:
    python -m ingestion.fundamentals_coverage          # print report, exit 1 on gaps
"""
from __future__ import annotations

import asyncio
import datetime as dt
import sys

from . import db

THIN_RATIO = 0.8             # 單日列數 < 近期中位數 × 0.8 → 視為抓取不完整
REVENUE_DUE_DAY = 15         # 每月 15 日後, 上月營收應已入庫
REVENUE_MIN_RATIO = 0.9      # 最新月家數應達前一月的 90%
GAP_LOOKBACK_DAYS = 400      # 未抓日檢查範圍 (日常); 回補進度另看 valuation_earliest


def _prev_month(d: dt.date) -> dt.date:
    return dt.date(d.year - 1, 12, 1) if d.month == 1 else dt.date(d.year, d.month - 1, 1)


def assess(s: dict) -> list[str]:
    """stats → warnings. See ``collect_stats`` for the keys."""
    out: list[str] = []
    for market, latest in sorted(s["valuation_latest"].items()):
        if latest is None or latest < s["last_trading_day"]:
            out.append(f"估值 {market} 最新 {latest}, 應到 {s['last_trading_day']}")
    if s["valuation_unfetched"]:
        sample = ", ".join(f"{m} {d}" for m, d in s["valuation_unfetched"][:5])
        out.append(f"估值有 {len(s['valuation_unfetched'])} 個平日未抓: {sample}")
    if s["valuation_thin_days"]:
        sample = ", ".join(f"{m} {d} ({n} 列)" for m, d, n in s["valuation_thin_days"][:5])
        out.append(f"估值有 {len(s['valuation_thin_days'])} 日列數偏少: {sample}")

    today = s["today"]
    expected = _prev_month(today.replace(day=1)) if today.day >= REVENUE_DUE_DAY \
        else _prev_month(_prev_month(today.replace(day=1)))
    latest = s["revenue_latest_month"]
    if latest is None or latest < expected:
        out.append(f"月營收最新 {latest}, 應到 {expected}")
    else:
        counts = s["revenue_counts"]
        cur, prev = counts.get(expected, 0), counts.get(_prev_month(expected), 0)
        if prev and cur < prev * REVENUE_MIN_RATIO:
            out.append(f"月營收 {expected:%Y-%m} 只有 {cur} 家 (前月 {prev} 家)")
    return out


async def collect_stats(today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    since = today - dt.timedelta(days=GAP_LOOKBACK_DAYS)
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        log = await conn.fetch(
            "SELECT market, trade_date, n_rows FROM valuation_fetch_log WHERE trade_date >= $1",
            since)
        bounds = await conn.fetch(
            "SELECT market, min(trade_date) AS lo, max(trade_date) AS hi, count(*) AS days "
            "FROM valuation_fetch_log WHERE n_rows > 0 GROUP BY market")
        total = await conn.fetchval("SELECT count(*) FROM valuation_daily")
        rev = await conn.fetch(
            "SELECT report_month, count(*) AS n FROM finmind_fundamentals "
            "GROUP BY report_month ORDER BY report_month")

    by_market: dict[str, dict] = {"TWSE": {}, "TPEX": {}}
    for r in log:
        by_market.setdefault(r["market"], {})[r["trade_date"]] = r["n_rows"]

    # 最後一個交易日 = 任一市場有資料的最新日 (兩市場休市日相同), 且不晚於昨天。
    # 當天的資料傍晚才公布, 不拿來要求。
    yesterday = today - dt.timedelta(days=1)
    traded = sorted({d for m in by_market.values() for d, n in m.items() if n > 0 and d <= yesterday})
    last_trading_day = traded[-1] if traded else yesterday

    unfetched, thin = [], []
    for market, days in by_market.items():
        d = since
        while d <= yesterday:
            if d.weekday() < 5 and d not in days:
                unfetched.append((market, d))
            d += dt.timedelta(days=1)
        counts = sorted(n for n in days.values() if n > 0)
        if counts:
            median = counts[len(counts) // 2]
            thin += [(market, d, n) for d, n in sorted(days.items())
                     if 0 < n < median * THIN_RATIO]

    rev_counts = {r["report_month"]: r["n"] for r in rev}
    return dict(
        today=today, last_trading_day=last_trading_day,
        valuation_latest={m: max((d for d, n in days.items() if n > 0), default=None)
                          for m, days in by_market.items()},
        valuation_unfetched=unfetched, valuation_thin_days=thin,
        valuation_span={r["market"]: (r["lo"], r["hi"], r["days"]) for r in bounds},
        valuation_rows=total,
        revenue_latest_month=max(rev_counts, default=None),
        revenue_first_month=min(rev_counts, default=None),
        revenue_months=len(rev_counts), revenue_counts=rev_counts,
    )


def format_report(s: dict, warnings: list[str]) -> str:
    lines = [f"基本面資料庫 {s['today']} — {'🚨 有缺口' if warnings else '完整'}"]
    for m, (lo, hi, days) in sorted(s["valuation_span"].items()):
        lines.append(f"估值 {m}: {lo} ~ {hi}, {days} 個交易日")
    lines.append(f"估值總列數: {s['valuation_rows']:,}")
    if s["revenue_latest_month"]:
        latest = s["revenue_latest_month"]
        lines.append(f"月營收: {s['revenue_first_month']:%Y-%m} ~ {latest:%Y-%m}, "
                     f"{s['revenue_months']} 個月, 最新月 {s['revenue_counts'][latest]} 家")
    else:
        lines.append("月營收: 無資料")
    lines += [f"⚠ {w}" for w in warnings]
    return "\n".join(lines)


def main() -> int:
    async def _go():
        try:
            return await collect_stats()
        finally:
            await db.close()

    s = asyncio.run(_go())
    w = assess(s)
    print(format_report(s, w))
    return 1 if w else 0


if __name__ == "__main__":
    sys.exit(main())
