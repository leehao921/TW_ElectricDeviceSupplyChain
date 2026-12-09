# -*- coding: utf-8 -*-
"""Tests for scripts/satellite_paper.py — 衛星紙上帳本 + 收割進回補池 (plan 2026-12-09)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import satellite_paper as sp  # noqa: E402


def _state():
    return sp.new_state("2026-12-09", capital=1_000_000, px891=29.31)


class TestBuy:
    def test_buy_uses_unit_and_cost(self):
        st = _state()
        pid = sp.buy(st, "A", "2330", 2000.0, "2026-12-09")
        p = st["positions"][pid]
        assert p["shares"] == 49                       # floor(100,000 / (2000×1.001425))
        assert st["cash"] == pytest.approx(1_000_000 - p["cost"])
        assert p["cost"] == pytest.approx(49 * 2000 * (1 + sp.BUY_COST))

    def test_max_positions_and_cash(self):
        st = _state()
        for i in range(sp.MAX_POS):
            assert sp.buy(st, "B", str(1000 + i), 10.0, "d")
        assert sp.buy(st, "B", "9999", 10.0, "d") is None
        assert st["skipped"][-1]["why"] == "max_positions"
        st2 = _state(); st2["cash"] = 50_000
        assert sp.buy(st2, "B", "1234", 10.0, "d") is None
        assert st2["skipped"][-1]["why"] == "cash"

    def test_no_duplicate_symbol(self):
        st = _state()
        sp.buy(st, "A", "2330", 2000.0, "d")
        assert sp.buy(st, "B", "2330", 2000.0, "d") is None


class TestExit:
    def test_strategy_a_harvest_red_below_ma20(self):
        pos = {"strategy": "A", "entry_px": 100.0}
        assert sp.exit_reason(pos, 120.0, bars=5, light="🔴", above_ma20=False) == "harvest"
        assert sp.exit_reason(pos, 120.0, bars=5, light="🔴", above_ma20=True) is None
        assert sp.exit_reason(pos, 120.0, bars=5, light="🟡", above_ma20=False) is None

    def test_stop_and_time(self):
        a = {"strategy": "A", "entry_px": 100.0}
        b = {"strategy": "B", "entry_px": 100.0}
        assert sp.exit_reason(a, 88.0, bars=3, light=None, above_ma20=True) == "stop"
        assert sp.exit_reason(a, 101.0, bars=60, light=None, above_ma20=True) == "time"
        assert sp.exit_reason(b, 101.0, bars=10, light=None, above_ma20=True) == "time"
        assert sp.exit_reason(b, 101.0, bars=9, light=None, above_ma20=True) is None


class TestSellHarvest:
    def test_profit_goes_to_pool_principal_to_cash(self):
        st = _state()
        pid = sp.buy(st, "A", "2330", 100.0, "d")
        cost = st["positions"][pid]["cost"]
        cash_before = st["cash"]
        tr = sp.sell(st, pid, 120.0, "e", "harvest", px891=30.0)
        assert tr["pnl"] > 0
        assert st["cash"] == pytest.approx(cash_before + cost)        # 本金回衛星
        assert st["pool"] == pytest.approx(tr["pnl"])                 # 獲利進回補池
        assert st["core_now_units"] == pytest.approx(tr["pnl"] / 30.0)  # 影子: 立刻買
        assert pid not in st["positions"] and st["closed"][-1]["reason"] == "harvest"

    def test_loss_not_harvested(self):
        st = _state()
        pid = sp.buy(st, "B", "1234", 100.0, "d")
        sp.sell(st, pid, 90.0, "e", "stop", px891=30.0)
        assert st["pool"] == 0 and st["core_now_units"] == 0


class TestPoolAndDividends:
    def test_deploy_batches(self):
        st = _state(); st["pool"] = 10_000
        assert sp.deploy_pool(st, "batch1", px891=25.0) == pytest.approx(5_000)
        assert st["core_wait_units"] == pytest.approx(200) and st["pool"] == pytest.approx(5_000)
        assert sp.deploy_pool(st, "batch1", px891=25.0) == 0
        assert sp.deploy_pool(st, "batch2", px891=20.0) == pytest.approx(5_000)
        assert st["pool"] == pytest.approx(0)

    def test_empty_pool_does_not_consume_batch(self):
        st = _state()
        assert sp.deploy_pool(st, "batch2", px891=25.0) == 0
        assert st["pool_state"]["used"] == []
        st["pool"] = 1_000                                   # 低點期間收割入池 → 仍可動用
        assert sp.deploy_pool(st, "batch2", px891=25.0) == pytest.approx(1_000)

    def test_dividends_wait_vs_now(self):
        st = _state(); st["core_wait_units"] = 1000; st["core_now_units"] = 1000
        sp.apply_dividend(st, dps=0.5, px891=25.0)
        assert st["pool"] == pytest.approx(500)                       # 等待版: 進池
        assert st["core_now_units"] == pytest.approx(1020)            # 立刻版: 再投入
        assert st["bench_units"] > 34_000                              # 基準也再投入


class TestEquity:
    def test_equity_and_shadow(self):
        st = _state()
        pid = sp.buy(st, "A", "2330", 100.0, "d")
        st["pool"] = 1_000; st["core_wait_units"] = 10; st["core_now_units"] = 50
        eq = sp.equity(st, {"2330": 110.0}, px891=30.0)
        sh = st["positions"][pid]["shares"]
        assert eq["wait"] == pytest.approx(st["cash"] + sh * 110 + 1_000 + 10 * 30)
        assert eq["now"] == pytest.approx(st["cash"] + sh * 110 + 50 * 30)
        assert eq["bench"] == pytest.approx(st["bench_units"] * 30)


class TestEvents:
    def test_revision_up_events_next_year_only(self):
        ev = [{"date": "2026-12-01", "code": "2454", "year": "2027", "old": 133.87, "new": 152.44},
              {"date": "2026-12-01", "code": "2330", "year": "2027", "old": 151.1, "new": 145.7},
              {"date": "2026-12-01", "code": "3443", "year": "2026", "old": 47.6, "new": 62.4}]
        assert sp.revision_candidates(ev, base_year=2026) == {"2454": "2026-12-01"}

    def test_month_report_day(self):
        assert sp.is_month_report("2026-12-01", last_run="2026-11-30") is True
        assert sp.is_month_report("2026-12-09", last_run="2026-12-08") is False
        assert sp.is_month_report("2026-12-09", last_run=None) is False
