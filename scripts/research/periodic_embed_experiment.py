#!/usr/bin/env python3
"""非單調因子 × periodic embedding 對照實驗 (權值股, 資料庫 2025-01 起)。

三個部分
  A. 因子反應曲線 (無模型): 各因子十分位 → 未來 20 日超額報酬; hump 統計檢查「中段 vs 兩端」
  B. 植入式合成檢驗: 用真實因子分布 + 已知的非單調訊號 + 不同雜訊量, 看各編碼還原訊號的能力
     (同時在這裡選 periodic 的頻率尺度 sigma — 不碰真實報酬, 避免 snooping)
  C. 真實報酬 walk-forward: ridge / MLP(raw) / MLP(rank) / MLP(PLE) / MLP(periodic) 的日 rank IC

執行 (torch 不在專案 .venv):
  uv run --no-project --python 3.13 --with torch --with numpy --with pandas --with scipy \
      --with matplotlib --with psycopg2-binary --with requests \
      python scripts/research/periodic_embed_experiment.py --universe top30
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from scripts.research.periodic_embed_data import (  # noqa: E402
    FEATURES, HORIZON, TOP30, build_panel, top_by_mcap, walk_forward_folds)

OUT = REPO / "analysis" / "periodic_embed"
SEEDS = range(5)
EPOCHS = 30
NN_KW = dict(epochs=EPOCHS, weight_decay=1e-3)


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested)
# --------------------------------------------------------------------------- #
class NormalScore:
    """訓練集經驗分位 → 常態分數 (單調轉換, 截 ±3; NaN → 0)。只用訓練資料 fit。"""

    def fit(self, x: np.ndarray) -> "NormalScore":
        q = np.linspace(0, 1, 201)
        self.maps = []
        for j in range(x.shape[1]):
            col = x[:, j][~np.isnan(x[:, j])]
            xp, inv = np.unique(np.quantile(col, q), return_inverse=True)
            fp = np.bincount(inv, weights=q) / np.bincount(inv)
            self.maps.append((xp, fp))
        return self

    def transform(self, x: np.ndarray) -> np.ndarray:
        out = np.zeros_like(x, dtype=float)
        lo, hi = norm.cdf(-3), norm.cdf(3)
        for j, (xp, fp) in enumerate(self.maps):
            p = np.clip(np.interp(x[:, j], xp, fp), lo, hi)
            out[:, j] = np.where(np.isnan(x[:, j]), 0.0, norm.ppf(p))
        return np.clip(out, -3.0, 3.0)


def daily_rank_ic(df: pd.DataFrame, col: str) -> pd.Series:
    return df.groupby("date", sort=True).apply(
        lambda g: g[col].rank().corr(g["y"].rank()), include_groups=False)


def overlap_adjusted_t(ic: pd.Series, horizon: int) -> float:
    """標籤重疊 horizon 日 → 有效樣本約 n/horizon。"""
    ic = ic.dropna()
    return float(ic.mean() / (ic.std(ddof=1) / np.sqrt(len(ic) / horizon)))


def hump_statistic(x: np.ndarray, y: np.ndarray) -> float:
    """中段 (30–70 分位) 平均 y − 兩端 (≤20 或 ≥80 分位) 平均 y。>0 = 倒 U。"""
    if len(x) < 10:
        return float("nan")
    q = np.quantile(x, [0.2, 0.3, 0.7, 0.8])
    mid = (x >= q[1]) & (x <= q[2])
    tail = (x <= q[0]) | (x >= q[3])
    return float(y[mid].mean() - y[tail].mean())


# --------------------------------------------------------------------------- #
# Preparation
# --------------------------------------------------------------------------- #
def prepare(panel: pd.DataFrame) -> tuple[pd.DataFrame, list]:
    df = panel.dropna(subset=["y", "mom20", "dev60", "foreign20"]).copy()
    df["date"] = pd.to_datetime(df["date"])
    flags = []
    for c in FEATURES:
        if df[c].isna().any():
            df[c + "_na"] = df[c].isna().astype(float)
            flags.append(c + "_na")
    return df.reset_index(drop=True), flags


def cs_rank(df: pd.DataFrame) -> np.ndarray:
    r = df.groupby("date")[FEATURES].rank(pct=True) * 2 - 1
    return r.fillna(0.0).to_numpy()


def ridge_fit_predict(x_tr, y_tr, x_te, alpha: float = 100.0) -> np.ndarray:
    a = np.c_[x_tr, np.ones(len(x_tr))]
    w = np.linalg.solve(a.T @ a + alpha * np.eye(a.shape[1]), a.T @ y_tr)
    return np.c_[x_te, np.ones(len(x_te))] @ w


def nn_ensemble(x_tr, y_tr, x_te, encoding: str, **kw) -> np.ndarray:
    from scripts.research.periodic_embed_model import fit_predict
    return np.mean([fit_predict(x_tr, y_tr, x_te, encoding=encoding, seed=s, **NN_KW, **kw)
                    for s in SEEDS], axis=0)


# --------------------------------------------------------------------------- #
# A. 反應曲線 (無模型)
# --------------------------------------------------------------------------- #
def response_table(df: pd.DataFrame, n_boot: int = 500) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    month = df["date"].dt.to_period("M")
    groups = [g for _, g in df.groupby(month)]
    rows = []
    for c in FEATURES:
        ic = daily_rank_ic(df.dropna(subset=[c]), c)
        sub = df.dropna(subset=[c])
        h = hump_statistic(sub[c].to_numpy(), sub["y"].to_numpy())
        boot = []
        for _ in range(n_boot):                      # 月區塊 bootstrap: 保留月內相關
            s = pd.concat([groups[i] for i in rng.integers(0, len(groups), len(groups))])
            s = s.dropna(subset=[c])
            boot.append(hump_statistic(s[c].to_numpy(), s["y"].to_numpy()))
        lo, hi = np.nanquantile(boot, [0.05, 0.95])
        rows.append(dict(factor=c, n=len(sub), ic=ic.mean(), ic_t=overlap_adjusted_t(ic, HORIZON),
                         hump=h, hump_lo=lo, hump_hi=hi))
    return pd.DataFrame(rows)


def decile_curve(df: pd.DataFrame, c: str, n_boot: int = 300):
    sub = df.dropna(subset=[c]).copy()
    sub["bin"] = pd.qcut(sub[c].rank(method="first"), 10, labels=False)
    mean = sub.groupby("bin")["y"].mean()
    rng = np.random.default_rng(1)
    groups = [g for _, g in sub.groupby(sub["date"].dt.to_period("M"))]
    boot = np.array([
        pd.concat([groups[i] for i in rng.integers(0, len(groups), len(groups))])
        .groupby("bin")["y"].mean().reindex(range(10)).to_numpy() for _ in range(n_boot)])
    med = sub.groupby("bin")[c].median()
    return med.to_numpy(), mean.to_numpy(), np.nanquantile(boot, 0.05, 0), np.nanquantile(boot, 0.95, 0)


# --------------------------------------------------------------------------- #
# B. 植入式合成檢驗
# --------------------------------------------------------------------------- #
def planted_signal(z: pd.DataFrame) -> np.ndarray:
    hump = np.exp(-z["pe"] ** 2 / (2 * 0.6 ** 2))                   # 本益比: 過高過低都差
    sweet = np.exp(-(z["rev_yoy"] - 1.0) ** 2 / (2 * 0.5 ** 2))     # 營收年增: 甜蜜點在 +1σ, 再高反轉
    s = hump + sweet + 0.3 * z["mom20"]                             # 外加一個單調因子
    return ((s - s.mean()) / s.std()).to_numpy()


def synthetic(df: pd.DataFrame, flags: list) -> pd.DataFrame:
    z = NormalScore().fit(df[FEATURES].to_numpy()).transform(df[FEATURES].to_numpy())
    x = np.c_[z, df[flags].to_numpy()] if flags else z
    sig = planted_signal(pd.DataFrame(z, columns=FEATURES))
    dates = np.sort(df["date"].unique())
    tr = (df["date"] <= dates[int(len(dates) * 0.7)]).to_numpy()
    te = ~tr
    variants = [("ridge", None, {}), ("mlp_raw", "raw", {}), ("mlp_ple", "ple", {})] + \
               [(f"mlp_periodic_s{s}", "periodic", dict(sigma=s)) for s in (0.1, 0.3, 1.0)]
    rows = []
    for r2 in (0.5, 0.05, 0.01):
        for noise_seed in range(3):
            eps = np.random.default_rng(100 + noise_seed).normal(size=len(df))
            y = sig + eps * np.sqrt((1 - r2) / r2)
            y = y / y[tr].std()
            for name, enc, kw in variants:
                pred = (ridge_fit_predict(x[tr], y[tr], x[te]) if enc is None
                        else nn_ensemble(x[tr], y[tr], x[te], enc, **kw))
                rows.append(dict(true_r2=r2, model=name, noise_seed=noise_seed,
                                 recovery=np.corrcoef(pred, sig[te])[0, 1]))
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# C. 真實報酬 walk-forward
# --------------------------------------------------------------------------- #
def walk_forward(df: pd.DataFrame, flags: list, sigma: float) -> pd.DataFrame:
    dates = pd.DatetimeIndex(np.sort(df["date"].unique()))
    folds = walk_forward_folds(dates, min_train=200, test_size=40, horizon=HORIZON)
    rank_all = cs_rank(df)
    fl = df[flags].to_numpy() if flags else np.zeros((len(df), 0))
    out = []
    for k, (trd, ted) in enumerate(folds):
        tr, te = df["date"].isin(trd).to_numpy(), df["date"].isin(ted).to_numpy()
        ns = NormalScore().fit(df.loc[tr, FEATURES].to_numpy())
        z = np.c_[ns.transform(df[FEATURES].to_numpy()), fl]
        rk = np.c_[rank_all, fl]
        sd = df.loc[tr, "y"].std()
        y = np.clip(df["y"].to_numpy() / sd, -3, 3)
        res = df.loc[te, ["date", "symbol", "y"]].copy()
        res["fold"] = k
        res["ridge"] = ridge_fit_predict(z[tr], y[tr], z[te])
        res["mlp_raw"] = nn_ensemble(z[tr], y[tr], z[te], "raw")
        res["mlp_rank"] = nn_ensemble(rk[tr], y[tr], rk[te], "raw")
        res["mlp_ple"] = nn_ensemble(z[tr], y[tr], z[te], "ple")
        res["mlp_periodic"] = nn_ensemble(z[tr], y[tr], z[te], "periodic", sigma=sigma)
        out.append(res)
        print(f"  fold {k}: train {trd[0]:%Y-%m-%d}..{trd[-1]:%Y-%m-%d} n={tr.sum()} | "
              f"test {ted[0]:%Y-%m-%d}..{ted[-1]:%Y-%m-%d} n={te.sum()}", flush=True)
    return pd.concat(out)


MODELS = ["ridge", "mlp_raw", "mlp_rank", "mlp_ple", "mlp_periodic"]


def ic_table(pred: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    ics = {m: daily_rank_ic(pred, m) for m in MODELS}
    rows = [dict(model=m, mean_ic=ic.mean(), t_adj=overlap_adjusted_t(ic, HORIZON),
                 pct_pos=(ic > 0).mean(),
                 **{f"fold{k}": daily_rank_ic(g, m).mean() for k, g in pred.groupby("fold")})
            for m, ic in ics.items()]
    diff = {m: dict(mean=float((ics["mlp_periodic"] - ics[m]).mean()),
                    t_adj=overlap_adjusted_t(ics["mlp_periodic"] - ics[m], HORIZON))
            for m in MODELS if m != "mlp_periodic"}
    return pd.DataFrame(rows), diff


# --------------------------------------------------------------------------- #
# Plot: 經驗十分位 vs 模型學到的反應曲線
# --------------------------------------------------------------------------- #
def plot_response(df: pd.DataFrame, flags: list, sigma: float, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from scripts.research.periodic_embed_model import fit, predict

    ns = NormalScore().fit(df[FEATURES].to_numpy())
    z = ns.transform(df[FEATURES].to_numpy())
    x = np.c_[z, df[flags].to_numpy()] if flags else z
    sd = df["y"].std()
    y = np.clip(df["y"].to_numpy() / sd, -3, 3)
    nets = {enc: [fit(x, y, enc, seed=s, **NN_KW, **kw) for s in SEEDS]
            for enc, kw in (("raw", {}), ("periodic", dict(sigma=sigma)))}
    grid = np.linspace(-2.5, 2.5, 101)
    fig, axes = plt.subplots(3, 3, figsize=(13, 10))
    for j, (c, ax) in enumerate(zip(FEATURES, axes.ravel())):
        med, mean, lo, hi = decile_curve(df, c)
        zmed = norm.ppf(np.clip(np.interp(med, *ns.maps[j]), norm.cdf(-3), norm.cdf(3)))
        ax.fill_between(zmed, lo * 100, hi * 100, color="#9aa5b1", alpha=0.3, lw=0)
        ax.plot(zmed, mean * 100, "o-", color="#3d4852", ms=4, lw=1.2, label="decile mean (90% band)")
        probe = np.zeros((len(grid), x.shape[1]))
        probe[:, j] = grid
        for enc, color in (("raw", "#d9822b"), ("periodic", "#1f6feb")):
            pd_curve = np.mean([predict(n, probe) for n in nets[enc]], axis=0) * sd * 100
            ax.plot(grid, pd_curve - pd_curve.mean(), color=color, lw=2, label=f"MLP {enc}")
        ax.axhline(0, color="#888", lw=0.6)
        ax.set_title(c, fontsize=11, loc="left")
        ax.set_xlabel("factor (normal score)")
        ax.set_ylabel(f"fwd {HORIZON}d excess ret (%)")
        ax.spines[["top", "right"]].set_visible(False)
    axes[0, 0].legend(fontsize=8, frameon=False)
    fig.suptitle("Factor response: empirical deciles vs learned partial dependence "
                 "(full-sample fit, in-sample)", fontsize=12, x=0.01, ha="left")
    fig.tight_layout()
    fig.savefig(path, dpi=130)


# --------------------------------------------------------------------------- #
def md(df: pd.DataFrame, digits: int = 3) -> str:
    return df.to_markdown(index=False, floatfmt=f".{digits}f")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--universe", default="top30", choices=["top30", "top100"])
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    symbols = TOP30 if a.universe == "top30" else top_by_mcap(100)
    df, flags = prepare(build_panel(symbols))
    print(f"# universe={a.universe} rows={len(df)} symbols={df['symbol'].nunique()} "
          f"dates={df['date'].nunique()} {df['date'].min():%Y-%m-%d}..{df['date'].max():%Y-%m-%d} "
          f"flags={flags}")
    print(df[FEATURES].describe().T[["count", "min", "50%", "max"]].round(3).to_string())

    print("\n## A. 因子反應 (無模型)")
    resp = response_table(df)
    print(md(resp))

    print("\n## B. 植入式合成檢驗 (recovery = corr(預測, 真實訊號), 測試期)")
    syn = synthetic(df, flags)
    piv = syn.pivot_table(index="model", columns="true_r2", values="recovery", aggfunc="mean")
    piv = piv[sorted(piv.columns, reverse=True)]
    print(piv.round(3).to_markdown())
    per = piv[piv.index.str.startswith("mlp_periodic")]
    sigma = float(per[0.01].idxmax().split("_s")[1])
    print(f"\nperiodic sigma 選擇 (依最低 SNR 的合成還原度, 未使用真實報酬): {sigma}")

    print("\n## C. 真實報酬 walk-forward")
    pred = walk_forward(df, flags, sigma)
    ict, diff = ic_table(pred)
    print(md(ict))
    print("\nperiodic − 其他 (日 IC 差):")
    print(json.dumps(diff, indent=1))

    pred.to_csv(OUT / f"{a.universe}_predictions.csv", index=False)
    plot_response(df, flags, sigma, OUT / f"{a.universe}_response.png")
    (OUT / f"{a.universe}_results.json").write_text(json.dumps(dict(
        universe=a.universe, rows=len(df), symbols=int(df["symbol"].nunique()),
        dates=int(df["date"].nunique()), start=str(df["date"].min().date()),
        end=str(df["date"].max().date()), sigma=sigma,
        response=resp.to_dict("records"), synthetic=piv.reset_index().to_dict("records"),
        walk_forward=ict.to_dict("records"), periodic_minus=diff), indent=1, default=float))
    return 0


if __name__ == "__main__":
    sys.exit(main())
