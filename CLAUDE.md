# TW Electronic Device Supply Chain — Project Rules

## Purpose
Equity research coverage of **926 Taiwan-listed electronics companies** (TWSE + OTC) across **11 electronics sectors** — semiconductors, IC packaging & test, IC design, PCB, passive components, semiconductor equipment & materials, and related electronic hardware. Each ticker report maps business overview, supply chain position, and customer/supplier relationships. **Wikilinks `[[...]]` are the core mechanism** — they create a searchable cross-reference graph across all tickers (e.g., find every company serving `[[Apple]]` or participating in `[[矽光子]]` supply chain).

This project pairs with two sibling systems on the same machine:
- `trading-timescaledb` (Docker, populated by `/Users/lulala/Documents/coding/database/` `tmf-*` stack) — authoritative Taiwan market-data source: ticks, trades, 三大法人 institutional flow, OFI, options IV. **Read-only from this platform.** Any TWSE data gap is fixed in that repo, not here.
- `knowledge_manager-*` Docker stack (FalkorDB :6381 + pgvector Postgres :5433). The electronics supply-chain graph lives in the dedicated Postgres DB `tw_electronics`, schema `kg` (typed edges built from the reports by `scripts/kg_build.py`). The Graphiti graph in FalkorDB holds the personal Obsidian vault only (`group_id="default"`); there is no `tw-electronics` Graphiti group.
  - **基本面也在 `tw_electronics`**: `valuation_daily` (全市場日頻本益比/淨值比/殖利率, 2012 起) 與 `monthly_revenue` view (月營收 + point-in-time `available_date`, 2013 起)。每日 18:40 由 `com.lulala.fundamentals-sync` 自動更新。**需要這些數字時從這裡讀 (`scripts/fundamentals_db.py` 或 MCP `get_valuation_history` / `get_monthly_revenue`), 不要重抓 TWSE / MOPS。** 資料字典: `docs/fundamentals_data.md`。

---

## 分析框架 — 看科技股 / TW 供應鏈分析的核心提問

科技股的存在不是為了維持現狀，而是為了**打破現狀**。任何 thesis 都應先回答這五個問題：

1. **這個變化從哪裡開始？**
2. **誰的成本被降低？**
3. **誰的利潤被壓縮？**
4. **誰的價值鏈位置被重估？**
5. **誰只是短期受惠？誰才是真正拿走大部分增量利潤的人？**

### Product cycle 同步帶動的六層變化

一個產品週期啟動時，**同時**觸發：(1) 終端需求變化、(2) 供應鏈重新排序、(3) 零組件價值重估、(4) 產能瓶頸轉移、(5) 庫存拉貨節奏、(6) 客戶份額轉移 → 市場預期重新定價。寫任何 deep-dive 都要分這六層解構，不能只談需求。

### TW 公司分析必問（供應鏈角色）

TW 股大多是供應鏈玩家，**不直接面對終端消費者**。每家公司逐一回答：

- 在供應鏈裡的位置有沒有變好？
- 原本設計的供應鏈架構是否會改變？
- 跟著產業成長 vs 正在拿別人的 share？
- 受惠於產品週期 vs 剛好站在這一輪拉貨的某個節點？
- 結構性成長 vs 庫存週期幻覺？

### Long/Short pairing — 同一個變化同時創造贏家與輸家

科技股非常適合 long/short equity，因為**同一個變化必然伴隨對稱輸家**：

- 一家公司拿 share → 另一家掉 share
- 新規格被採用 → 舊規格供應商邊緣化
- 一個環節成瓶頸 → 另一個環節 commoditize

每個 long thesis 都要問：**對應的 short candidate 是誰？** Deep-dive 報告應在風險段落明示「誰會被擠壓」，不能只談受惠者。

### Channel check 資訊加權系統

聽到資訊**不要直接下結論** — 重點是判斷該給多少權重。每個訊號問四個問題：

1. **第幾手資訊？**
   - 供應商談自己 client：有參考價值
   - 供應商談 competitor：打折處理（聽來的，夾雜立場）
2. **這個人在產業裡看得到什麼？**
   - 業務看訂單、採購看價格、工程師看技術瓶頸、財務看數字、管理層看策略方向
   - **每人都可能講真話，但都只看到局部真相**；認真的分析要把局部真相拼成全局
3. **他為什麼要告訴我？**
   - 建立關係 / 影響市場預期 / 測風向 / 證明自己知道很多
   - 資訊不是免費的，**誘因結構決定資訊品質**
