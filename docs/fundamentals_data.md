# 基本面資料庫 (估值 + 月營收)

位置: Postgres `tw_electronics` (`knowledge_manager-postgres-1`, host port 5433), schema `public`。
範圍: **全市場** 上市 (TWSE) + 上櫃 (TPEx), 不限電子股。

**要用本益比、淨值比、殖利率或月營收時, 一律從這裡讀, 不要重抓 TWSE / MOPS。**

## 資料表

### `valuation_daily` — 日頻估值

| 欄位 | 型別 | 說明 |
|---|---|---|
| `ticker` | text | 股票代號 |
| `trade_date` | date | 交易日 |
| `market` | text | `TWSE` / `TPEX` |
| `pe` | numeric | 本益比; **NULL = 虧損或交易所未提供**, 不是 0 |
| `pb` | numeric | 股價淨值比 |
| `dividend_yield` | numeric | 殖利率, 百分比 (1.49 = 1.49%) |

主鍵 `(ticker, trade_date)`。來源: TWSE `BWIBBU_d`、TPEx `peQryDate`, 自 2012-01 起。
當日資料於收盤後公布, 回測時當日估值只能用來預測之後的報酬。

### `monthly_revenue` (view) — 月營收

| 欄位 | 型別 | 說明 |
|---|---|---|
| `ticker` | text | 股票代號 |
| `report_month` | date | 營收所屬月份 (該月 1 日) |
| `monthly_revenue` | bigint | 當月營收, **元** |
| `yoy_pct` / `mom_pct` | numeric | 年增 / 月增, 百分比; 基期 ≤ 0 時為 NULL |
| `market` | text | `TWSE` / `TPEX` |
| `available_date` | date | **次月 11 日** — point-in-time 可用日 |

底層表是 `finmind_fundamentals` (歷史名稱, 主鍵 `(ticker, report_month)`), 讀取請用 view。
來源: MOPS `t21sc03` 彙總頁 (上市/上櫃 × 國內/KY), 自 2013-01 (IFRS 合併營收) 起。
回測必須以 `available_date <= 交易日` 做 as-of join, 否則會偷看未公告的營收。
金控等金融業的「營收」口徑與一般公司不同, 可能為負。

### `valuation_fetch_log` — 抓取紀錄 (完整度依據)

每個 (market, 平日) 一列。`n_rows = 0` 表示交易所當日無資料 (休市)。
**某個平日不在這張表 = 從未抓過 = 缺口。** 不需要另外維護假日表。

## 怎麼讀

Python (回傳 DataFrame):

```python
from scripts.fundamentals_db import load_valuation, load_monthly_revenue
val = load_valuation(["2330", "2454"], start="2020-01-01")   # tickers=None → 全市場
rev = load_monthly_revenue(["2330"])
```

MCP (`tw-electronics-research`): `get_valuation_history(ticker, days)`、
`get_monthly_revenue(ticker, months)`、`get_fundamentals_coverage()`。
任意 SQL 可用 `postgres-tw-electronics` MCP。

## 自動更新

| 項目 | 內容 |
|---|---|
| Routine | launchd `com.lulala.fundamentals-sync`, **每日 18:40** → `scripts/fundamentals_sync.py` |
| 估值 | 補近 10 日內尚未抓到的平日; 近 3 日的空結果會重抓 (可能只是尚未公布) |
| 月營收 | 每次重讀最近 3 個月並 upsert (公告期內頁面持續增補) |
| 紀錄 | 每步寫 `ingest_runs` (`valuation_daily` / `monthly_revenue_mops` / `fundamentals_coverage`) |
| 通知 | `claude:inbox` topic=`fundamentals-sync`; 有缺口或失敗時以 🚨 開頭 |
| 監管 | `routine_watchdog` 納管, 交易日漏跑會自動補跑 |
| Log | `~/Library/Logs/fundamentals-sync.log` |

抓取失敗的日子不會寫入 `valuation_fetch_log`, 因此隔天會自動再試, 不需要人工介入。

第二道: Docker 容器 `tw-electronics-scheduler` (`docker/docker-compose.yml`) 每日 19:40 / 19:50 再跑一次
同樣的估值與月營收工作。兩條路徑都是冪等的 (fetch log + upsert), 重複執行不會重抓已有的日子。
容器另外負責新聞 RSS、MOPS 重訊等工作; 要停用個別工作, 在 `docker/.env` 設 `INGEST_DISABLED_JOBS=a,b`。

## 完整度檢查

```bash
.venv/bin/python scripts/fundamentals_db.py     # 印出涵蓋範圍與缺口; 有缺口 exit 1
```

判定規則 (`ingestion/fundamentals_coverage.py`):
- 各市場估值最新日 ≥ 最後一個交易日
- 近 400 日內沒有未抓的平日
- 沒有單日列數低於近期中位數 80% 的日子 (抓取不完整)
- 每月 15 日後, 上月營收已入庫, 且家數達前一月的 90%

## 手動回補

```bash
.venv/bin/python -m ingestion.collectors.valuation --since 2012-01-02   # 可中斷續跑
.venv/bin/python -m ingestion.collectors.mops_revenue --since 2013-01
```

## 尚未涵蓋

季報 (EPS、毛利率、資產負債) 不在這裡; 個股報告的 `## 財務概況` 仍由 `update_financials.py` (yfinance) 產生。
