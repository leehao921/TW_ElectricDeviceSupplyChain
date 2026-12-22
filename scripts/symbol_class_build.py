#!/usr/bin/env python3
"""代號對照表 symbol_class (tw_electronics): 每個出現在 institutional_stock 的代號
標上商品類型、官方產業、報告板塊、供應鏈題材。

    python scripts/symbol_class_build.py [--dry-run]

來源 (只讀): trading-timescaledb 的 institutional_stock / stock_quote_daily,
tw_electronics 的 kg.entity / kg.edge。資料字典: docs/fundamentals_data.md。
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.sector_treemap import INDUSTRY_NAMES, TDR  # noqa: E402

THEME_RELATIONS = ("USES_TECH", "USES_MATERIAL", "SERVES_APPLICATION")
_STOCK = re.compile(r"^[1-9]\d{3}$")
_PREFERRED = re.compile(r"^[1-9]\d{3}[A-Z]\d?$")
_WARRANT = re.compile(r"^(0[3-8]|7\d)\d{3}[0-9A-Z]$")
_ETN = re.compile(r"^02\d{3}[0-9A-Z]$")
_TDR6 = re.compile(r"^91\d{4}$")


def classify_instrument(symbol: str, industry_code: str | None) -> str:
    """stock / etf / etn / warrant / preferred / dr / other, 依代號規則。"""
    if industry_code == TDR or _TDR6.match(symbol):
        return "dr"
    if _STOCK.match(symbol):
        return "stock"
    if _PREFERRED.match(symbol):
        return "preferred"
    if _ETN.match(symbol):
        return "etn"
    if _WARRANT.match(symbol):
        return "warrant"
    if symbol.startswith("00") and symbol[:4].isdigit():
        return "etf"
    return "other"


def build_rows(symbols, quotes, report_industry, themes, legacy_chain) -> list[dict]:
    """quotes: {symbol: (name, market, industry_code)}; 其餘皆 {symbol: 值}。"""
    rows = []
    for s in sorted(set(symbols)):
        name, market, code = quotes.get(s, (None, None, None))
        code = code or None
        rows.append({
            "symbol": s, "name": name, "market": market,
            "instrument_type": classify_instrument(s, code),
            "industry_code": code, "industry_name": INDUSTRY_NAMES.get(code) if code else None,
            "report_industry": report_industry.get(s),
            "themes": sorted(themes.get(s, ())),
            "legacy_chain": legacy_chain.get(s) or None,
        })
    return rows


def load_inputs(src, dst):
    """(symbols, quotes, report_industry, themes, legacy_chain) 自兩個資料庫。"""
    with src.cursor() as cur:
        cur.execute("SELECT symbol, max(nullif(chain, '')) FROM institutional_stock GROUP BY 1")
        chains = dict(cur.fetchall())
        cur.execute("""SELECT DISTINCT ON (code) code, name, market, industry_code
                       FROM stock_quote_daily ORDER BY code, date DESC""")
        quotes = {c: (n, m, i) for c, n, m, i in cur.fetchall()}
    with dst.cursor() as cur:
        cur.execute("""SELECT ticker, industry FROM kg.entity
                       WHERE etype = 'company_tw' AND ticker IS NOT NULL""")
        report_industry = dict(cur.fetchall())
        cur.execute("""SELECT e.src_ticker, n.name FROM kg.edge e
                       JOIN kg.entity n ON n.entity_id = e.dst_entity_id
                       WHERE e.invalidated_at IS NULL AND e.relation = ANY(%s)""",
                    (list(THEME_RELATIONS),))
        themes: dict[str, set] = {}
        for t, name in cur.fetchall():
            themes.setdefault(t, set()).add(name)
    symbols = set(chains) | set(quotes)
    legacy = {s: c for s, c in chains.items() if c}
    return symbols, quotes, report_industry, themes, legacy


def run(src, dst, dry_run: bool = False) -> dict:
    from scripts import label_store
    rows = build_rows(*load_inputs(src, dst))
    if not dry_run:
        label_store.upsert_symbol_class(dst, rows)
    return dict(Counter(r["instrument_type"] for r in rows))


def main() -> int:
    from scripts import label_store
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    src, dst = label_store.source_conn(), label_store.dest_conn()
    try:
        print("symbol_class", run(src, dst, a.dry_run), "(dry-run)" if a.dry_run else "")
    finally:
        src.close()
        dst.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
