# 法人流向與新聞的分類標記層

## Context

兩組資料「有收、沒研究」，原因是缺標記，無法分組：

| 資料 | 實測現況 (2026-12-22) | 缺口 |
|---|---|---|
| `institutional_stock` | 742 萬列、77,125 個代號、490 個交易日 | 673 萬列 (91%) 是 6 碼權證；4 碼 2,060 檔只有 30 檔有 `chain` |
| `institutional_chain` | 21 條鏈、10,110 列 | 每條鏈只有 1–3 檔 (手選清單)，`chain_weight` 全為 0，不能代表產業鏈 |
| `news_events` | 33,690 則 (5/18 起)，93% 來自 yahoo_tw，`body` 全空 | 96% 無 `category`；`symbol_affected` 只有 798 則 |
| `news_labels` / `news_labels_session` | 關鍵字版 32,745、Haiku 版 32,643 (10/27 起) | 只有 topic / scope / direction；沒有個股與產業鏈；兩版 topic 一致率 56% |

目標：補上標記，讓之後能直接做「分產業鏈外資流向」與「新聞 × 個股 / 產業鏈」研究。**本次不做量化檢定。**

## 原則

- `trading-timescaledb` 只讀 (專案規則)。新表全部寫在 `tw_electronics` (:5433)，與基本面同一個庫。
- 不動 `institutional_stock.chain` 與 collector 的 `STOCKS` 清單 (nautilus 的 `regime_refit.py`、`institutional_flow_report.py` 還在讀)。
- 不重做 topic / direction：兩版已存在，新表只補「實體」維度。
- 標記用確定性字典比對，不用 LLM：可重跑、可稽核。

## 產出：三張表 (`tw_electronics.public`)

### 1. `symbol_class`：代號對照表 (一列一代號)

| 欄位 | 來源 |
|---|---|
| `symbol`, `name`, `market` | `stock_quote_daily` 最新日 |
| `instrument_type` | 代號規則：4 碼 1–9 開頭 = stock；`00` 開頭 = etf；`02` 開頭 6 碼 = etn；`03`–`08` 開頭 6 碼 = warrant；產業代碼 91 = dr；其餘 = other |
| `industry_code`, `industry_name` | `stock_quote_daily.industry_code` + `scripts/sector_treemap.py` 的 `INDUSTRY_NAMES` (上市 33 類、上櫃 28 類，約 1,945 檔) |
| `report_industry` | `kg.entity.industry` (924 檔、11 個電子板塊) |
| `themes text[]` | `kg.edge` 的 USES_TECH / USES_MATERIAL / SERVES_APPLICATION (例：CoWoS、ABF 載板、AI 伺服器) |
| `legacy_chain` | `institutional_stock.chain` 現有 30 檔，保留對照 |

權證只標 `instrument_type='warrant'`。權證對標的的對照表目前不存在 (`warrant_flow_daily` 已按標的彙總)，不在本次範圍。

### 2. `flow_group_daily`：重算的分組流向

`(date, group_type, group_name)` 為主鍵，`group_type` ∈ `official_industry` / `report_industry` / `theme`。
欄位：`foreign_value`, `trust_value`, `dealer_value`, `total_value` (元 = 股數 × `close_price`)、`stock_count`。
只計 `instrument_type='stock'`，自 2025-01-02 回補。一檔股票可屬多個 theme。

### 3. `news_event_tags`：新聞實體標記

`news_id` 主鍵，`tickers text[]`, `industries text[]`, `themes text[]`, `method`, `tagged_at`。
- 公司名比對：字典 = `stock_quote_daily` 全市場名稱 + `Pilot_Reports` 檔名；長名優先，2 字以下名稱與歧義名進 blocklist。
- 題材比對：`WIKILINKS.md` 實體，ASCII 用邊界比對。
- `industries` 由命中的 `tickers` 經 `symbol_class` 推得。
- 只比對標題 (`body` 全空)。

## 實作

分支：從目前 HEAD 開 `feat/flow-news-labels` (不碰工作區內未提交的 Pilot_Reports 變更)。
計畫檔另存 `docs/plans/2026-12-22-flow-news-labels.md` 並 commit。全程 TDD。

| 檔案 | 內容 |
|---|---|
| `scripts/label_store.py` (新) | 三張表的 DDL 與 upsert；兩個連線 (來源只讀、目的寫入)。DSN 寫法照 `scripts/fundamentals_db.py:21` 與 `scripts/news_pulse.py:337` |
| `scripts/symbol_class_build.py` (新) | 純函數 `classify_instrument(symbol, industry_code)`；組裝並 upsert `symbol_class` |
| `scripts/flow_group_build.py` (新) | 純函數 `aggregate(rows, classes)`；`--since` 回補、預設只補缺日 |
| `scripts/news_entity_tag.py` (新) | 重用 `news_pulse.py` 的 `extract_tickers`、`extract_themes`、`build_ticker_names`、`_ascii_boundary_match`；只處理尚未標記的 `news_events` |
| `scripts/fundamentals_sync.py` (改) | 每日 18:40 的同步尾端依序呼叫上面三支，結果併入既有 inbox 訊息的 warnings |
| `tests/test_symbol_class.py`, `tests/test_flow_group.py`, `tests/test_news_entity_tag.py` (新) | 純函數測試 |
| `docs/fundamentals_data.md`, `CLAUDE.md` (改) | 資料字典加三張表；Scripts 表加三支指令 |

## 驗證

1. `pytest tests/test_symbol_class.py tests/test_flow_group.py tests/test_news_entity_tag.py`：先紅後綠。
2. `symbol_class`：`instrument_type` 各類計數對得上實測 (stock 約 1,800、warrant 約 14,000/日)；`report_industry` 非空 = 924；`legacy_chain` 非空 = 30。
3. `flow_group_daily` 對帳：任一日 `official_industry` 各組 `foreign_value` 加總 = 當日 `institutional_stock` 全部 stock 的 Σ(`foreign_net` × `close_price`)；另抽「半導體業」12/22 與 inbox 外資數字同向。
4. `news_event_tags`：
   - 回收率：現有 798 則 `symbol_affected` 中，被新標記命中同一代號的比例。
   - 精確率：隨機抽 200 則有命中的標題，列出供人工檢視，誤中名稱補進 blocklist 後重跑。
   - 報告標記率 (有 ticker / 有 theme 的則數占比)，不預設門檻。
5. 手動跑一次 `python scripts/fundamentals_sync.py --no-notify`，確認三步都執行且可重跑不重複寫入。

## 不在範圍

- 任何檢定 (流向對後續報酬、新聞事件研究)：標記層上線後另開計畫。
- 權證對標的對照、權證流向併入標的。
- 新聞內文回補、LLM 標註、合併 kw / Haiku 兩版 topic。
