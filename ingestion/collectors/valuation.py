"""Daily valuation collector: P/E, P/B, dividend yield for every listed stock.

Sources (one request per market per trading day, whole market in each):
  - TWSE  BWIBBU_d
  - TPEx  afterTrading/peQryDate

Writes ``valuation_daily`` and records every asked (market, date) in
``valuation_fetch_log`` so gaps are detectable and backfills are resumable.

CLI:
    python -m ingestion.collectors.valuation                 # last 10 days, gap-fill
    python -m ingestion.collectors.valuation --since 2012-01-02   # backfill (resumable)
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import sys

import httpx

from ..config import USER_AGENT
from ..db import close_pool, get_pool

LOGGER = logging.getLogger("ingestion.valuation")

MARKETS = ("TWSE", "TPEX")
SLEEP = 3.0                 # 兩個交易所都對 burst 敏感; 3 秒實測穩定
RETRY_EMPTY_DAYS = 3        # 近 3 日的空結果可能只是尚未公布 → 重抓
MAX_CONSECUTIVE_FAILURES = 5

UPSERT_SQL = """
INSERT INTO valuation_daily (ticker, trade_date, market, pe, pb, dividend_yield)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (ticker, trade_date) DO UPDATE SET
    market = EXCLUDED.market, pe = EXCLUDED.pe, pb = EXCLUDED.pb,
    dividend_yield = EXCLUDED.dividend_yield, ingested_at = now()
"""
LOG_SQL = """
INSERT INTO valuation_fetch_log (market, trade_date, n_rows) VALUES ($1, $2, $3)
ON CONFLICT (market, trade_date) DO UPDATE SET n_rows = EXCLUDED.n_rows, fetched_at = now()
"""


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested)
# --------------------------------------------------------------------------- #
def _num(x) -> float | None:
    try:
        return float(str(x).replace(",", "").strip())
    except ValueError:
        return None


def _rows(fields: list, data: list, code_key: str) -> list[tuple]:
    if "本益比" not in fields:
        return []
    ic, ipe, ipb, iy = (fields.index(k) for k in (code_key, "本益比", "股價淨值比", "殖利率(%)"))
    return [(str(r[ic]).strip(), _num(r[ipe]), _num(r[ipb]), _num(r[iy])) for r in data]


def parse_twse(payload: dict) -> list[tuple]:
    """BWIBBU_d → [(ticker, pe, pb, dividend_yield)]; 欄位依名稱取, 新舊版面皆可。"""
    return _rows(payload.get("fields") or [], payload.get("data") or [], "證券代號")


def parse_tpex(payload: dict, day: dt.date) -> list[tuple]:
    """TPEx peQryDate → 同上。回傳日期與請求日不符 (休市日回舊資料) 時回空。"""
    tables = payload.get("tables") or []
    if not tables:
        return []
    t = tables[0]
    if t.get("date") != f"{day.year - 1911}/{day.month:02d}/{day.day:02d}":
        return []
    return _rows(t.get("fields") or [], t.get("data") or [], "股票代號")


def dates_to_fetch(start: dt.date, end: dt.date, logged: dict, *, today: dt.date) -> list[dt.date]:
    """[start, end] 內尚需請求的平日, 新到舊。

    logged: {date: n_rows}。已有資料的日子跳過; n_rows=0 且距今超過
    RETRY_EMPTY_DAYS 視為假日不再重抓。
    """
    out, d = [], end
    while d >= start:
        if d.weekday() < 5:
            n = logged.get(d)
            if n is None or (n == 0 and (today - d).days <= RETRY_EMPTY_DAYS):
                out.append(d)
        d -= dt.timedelta(days=1)
    return out


# --------------------------------------------------------------------------- #
# Network + DB
# --------------------------------------------------------------------------- #
async def fetch_day(client: httpx.AsyncClient, market: str, day: dt.date) -> list[tuple]:
    """One market, one day. Raises on transport / non-JSON failure."""
    if market == "TWSE":
        r = await client.get("https://www.twse.com.tw/exchangeReport/BWIBBU_d",
                             params={"response": "json", "date": f"{day:%Y%m%d}",
                                     "selectType": "ALL"})
        r.raise_for_status()
        return parse_twse(r.json())
    r = await client.get("https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate",
                         params={"date": f"{day:%Y/%m/%d}", "response": "json"})
    r.raise_for_status()
    return parse_tpex(r.json(), day)


async def _sync_market(pool, client, market: str, start: dt.date, end: dt.date) -> int:
    async with pool.acquire() as conn:
        logged = {r["trade_date"]: r["n_rows"] for r in await conn.fetch(
            "SELECT trade_date, n_rows FROM valuation_fetch_log "
            "WHERE market = $1 AND trade_date BETWEEN $2 AND $3", market, start, end)}
    todo = dates_to_fetch(start, end, logged, today=dt.date.today())
    LOGGER.info("%s: %d dates to fetch (%s..%s)", market, len(todo), start, end)
    total = failures = 0
    for i, day in enumerate(todo):
        try:
            rows = await fetch_day(client, market, day)
            failures = 0
        except Exception as exc:  # noqa: BLE001 — 留作缺口, 下次補
            failures += 1
            LOGGER.warning("%s %s failed (%d): %s", market, day, failures, exc)
            if failures >= MAX_CONSECUTIVE_FAILURES:
                raise RuntimeError(f"{market}: {failures} consecutive failures, aborting") from exc
            await asyncio.sleep(SLEEP * 5 * failures)
            continue
        async with pool.acquire() as conn, conn.transaction():
            if rows:
                await conn.executemany(
                    UPSERT_SQL, [(t, day, market, pe, pb, y) for t, pe, pb, y in rows])
            await conn.execute(LOG_SQL, market, day, len(rows))
        total += len(rows)
        if i % 50 == 0:
            LOGGER.info("%s: %d/%d %s rows=%d", market, i, len(todo), day, len(rows))
        await asyncio.sleep(SLEEP)
    return total


async def sync(since: dt.date | None = None, until: dt.date | None = None) -> int:
    """Fetch every not-yet-fetched weekday in [since, until] for both markets."""
    until = until or dt.date.today()
    since = since or until - dt.timedelta(days=10)
    pool = await get_pool()
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=30.0) as client:
        counts = await asyncio.gather(
            *(_sync_market(pool, client, m, since, until) for m in MARKETS))
    return sum(counts)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(prog="ingestion.collectors.valuation")
    ap.add_argument("--since", type=dt.date.fromisoformat)
    ap.add_argument("--until", type=dt.date.fromisoformat)
    a = ap.parse_args(argv)

    async def _go() -> int:
        try:
            return await sync(a.since, a.until)
        finally:
            await close_pool()

    print(f"valuation rows written: {asyncio.run(_go())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
