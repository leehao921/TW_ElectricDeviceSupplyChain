"""Monthly revenue collector — MOPS t21sc03 bulk pages (whole market).

One month = 4 requests (上市/上櫃 × 國內/KY) covering every company, versus one
request per ticker through FinMind. Writes ``finmind_fundamentals`` (read it
through the ``monthly_revenue`` view), revenue in 元, growth in percent.

Pages for month M keep filling in until about the 15th of M+1, so the routine
sync re-reads the last few months every run and upserts.

CLI:
    python -m ingestion.collectors.mops_revenue                  # last 3 months
    python -m ingestion.collectors.mops_revenue --since 2013-01  # backfill
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import re
import sys

import httpx

from ..config import USER_AGENT
from ..db import close_pool, get_pool

LOGGER = logging.getLogger("ingestion.mops_revenue")

BASE = "https://mopsov.twse.com.tw/nas/t21"
REFERER = "https://mops.twse.com.tw/mops/web/t05st10_ifrs"
BOARDS = (("sii", "TWSE"), ("otc", "TPEX"))
SLEEP = 2.0
FIRST_MONTH = (2013, 1)      # IFRS 合併營收起點; 更早的頁面口徑不同

UPSERT_SQL = """
INSERT INTO finmind_fundamentals
    (ticker, report_month, monthly_revenue, yoy_pct, mom_pct, market, source)
VALUES ($1, $2, $3, $4, $5, $6, 'mops')
ON CONFLICT (ticker, report_month) DO UPDATE SET
    monthly_revenue = EXCLUDED.monthly_revenue, yoy_pct = EXCLUDED.yoy_pct,
    mom_pct = EXCLUDED.mom_pct, market = EXCLUDED.market, source = 'mops',
    ingested_at = now()
"""

# <tr><td>代號</td><td>名稱</td><td>當月營收</td><td>上月營收</td><td>去年當月營收</td>... (千元)
_ROW = re.compile(
    r"<tr[^>]*>\s*<td[^>]*>(\d{4})</td>\s*<td[^>]*>[^<]*</td>"
    r"\s*<td[^>]*>\s*(-?[\d,]+)\s*</td>\s*<td[^>]*>([^<]*)</td>"
    r"\s*<td[^>]*>([^<]*)</td>",
    re.S | re.I,
)


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested)
# --------------------------------------------------------------------------- #
def _int(text: str) -> int | None:
    try:
        return int(text.replace(",", "").strip())
    except ValueError:                       # 「不適用」或空白
        return None


def _pct(cur: int, base: int | None) -> float | None:
    return round((cur / base - 1.0) * 100, 4) if base and base > 0 else None


def parse_revenue_page(html: str) -> list[tuple]:
    """→ [(ticker, revenue_元, yoy_pct, mom_pct)]。成長率由水準值自算, 基期 ≤ 0 為 None。"""
    out = []
    for m in _ROW.finditer(html):
        cur, prev, ly = (_int(g) for g in m.groups()[1:])
        out.append((m.group(1), cur * 1000, _pct(cur, ly), _pct(cur, prev)))
    return out


def recent_months(today: dt.date, n: int) -> list[tuple[int, int]]:
    """最近 n 個「已結束」的月份, 新到舊。"""
    idx = today.year * 12 + today.month - 1
    return [((idx - k) // 12, (idx - k) % 12 + 1) for k in range(1, n + 1)]


def months_since(start: tuple[int, int], today: dt.date) -> list[tuple[int, int]]:
    n = (today.year * 12 + today.month - 1) - (start[0] * 12 + start[1] - 1)
    return recent_months(today, n)


def available_date(report_month: dt.date) -> dt.date:
    """Point-in-time 可用日: 次月 11 日 (法定 10 日前公告)。與 monthly_revenue view 一致。"""
    y, m = (report_month.year + 1, 1) if report_month.month == 12 \
        else (report_month.year, report_month.month + 1)
    return dt.date(y, m, 11)


# --------------------------------------------------------------------------- #
# Network + DB
# --------------------------------------------------------------------------- #
async def fetch_month(client: httpx.AsyncClient, year: int, month: int) -> list[tuple]:
    """→ [(ticker, report_month, revenue, yoy, mom, market)] for the whole market."""
    rows, report_month = [], dt.date(year, month, 1)
    for board, market in BOARDS:
        for suffix in (0, 1):                       # 0 = 國內公司, 1 = 國外 (KY)
            url = f"{BASE}/{board}/t21sc03_{year - 1911}_{month}_{suffix}.html"
            r = await client.get(url)
            await asyncio.sleep(SLEEP)
            if r.status_code == 404:
                continue
            r.raise_for_status()
            text = r.content.decode("big5", errors="replace")
            if "FOR SECURITY REASONS" in text or "因為安全性考量" in text:
                raise RuntimeError(f"MOPS security block: {url}")
            rows += [(t, report_month, rev, yoy, mom, market)
                     for t, rev, yoy, mom in parse_revenue_page(text)]
    return rows


async def sync(months: list[tuple[int, int]] | None = None) -> int:
    months = months or recent_months(dt.date.today(), 3)
    pool = await get_pool()
    total = 0
    headers = {"User-Agent": USER_AGENT, "Referer": REFERER,
               "Accept-Language": "zh-TW,zh;q=0.9"}
    async with httpx.AsyncClient(headers=headers, timeout=30.0) as client:
        for y, m in months:
            try:
                rows = await fetch_month(client, y, m)
            except Exception as exc:  # noqa: BLE001 — 單月失敗不拖垮其他月
                LOGGER.warning("revenue %d-%02d failed: %s", y, m, exc)
                await asyncio.sleep(SLEEP * 10)
                continue
            if rows:
                async with pool.acquire() as conn:
                    await conn.executemany(UPSERT_SQL, rows)
            total += len(rows)
            LOGGER.info("revenue %d-%02d rows=%d", y, m, len(rows))
    return total


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(prog="ingestion.collectors.mops_revenue")
    ap.add_argument("--since", help="YYYY-MM; backfill from this month (default: last 3 months)")
    a = ap.parse_args(argv)
    months = None
    if a.since:
        y, m = (int(x) for x in a.since.split("-"))
        months = months_since(max((y, m), FIRST_MONTH), dt.date.today())

    async def _go() -> int:
        try:
            return await sync(months)
        finally:
            await close_pool()

    print(f"revenue rows written: {asyncio.run(_go())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
