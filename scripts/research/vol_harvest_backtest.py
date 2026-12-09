"""00891 波動收割: 固定比例再平衡 (2026-12-09, 用戶「跌幅大的標的為甚麼不能用波動作為獲利來源」)。

再平衡紅利 ≈ ½ · w1 · w2 · σ_spread²  (σ_spread² = σ1² + σ2² − 2ρσ1σ2)。
組合: 00891 搭配 0050 / 0056 / 現金 (年 1.5%)；再平衡方式: 每月、每季、偏離 ±5 / ±10 個百分點才調。
成本: 每次調整金額 × 0.385% (ETF 稅 0.1% + 手續費 0.1425%×2)。資料 2021-06 → 2026-12-08。
"""
import numpy as np, pandas as pd, yfinance as yf

END = "2026-12-09"


def get(t):
    d = yf.download(t + ".TW", start="2021-06-01", end=END, progress=False, auto_adjust=True)
    d.columns = [c[0] for c in d.columns]
    return d.Close.dropna()


def sim(a, b, w, rule):
    """a, b 日報酬; w = a 的目標權重; rule: 'M' 'Q' 或 band 浮點 (偏離門檻)。"""
    va, vb, n_reb, cost = w, 1 - w, 0, 0.0
    eq = []
    prev_m = None
    for d, ra, rb in zip(a.index, a.values, b.values):
        va *= 1 + ra; vb *= 1 + rb
        tot = va + vb; wa = va / tot
        due = (isinstance(rule, float) and abs(wa - w) >= rule) or \
              (rule == "M" and prev_m is not None and d.month != prev_m) or \
              (rule == "Q" and prev_m is not None and d.month != prev_m and d.month in (1, 4, 7, 10))
        if due:
            trade = abs(va - w * tot)
            tot -= 2 * trade * 0.00385 / 2
            va, vb = w * tot, (1 - w) * tot
            n_reb += 1; cost += trade * 0.00385
        prev_m = d.month
        eq.append(va + vb)
    eq = pd.Series(eq, index=a.index)
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    return eq.iloc[-1] ** (1 / yrs) - 1, (eq / eq.cummax() - 1).min(), n_reb


px = pd.DataFrame({t: get(t) for t in ["00891", "0050", "0056"]}).dropna()
r = px.pct_change().dropna()
r["cash"] = (1.015) ** (1 / 252) - 1
rows = []
for other in ["0050", "0056", "cash"]:
    rho = r["00891"].corr(r[other]) if other != "cash" else 0.0
    s1, s2 = r["00891"].std() * np.sqrt(252), r[other].std() * np.sqrt(252)
    spread = np.sqrt(s1**2 + s2**2 - 2 * rho * s1 * s2)
    for w in (0.5, 0.7):
        bh = sim(r["00891"], r[other], w, 9.9)            # 不再平衡 (門檻永不觸發)
        rows.append(dict(pair="00891+" + other, w891=w, rule="不調", cagr=bh[0], mdd=bh[1], n=0,
                         theory_bonus=0.5 * w * (1 - w) * spread**2, rho=rho))
        for rule in ["M", "Q", 0.05, 0.10]:
            c, m, n = sim(r["00891"], r[other], w, rule)
            rows.append(dict(pair="00891+" + other, w891=w, rule=str(rule), cagr=c, mdd=m, n=n,
                             theory_bonus=None, rho=rho))
for t in ["00891", "0050", "0056"]:
    c = px[t]; yrs = (c.index[-1] - c.index[0]).days / 365.25
    rows.append(dict(pair=t + " 單持", w891=None, rule="-", cagr=(c.iloc[-1] / c.iloc[0]) ** (1 / yrs) - 1,
                     mdd=(c / c.cummax() - 1).min(), n=0, theory_bonus=None, rho=None))
df = pd.DataFrame(rows)
for k in ("cagr", "mdd", "theory_bonus"):
    df[k] = (df[k] * 100).round(2)
df["rho"] = df["rho"].round(2)
pd.set_option("display.width", 200)
print(df.to_string(index=False))