4. **他的 track record 如何？**
   - 資訊源本身需要被打分數，分數隨時間與互動調整

### Channel check 的三個層次

- **Expert network**：防守策略 — 避免「你不知道市場上其他人已經知道什麼」。Value add 已下降但仍要做。
- **內線親友**：藝術 — 知道什麼資訊有意義、去蕪存菁、維持健康長期關係。
- **最進階**：讓自己變成產業 key node，資訊主動流向你，甚至反過來影響公司決策（投資人是少數有機會對產業形成全局觀的人）。

### 寫 deep-dive 報告時的具體要求

每份產業 deep-dive / 個股分析應：

- 明示「變化從哪裡開始」（catalyst origin），不能只寫「最近上漲」
- 列出贏家與輸家**對偶名單**（誰受惠 → 對偶誰被擠壓）
- 區分**結構性 vs 庫存週期**驅動
- Channel check 資料引用必標 confidence marker（IR/法說會 vs 媒體 vs 推測），並寫明「為什麼這個 source 該被信」
- 對任何 share gain 主張，**列出對偶 short candidate**（即使本報告只 long 一方）

---

## Golden Rules

### 0. 量化主張必先驗證 (Quant Claim Verification)
任何含「σ」「罕見」「極端」「outlier」「percentile」「最大/最高/最低」之類分布性形容詞的主張，**寫入報告前必須先跑** `scripts/verify_flow_zscore.py`，並把輸出貼入該報告的 *Verification log* 區段。沒有驗證 → 不可使用該形容詞。詳見 `docs/quant_claim_verification.md`。

> 起源: 2026-04-29 一份分析將 −1,386 億 3-day 外資外流誤稱「3σ 罕見」，實測 z=−1.04σ (17.2 percentile)。此後此類措辭一律先驗證。

### 1. Wikilinks Must Be Specific Proper Nouns (MOST IMPORTANT RULE)
Every `[[wikilink]]` MUST resolve to a **specific, searchable proper noun**: a company name, product name, named technology, named material, or named process. Generic category words must NEVER be wikilinked.

**Three categories of wikilinks** — all equally important:

**A. Companies:** `[[台積電]]`, `[[Apple]]`, `[[Bosch]]`
**B. Named Technologies & Products:** `[[CoWoS]]`, `[[HBM]]`, `[[矽光子]]`, `[[VCSEL]]`, `[[MLCC]]`, `[[ABF 載板]]`, `[[EUV]]`
**C. Named Materials & Chemicals:** `[[光阻液]]`, `[[研磨液]]`, `[[超純水]]`, `[[氦氣]]`, `[[氖氣]]`, `[[鈦酸鋇]]`, `[[聚醯亞胺]]`

The purpose: a user searching `[[CoWoS]]` should find every company involved in CoWoS packaging. Searching `[[光阻液]]` should find every supplier and consumer of photoresist. **If a technology, product, or material is specific enough to be a meaningful search term, it MUST be wikilinked.**

**Examples of technology/material wikilinks to ALWAYS include when mentioned:**

| Category | Must-wikilink examples |
|---|---|
| Packaging | `[[CoWoS]]`, `[[InFO]]`, `[[FOPLP]]`, `[[CPO]]`, `[[HBM]]`, `[[2.5D 封裝]]`, `[[3D 封裝]]` |
| Photonics | `[[矽光子]]`, `[[EML]]`, `[[VCSEL]]`, `[[光收發模組]]`, `[[CPO]]` |
| Processes | `[[EUV]]`, `[[蝕刻]]`, `[[CVD]]`, `[[PVD]]`, `[[CMP]]`, `[[微影]]`, `[[磊晶]]` |
| Materials | `[[光阻液]]`, `[[研磨液]]`, `[[超純水]]`, `[[ABF]]`, `[[BT 樹脂]]`, `[[銅箔]]`, `[[玻纖布]]` |
| Substrates | `[[ABF 載板]]`, `[[BT 載板]]`, `[[矽晶圓]]`, `[[碳化矽]]`, `[[氮化鎵]]`, `[[磷化銦]]` |
| Components | `[[MLCC]]`, `[[MOSFET]]`, `[[IGBT]]`, `[[導線架]]`, `[[探針卡]]` |
| Applications | `[[AI 伺服器]]`, `[[電動車]]`, `[[5G]]`, `[[低軌衛星]]`, `[[資料中心]]` |

