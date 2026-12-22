"""symbol_class: instrument type by code rule + label assembly (no live DB needed)."""
import pytest

import scripts.symbol_class_build as sc


@pytest.mark.parametrize("symbol,industry_code,expected", [
    ("2330", "24", "stock"),
    ("6274", "28", "stock"),
    ("0050", None, "etf"),
    ("00636", None, "etf"),
    ("00400A", None, "etf"),
    ("020011", None, "etn"),
    ("030001", None, "warrant"),
    ("08123P", None, "warrant"),
    ("712345", None, "warrant"),
    ("2881A", None, "preferred"),
    ("9136", "91", "dr"),
    ("XYZ", None, "other"),
])
def test_classify_instrument(symbol, industry_code, expected):
    assert sc.classify_instrument(symbol, industry_code) == expected


def test_build_rows_merges_quote_report_theme_and_legacy_chain():
    rows = sc.build_rows(
        symbols=["2330", "030001", "1101"],
        quotes={"2330": ("台積電", "TWSE", "24"), "1101": ("台泥", "TWSE", "01")},
        report_industry={"2330": "Semiconductors"},
        themes={"2330": {"CoWoS", "EUV"}},
        legacy_chain={"2330": "晶圓代工", "1101": "水泥"},
    )
    by = {r["symbol"]: r for r in rows}
    assert by["2330"] == {
        "symbol": "2330", "name": "台積電", "market": "TWSE", "instrument_type": "stock",
        "industry_code": "24", "industry_name": "半導體業",
        "report_industry": "Semiconductors", "themes": ["CoWoS", "EUV"],
        "legacy_chain": "晶圓代工",
    }
    assert by["030001"]["instrument_type"] == "warrant"
    assert by["030001"]["name"] is None and by["030001"]["themes"] == []
    assert by["1101"]["industry_name"] == "水泥" and by["1101"]["report_industry"] is None
