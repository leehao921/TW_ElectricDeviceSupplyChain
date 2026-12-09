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

    def test_below_current_year_on_falling_path_is_green_floor(self):
        # 聯電 12/08: 需 EPS 5.4 < 2026E 7.15, 路徑下滑 → 仍是「低於今年」= -1.0
        y = pw.years_ahead(5.4, {2026: 7.15, 2027: 7.05}, base_year=2026)
        assert y == -1.0 and pw.light(y) == "🟢"

    def test_backward_extrapolation_floored(self):
        # 聯電 FactSet 7.42→7.47 (+0.7%/年): 需 EPS 5.4 往回外推 -47 年 → 地板 -1.0
        assert pw.years_ahead(5.4, {2026: 7.42, 2027: 7.47}, base_year=2026) == -1.0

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

    def test_low_confidence_flag_shown(self):
        r = pw.evaluate("3443 創意", 6390, 38.7, {2026: 47.64, 2027: 101.19}, base_year=2026,
                        confidence="low")
        assert "低信心" in pw.format_message([r], as_of="x", stale=False)


FIX = Path(__file__).resolve().parent / "fixtures" / "cnyes_factset_3443.html"


class TestFactsetConsensus:
    def test_parse_median_row_and_analysts(self):
        out = pw.parse_factset(FIX.read_text(encoding="utf-8"))
        assert out["eps"] == {"2026": 62.41, "2027": 167.0, "2028": 281.97}
        assert out["n_analysts"] == 16

    def test_parse_garbage_returns_none(self):
        assert pw.parse_factset("<html>no table</html>") is None

    def test_merge_updates_and_reports_diff(self):
        inputs = {"stocks": {"3443": {"name": "創意", "eps": {"2026": 47.64, "2027": 101.19},
                                      "confidence": "low"}}}
        got = {"eps": {"2026": 62.41, "2027": 167.0, "2028": 281.97}, "n_analysts": 16}
        diffs = pw.merge_consensus(inputs, "3443", got, "2026-12-08", "https://x/6683859")
        s = inputs["stocks"]["3443"]
        assert s["eps"]["2027"] == 167.0 and s["consensus_date"] == "2026-12-08"
        assert "FactSet" in s["source"] and "16" in s["source"]
        assert s.get("confidence") is None            # n>=5 → 不再低信心
        assert any("2027" in d and "101.19" in d and "167" in d for d in diffs)

    def test_merge_respects_manual_lock(self):
        inputs = {"stocks": {"2330": {"eps": {"2026": 110.83, "2027": 151.11}, "manual": True}}}
        diffs = pw.merge_consensus(inputs, "2330", {"eps": {"2026": 93.0, "2027": 116.6},
                                                    "n_analysts": 40}, "2026-10-16", "u")
        assert diffs == [] and inputs["stocks"]["2330"]["eps"]["2027"] == 151.11

    def test_few_analysts_is_low_confidence(self):
        inputs = {"stocks": {"9999": {"eps": {}}}}
        pw.merge_consensus(inputs, "9999", {"eps": {"2026": 1.0, "2027": 2.0}, "n_analysts": 3},
                           "2026-12-01", "u")
        assert inputs["stocks"]["9999"]["confidence"] == "low"

    def test_old_estimate_flagged(self):
        r = pw.evaluate("2317 鴻海", 217, 10.9, {2026: 19.0, 2027: 22.5}, base_year=2026, est_age=111)
        assert "111 天前" in pw.format_message([r], as_of="x", stale=False)

    def test_diffs_listed_in_message(self):
        r = pw.evaluate("加權", 41463, 16.0, IDX_EPS, base_year=2026)
        msg = pw.format_message([r], as_of="x", stale=False, diffs=["創意 2027: 101.19→167.0"])
        assert "EPS 共識更新" in msg and "101.19→167.0" in msg


class TestLadderAndTech:
    def test_price_ladder_tsmc(self):
        lad = pw.price_ladder(17.3, {"2026": 109.21, "2027": 145.69}, base_year=2026)
        assert lad == (1889, 2182, 2520)

    def test_ladder_missing_year(self):
        assert pw.price_ladder(17.3, {"2027": 145.69}, base_year=2026) is None

    def test_tech_status_uptrend_higher_low(self):
        closes = [100 - i for i in range(20)] + [81 + i for i in range(25)]   # 低點 81 後墊高
        st = pw.tech_status(closes)
        assert st["above_ma20"] and st["ma20_up"] and st["higher_low"]

    def test_tech_status_downtrend(self):
        st = pw.tech_status([200 - i for i in range(45)])
        assert not st["above_ma20"] and not st["ma20_up"] and not st["higher_low"]

    def test_tech_status_short_history(self):
        assert pw.tech_status([1.0] * 10) is None

    def test_tech_text(self):
        assert pw.tech_text({"above_ma20": True, "ma20_up": True, "higher_low": False}) == "站上MA20↑"
        assert pw.tech_text({"above_ma20": False, "ma20_up": False, "higher_low": True}) == "MA20下↓ 低點墊高"
        assert pw.tech_text(None) == "—"

    def test_message_shows_ladder_and_tech(self):
        r = pw.evaluate("2330 台積電", 2130, 17.3, {"2026": 109.21, "2027": 145.69}, base_year=2026,
                        tech={"above_ma20": True, "ma20_up": False, "higher_low": True})
        msg = pw.format_message([r], as_of="x", stale=False)
        assert "1,889/2,182/2,520" in msg and "站上MA20↓ 低點墊高" in msg
        assert "回測" in msg                       # 誠實標註回測結論


class TestRevisionEvents:
    def test_events_for_changed_years(self):
        ev = pw.revision_events("2454", {"2026": 68.53, "2027": 133.87},
                                {"2026": 73.43, "2027": 152.44, "2028": 270.0}, "2026-12-01")
        assert {"date": "2026-12-01", "code": "2454", "year": "2027",
                "old": 133.87, "new": 152.44} in ev
        assert all(e["year"] != "2028" for e in ev)          # 無舊值不算修正

    def test_no_change_no_event(self):
        assert pw.revision_events("2330", {"2027": 1.0}, {"2027": 1.0}, "d") == []