**Generic terms are allowed and encouraged as plain-text context/labels** before the specific names — they help the reader understand what the proper nouns refer to. Just don't wrap them in `[[...]]`.

| WRONG | RIGHT |
|---|---|
| `[[國際農藥原廠]]` | 國際農藥原廠如 [[Syngenta]]、[[Bayer CropScience]] |
| `[[跨國農化公司]]` | 跨國農化公司如 [[BASF]]、[[Corteva]] |
| `[[電信營運商]]` | 電信營運商如 [[中華電信]]、[[台灣大哥大]]、[[遠傳電信]] |
| `[[北美大型車廠]]` | 北美車廠如 [[Tesla]]、[[Ford]]、[[GM]] |

**Banned in wikilinks** — generic words like: 大廠, 供應商, 客戶, 廠商, 原廠, 經銷商, 製造商, 業者, 企業, 公司 (when used as category labels, not part of a proper noun)

**When specific names are genuinely unobtainable** (NDA-protected, private companies): use the generic descriptive phrase as plain text without wikilink brackets.

### 2. Ticker-Company Identity Must Match (CRITICAL — DATA INTEGRITY)
Before writing ANY enrichment content for a ticker, you MUST verify that the **company name in the filename** matches the company you researched. A ticker number can map to a completely different company than what you assume.

**Mandatory verification step:**
1. Read the actual filename: `XXXX_公司名.md`
2. Confirm your research is about **that exact company name**, not a similarly-named or better-known company with a different ticker
3. If web search returns a different company for the ticker number, **trust the filename** — the filename is ground truth

| WRONG (assumed) | RIGHT (from filename) |
|---|---|
| 6735 = 英特磊 (actually 4971) | 6735 = **美達科技** |
| 6787 = 萬潤科技 (actually 6187) | 6787 = **晶瑞光** |
| 6826 = 家登精密 (actually 3680) | 6826 = **和淞** |
| 6877 = 揚明光學 (actually 6877 was renamed) | 6877 = **鏵友益** |

**Never inject content about Company A into Company B's file.** This silently corrupts the database and is the single most damaging error possible.

### 3. Research Quality Never Degrades
The 100th ticker must receive the same deep research as the 1st. Search strategies:
- `[Ticker] 法說會` (investor conference)
- `[Ticker] 年報 主要客戶` (annual report customers)
- `[Ticker] 供應商 供應鏈` (supply chain)
- `[Company Name] supplier customer`
- Company IR pages and MOPS filings

**Never guess. Never fill generically to save time. If unsure, research more.**

### 4. Minimum 8 Proper-Noun Wikilinks Per File
Each enriched report must contain at least 8 wikilinks, and every one must pass the "specific proper noun" rule above.

### 5. Financial Tables Are Sacred
Never modify, delete, or regenerate the `## 財務概況` section or any financial tables.

### 6. All Content in Traditional Chinese
Business descriptions must be professional Traditional Chinese. Remove all original English text completely.

### 7. No Placeholders in Final Output
These strings must never appear in a completed report:
- `*(待 AI 補充)*` / `*(待 [[AI]] 補充)*`
- `(待更新)`
- `(基於嚴格實名制，因未查獲確切客戶全名而予省略)`

### 8. Metadata Must Be Complete
Every report must have these fields populated (no placeholders):
```
**板塊:** [Sector in English]
**產業:** [Industry in English]
**市值:** [number] 百萬台幣
**企業價值:** [number] 百萬台幣
```
Use `N/A 百萬台幣` for Enterprise Value only when fundamentally unavailable (e.g., banks).

### 9. Supply Chain Must Be Segmented
Break down by business segment or category — never cram into single lines:
```markdown
**上游 (原料與設備):**
- **晶圓代工:** [[台積電]], [[聯電]]
- **封裝基板:** 基板廠如 [[欣興]], [[南亞電路板]]

**中游:**
- **IC 封測:** **公司名** (封裝與測試服務)

**下游 (終端應用):**
- **AI 伺服器:** [[NVIDIA]], [[Supermicro]]
- **消費電子:** [[Apple]], [[Samsung]]
```

### 10. Customers & Suppliers Must Use Specific Names
Break down by business segment with generic context labels followed by specific wikilinked names. Same rules as above apply.

---

## File Structure

