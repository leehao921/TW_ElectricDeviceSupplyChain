#!/usr/bin/env python3
"""基本面資料庫每日同步 (launchd com.lulala.fundamentals-sync, 每日 18:40)。

1. 估值 (本益比/淨值比/殖利率): 補近 10 日內尚未抓到的交易日 (上市 + 上櫃)
2. 月營收: 重讀最近 3 個月 (公告期內頁面持續增補)
3. 完整度檢查 → 推 claude:inbox topic=fundamentals-sync (有缺口 🚨)
4. 標記層: symbol_class → flow_group_daily → news_event_tags (只補新增的部分)

每一步結果寫入 tw_electronics.ingest_runs。缺口會在之後每天自動重試補齊。
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TOPIC = "fundamentals-sync"


def build_msg(report: str, warnings: list[str], errors: list[str]) -> str:
    head = "🚨 " if (warnings or errors) else ""
    tail = "".join(f"\n✗ {e}" for e in errors)
    return f"{head}{report}{tail}"


def tags(warnings: list[str], errors: list[str]) -> str:
    return "fundamentals,data" + (",alert" if (warnings or errors) else "")


async def run() -> tuple[str, list[str], list[str]]:
    from ingestion import db
    from ingestion.collectors import mops_revenue, valuation
    from ingestion.fundamentals_coverage import assess, collect_stats, format_report

    errors: list[str] = []
    try:
        for name, job in (("valuation_daily", valuation.sync),
                          ("monthly_revenue_mops", mops_revenue.sync)):
            try:
                await db.log_run(name, "success", await job())
            except Exception as exc:  # noqa: BLE001 — 一步失敗仍要做完整度檢查
                errors.append(f"{name}: {exc}")
                await db.log_run(name, "error", None, error=str(exc))
        stats = await collect_stats()
        warnings = assess(stats)
        if warnings:
            await db.log_run("fundamentals_coverage", "warn", len(warnings),
                             error="; ".join(warnings))
        return format_report(stats, warnings), warnings, errors
    finally:
        await db.close()


def _label_steps():
    from scripts import flow_group_build, news_entity_tag, symbol_class_build
    return (("symbol_class", symbol_class_build.run),
            ("flow_group_daily", flow_group_build.run),
            ("news_event_tags", news_entity_tag.run))


def _label_conns():
    from scripts import label_store
    return label_store.source_conn(), label_store.dest_conn()


def run_labels(steps=None, conns=_label_conns) -> tuple[list[str], list[str]]:
    """標記層三步依序執行; 任一步失敗記入 errors, 其餘照跑。"""
    lines: list[str] = []
    errors: list[str] = []
    try:
        src, dst = conns()
    except Exception as exc:  # noqa: BLE001 — 連不上也要讓基本面結果送出
        return lines, [f"label layer: {exc}"]
    try:
        for name, step in (_label_steps() if steps is None else steps):
            try:
                lines.append(f"{name} {step(src, dst)}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
                if dst is not None:
                    dst.rollback()
    finally:
        for c in (src, dst):
            if c is not None:
                c.close()
    return lines, errors


def push_inbox(msg: str, tag: str) -> bool:
    try:
        import redis
        redis.Redis().xadd("claude:inbox", {
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "from": "fundamentals_sync", "topic": TOPIC, "tags": tag,
            "as_of": datetime.now().strftime("%Y-%m-%d"), "msg": msg,
        })
        return True
    except Exception as e:  # noqa: BLE001 — inbox 失敗不影響同步結果
        print(f"[warn] inbox push failed: {e}", file=sys.stderr)
        return False


def main() -> int:
    report, warnings, errors = asyncio.run(run())
    label_lines, label_errors = run_labels()
    errors += label_errors
    msg = build_msg(report, warnings, errors)
    print(msg)
    print("\n".join(label_lines))
    if "--no-notify" not in sys.argv:
        push_inbox(msg, tags(warnings, errors))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
