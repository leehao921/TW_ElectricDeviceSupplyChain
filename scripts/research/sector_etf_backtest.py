"""台股產業/主題 ETF 2020 年後比較 (2026-12-09, 用戶「那產業 ETF 呢? 並且只看 2020 以後」)。

資料: yfinance auto_adjust (含配息); 截至 2026-12-08 (12-09 盤中值不用)。
修正: 單日 ≤ −50% 且接近整數分割比 → 視為未調整分割, 之前價格 ÷ 比例 (0052 2025-11-17)。
指標: 年化、最大回撤、每月定期定額 1 元期末價值; 月頻輪動 (前 6 個月報酬最高 top1/top2, 換倉成本 0.385%)。
限制: 只有 ~6 年、主要是一段 AI/半導體多頭; 窗口由用戶指定 (2020 起) 本身含後見之明。
"""
import numpy as np, pandas as pd, yfinance as yf

END = "2026-12-09"
T = {"0050": "元大台灣50", "006208": "富邦台50", "0052": "富邦科技", "0053": "元大電子",
     "0055": "元大MSCI金融", "0056": "元大高股息", "00878": "國泰永續高股息", "00713": "元大高息低波",
     "00881": "國泰台灣5G+", "00891": "中信關鍵半導體", "00892": "富邦台灣半導體",
     "0051": "元大中型100", "00733": "富邦臺灣中小"}
COST = 0.00385


def load():
    px = {}
    for t in T:
        d = yf.download(t + ".TW", start="2019-12-01", end=END, progress=False, auto_adjust=True)
        d.columns = [c[0] for c in d.columns]
        c = d.Close.dropna()
        r = c / c.shift(1)
        for day, ratio in r[r < 0.5].items():
            k = round(1 / ratio)
            if k >= 2 and abs(1 / ratio - k) / k < 0.05:
                c[c.index < day] = c[c.index < day] / k
                print("[split] %s %s 1:%d" % (t, day.date(), k))
        px[t] = c
    return pd.DataFrame(px)


def stats(c):
    c = c.dropna(); yrs = (c.index[-1] - c.index[0]).days / 365.25
    m = c.resample("ME").last(); first = c.resample("MS").first().dropna()
    dca = (1 / first).sum() * c.iloc[-1] / len(first)
    return dict(cagr=(c.iloc[-1] / c.iloc[0]) ** (1 / yrs) - 1, mdd=(c / c.cummax() - 1).min(),
                vol=c.pct_change().std() * np.sqrt(252), dca=dca)


def rotation(px, top, look=6):
    m = px.resample("ME").last()
    mom = m / m.shift(look) - 1
    ret = m.pct_change().shift(-1)
    eq, hold, out = 1.0, set(), []
    for d in m.index[look:-1]:
        pick = set(mom.loc[d].dropna().nlargest(top).index)
        turn = len(pick ^ hold) / (2 * top) if hold else 1.0
        r = ret.loc[d, list(pick)].mean() - turn * COST
        eq *= 1 + r; hold = pick; out.append((d, eq, ",".join(sorted(pick))))
    return pd.DataFrame(out, columns=["d", "eq", "hold"]).set_index("d")


if __name__ == "__main__":
    px = load()
    for name, start in [("A 2020-01 起 (既有 ETF)", "2020-01-02"), ("B 2021-07 起 (含 00891/00892/00881/00878)", "2021-07-01")]:
        sub = px[px.index >= start].dropna(axis=1, subset=[px.index[px.index >= start][0]])
        rows = []
        for t in sub:
            s = stats(sub[t]); rows.append(dict(etf=t, name=T[t], **{k: round(v * (100 if k != "dca" else 1), 1 if k != "dca" else 2) for k, v in s.items()}))
        for top in (1, 2):
            rot = rotation(sub, top)
            eq = rot["eq"]; yrs = (eq.index[-1] - eq.index[0]).days / 365.25
            rows.append(dict(etf="輪動top%d" % top, name="6月動能月換",
                             cagr=round(((eq.iloc[-1]) ** (1 / yrs) - 1) * 100, 1),
                             mdd=round(((eq / eq.cummax()) - 1).min() * 100, 1), vol=None, dca=None))
            print("輪動 top%d 最近持有:" % top, rot["hold"].iloc[-6:].tolist())
        df = pd.DataFrame(rows).sort_values("cagr", ascending=False)
        print("\n== %s ==" % name); print(df.to_string(index=False))
    # 每年報酬 (B 窗口)
    sub = px[px.index >= "2021-07-01"]
    yr = sub.resample("YE").last().pct_change().iloc[1:] * 100
    print("\n== 年度報酬 % =="); print(yr.round(1).T.to_string())
