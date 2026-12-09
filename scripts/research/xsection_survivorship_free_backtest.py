#!/usr/bin/env python3
"""無倖存者偏差的月頻橫斷面選股回測 (TWSE 上市股, 2013-01 ~ 2026-11)。

為何要做: 先前以「今天 00891 前幾大持股」做的回測只包含今日贏家 (倖存者偏差),
無法回答「選股規則能否打敗定期定額 0050/00891」。本腳本每月只用「當月 TWSE 全市場
快照」決定股票池 (含日後下市者), 因此不會偷看未來。

資料來源 (無需 API key):
  - MI_INDEX  (每日收盤行情, type=ALLBUT0999): 收盤價、成交金額
  - BWIBBU_d  (本益比/殖利率/股價淨值比)
  - MI_INDEX  type=24..31 (電子 8 個子產業; 每年 1 月抓一次做電子股名單)
  - TWT49U  (除權除息計算結果表, 每年一次): 實際除權息調整因子 (個股與 0050)
  - 0050 基準 = TWSE 原始收盤 + TWT49U 配息 (yfinance 0050 序列 2014 前分割調整錯誤, 不採用)

用法:
  .venv/bin/python scripts/research/xsection_survivorship_free_backtest.py --fetch-only
  .venv/bin/python scripts/research/xsection_survivorship_free_backtest.py           # 回測+印報表
快取於 scratchpad/twse_cache/, 重跑不會重抓。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

CACHE = Path(os.environ.get(
    "TWSE_CACHE",
    "/private/tmp/claude-501/-Users-lulala-Documents-coding-My-TW-Coverage/"
    "b62b692c-3c0a-471d-859c-3859afe8feb0/scratchpad/twse_cache"))
CACHE.mkdir(parents=True, exist_ok=True)

START = dt.date(2011, 12, 1)      # 動能 12-1 需要 13 個月歷史
BT_START = "2013-01"
END = dt.date(2026, 12, 1)        # 最後一個取樣月 (2026-11 持有期的期末)
COST_RT = 0.00585                 # 來回成本 (手續費 0.1425%×2 + 證交稅 0.3%)
TOPN = 50
PICK = 10
ELEC_TYPES = {str(t): None for t in range(24, 32)}  # 半導體..其他電子 (標題已人工驗證)
SLEEP = 3.6
UA = {"User-Agent": "Mozilla/5.0 (research backtest; low rate)"}

_last_req = [0.0]

# 被持有過且於下月消失、經查為併購 (非倒閉) 的個股: 以公開併購條件換算終值, 取代 -50% 規則。
# 條件來源為公開新聞/公告之記憶 (信心: 中高), 報告中逐筆列出。
#   code: (說明, 換股對象, 換股比例, 每股現金)
MERGERS = {
    "3697": ("晨星併入聯發科 2014-02", "2454", 0.794, 1.0),
    "3474": ("華亞科由美光現金收購 2016-12", None, 0.0, 30.0),
    "2311": ("日月光轉為日月光投控 2018-04", "3711", 0.5, 0.0),
    "2325": ("矽品由日月光投控現金收購 2018-04", None, 0.0, 51.2),
}


# ---------------------------------------------------------------- fetching
def _get_json(url: str) -> dict | None:
    for attempt in range(3):
        wait = SLEEP - (time.time() - _last_req[0])
        if wait > 0:
            time.sleep(wait)
        try:
            r = requests.get(url, headers=UA, timeout=40)
            _last_req[0] = time.time()
            return r.json()
        except Exception as e:  # 非 JSON / 被擋
            _last_req[0] = time.time()
            print(f"  blocked/non-JSON ({e.__class__.__name__}), wait 60s, attempt {attempt+1}", flush=True)
            time.sleep(60)
    return None


def cached(kind: str, date: str, url: str) -> dict | None:
    f = CACHE / f"{kind}_{date}.json"
    if f.exists():
        return json.loads(f.read_text())
    j = _get_json(url)
    if j is None:
        return None
    f.write_text(json.dumps(j, ensure_ascii=False))
    return j


def mi_index(date: str, typ: str = "ALLBUT0999") -> dict | None:
    kind = "MI" if typ == "ALLBUT0999" else f"MI{typ}"
    return cached(kind, date, "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
                              f"?date={date}&type={typ}&response=json")


def bwibbu(date: str) -> dict | None:
    return cached("BW", date, "https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d"
                              f"?date={date}&selectType=ALL&response=json")


def twt49u(year: int) -> dict | None:
    """除權除息計算結果表 (含股票股利/現金股利, 上市股與 ETF)。一年一次請求。"""
    return cached("EXR", str(year), "https://www.twse.com.tw/rwd/zh/exRight/TWT49U"
                                    f"?startDate={year}0101&endDate={year}1231&response=json")


def quote_table(j: dict | None) -> tuple[list, list] | None:
    if not j or j.get("stat") != "OK":
        return None
    for t in j.get("tables", []):
        f = t.get("fields") or []
        if "證券代號" in f and "成交金額" in f and "收盤價" in f and t.get("data"):
            return f, t["data"]
    return None


def month_starts():
    d = START
    while d <= END:
        yield d
        d = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def first_trading_day(m: dt.date) -> str | None:
    """當月第一個有資料的日期。原定最多試 7 個日曆日, 但 2019-02 春節休市 (2/1~2/10)
    使 7 天落空, 故放寬為 14 個日曆日。結果記在 sample_dates.json。"""
    idx_f = CACHE / "sample_dates.json"
    idx = json.loads(idx_f.read_text()) if idx_f.exists() else {}
    key = m.strftime("%Y-%m")
    if idx.get(key):
        return idx[key]
    for k in range(14):
        d = (m + dt.timedelta(days=k))
        if d.weekday() >= 5:
            continue
        ds = d.strftime("%Y%m%d")
        if quote_table(mi_index(ds)):
            idx[key] = ds
            idx_f.write_text(json.dumps(idx, indent=0))
            return ds
    idx[key] = None
    idx_f.write_text(json.dumps(idx, indent=0))
    return None


def fetch_all():
    dates = {}
    for m in month_starts():
        ds = first_trading_day(m)
        dates[m.strftime("%Y-%m")] = ds
        if ds:
            bwibbu(ds)
        print(m.strftime("%Y-%m"), ds, flush=True)
    for y in range(START.year, END.year + 1):
        twt49u(y)
    # 電子股名單: 每年 1 月取樣日抓 8 個電子子產業
    for y in range(START.year, END.year + 1):
        ds = dates.get(f"{y}-01")
        if not ds:
            continue
        for t in ELEC_TYPES:
            mi_index(ds, t)
        print("elec", y, flush=True)
    return dates


# ---------------------------------------------------------------- parsing
def num(x):
    try:
        x = str(x).replace(",", "").strip()
        if x in ("", "--", "---", "-", "N/A"):
            return np.nan
        return float(x)
    except ValueError:
        return np.nan


def is_common(code: str) -> bool:
    return len(code) == 4 and code.isdigit() and not code.startswith("00") and not code.startswith("91")


def load_panel(dates: dict[str, str]) -> pd.DataFrame:
    rows = []
    for mkey, ds in dates.items():
        if not ds:
            continue
        qt = quote_table(mi_index(ds))
        f, data = qt
        ic, iv, ip = f.index("證券代號"), f.index("成交金額"), f.index("收盤價")
        bw = bwibbu(ds) or {}
        bwmap = {}
        if bw.get("stat") == "OK":
            bf = bw["fields"]
            jc = bf.index("證券代號")
            jpe = bf.index("本益比"); jdy = bf.index("殖利率(%)"); jpb = bf.index("股價淨值比")
            for r in bw["data"]:
                bwmap[r[jc].strip()] = (num(r[jpe]), num(r[jdy]), num(r[jpb]))
        for r in data:
            code = str(r[ic]).strip()
            if not is_common(code):
                continue
            pe, dy, pb = bwmap.get(code, (np.nan, np.nan, np.nan))
            rows.append((mkey, ds, code, num(r[ip]), num(r[iv]), pe, dy, pb))
    df = pd.DataFrame(rows, columns=["month", "date", "code", "close", "value", "pe", "dy", "pb"])
    # 穩健性: 以最近 3 個取樣日成交金額平均排序 (只用當下及過去資料)
    wide = df.pivot(index="month", columns="code", values="value").sort_index()
    v3 = wide.fillna(0).rolling(3, min_periods=1).mean().where(wide.notna()).stack().rename("value3")
    return df.merge(v3.reset_index(), on=["month", "code"], how="left")


def load_electronics(dates: dict[str, str]) -> dict[int, set]:
    out = {}
    for y in range(START.year, END.year + 1):
        ds = dates.get(f"{y}-01")
        s = set()
        for t in ELEC_TYPES:
            j = mi_index(ds, t) if ds else None
            if not j or j.get("stat") != "OK":
                continue
            for tb in j.get("tables", []):
                if "證券代號" in (tb.get("fields") or []) and "業" in (tb.get("title") or ""):
                    s |= {str(r[0]).strip() for r in tb["data"] if is_common(str(r[0]).strip())}
        out[y] = s
    return out


def load_exright() -> pd.DataFrame:
    """回傳 (date, code, factor): factor = 除權息前收盤價 / 除權息參考價 (≥1)。"""
    rows = []
    for y in range(START.year, END.year + 1):
        j = twt49u(y)
        if not j or j.get("stat") != "OK":
            continue
        f = j["fields"]
        i_d, i_c = f.index("資料日期"), f.index("股票代號")
        i_p, i_r = f.index("除權息前收盤價"), f.index("除權息參考價")
        for r in j["data"]:
            roc = r[i_d].replace("年", "-").replace("月", "-").replace("日", "")
            yy, mm, dd = (int(x) for x in roc.split("-"))
            p0, ref = num(r[i_p]), num(r[i_r])
            if p0 > 0 and ref > 0:
                rows.append((pd.Timestamp(yy + 1911, mm, dd), str(r[i_c]).strip(), p0 / ref))
    return pd.DataFrame(rows, columns=["date", "code", "factor"])


def exright_factor_matrix(months, dates, exr: pd.DataFrame) -> pd.DataFrame:
    """持有期 (取樣日 t, 取樣日 t+1] 內所有除權息事件的乘積調整因子。"""
    ds = [pd.Timestamp(dates[m]) for m in months]
    out = {}
    for i in range(len(months) - 1):
        ev = exr[(exr["date"] > ds[i]) & (exr["date"] <= ds[i + 1])]
        out[months[i]] = ev.groupby("code")["factor"].prod()
    return pd.DataFrame(out).T.reindex(months)


# ---------------------------------------------------------------- returns
def build_returns(panel: pd.DataFrame, exf: pd.DataFrame | None = None):
    """exf 為 None 時用規格指定的近似 (殖利率/12); 否則用 TWT49U 實際除權息因子 (主結果)。"""
    months = sorted(panel["month"].unique())
    close = panel.pivot(index="month", columns="code", values="close").reindex(months)
    pb = panel.pivot(index="month", columns="code", values="pb").reindex(months)
    dy = panel.pivot(index="month", columns="code", values="dy").reindex(months)

    ret = pd.DataFrame(np.nan, index=months, columns=close.columns)
    flags = pd.DataFrame("", index=months, columns=close.columns)
    for i in range(len(months) - 1):
        c0 = close.iloc[i]
        for code in c0.index[c0.notna()]:
            c1 = close.iloc[i + 1].get(code, np.nan)
            flag = ""
            if np.isnan(c1):
                # 下月取樣日無收盤 (停牌/下市): 往後兩個月找最後可得收盤
                for k in (2, 3):
                    if i + k < len(months) and not np.isnan(close.iloc[i + k].get(code, np.nan)):
                        c1, flag = close.iloc[i + k][code], "suspended_resolved"
                        break
                else:
                    if code in MERGERS:
                        _, tgt, ratio, cash = MERGERS[code]
                        tv = close.iloc[i + 1].get(tgt, np.nan) if tgt else 0.0
                        if not np.isnan(tv):
                            ret.iat[i, ret.columns.get_loc(code)] = (ratio * tv + cash) / c0[code] - 1
                            flags.iat[i, flags.columns.get_loc(code)] = "merger_override"
                            continue
                    if True:
                        r = -0.5
                        ret.iat[i, ret.columns.get_loc(code)] = r
                        flags.iat[i, flags.columns.get_loc(code)] = "missing_-50"
                        continue
            r = c1 / c0[code] - 1
            fac0 = (exf.iloc[i].get(code, np.nan) if (exf is not None and code in exf.columns) else np.nan)
            r_adj = r if np.isnan(fac0) else (1 + r) * fac0 - 1
            if abs(r_adj) > 0.8:
                # 公司行動判別: 真實漲跌 P/B 應同幅變動; 減資/分割時每股淨值同步跳動 → P/B 幾乎不變
                pb0, pb1 = pb.iloc[i].get(code, np.nan), pb.iloc[i + 1].get(code, np.nan)
                real = (not np.isnan(pb0) and not np.isnan(pb1) and pb0 > 0 and pb1 > 0
                        and abs(np.log(pb1 / pb0)) > 0.5 * abs(np.log1p(r)))
                if real:
                    flag = "big_move_kept"
                else:
                    r, flag = 0.0, "clipped_corp_action"
            if exf is None:
                d = dy.iloc[i].get(code, np.nan)
                r += (0 if np.isnan(d) else d / 100 / 12)
            elif flag != "clipped_corp_action":
                fac = exf.iloc[i].get(code, np.nan) if code in exf.columns else np.nan
                if not np.isnan(fac):
                    r = (1 + r) * fac - 1
            ret.iat[i, ret.columns.get_loc(code)] = r
            flags.iat[i, flags.columns.get_loc(code)] = flag
    return months, close, ret, flags


# ---------------------------------------------------------------- strategies
def run_strategy(months, panel, ret, select_fn, universe_filter=None, rank_col="value"):
    """回傳 DataFrame: month, gross, net, turnover(one-way), names"""
    out = []
    w_prev = pd.Series(dtype=float)
    for i, m in enumerate(months[:-1]):
        if m < BT_START:
            continue
        snap = panel[panel["month"] == m].dropna(subset=["close", "value"])
        if universe_filter is not None:
            snap = snap[snap["code"].isin(universe_filter(m))]
        uni = snap.nlargest(TOPN, rank_col)
        picks = select_fn(uni, i)
        if len(picks) == 0:
            picks = list(uni["code"])
        w = pd.Series(1 / len(picks), index=picks)
        allc = w.index.union(w_prev.index)
        turn = 0.5 * (w.reindex(allc, fill_value=0) - w_prev.reindex(allc, fill_value=0)).abs().sum()
        r = ret.iloc[i].reindex(w.index).fillna(0.0)
        gross = float((w * r).sum())
        net = gross - turn * COST_RT
        # 漂移後權重
        grown = w * (1 + r)
        w_prev = grown / grown.sum() if grown.sum() > 0 else pd.Series(dtype=float)
        out.append((m, gross, net, turn, ",".join(picks)))
    return pd.DataFrame(out, columns=["month", "gross", "net", "turnover", "names"]).set_index("month")


def make_selectors(months, ret):
    # 動能 12-1: t-12 → t-1 的月報酬連乘 (使用已清洗之月報酬, 不含本月)
    logr = np.log1p(ret.clip(lower=-0.99))

    def mom_scores(i):
        if i < 12:
            return None
        win = logr.iloc[i - 12:i - 1]   # 月份 i-12 .. i-2 的持有期 = 價格 t-12 → t-1
        ok = win.notna().sum() >= 10
        return win.sum()[ok]

    def ew(uni, i):
        return list(uni["code"])

    def value(uni, i):
        u = uni[uni["pe"] > 0]
        return list(u.nsmallest(PICK, "pe")["code"])

    def mom(uni, i):
        s = mom_scores(i)
        if s is None:
            return []
        s = s.reindex(uni["code"]).dropna()
        return list(s.nlargest(PICK).index)

    def valmom(uni, i):
        s = mom_scores(i)
        u = uni[uni["pe"] > 0].set_index("code")
        if s is None:
            return []
        u = u.assign(mom=s.reindex(u.index)).dropna(subset=["mom"])
        rank = u["pe"].rank(ascending=True) + u["mom"].rank(ascending=False)
        return list(rank.nsmallest(PICK).index)

    return {"EW50": ew, "Value (低本益比)": value, "Momentum 12-1": mom, "Value+Momentum": valmom}


# ---------------------------------------------------------------- 0050
def bench_0050(dates, exr: pd.DataFrame):
    """0050 總報酬 (月)。

    原規劃用 yfinance auto_adjust, 但實測其 0050 序列在 2014-01 前未除以 2025 年 1:4 分割
    (2014-01 出現 -74.5% 假跌), 且 2015 前配息仍為分割前單位, 故改為全 TWSE 來源:
      價格 = MI_INDEX 取樣日原始收盤 (2025-06-18 分割生效前 ÷4 換成分割後單位)
      配息 = TWT49U 除息事件的 前收盤/參考價 因子 (與個股同一套方法)
    """
    SPLIT = pd.Timestamp("2025-06-18")
    px = {}
    for m, ds in dates.items():
        qt = quote_table(mi_index(ds)) if ds else None
        if not qt:
            continue
        f, data = qt
        i, j = f.index("證券代號"), f.index("收盤價")
        for r in data:
            if str(r[i]).strip() == "0050":
                v = num(r[j])
                px[pd.Timestamp(ds)] = v / 4 if pd.Timestamp(ds) < SPLIT else v
    px = pd.Series(px).sort_index()
    ev = exr[exr["code"] == "0050"]
    out = {}
    idx = list(px.index)
    for d0, d1 in zip(idx[:-1], idx[1:]):
        fac = ev[(ev["date"] > d0) & (ev["date"] <= d1)]["factor"].prod()
        out[d0.strftime("%Y-%m")] = px[d1] / px[d0] * fac - 1
    return pd.Series(out).sort_index()


# ---------------------------------------------------------------- metrics
def metrics(r: pd.Series, turn: pd.Series | None, ew: pd.Series):
    r = r.dropna()
    n = len(r)
    eq = (1 + r).cumprod()
    cagr = eq.iloc[-1] ** (12 / n) - 1
    mdd = (eq / eq.cummax() - 1).min()
    vol = r.std() * np.sqrt(12)
    beat = (r > ew.reindex(r.index)).mean()
    # DCA: 每月初投入 1, 期末價值 / 總投入
    v = 0.0
    for x in r:
        v = (v + 1) * (1 + x)
    dca = v / n
    at = turn.mean() * 12 if turn is not None else np.nan
    return dict(n=n, CAGR=cagr, MDD=mdd, Vol=vol, Turnover=at, BeatEW=beat, DCA=dca)


def excess_stats(a: pd.Series, b: pd.Series, n_boot=10000, seed=0):
    x = (a - b.reindex(a.index)).dropna()
    n = len(x)
    t = x.mean() / (x.std(ddof=1) / np.sqrt(n))
    rng = np.random.default_rng(seed)
    # 區塊 bootstrap (block=12) 保留部分自相關
    blk = 12
    nb = int(np.ceil(n / blk))
    arr = x.values
    means = np.empty(n_boot)
    for k in range(n_boot):
        st = rng.integers(0, n - blk + 1, nb)
        means[k] = np.concatenate([arr[s:s + blk] for s in st])[:n].mean()
    p_le0 = (means <= 0).mean()
    return dict(n=n, mean_m=x.mean(), ann=x.mean() * 12, t=t, p_boot=p_le0,
                ci_lo=np.percentile(means, 2.5) * 12, ci_hi=np.percentile(means, 97.5) * 12)


def fmt_table(res: dict) -> str:
    lines = ["| 策略 | n(月) | CAGR | 最大回撤 | 年化波動 | 年週轉率(單邊) | 勝 EW50 月比例 | DCA 期末價值/每元投入 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for k, m in res.items():
        to = "—" if np.isnan(m["Turnover"]) else f"{m['Turnover']*100:.0f}%"
        lines.append(f"| {k} | {m['n']} | {m['CAGR']*100:.1f}% | {m['MDD']*100:.1f}% | {m['Vol']*100:.1f}% | "
                     f"{to} | {m['BeatEW']*100:.0f}% | {m['DCA']:.2f} |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch-only", action="store_true")
    ap.add_argument("--json-out", default=None)
    a = ap.parse_args()
    dates = fetch_all()
    if a.fetch_only:
        return
    panel = load_panel(dates)
    exr = load_exright()
    months0 = sorted(panel["month"].unique())
    exf = exright_factor_matrix(months0, dates, exr)
    # 敏感度: 規格原訂的「殖利率/12」近似
    m_, c_, ret_dy, _ = build_returns(panel, None)
    sels_dy = make_selectors(m_, ret_dy)
    sens = {k: run_strategy(m_, panel, ret_dy, sels_dy[k])["net"] for k in sels_dy}
    months, close, ret, flags = build_returns(panel, exf)
    elec = load_electronics(dates)
    sels = make_selectors(months, ret)

    strat = {}
    for name, fn in sels.items():
        strat[name] = run_strategy(months, panel, ret, fn)
    strat["EW50 (3月均量排序)"] = run_strategy(months, panel, ret, sels["EW50"], rank_col="value3")
    strat["Value+Momentum (3月均量排序)"] = run_strategy(months, panel, ret, sels["Value+Momentum"], rank_col="value3")
    efilter = lambda m: elec.get(int(m[:4]), set())
    for name in ["EW50", "Value (低本益比)", "Momentum 12-1", "Value+Momentum"]:
        strat["電子 " + name] = run_strategy(months, panel, ret, sels[name], universe_filter=efilter)
    b0050 = bench_0050(dates, exr)
    b0050 = b0050[(b0050.index >= BT_START)].reindex(strat["EW50"].index)

    # 下市/停牌/清洗統計: 只算「曾被任一策略持有」與「top50 全體」
    held = set()
    for s in strat.values():
        for i, row in s.iterrows():
            held |= {(i, c) for c in row["names"].split(",")}
    fl = flags.stack()
    fl = fl[fl != ""]
    fl_held = fl[[k in held for k in fl.index]]
    top50 = {(i, c) for i, row in strat["EW50"].iterrows() for c in row["names"].split(",")}
    fl_top = fl[[k in top50 for k in fl.index]]
    counts = {"top50": fl_top.value_counts().to_dict(), "n_top50_stock_months": len(top50),
              "all_listed": fl.value_counts().to_dict(),
              "held": fl_held.value_counts().to_dict(),
              "held_detail": {f"{k[0]} {k[1]}": v for k, v in fl_held.items()},
              "n_held_stock_months": len(held)}

    ew = strat["EW50"]["net"]
    out = {"counts": counts, "periods": {}, "excess": {}, "elec_size": {y: len(s) for y, s in elec.items()}}
    for label, lo, hi in [("全期 2013-01~2026-11", "2013-01", "2026-11"),
                          ("前半 2013-01~2019-12", "2013-01", "2019-12"),
                          ("後半 2020-01~2026-11", "2020-01", "2026-11")]:
        res = {}
        ewp = ew.loc[lo:hi]
        for k, s in strat.items():
            ss = s.loc[lo:hi]
            res[k] = metrics(ss["net"], ss["turnover"], ewp)
        res["0050 買進持有 (TWSE 價+配息)"] = metrics(b0050.loc[lo:hi], None, ewp)
        out["periods"][label] = res
        print(f"\n### {label}\n" + fmt_table(res))
        ex = {}
        for k, s in strat.items():
            if k in ("EW50", "電子 EW50"):
                ex[k + " vs 0050"] = excess_stats(s["net"].loc[lo:hi], b0050.loc[lo:hi])
                continue
            bname = ("電子 EW50" if k.startswith("電子") else
                     "EW50 (3月均量排序)" if ("3月均量" in k and k != "EW50 (3月均量排序)") else "EW50")
            base = strat[bname]["net"]
            ex[k + " vs " + bname] = excess_stats(s["net"].loc[lo:hi], base.loc[lo:hi])
            ex[k + " vs 0050"] = excess_stats(s["net"].loc[lo:hi], b0050.loc[lo:hi])
        out["excess"][label] = ex
        for k, e in ex.items():
            print(f"  {k}: n={e['n']} 年化超額={e['ann']*100:+.2f}% t={e['t']:.2f} "
                  f"boot P(≤0)={e['p_boot']:.3f} 95%CI=[{e['ci_lo']*100:+.1f}%, {e['ci_hi']*100:+.1f}%]")
    print("\nflags top50:", counts["top50"], "of", counts["n_top50_stock_months"], "| all listed:", counts["all_listed"])
    print("flags (held):", counts["held"], "held stock-months:", counts["n_held_stock_months"])
    for k, v in counts["held_detail"].items():
        print("   ", k, v)
    print("elec universe size by year:", out["elec_size"])
    print("\n### 敏感度: 股利用 殖利率/12 近似 (規格原法) vs TWT49U 實際除權息因子 — 全期淨 CAGR")
    sens_out = {}
    for k, r in sens.items():
        c_dy = (1 + r).prod() ** (12 / len(r)) - 1
        r2 = strat[k]["net"]
        c_ex = (1 + r2).prod() ** (12 / len(r2)) - 1
        sens_out[k] = (c_dy, c_ex)
        print(f"| {k} | {c_dy*100:.1f}% | {c_ex*100:.1f}% |")
    out["sens"] = sens_out
    # 最近一期持股
    last = {k: s["names"].iloc[-1] for k, s in strat.items()}
    out["last_picks"] = last
    print("last picks:", json.dumps(last, ensure_ascii=False, indent=0))
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float))


if __name__ == "__main__":
    sys.exit(main())
