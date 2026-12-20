# 基本面入庫: 估值 + 月營收存進 tw_electronics, 自動更新, 可直接讀取

日期: 2026-12-13

## 起因

做 periodic embedding 實驗時發現系統拿不到本益比與月營收。調查結果:

1. `tw_electronics.finmind_fundamentals` (月營收) 早就建表、也有 collector 與排程, 但 **0 列**。
2. `ingestion/jobs.py` 自 2026-05-07 (dd3a7ab5) 合併錯位後一直是語法錯誤, 排程器註冊不到任何工作。
3. `tw-electronics-scheduler` 容器從未部署。
4. 本益比沒有任何一張表。

## 目標

- 本益比 / 淨值比 / 殖利率 與 月營收 存進 `tw_electronics`, 全市場, 歷史回到 2012 / 2013。
- 每日自動更新, 缺口自動補, 有缺口會通知。
- 有固定的讀取介面與文件, 之後任何分析都能直接用。

## 設計決定

| 決定 | 理由 |
|---|---|
| 月營收改用 MOPS 彙總頁, 不走既有的 FinMind 逐檔抓 | 全市場一個月 4 個請求 vs 每檔一個請求; 官方來源。寫入同一張表, FinMind job 取消排程避免兩個寫入者 |
| 沿用 `finmind_fundamentals` 表, 另建 `monthly_revenue` view | 不搬動既有結構; view 提供語意正確的名字與 `available_date` (point-in-time) |
| 新表 `valuation_daily` + `valuation_fetch_log` | fetch log 讓「未抓」與「休市」可區分, 缺口偵測不需假日表, 回補可續跑 |
| 自動更新用 launchd routine, 不啟動 scheduler 容器 | 容器會同時啟動 14 個其他工作 (新聞爬蟲、盤中警示等), 超出本次範圍; launchd + watchdog 是目前實際在運作的模式 |
| 存全市場而非只存 926 檔電子股 | 請求數相同; 橫斷面研究需要完整 universe |

## 檔案

- `ingestion/migrations/007_fundamentals.sql`
- `ingestion/collectors/valuation.py`, `ingestion/collectors/mops_revenue.py`
- `ingestion/fundamentals_coverage.py` — 完整度判定
- `ingestion/jobs.py` — 修復語法錯誤, 註冊新 job
- `scripts/fundamentals_sync.py` + `scripts/launchd/com.lulala.fundamentals-sync.plist` (每日 18:40)
- `scripts/routine_watchdog.py` — 納管
- `scripts/fundamentals_db.py` — pandas 讀取
- `mcp_server/tools/fundamentals.py` + `server.py` — 3 個 MCP 工具
- `scripts/research/periodic_embed_data.py` — 改讀資料庫, 移除自帶抓取
- `docs/fundamentals_data.md`, `CLAUDE.md`

## 驗證

- 單元測試: parsers、補抓日期判定、完整度判定、讀取 SQL、MCP fail-soft、watchdog 註冊、jobs 模組可 import。
- 實跑: collector 寫入、`fundamentals_sync.py --no-notify`、回補完成後 `scripts/fundamentals_db.py` 無缺口。

## 不在範圍

- 季報 (EPS、毛利率)。
- 部署 `tw-electronics-scheduler` 容器。
- 修 `institutional_stock.close_price` 壞日 (database repo)。
