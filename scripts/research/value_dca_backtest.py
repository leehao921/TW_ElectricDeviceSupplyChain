"""估值加權定期定額 vs 一般定期定額 (永不賣出, 只調整投入節奏)。
每月第一個交易日入金 1 單位: DCA 全額買;
VDCA: 百分位 ≤40 → 本月 + 備用金全部買; ≥85 → 本月存入備用金不買; 其餘 → 買本月 1 單位。
期末備用金以現金計 (0 利息)。比較期末總值與股數。"""
import sys
import numpy as np, pandas as pd
sys.path.insert(0, "scripts/research")
from value_tech_backtest import CODES, pe_series  # noqa: E402
import yfinance as yf

rows = []
for code, name in CODES.items():
    px = yf.download("%s.TW" % code, start="2012-01-01", progress=False, auto_adjust=False)
    px.columns = [c[0] for c in px.columns]
    close, adj = px["Close"], px["Adj Close"]
    pe = pe_series(code)
    eps = (close.reindex(pe.index) / pe).dropna().reindex(close.index).ffill()
    pe_d = close / eps
    hist = pe.reindex(close.index); arr, pct = [], []
    for t in close.index:
        if not np.isnan(hist.get(t, np.nan)):
            arr.append(hist[t])
        pct.append(100 * np.mean(np.array(arr) < pe_d[t]) if len(arr) >= 150 and not np.isnan(pe_d[t]) else np.nan)
    pct = pd.Series(pct, index=close.index)
    idx = close.index[close.index >= pct.first_valid_index()]
    months = pd.Series(idx, index=idx).groupby([idx.year, idx.month]).first().values
    for lo, hi in [(40, 85), (30, 90), (50, 80)]:
        sh_d = sh_v = cash = paid = 0.0
        for d in months:
            p = adj[d]; paid += 1
            sh_d += 1 / p
            q = pct[d]
            if q <= lo:
                sh_v += (1 + cash) / p; cash = 0
            elif q >= hi:
                cash += 1
            else:
                sh_v += 1 / p
        last = adj[idx[-1]]
        rows.append(dict(code=code, name=name, params="%d/%d" % (lo, hi), months=int(paid),
                         dca_value=round(sh_d * last / paid, 2), vdca_value=round((sh_v * last + cash) / paid, 2),
                         vdca_vs_dca=round((sh_v * last + cash) / (sh_d * last) - 1, 3), cash_left=int(cash)))
df = pd.DataFrame(rows); pd.set_option("display.width", 200)
print(df.to_string(index=False))
print("\nVDCA 勝過 DCA 的組合: %d / %d" % ((df.vdca_vs_dca > 0).sum(), len(df)))
