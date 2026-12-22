"""flow_group_daily: share flows × close → NTD value, summed per group (no live DB)."""
import datetime as dt

import scripts.flow_group_build as fg

D = dt.date(2026, 12, 22)
CLASSES = {
    "2330": {"instrument_type": "stock", "industry_name": "半導體業",
             "report_industry": "Semiconductors", "themes": ["CoWoS", "EUV"]},
    "3037": {"instrument_type": "stock", "industry_name": "電子零組件",
             "report_industry": "Electronic Components", "themes": ["CoWoS"]},
    "1101": {"instrument_type": "stock", "industry_name": "水泥",
             "report_industry": None, "themes": []},
    "030001": {"instrument_type": "warrant", "industry_name": None,
               "report_industry": None, "themes": []},
}
# (date, symbol, foreign_net, trust_net, dealer_net, total_net, close_price)
ROWS = [
    (D, "2330", 1000, -200, 50, 850, 2000.0),
    (D, "3037", -500, 100, 0, -400, 600.0),
    (D, "1101", 300, 0, 0, 300, 30.0),
    (D, "030001", 9999, 0, 0, 9999, 1.5),
    (D, "9999", 7, 7, 7, 21, 10.0),
]


def _by(out):
    return {(r["group_type"], r["group_name"]): r for r in out}


def test_values_are_shares_times_close_summed_per_official_industry():
    got = _by(fg.aggregate(ROWS, CLASSES))
    semi = got[("official_industry", "半導體業")]
    assert semi["date"] == D and semi["stock_count"] == 1
    assert (semi["foreign_value"], semi["trust_value"], semi["dealer_value"],
            semi["total_value"]) == (2_000_000, -400_000, 100_000, 1_700_000)


def test_a_stock_counts_in_every_theme_it_carries():
    got = _by(fg.aggregate(ROWS, CLASSES))
    cowos = got[("theme", "CoWoS")]
    assert cowos["stock_count"] == 2 and cowos["foreign_value"] == 2_000_000 - 300_000
    assert got[("theme", "EUV")]["stock_count"] == 1


def test_non_stocks_and_unclassified_symbols_are_left_out():
    out = fg.aggregate(ROWS, CLASSES)
    official = [r for r in out if r["group_type"] == "official_industry"]
    assert sum(r["foreign_value"] for r in official) == 2_000_000 - 300_000 + 9_000
    assert sum(r["stock_count"] for r in official) == 3


def test_stocks_without_report_industry_have_no_report_group():
    got = _by(fg.aggregate(ROWS, CLASSES))
    assert {k[1] for k in got if k[0] == "report_industry"} == {
        "Semiconductors", "Electronic Components"}