### Report Format
```
Pilot_Reports/{Industry}/{Ticker}_{ChineseName}.md
```
- Filename: `XXXX_中文名.md` (4-digit ticker + Chinese company name)
- 11 electronics sector folders (Semiconductors, Semiconductor Equipment & Materials, Electronic Components, Computer Hardware, Communication Equipment, Consumer Electronics, Electronics & Computer Distribution, Electrical Equipment & Parts, Specialty Industrial Machinery, Software - Infrastructure, Scientific & Technical Instruments)

### Report Sections (in order)
1. `# {Ticker} - [[{Company Name}]]` — Title with wikilinked company name
2. `## 業務簡介` — Metadata block + Traditional Chinese business description
3. `## 供應鏈位置` — Segmented upstream/midstream/downstream
4. `## 主要客戶及供應商` — Specific names by segment
5. `## 財務概況` — Financial tables (DO NOT TOUCH)

---

## Units & Formatting
- All monetary values: **百萬台幣** (Million NTD)
- Margins: percentage with `%`
- Wikilinks: `[[entity]]` — no bold inside brackets
- UTF-8 encoding for all file operations

---

## Tools & Skills

### Scripts
| Script | Command | Purpose |
|---|---|---|
| Add Ticker | `python scripts/add_ticker.py <ticker> <name>` | Generate new report with financials |
| Update Financials | `python scripts/update_financials.py [scope]` | Refresh financial tables (3yr annual + 4Q) |
| Update Enrichment | `python scripts/update_enrichment.py --data <json> [scope]` | Update desc/supply chain/customers |
| Audit | `python scripts/audit_batch.py <batch> -v` | Quality check (single batch) |
| Audit All | `python scripts/audit_batch.py --all -v` | Quality check (all completed batches) |
| Wikilink Index | `python scripts/build_wikilink_index.py` | Rebuild WIKILINKS.md from all reports |
| Update Valuation | `python scripts/update_valuation.py [scope]` | Refresh 估值指標 only (fast, no financials) |
| Discover | `python scripts/discover.py "<buzzword>" [--smart] [--apply]` | Reverse search: find companies by buzzword |
| Thematic Screens | `python scripts/build_themes.py` | Generate themes/ supply chain maps |
| Supply-chain Edges | `python scripts/kg_build.py [--dry-run] [scope]` | Reports → typed edges (供應商/客戶/競爭/技術/材料/應用) in Postgres `tw_electronics.kg`; needs `KG_DSN` |
| Fundamentals Sync | `python scripts/fundamentals_sync.py [--no-notify]` | 估值 + 月營收寫入 `tw_electronics` 並檢查完整度 (launchd 每日 18:40) |
| Fundamentals Coverage | `python scripts/fundamentals_db.py` | 印出基本面資料涵蓋範圍與缺口 |
| Symbol Class | `python scripts/symbol_class_build.py` | 代號 → 商品類型 / 官方產業 / 報告板塊 / 題材, 寫入 `tw_electronics.symbol_class` |
| Grouped Flow | `python scripts/flow_group_build.py [--rebuild]` | 法人流向依產業 / 板塊 / 題材加總 (元) → `flow_group_daily` |
| News Entity Tags | `python scripts/news_entity_tag.py [--retag\|--sample N]` | 新聞標題 → 個股 / 產業 / 題材 → `news_event_tags` |

### Scope Syntax (shared across all scripts)
```
<ticker>                    # Single ticker:  2330
<ticker> <ticker> ...       # Multiple:       2330 2317 3034
--batch <num>               # By batch:       --batch 101
--sector <name>             # By sector:      --sector Semiconductors
(no args)                   # ALL tickers
```

### Slash Commands
| Command | What it does |
|---|---|
| `/add-ticker 2330 台積電` | Generate .md + fetch financials + research & enrich |
| `/update-financials 2330` | Refresh 財務概況 from yfinance (preserves enrichment) |
| `/update-valuation 2330` | Refresh 估值指標 only — fast, no financial tables |
| `/update-enrichment 2330` | Re-research & update 業務簡介/供應鏈/客戶 (preserves financials) |
| `/discover 液冷散熱` | Reverse search: buzzword → related companies + web research fallback |

### Research Queries (per ticker)
- `[Ticker] 法說會` — investor conference transcripts
- `[Ticker] 年報 主要客戶` — annual report customer disclosures
- `[Ticker] 供應商 供應鏈` — supply chain information
- `[Company Name] supplier customer` — English-language sources
- Company IR pages, MOPS filings, industry reports

### Batch Progress
- **Batch definitions & progress**: `task.md`
- **Batch status**: `[x]` = completed, `[ ]` = pending
