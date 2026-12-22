"""Read side + routine wiring for the fundamentals store (no live DB needed)."""
import asyncio
import datetime as dt

import scripts.fundamentals_db as fdb
import scripts.fundamentals_sync as fsync
import scripts.routine_watchdog as rw


def test_where_clause_is_empty_without_filters():
    assert fdb._where("trade_date") == ("", [])


def test_where_clause_parameterises_tickers_and_date_range():
    sql, params = fdb._where("trade_date", tickers=["2330", "2454"],
                             start="2025-01-01", end=dt.date(2025, 6, 30))
    assert sql == " WHERE ticker = ANY(%s) AND trade_date >= %s AND trade_date <= %s"
    assert params == [["2330", "2454"], "2025-01-01", dt.date(2025, 6, 30)]


def test_mcp_tools_fail_soft_when_db_unreachable(monkeypatch):
    from mcp_server.tools import fundamentals as f
    monkeypatch.setattr(f, "PG_NEWS_DSN", "postgresql://x:x@127.0.0.1:1/none")
    for coro in (f.get_valuation_history("2330"), f.get_monthly_revenue("2330")):
        out = asyncio.run(coro)
        assert "error" in out[0]
    assert "error" in asyncio.run(f.get_fundamentals_coverage())


def test_mcp_server_registers_fundamentals_tools():
    src = open("mcp_server/server.py", encoding="utf-8").read()
    for name in ("get_valuation_history", "get_monthly_revenue", "get_fundamentals_coverage"):
        assert f"async def {name}" in src


def test_sync_message_is_quiet_when_complete_and_loud_on_gaps():
    ok = fsync.build_msg(report="基本面資料庫 完整", warnings=[], errors=[])
    assert "🚨" not in ok and fsync.tags([], []) == "fundamentals,data"
    bad = fsync.build_msg(report="r", warnings=["估值 TPEX 最新 ..."], errors=["valuation: boom"])
    assert bad.startswith("🚨") and "boom" in bad
    assert "alert" in fsync.tags(["w"], [])


def test_watchdog_supervises_fundamentals_sync():
    chk = {c.key: c for c in rw.build_checks()}["fundamentals-sync"]
    assert chk.label == "com.lulala.fundamentals-sync"


def test_ingestion_jobs_module_imports_and_registers_fundamentals_jobs():
    # jobs.py 曾因合併錯位而語法錯誤 (2026-05-07 起), 排程器因此註冊不到任何工作。
    from ingestion import jobs
    assert {"valuation_daily", "monthly_revenue_mops"} <= set(jobs.JOBS)
    assert "finmind_revenue" not in jobs.JOBS
    assert {"event_factor_refresh_weekly", "market_monitor_intraday"} <= set(jobs.JOBS)


def test_scheduler_skips_jobs_listed_in_disabled_env(monkeypatch):
    from ingestion import scheduler
    monkeypatch.setenv("INGEST_DISABLED_JOBS", "graphiti_news_incremental, rss_udn")
    monkeypatch.setattr(scheduler, "JOBS", {})
    scheduler._load_jobs()
    assert "graphiti_news_incremental" not in scheduler.JOBS
    assert "rss_udn" not in scheduler.JOBS
    assert "valuation_daily" in scheduler.JOBS


def test_label_steps_run_in_order_and_one_failure_does_not_stop_the_rest():
    calls = []

    def ok(name):
        return lambda src, dst: calls.append(name) or {"n": 1}

    def boom(src, dst):
        calls.append("flow")
        raise RuntimeError("db down")

    lines, errors = fsync.run_labels(
        steps=(("symbol_class", ok("symbol")), ("flow_group_daily", boom),
               ("news_event_tags", ok("news"))),
        conns=lambda: (None, None))
    assert calls == ["symbol", "flow", "news"]
    assert errors == ["flow_group_daily: db down"]
    assert lines == ["symbol_class {'n': 1}", "news_event_tags {'n': 1}"]


def test_label_layer_reports_a_connection_failure_instead_of_raising():
    def no_db():
        raise OSError("refused")

    lines, errors = fsync.run_labels(steps=(), conns=no_db)
    assert lines == [] and errors == ["label layer: refused"]
