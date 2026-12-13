"""Tests for the experiment's pure statistics helpers (no torch needed)."""
import numpy as np
import pandas as pd
import pytest

from scripts.research.periodic_embed_experiment import (
    NormalScore,
    daily_rank_ic,
    hump_statistic,
    overlap_adjusted_t,
)


def test_normal_score_is_fit_on_train_only_and_monotone():
    tr = np.array([[1.0], [2.0], [3.0], [4.0], [100.0]])
    ns = NormalScore().fit(tr)
    z = ns.transform(np.array([[0.0], [2.5], [3.0], [1e9]]))[:, 0]
    assert np.all(np.diff(z) > 0)                 # 單調: 只改刻度不改順序
    assert z[2] == pytest.approx(0.0, abs=1e-6)   # 訓練中位數 → 0
    assert abs(z[0]) <= 3.0 and abs(z[3]) <= 3.0  # 超出訓練範圍被截在 ±3


def test_normal_score_maps_nan_to_zero():
    ns = NormalScore().fit(np.array([[1.0], [np.nan], [3.0], [5.0]]))
    assert ns.transform(np.array([[np.nan]]))[0, 0] == 0.0


def test_daily_rank_ic_is_spearman_within_each_date():
    df = pd.DataFrame({
        "date": ["d1"] * 4 + ["d2"] * 4,
        "pred": [1, 2, 3, 4, 1, 2, 3, 4],
        "y": [10, 20, 30, 40, 40, 30, 20, 10],
    })
    ic = daily_rank_ic(df, "pred")
    assert ic.tolist() == [1.0, -1.0]


def test_overlap_adjusted_t_shrinks_sample_by_label_horizon():
    ic = pd.Series([0.1] * 50 + [0.3] * 50)
    naive = ic.mean() / (ic.std(ddof=1) / np.sqrt(100))
    assert overlap_adjusted_t(ic, horizon=20) == pytest.approx(naive * np.sqrt(5 / 100))


def test_hump_statistic_positive_for_inverted_u_and_zero_for_linear():
    x = np.linspace(-2, 2, 2001)
    assert hump_statistic(x, -x ** 2) > 0.5       # 中段好、兩端差
    assert hump_statistic(x, x) == pytest.approx(0.0, abs=1e-9)


def test_hump_statistic_is_nan_when_sample_too_small():
    assert np.isnan(hump_statistic(np.array([]), np.array([])))
