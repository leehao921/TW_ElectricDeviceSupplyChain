"""Data-layer tests for the periodic-embedding factor study (pure functions only)."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from scripts.research.periodic_embed_data import (
    attach_revenue_pit,
    forward_excess_return,
    parse_bwibbu_day,
    parse_revenue_page,
    revenue_available_date,
    walk_forward_folds,
)


def test_parse_bwibbu_day_reads_fields_by_name_and_blanks_missing_pe():
    j = {
        "stat": "OK",
        "fields": ["證券代號", "證券名稱", "收盤價", "殖利率(%)", "股利年度", "本益比", "股價淨值比", "財報年/季"],
        "data": [
            ["2330", "台積電", "1,075.00", "1.49", 113, "27.80", "6.90", "113/3"],
            ["2408", "南亞科", "30.00", "0.00", 113, "-", "0.55", "113/3"],
        ],
    }
    out = parse_bwibbu_day(j)
    assert out["2330"] == {"pe": 27.8, "pb": 6.9, "yld": 1.49}
    assert out["2408"]["pe"] is None          # loss-making: no P/E, must not become 0
    assert out["2408"]["yld"] == 0.0          # a real zero yield stays zero


def test_parse_bwibbu_day_returns_empty_on_holiday_payload():
    assert parse_bwibbu_day({"stat": "很抱歉，沒有符合條件的資料!"}) == {}


REV_HTML = """
<tr align=right><td align=center>2330</td><td align=left>台積電</td>
<td nowrap> 300,000</td><td nowrap> 250,000</td><td nowrap> 200,000</td>
<td nowrap> 20.00</td><Td nowrap> 50.00</td><td nowrap>1</td><td nowrap>1</td><td nowrap>1</td><td align=center>-</td></tr>
<tr align=right><td align=center>9999</td><td align=left>新上市</td>
<td nowrap> 100</td><td nowrap> 0</td><td nowrap> 0</td>
<td nowrap> 0.00</td><Td nowrap> 0.00</td><td nowrap>1</td><td nowrap>1</td><td nowrap>1</td><td align=center>-</td></tr>
"""


def test_parse_revenue_page_computes_mom_and_yoy_from_levels():
    out = parse_revenue_page(REV_HTML)
    assert out["2330"]["rev"] == 300000
    assert out["2330"]["mom"] == pytest.approx(0.20)
    assert out["2330"]["yoy"] == pytest.approx(0.50)


def test_parse_revenue_page_zero_base_gives_nan_not_inf():
    out = parse_revenue_page(REV_HTML)
    assert np.isnan(out["9999"]["yoy"]) and np.isnan(out["9999"]["mom"])


def test_revenue_available_date_is_day_after_statutory_deadline():
    # 月營收法定 10 日前公告 → 保守視為次月 11 日起可用
    assert revenue_available_date(2025, 3) == dt.date(2025, 4, 11)
    assert revenue_available_date(2025, 12) == dt.date(2026, 1, 11)


def test_attach_revenue_pit_never_uses_unpublished_month():
    panel = pd.DataFrame({
        "date": pd.to_datetime(["2025-04-10", "2025-04-11", "2025-05-12"]),
        "symbol": ["2330"] * 3,
    })
    rev = pd.DataFrame({
        "symbol": ["2330", "2330"],
        "year": [2025, 2025], "month": [2, 3],
        "yoy": [0.1, 0.9], "mom": [0.0, 0.3],
    })
    out = attach_revenue_pit(panel, rev).sort_values("date")
    # 4/10 時 3 月營收尚未到期 → 只能看到 2 月
    assert out["yoy"].tolist() == [0.1, 0.9, 0.9]


def test_forward_excess_return_demeans_within_each_date():
    dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"])
    df = pd.DataFrame({
        "date": list(dates) * 2,
        "symbol": ["A"] * 3 + ["B"] * 3,
        "close": [100, 110, 121, 100, 100, 100],
    })
    out = forward_excess_return(df, horizon=1).set_index(["symbol", "date"])["y"]
    assert out[("A", dates[0])] == pytest.approx(0.05)    # +10% vs 等權平均 +5%
    assert out[("B", dates[0])] == pytest.approx(-0.05)
    assert np.isnan(out[("A", dates[2])])                 # 尾端沒有未來報酬


def test_walk_forward_folds_purge_label_horizon_between_train_and_test():
    dates = pd.bdate_range("2025-01-01", periods=100)
    folds = walk_forward_folds(dates, min_train=40, test_size=20, horizon=5)
    assert len(folds) == 3
    for train, test in folds:
        gap = dates.get_loc(test[0]) - dates.get_loc(train[-1])
        assert gap > 5                                    # 訓練標籤不得窺見測試期價格
    assert folds[1][0][0] == dates[0]                     # expanding window


def test_clean_close_prefers_adjusted_source_and_blanks_corrupt_dates():
    from scripts.research.periodic_embed_data import clean_close
    d = pd.to_datetime(["2025-07-18", "2025-07-21", "2025-07-22"])
    df = pd.DataFrame({
        "date": list(d) * 2,
        "symbol": ["2327"] * 3 + ["2881"] * 3,
        "close_inst": [512.0, 107.0, 505.0, 80.0, 47.15, 82.5],
        "close_adj": [128.0, 128.25, 126.25, np.nan, np.nan, np.nan],
    })
    out = clean_close(df, bad_dates={d[1]}).set_index(["symbol", "date"])["close"]
    assert out[("2327", d[1])] == 128.25      # 有分割還原源 → 全程用它
    assert out[("2881", d[1])] == 80.0        # 只有法人表 → 壞日以前一日收盤補
    assert out[("2881", d[2])] == 82.5


def test_clean_close_does_not_splice_partially_covered_adjusted_series():
    from scripts.research.periodic_embed_data import clean_close
    d = pd.bdate_range("2025-01-01", periods=10)
    df = pd.DataFrame({"date": d, "symbol": "2059", "close_inst": 100.0,
                       "close_adj": [np.nan] * 8 + [25.0, 25.0]})
    assert clean_close(df, bad_dates=set())["close"].tolist() == [100.0] * 10
