# 非單調因子 × periodic embedding 對照實驗 (權值股)

日期: 2026-12-13

## 問題

本益比、營收年增/月增這類因子與未來報酬的關係不是單調的 (過高過低都可能不好, 且受基期影響)。
排名與 z-score 都是單調轉換, 只改刻度不改順序。想驗證: 把數值因子用 periodic embedding
(cos/sin 多頻率, 頻率可訓練; Gorishniy et al. 2022) 餵給 NN, 在台股權值股上是否真的比較好。

## 要回答的三件事

1. **資料裡真的有非單調嗎?** — 無模型的十分位反應曲線 + hump 統計 (中段 − 兩端), 月區塊 bootstrap 區間。
2. **機制成立嗎?** — 用真實因子分布植入已知的非單調訊號, 在不同雜訊量下比較各編碼還原訊號的能力。
3. **真實報酬上有沒有差?** — purged expanding walk-forward, 日橫斷面 rank IC。

## 資料

| 項目 | 來源 | 備註 |
|---|---|---|
| 價格、外資買賣超 | `trading-timescaledb.institutional_stock` (唯讀) | `stock_daily_ohlcv` 覆蓋足夠者改用其分割還原價 |
| 本益比 / 淨值比 / 殖利率 | TWSE BWIBBU_d 單日全市場 | 資料庫沒有; 快取 `data/periodic_embed/bwibbu/` (gitignore) |
| 月營收 YoY / MoM / 基期 | MOPS t21sc03 彙總表 | 資料庫沒有; 次月 11 日起才可用 (point-in-time) |

Universe: TAIEX 權重前 30 (同 `ma_touch_alert.py`); 穩健性: TWSE 市值前 100。
樣本期: 資料庫起點 2025-01 至今 (約 470 個交易日) — **單一多頭 regime, 樣本很小, 這是主要限制。**

特徵 9 個: pe, pb, yld, rev_yoy, rev_mom, rev_yoy_base (去年同月的 YoY), mom20, dev60, foreign20。
標籤: 未來 20 日報酬 − 同日橫斷面等權平均。

## 方法

- 編碼對照 (同一 MLP 骨幹): raw (訓練集分位→常態分數)、rank (每日橫斷面排名)、PLE (分位 bin 分段線性)、periodic (PLR)。另加 ridge 線性基準。
- periodic 的頻率尺度 sigma 只用**合成資料**選, 不碰真實報酬。
- Walk-forward: 前 200 日起訓, 每 40 日一折, 訓練尾端 purge 20 日; 每個 NN 5 個 seed 平均。
- IC 的 t 值以有效樣本 n/20 修正 (標籤重疊)。
- torch 不進專案 `.venv` (uv lock 才是部署真相) — 以 `uv run --no-project --with torch` 隔離執行。

## 檔案

- `scripts/research/periodic_embed_data.py` — 抓取、PIT 併表、價格清理、walk-forward 切折
- `scripts/research/periodic_embed_model.py` — PeriodicEmbedding / PiecewiseLinearEncoding / FactorNet
- `scripts/research/periodic_embed_experiment.py` — 三段實驗 + 圖
- `tests/test_periodic_embed_{data,model,experiment}.py`
- 輸出: `analysis/periodic_embed/` + `analysis/periodic_embedding_factors_2026-12-13.md`

## 不做

- 不接 routine、不產生交易訊號。這是方法驗證。
- 不修 `institutional_stock.close_price` 的壞日 (屬 database repo); 本研究只繞過並回報。
