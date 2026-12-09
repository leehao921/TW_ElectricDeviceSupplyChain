# -*- coding: utf-8 -*-
"""回補現金池燈 (用戶 2026-12-09「收割後等適合的時候再加碼，股利也是先保存，等低點時才進場」)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import rebuy_pool as rp  # noqa: E402


@pytest.mark.parametrize("dd,iv,expected", [
    (-5.0, 20.0, None), (-14.9, 29.9, None),
    (-15.0, 20.0, "batch1"), (-3.0, 30.0, "batch1"),
    (-20.0, 20.0, "batch2"), (-10.0, 35.0, "batch2"), (-24.5, None, "batch2"),
    (-10.0, None, None),
])
def test_light(dd, iv, expected):
    assert rp.light(dd, iv) == expected


def test_deploy_fraction_batches_once_each():
    st = {}
    assert rp.deploy_fraction(st, "batch1") == 0.5 and st["used"] == ["batch1"]
    assert rp.deploy_fraction(st, "batch1") == 0.0                    # 同批不重複
    assert rp.deploy_fraction(st, "batch2") == 1.0                    # 第 2 批: 池子剩餘全部
    assert rp.deploy_fraction(st, None) == 0.0


def test_batch2_first_uses_all():
    st = {}
    assert rp.deploy_fraction(st, "batch2") == 1.0 and set(st["used"]) == {"batch1", "batch2"}


def test_reset_on_new_high():
    st = {"used": ["batch1", "batch2"]}
    rp.maybe_reset(st, drawdown=0.0)
    assert st["used"] == []
    st = {"used": ["batch1"]}
    rp.maybe_reset(st, drawdown=-1.0)
    assert st["used"] == ["batch1"]


def test_text():
    assert "保存" in rp.text(None) and "−15%" in rp.text(None)
    assert "第 1 批" in rp.text("batch1") and "50%" in rp.text("batch1")
    assert "第 2 批" in rp.text("batch2") and "全部" in rp.text("batch2")
