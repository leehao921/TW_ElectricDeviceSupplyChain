"""Pure-function tests for the fundamentals store (valuation + monthly revenue)."""
import datetime as dt

from ingestion.collectors import mops_revenue as rev
from ingestion.collectors import valuation as val
from ingestion.fundamentals_coverage import assess


# --- valuation parsers ------------------------------------------------------
def test_parse_twse_reads_by_field_name_and_keeps_loss_makers_as_null_pe():
    j = {"stat": "OK",
         "fields": ["證券代號", "證券名稱", "收盤價", "殖利率(%)", "股利年度", "本益比", "股價淨值比", "財報年/季"],
         "data": [["2330", "台積電", "1,075.00", "1.49", 113, "27.80", "6.90", "113/3"],
                  ["2408", "南亞科", "30.00", "0.00", 113, "-", "0.55", "113/3"]]}
    assert val.parse_twse(j) == [("2330", 27.8, 6.9, 1.49), ("2408", None, 0.55, 0.0)]


def test_parse_twse_handles_2012_layout_without_price_column():
    j = {"stat": "OK", "fields": ["證券代號", "證券名稱", "本益比", "殖利率(%)", "股價淨值比"],
         "data": [["1101", "台泥", "14.18", "5.62", "1.40"]]}
    assert val.parse_twse(j) == [("1101", 14.18, 1.4, 5.62)]


def test_parse_twse_empty_on_holiday():
    assert val.parse_twse({"stat": "很抱歉，沒有符合條件的資料!"}) == []


TPEX = {"tables": [{"date": "114/01/02",
                    "fields": ["股票代號", "公司名稱", "本益比", "每股股利", "股利年度", "殖利率(%)", "股價淨值比", "財報年/季"],
                    "data": [["1240", "茂生農經        ", "11.73", "3.40", 113, "5.17", "1.17", "113Q3"],
                             ["1107", "建台", "N/A", "0.00", 99, "0.00", "N/A", "113Q3"]]}]}


def test_parse_tpex_maps_na_to_null():
    assert val.parse_tpex(TPEX, dt.date(2025, 1, 2)) == [
        ("1240", 11.73, 1.17, 5.17), ("1107", None, None, 0.0)]


def test_parse_tpex_rejects_payload_for_a_different_date():
    # TPEx 對休市日可能回最近交易日的資料; 日期不符不得寫入
    assert val.parse_tpex(TPEX, dt.date(2025, 1, 3)) == []


def test_dates_to_fetch_skips_weekends_and_logged_days_but_retries_recent_empties():
    today = dt.date(2025, 1, 10)                       # Friday
    logged = {dt.date(2025, 1, 7): 1000,               # 已抓
              dt.date(2025, 1, 6): 0,                  # 4 天前的空日 = 假日, 不重抓
              dt.date(2025, 1, 9): 0}                  # 近 3 日的空日 = 可能尚未公布, 重抓
    out = val.dates_to_fetch(dt.date(2025, 1, 4), today, logged, today=today)
    assert out == [dt.date(2025, 1, 10), dt.date(2025, 1, 9), dt.date(2025, 1, 8)]


# --- monthly revenue --------------------------------------------------------
REV_HTML = """
<tr align=right><td align=center>2330</td><td align=left>台積電</td>
<td nowrap> 300,000</td><td nowrap> 250,000</td><td nowrap> 200,000</td>
<td nowrap> 20.00</td><Td nowrap> 50.00</td><td nowrap>1</td><td nowrap>1</td><td nowrap>1</td><td align=center>-</td></tr>
<tr align=right><td align=center>9999</td><td align=left>新上市</td>
<td nowrap> 100</td><td nowrap> 0</td><td nowrap> 0</td>
<td nowrap> 0.00</td><Td nowrap> 0.00</td><td nowrap>1</td><td nowrap>1</td><td nowrap>1</td><td align=center>-</td></tr>
"""


def test_parse_revenue_page_stores_ntd_and_percent_growth_from_levels():
    rows = {r[0]: r for r in rev.parse_revenue_page(REV_HTML)}
    assert rows["2330"] == ("2330", 300_000_000, 50.0, 20.0)   # (ticker, 元, YoY%, MoM%)


def test_parse_revenue_page_zero_base_gives_null_growth():
    rows = {r[0]: r for r in rev.parse_revenue_page(REV_HTML)}
    assert rows["9999"] == ("9999", 100_000, None, None)


def test_recent_months_are_completed_months_newest_first():
    assert rev.recent_months(dt.date(2026, 1, 5), 3) == [(2025, 12), (2025, 11), (2025, 10)]


def test_available_date_is_eleventh_of_following_month():
    assert rev.available_date(dt.date(2025, 12, 1)) == dt.date(2026, 1, 11)


# --- coverage ---------------------------------------------------------------
def _stats(**kw):
    base = dict(today=dt.date(2026, 12, 16), last_trading_day=dt.date(2026, 12, 15),
                valuation_latest={"TWSE": dt.date(2026, 12, 15), "TPEX": dt.date(2026, 12, 15)},
                valuation_unfetched=[], valuation_thin_days=[],
                revenue_latest_month=dt.date(2026, 11, 1),
                revenue_counts={dt.date(2026, 11, 1): 1800, dt.date(2026, 10, 1): 1810})
    base.update(kw)
    return base


def test_assess_is_clean_when_everything_is_current():
    assert assess(_stats()) == []


def test_assess_flags_stale_valuation_market():
    out = assess(_stats(valuation_latest={"TWSE": dt.date(2026, 12, 15), "TPEX": dt.date(2026, 12, 10)}))
    assert len(out) == 1 and "TPEX" in out[0]


def test_assess_flags_unfetched_dates_and_thin_days():
    out = assess(_stats(valuation_unfetched=[("TWSE", dt.date(2026, 12, 1))],
                        valuation_thin_days=[("TPEX", dt.date(2026, 12, 2), 120)]))
    assert len(out) == 2


def test_assess_expects_last_month_revenue_only_after_the_15th():
    late = _stats(revenue_latest_month=dt.date(2026, 10, 1),
                  revenue_counts={dt.date(2026, 10, 1): 1810})
    assert any("月營收" in w for w in assess(late))
    early = dict(late, today=dt.date(2026, 12, 9))
    assert assess(early) == []


def test_assess_flags_partial_latest_revenue_month():
    out = assess(_stats(revenue_counts={dt.date(2026, 11, 1): 900, dt.date(2026, 10, 1): 1810}))
    assert any("900" in w for w in out)


def test_parse_revenue_page_keeps_row_when_prior_month_is_not_applicable():
    # 2013-01 是 IFRS 首月, 「上月營收」欄為「不適用」; 該列仍須入庫
    html = ("<tr align=right><td align=center>1101</td><td align=left>台泥</td>"
            "<td nowrap> 9,134,465</td><td nowrap>不適用</td><td nowrap> 7,125,036</td>"
            "<td>不適用</td><Td nowrap> 28.20</td></tr>")
    assert rev.parse_revenue_page(html) == [("1101", 9_134_465_000, 28.2024, None)]
