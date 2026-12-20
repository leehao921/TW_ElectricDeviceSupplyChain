"""Data-layer tests for the periodic-embedding factor study (pure functions only)."""
import numpy as np
import pandas as pd
import pytest

from scripts.research.periodic_embed_data import (
    attach_revenue_pit,
    forward_excess_return,
    walk_forward_folds,
)


def test_attach_revenue_pit_never_uses_unpublished_month():
    panel = pd.DataFrame({
        "date": pd.to_datetime(["2025-04-10", "2025-04-11", "2025-05-12"]),
        "symbol": ["2330"] * 3,
    })
    rev = pd.DataFrame({
        "symbol": ["2330", "2330"],
        "available_date": pd.to_datetime(["2025-03-11", "2025-04-11"]),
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
