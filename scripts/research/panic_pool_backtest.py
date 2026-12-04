"""回補現金池規則驗證: 收割日 (TWII S5 euphoria) 拿到 1 元，
立刻買 ETF vs 等恐慌燈 (ETF 從 ATH 跌 15%/20%, 分兩批) 再買，逾時則買。
指標: 同一筆錢最後換到的股數比 (等待 / 立刻)。"""
import sys; sys.path.insert(0, 'scripts/research')
import numpy as np, pandas as pd
src = open('scripts/research/harvest_signal_backtest.py').read().split('rows=[]')[0]; exec(src)
S5 = signals(tw)['S5_S2&z>=1.5']
rows = []
for etf in ['0050.TW', '0056.TW', '00891.TW']:
    px = get(etf).Close.dropna(); ath = px.cummax(); dd = px / ath - 1
    sig = S5.reindex(px.index).fillna(False)
    dates = [d for i, d in enumerate(sig[sig].index) if i == 0 or (d - sig[sig].index[i-1]).days > 20]
    for T in [120, 250, 500]:
        for lv in [(-.15, -.20), (-.10, -.15)]:
            ratios = []; hits = 0
            for d in dates:
                i = px.index.get_loc(d); p0 = px.iloc[i]; w = px.iloc[i+1:i+1+T]; dw = dd.iloc[i+1:i+1+T]
                if len(w) < T: continue  # 尚未走完的期間不算
                buys = []
                for half, l in zip((.5, .5), lv):
                    hit = dw[dw <= l]
                    buys.append(half / (w.loc[hit.index[0]] if len(hit) else w.iloc[-1]))
                    hits += len(hit) > 0
                ratios.append(sum(buys) * p0)  # 股數比
            if ratios:
                r = np.array(ratios)
                rows.append(dict(etf=etf, T=T, levels=lv, n=len(r), beat=round((r > 1).mean(), 2),
                                 median=round(np.median(r), 3), mean=round(r.mean(), 3), light_hit=round(hits/(2*len(r)), 2)))
print(pd.DataFrame(rows).to_string(index=False))
