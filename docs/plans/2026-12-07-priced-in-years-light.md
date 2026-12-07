# 「已反映年數」燈 (priced-in years) — 每日推播 + regime 依據

來源: 用戶 2026-12-04/07「如何從本益比分析出今年價格已反映到 2027」「每天推播，並且作為 regime 分析的依據」。
分析: analysis/priced_in_2027_valuation_20261204.md

## 定義
- implied_eps = 價格 ÷ fair_pe
  - 個股 fair_pe = 自身近四季本益比歷史中位 (TWSE BWIBBU, 2012 起每季抽 1 個月, 快取 data/pe_history/<code>.json)
  - 指數 fair_pe = inputs 指定 (預設 16, 法人引用長期平均)
- years_ahead = 在 EPS 預估路徑 (當年 → 次年, 之後沿最後一段成長外推) 上, implied_eps 落在幾年後 (對數內插), 以當年 = 0
- 燈: <0.5 🟢 / 0.5–1.0 🟡 已反映次年大半 / ≥1.0 🔴 已反映次年全年以上
- 10/05 驗證: 台積電 2575/17.3=149 → 0.96 (🟡 臨界)；加權 49712/16=3107 → 1.64 🔴
- 12/04: 台積電 2290 → 0.57 🟡；加權 41463 → 0.91 🟡

## 輸入 (人工每月)
data/priced_in_inputs.json — 指數與個股 EPS 預估 + 來源 + updated；>45 天未更新 → 訊息標「EPS 輸入過期」

## 輸出
- claude:inbox topic=priced-in (帶 report_path → #lulu)，每交易日 15:40 (stock_quote_daily 15:20 之後、daily-synthesis 15:50 之前)
- data/priced_in_state.json + Redis h:agent:priced_in (nautilus regime 可讀)
- market_regime.banner(): 指數燈 🔴 時加估值警示行 (bb_inbox_alert / buy_list 已接 banner)
- daily_synthesis_prompt 讀 state；routine_watchdog 納管；discord REPORT_TOPICS 加 priced-in

## TDD
tests/test_priced_in_watch.py: years_ahead 內插/外推、燈號邊界、fair_pe 中位、inputs 過期、訊息格式；
tests/test_market_regime.py: banner 加估值行
