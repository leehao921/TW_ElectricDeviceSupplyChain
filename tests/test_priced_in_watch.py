# -*- coding: utf-8 -*-
"""Tests for scripts/priced_in_watch.py — 已反映年數燈 (plan 2026-12-07)."""
import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import priced_in_watch as pw  # noqa: E402

TSMC_EPS = {2026: 110.8, 2027: 151.0}
IDX_EPS = {2026: 2070.0, 2027: 2650.0}


class TestYearsAhead:
    def test_tsmc_oct_high_is_about_one_year(self):
        y = pw.years_ahead(2575 / 17.3, TSMC_EPS, base_year=2026)
        assert y == pytest.approx(0.96, abs=0.02)

    def test_index_oct_high_beyond_next_year(self):
        y = pw.years_ahead(49712 / 16, IDX_EPS, base_year=2026)
        assert y == pytest.approx(1.64, abs=0.02)

    def test_below_current_year_is_negative(self):
        assert pw.years_ahead(100.0, TSMC_EPS, base_year=2026) < 0

    def test_needs_base_year(self):
        assert pw.years_ahead(150.0, {2027: 151.0}, base_year=2026) is None

    def test_flat_or_falling_eps_path(self):
        # 無成長: 高於當年即視為無限遠 → 上限 9.9
        assert pw.years_ahead(120.0, {2026: 100.0, 2027: 100.0}, base_year=2026) == 9.9


class TestLight:
    @pytest.mark.parametrize("y,expected", [(None, "⚪"), (-0.3, "🟢"), (0.49, "🟢"),
                                            (0.5, "🟡"), (0.99, "🟡"), (1.0, "🔴"), (1.6, "🔴")])
    def test_bounds(self, y, expected):
        assert pw.light(y) == expected


class TestFairPe:
    def test_median_ignores_missing(self):
        assert pw.fair_pe([10.0, None, 20.0, 30.0, 0.0]) == 20.0

    def test_empty(self):
        assert pw.fair_pe([]) is None


class TestPeHistoryParse:
    def test_old_and_new_field_orders(self):
        old = {"fields": ["日期", "本益比", "殖利率(%)", "股價淨值比"],
               "data": [["105年01月04日", "11.53", "3.23", "3.14"]]}
        new = {"fields": ["日期", "殖利率(%)", "股利年度", "本益比", "股價淨值比", "財報年/季"],
               "data": [["115年10月05日", "0.85", 114, "29.85", "10.38", "115/2"]]}
        assert pw.parse_bwibbu(old) == [("2016-01-04", 11.53, 3.14)]
        assert pw.parse_bwibbu(new) == [("2026-10-05", 29.85, 10.38)]

    def test_dash_values_skipped(self):
        j = {"fields": ["日期", "本益比", "殖利率(%)", "股價淨值比"], "data": [["105年01月04日", "-", "0", "1.2"]]}
        assert pw.parse_bwibbu(j) == [("2016-01-04", None, 1.2)]


class TestInputsStale:
    def test_stale_after_45_days(self):
        assert pw.inputs_stale("2026-10-20", dt.date(2026, 12, 7)) is True
        assert pw.inputs_stale("2026-12-01", dt.date(2026, 12, 7)) is False
        assert pw.inputs_stale(None, dt.date(2026, 12, 7)) is True


class TestEvaluate:
    def test_row_fields(self):
        r = pw.evaluate("加權", 41463, 16.0, IDX_EPS, base_year=2026)
        assert r["implied_eps"] == pytest.approx(2591.4, abs=0.1)
        assert r["fwd_pe"] == pytest.approx(41463 / 2650, abs=0.01)
        assert r["light"] == "🟡"

    def test_message_contains_lines_and_stale_flag(self):
        rows = [pw.evaluate("加權", 49712, 16.0, IDX_EPS, base_year=2026),
                pw.evaluate("2330 台積電", 2575, 17.3, TSMC_EPS, base_year=2026)]
        msg = pw.format_message(rows, as_of="2026-10-05", stale=True)
        assert "加權" in msg and "🔴" in msg and "2330" in msg
        assert "EPS 輸入過期" in msg
