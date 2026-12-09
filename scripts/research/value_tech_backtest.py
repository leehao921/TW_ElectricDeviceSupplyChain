"""估值區間 × 技術確認 回測 (2026-12-09, 用戶「以價值投資法和技術線分析入場出場」)。

trailing EPS = 收盤 ÷ 近四季本益比 (data/pe_history 每季抽 1 個月, 之後 forward-fill, 無前視);
估值百分位 = 當日本益比在「此前」全部樣本的位置 (expanding, ≥3 年才啟用)。
策略 (單一部位 0/1, 來回成本 0.585%):
  BH   買進持有
  V    估值: 百分位 ≤ BUY_P 買, ≥ SELL_P 賣
  T    技術: 收盤 > MA20 且 MA20 上彎 持有, 收盤 < MA20 出
  VT   進場 = 近 20 日曾在估值區 且 收盤站上 MA20; 出場 = 百分位 ≥ SELL_P 且 收盤 < MA20,
       或 收盤 < MA60 × 0.92 (保護停損)
"""
import json, sys
from pathlib import Path
import numpy as np, pandas as pd, yfinance as yf

REPO = Path(__file__).resolve().parents[2]
COST = 0.00585
CODES = {"2330": "台積電", "2454": "聯發科", "2317": "鴻海", "3711": "日月光投控",
         "3443": "創意", "3653": "健策", "2303": "聯電"}


def pe_series(code):
    m = json.loads((REPO / ("data/pe_history/%s.json" % code)).read_text())["months"]
    rows = {d: pe for v in m.values() for d, pe, _ in v if pe}
    s = pd.Series(rows); s.index = pd.to_datetime(s.index); return s.sort_index()


def run(pos, ret):
    pos = pos.shift(1).fillna(0)                      # 次日開盤後才持有 (收盤訊號)
    trades = pos.diff().abs().fillna(0)
    r = pos * ret - trades * COST / 2
    eq = (1 + r).cumprod()
    yrs = len(r) / 252
    return dict(cagr=eq.iloc[-1] ** (1 / yrs) - 1, mdd=(eq / eq.cummax() - 1).min(),
                expo=pos.mean(), trades=int(trades.sum() / 2))


def stock(code, buy_p=40, sell_p=85):
    px = yf.download("%s.TW" % code, start="2012-01-01", progress=False, auto_adjust=False)
    px.columns = [c[0] for c in px.columns]
    close, adj = px["Close"], px["Adj Close"]
    pe = pe_series(code)
    eps = (close.reindex(pe.index) / pe).dropna()
    eps = eps.reindex(close.index).ffill()            # 只用過去抽樣 → 無前視
    pe_d = close / eps
    hist = pe.reindex(close.index)                    # 只在抽樣日進入歷史
    # 百分位: 當日本益比 vs 此前已出現的抽樣日本益比 (≥150 個 ≈ 3 年)
    snap = []; arr = []
    for t in close.index:
        if not np.isnan(hist.get(t, np.nan)):
            arr.append(hist[t])
        snap.append(100 * np.mean(np.array(arr) < pe_d[t]) if len(arr) >= 150 and not np.isnan(pe_d[t]) else np.nan)
    pctl = pd.Series(snap, index=close.index)
    start = pctl.first_valid_index(); idx = close.index[close.index >= start]
    ma20, ma60 = close.rolling(20).mean(), close.rolling(60).mean()
    ret = adj.pct_change().fillna(0)
    out = {}
    out["BH"] = run(pd.Series(1.0, index=idx), ret[idx])
    v = pd.Series(np.nan, index=idx); v[pctl[idx] <= buy_p] = 1; v[pctl[idx] >= sell_p] = 0
    out["V"] = run(v.ffill().fillna(0), ret[idx])
    t = ((close > ma20) & (ma20 > ma20.shift(5))).astype(float)[idx]
    out["T"] = run(t, ret[idx])
    inzone = (pctl <= buy_p).rolling(20, min_periods=1).max().astype(bool)
    vt, hold = [], 0
    for d in idx:
        if not hold and inzone[d] and close[d] > ma20[d]:
            hold = 1
        elif hold and ((pctl[d] >= sell_p and close[d] < ma20[d]) or close[d] < ma60[d] * 0.92):
            hold = 0
        vt.append(hold)
    out["VT"] = run(pd.Series(vt, index=idx, dtype=float), ret[idx])
    return start.date(), out


if __name__ == "__main__":
    rows = []
    for code, name in CODES.items():
        for bp, sp in [(40, 85), (30, 90), (50, 80)]:
            st, o = stock(code, bp, sp)
            for k, m in o.items():
                if k == "BH" and (bp, sp) != (40, 85):
                    continue
                rows.append(dict(code=code, name=name, start=st, params="%d/%d" % (bp, sp) if k != "BH" else "-",
                                 strat=k, cagr=round(m["cagr"] * 100, 1), mdd=round(m["mdd"] * 100, 1),
                                 expo=round(m["expo"], 2), trades=m["trades"]))
    df = pd.DataFrame(rows)
    pd.set_option("display.width", 200); pd.set_option("display.max_rows", 200)
    print(df.to_string(index=False))
    df.to_csv(REPO / "analysis/value_tech_backtest_20261209.csv", index=False)
