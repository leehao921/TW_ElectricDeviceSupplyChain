#!/usr/bin/env python3
"""分組法人流向 flow_group_daily (tw_electronics): institutional_stock 的股數流向
× 收盤價 = 金額 (元), 依官方產業 / 報告板塊 / 供應鏈題材加總。只計普通股。

    python scripts/flow_group_build.py [--since 2025-01-02] [--rebuild]

預設只補 flow_group_daily 還沒有的交易日; --rebuild 重算 --since 之後全部。
需先跑 symbol_class_build.py。
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SINCE = dt.date(2025, 1, 2)
_VALUES = ("foreign_value", "trust_value", "dealer_value", "total_value")


def _groups(cls: dict):
    if cls.get("industry_name"):
        yield "official_industry", cls["industry_name"]
    if cls.get("report_industry"):
        yield "report_industry", cls["report_industry"]
    for th in cls.get("themes") or ():
        yield "theme", th


def aggregate(rows, classes: dict[str, dict]) -> list[dict]:
    """rows: (date, symbol, foreign_net, trust_net, dealer_net, total_net, close_price)。"""
    acc: dict[tuple, dict] = {}
    for date, symbol, *nets, close in rows:
        cls = classes.get(symbol)
        if not cls or cls["instrument_type"] != "stock" or close is None:
            continue
        for gtype, gname in _groups(cls):
            g = acc.setdefault((date, gtype, gname), dict.fromkeys(_VALUES, 0) | {"stock_count": 0})
            for k, n in zip(_VALUES, nets):
                g[k] += round((n or 0) * close)
            g["stock_count"] += 1
    return [{"date": d, "group_type": t, "group_name": n, **v} for (d, t, n), v in acc.items()]


def pending_dates(src, dst, since: dt.date, rebuild: bool) -> list[dt.date]:
    with src.cursor() as cur:
        cur.execute("SELECT DISTINCT date FROM institutional_stock WHERE date >= %s", (since,))
        have = {r[0] for r in cur.fetchall()}
    if not rebuild:
        with dst.cursor() as cur:
            cur.execute("SELECT DISTINCT date FROM flow_group_daily WHERE date >= %s", (since,))
            have -= {r[0] for r in cur.fetchall()}
    return sorted(have)


def run(src, dst, since: dt.date = SINCE, rebuild: bool = False) -> dict:
    from scripts import label_store
    classes = label_store.load_symbol_class(dst)
    dates = pending_dates(src, dst, since, rebuild)
    n = 0
    for d in dates:
        with src.cursor() as cur:
            cur.execute("""SELECT date, symbol, foreign_net, trust_net, dealer_net, total_net,
                                  close_price
                           FROM institutional_stock
                           WHERE date = %s AND symbol ~ '^[1-9][0-9]{3}$'""", (d,))
            out = aggregate(cur.fetchall(), classes)
        label_store.upsert_flow_groups(dst, out)
        n += len(out)
    return {"dates": len(dates), "rows": n}


def main() -> int:
    from scripts import label_store
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", type=dt.date.fromisoformat, default=SINCE)
    ap.add_argument("--rebuild", action="store_true")
    a = ap.parse_args()
    src, dst = label_store.source_conn(), label_store.dest_conn()
    try:
        print("flow_group_daily", run(src, dst, a.since, a.rebuild))
    finally:
        src.close()
        dst.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
