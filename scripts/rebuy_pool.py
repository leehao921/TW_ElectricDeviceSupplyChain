#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rebuy_pool.py — 回補現金池燈 (收割獲利 + 股利 先保存, 低點才進場)。

用戶 2026-12-09「收割後等適合的時候再加碼，股利也是先保存，等低點時才進場」。
燈 (沿用 analysis/etf_swing_plan_20261030.md 回補燈, 以 00891 距 ATH 與 TXO IV):
  第 1 批 (池子 50%): 距 ATH ≤ −15% 或 IV ≥ 30
  第 2 批 (池子剩餘全部): 距 ATH ≤ −20% 或 IV ≥ 35
每批觸發一次; 00891 回到 ATH (距 ATH ≥ 0) 時重置。
注意: harvest_signal_backtest_20261204 顯示「等待」股數中位較「立刻買」少 1–13%,
satellite_paper 帳本同時記立刻版影子對照。
"""
from __future__ import annotations

B1_DD, B1_IV = -15.0, 30.0
B2_DD, B2_IV = -20.0, 35.0


def light(drawdown: float, iv) -> str | None:
    if drawdown <= B2_DD or (iv is not None and iv >= B2_IV):
        return "batch2"
    if drawdown <= B1_DD or (iv is not None and iv >= B1_IV):
        return "batch1"
    return None


def deploy_fraction(state: dict, lit) -> float:
    """依燈號回傳本次動用池子的比例, 並記錄已用批次 (state["used"])。"""
    used = state.setdefault("used", [])
    if lit == "batch2" and "batch2" not in used:
        used[:] = sorted(set(used) | {"batch1", "batch2"})
        return 1.0
    if lit == "batch1" and "batch1" not in used:
        used.append("batch1")
        return 0.5
    return 0.0


def maybe_reset(state: dict, drawdown: float) -> None:
    if drawdown >= 0:
        state["used"] = []


def text(lit) -> str:
    if lit == "batch2":
        return "🎯 回補燈 第 2 批: 動用池子剩餘全部 (距 ATH ≤ −20% 或 IV ≥ 35)"
    if lit == "batch1":
        return "🎯 回補燈 第 1 批: 動用池子 50% (距 ATH ≤ −15% 或 IV ≥ 30)"
    return "股利/收割池: 保存 (等 00891 距 ATH −15% 或 IV ≥ 30)"


def latest_iv():
    """vix_daily 最新值 (TXO 近月 IV×100); 失敗回 None。"""
    try:
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import psycopg2
        from position_watch import DB
        with psycopg2.connect(**DB) as c, c.cursor() as cur:
            cur.execute("select column_name from information_schema.columns "
                        "where table_name='vix_daily'")
            cols = [r[0] for r in cur.fetchall()]
            col = next(x for x in ("vix", "vix_m", "close", "value") if x in cols)
            cur.execute("select %s from vix_daily where %s is not null order by date desc limit 1"
                        % (col, col))
            r = cur.fetchone()
        return float(r[0]) if r else None
    except Exception:                                # noqa: BLE001
        return None
