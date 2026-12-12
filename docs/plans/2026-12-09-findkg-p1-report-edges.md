# FinDKG P1 — 926 份報告 → 有型別、有時間的供應鏈邊

## Context

`analysis/findkg_gap_analysis_20261030.md` 的結論：我們的研究圖「關係很深、但沒有型別也沒有時間軸」。926 份 `Pilot_Reports` 的邊只隱含在段落位置 (上游/下游/客戶/競爭)，無法查「誰供給誰」，也無法支撐 P3 的「題材升溫 → 沿供應鏈找受惠者與被擠壓者」。

P1 是整條路線最便宜的一步：**零 LLM**，純解析既有分段，產出 (公司, 關係, 實體, 時間) 邊表。P2 (新聞四元組)、P3 (中心性+傳導)、P4 (驗證) 各自之後另開計畫。

**已定案 (2026-12-09)：**
- 範圍：只做 P1
- Schema：6 種關係；「屬於族群」改為公司節點屬性
- 儲存：Postgres `tw_electronics` (:5433)
- MOPS 歷史回補：平行另開計畫 (屬 database repo，不在本計畫)

**今日實測現況：**
- 報告 926 份；上游段 2,148 行、`### 主要客戶` 1,779 段、segment bullet 8,703 行、競爭對手約 146 檔
- 格式有新舊兩種：舊 `**上游:** 行內文字`、新 `**上游 (…):**` + `- **分段:** …` bullets；另有全形 `（）：` 變體
- 報告 git 歷史只有 39 個 commit (多數集中 2026-03) → 時間粒度粗
- 工作樹有 1,635 個未 commit 修改 (多為估值刷新) → 不可碰、不可順手 commit
- **阻塞：Docker VM 磁碟 63G 100% 滿**，:5433 Postgres 拒絕連線 (`could not write init file`)。主要佔用：`database_redis_data` volume 30GB、容器可寫層 19GB (tmf-* 每個約 1GB)。trading-timescaledb 在 host 掛載碟，不受影響

## 步驟 0 — 解除 Docker 磁碟阻塞 (需你決定，我不自行刪除)

建議順序 (由無損到有損)：
1. Docker Desktop → Settings → Resources → Disk limit 63G → 96G (host 尚有 134G 可用)；無損
2. `docker builder prune` 回收 build cache 約 1.4GB；無損
3. 查 `database_redis_data` 為何 30GB (trading-redis 現為 replica，疑似 AOF/RDB 累積)；另案處理，不在本計畫動手

驗收：`mcp__postgres-tw-electronics__get_schema_info` 能連上。
在這之前步驟 1–3 (純解析 + 測試) 不依賴 DB，可先做。

## 關係 schema

| 關係 | 觸發條件 |
|---|---|
| `SUPPLIED_BY` | 公司類 wikilink 出現在 上游段 或 `### 主要供應商*` |
| `SELLS_TO` | 公司類 wikilink 出現在 下游段 或 `### 主要客戶` |
| `COMPETES_WITH` | 公司類 wikilink 出現在 `### 競爭對手` 或標籤含「競爭」的 bullet (覆蓋所在 H3) |
| `USES_TECH` | wikilink 分類為 technology (任何段落) |
| `USES_MATERIAL` | wikilink 分類為 material (任何段落) |
| `SERVES_APPLICATION` | wikilink 分類為 application (任何段落) |

不產生邊：業務簡介/中游/角色 段的公司類 wikilink (方向不明，只計入統計)；`### 分析更新` 區塊；`## 財務概況` 之後；指向自己的連結。

實體類型：`company_tw` (名稱對得到檔名 ticker)、`company_unresolved` (CJK 但對不到 ticker，例如地名 `[[高雄]]`，列入待審清單，不自動修)、`company_intl`、`technology`、`material`、`application`。公司節點帶 `industry` 屬性 (來自資料夾名)。

## 時間欄位 (誠實標示)

- `first_seen`：該證據行在 `git blame HEAD` 的 author date；行尚未 commit 則用執行日。這是**「我們何時寫下」**，不是關係何時成立，欄位名不叫 valid_from
- `last_seen`：最近一次 build 仍抽到的日期
- `invalidated_at`：某次 build 起不再出現的日期 (不刪列)

之後每次重跑 build 就是一張快照，時間軸由此往前累積。

## 實作

沿用 `scripts/` 平鋪慣例與 `tests/conftest.py` 的 `from scripts.X import` 模式。

**新檔：**
- `scripts/kg_extract.py` — 純函式，無 I/O 依賴。`extract_edges(text, ticker, name) -> list[Edge]`：逐行狀態機追蹤 H2 / 粗體上中下游標籤 / H3 / bullet 分段標籤，容忍半形與全形標點。`Edge` = (src_ticker, relation, dst_name, dst_type, context, segment, line_no, evidence)
- `scripts/kg_store.py` — DDL 與同步。`diff_snapshot(active, extracted) -> (add, touch, invalidate)` 為純函式；`sync()` 在單一 transaction 內套用。DSN 讀環境變數 `KG_DSN` (憑證取自現有 MCP 設定，不寫死在程式)
- `scripts/kg_build.py` — CLI。沿用 `utils.parse_scope_args` 的 scope 語法；`--dry-run` 只印統計不寫 DB
- `tests/test_kg_extract.py`、`tests/test_kg_store.py`

**重用 (不重寫)：**
- `scripts/utils.py`：`find_ticker_files` (:23)、`get_ticker_from_filename` (:46)、`parse_scope_args` (:84)、`WIKILINK_ALIASES` (:120，抽取時做別名正規化，不改報告檔)、`classify_wikilink` (:235)

**資料表 (schema `kg`)：**
- `kg.entity(entity_id, name UNIQUE, etype CHECK, ticker, industry)`
- `kg.edge(edge_id, src_ticker, relation CHECK 6 種, dst_entity_id FK, contexts text[], segments text[], evidence, source_file, first_seen, last_seen, invalidated_at, UNIQUE(src_ticker, relation, dst_entity_id))` — 同一對在 下游 與 主要客戶 重複出現時合併為一條
- `kg.build_run(run_id, ran_at, git_head, files, edges_total, added, invalidated, unresolved)`
- view `kg.v_edge_active` (`invalidated_at IS NULL`)

**安全閥：** 全量 build 抽到的邊數若低於上次的 80%，中止且不做任何 invalidate (防解析器壞掉造成整批失效)。局部 scope 的 build 只 invalidate 該 scope 內的邊。

**文件：**
- 計畫存 `docs/plans/2026-12-09-findkg-p1-report-edges.md` 並 commit (全域 CLAUDE.md 規定)
- 專案 `CLAUDE.md`：Scripts 表加 `kg_build.py`；更正過時敘述 (FalkorDB 實為 :6381、`tw-electronics` Graphiti group 不存在)
- 更新 memory `project_findkg_kickoff.md` 記錄四個決定

## 執行順序 (TDD)

1. 開分支 `feat/findkg-p1-report-edges`；只 stage 自己的檔案
2. RED→GREEN `test_kg_extract.py`，案例：舊行內格式、新分段格式、全形標點、主要供應商 H3 內的「競爭同業」bullet、財務段忽略、自連結略過、別名正規化、技術/材料/應用分型、`分析更新` 略過
3. RED→GREEN `test_kg_store.py`：`diff_snapshot` 的 新增 / 續見 / 失效 / 80% 安全閥
4. `kg_build.py --dry-run` 跑全量，檢視統計與零邊檔案清單，回頭補解析器漏掉的格式變體 (每個變體先加測試)
5. 步驟 0 完成後：建表 → 全量 build → 驗證
6. 文件、commit、push (裸 `git push`，pushdefault=personal)、PR

## 驗證

- `.venv/bin/python -m pytest tests/test_kg_extract.py tests/test_kg_store.py -v` 全綠
- `--dry-run` 輸出：解析 926 檔；各關係邊數；零邊檔案數 (預期接近 0，逐一看原因)；`company_unresolved` 清單
- 人工比對 3 檔 (3711 舊格式、2345 新格式、2330) 的邊與報告原文一致
- 反查對帳：`USES_TECH → CoWoS` 的公司數 = `grep -l '\[\[CoWoS\]\]'` 檔案數 (扣掉只出現在排除區塊者)；`SELLS_TO → Apple` 抽樣 10 筆回原文確認確實是客戶
- 冪等：立刻重跑一次，`added=0, invalidated=0`
- 用 `mcp__postgres-tw-electronics__query_database` 查 `kg.v_edge_active` 確認落地

## 不在本計畫

- MOPS 重訊歷史回補 → database repo 另開計畫 (本計畫核准後接著寫)
- P2–P5、launchd routine (報告更新頻率低，P1 以手動重跑為準)
- 修正報告內的 wikilink 品質問題 (只列清單)

## 執行結果 (2026-12-09)

- 924 個 ticker 檔 → **6,859 條邊**：SELLS_TO 3,200 / SUPPLIED_BY 1,755 / USES_TECH 866 / SERVES_APPLICATION 454 / COMPETES_WITH 362 / USES_MATERIAL 222；實體 2,282 個
- 實際遇到四種格式 (計畫只預期兩種)：行內 `**上游:**`、分段 bullet、上中下游本身寫成 bullet、`- **主要客戶:**` 父 bullet 帶巢狀子項。後兩種各先加測試再補解析
- 驗證：35 個測試全綠；CoWoS 邊 33 = grep 檔案數 33；重跑 `+0 / 6859 still seen / 0 invalidated`；`first_seen` 分布 2026-02 1,207、2026-03 5,496、05 73、06 83
- 4,255 個公司提及因無方向語境 (業務簡介 3,700、中游 429 等) 未產生邊

**已知限制 (未處理，僅記錄)：**
- 位置啟發式不分直接/間接：「透過 [[LG Innotek]] 間接供貨 [[Apple]]」兩者都算 SELLS_TO；客戶行裡順帶提到的同業也會被算成客戶
- `company_unresolved` 477 個名稱 / 1,246 條邊：一部分是全名沒對到 ticker (聯華電子、光寶科技、友達光電)，一部分是違反 Rule 1 的泛稱 wikilink (半導體、伺服器、網通)；查詢時可用 `dst_type` 過濾
- `utils.TECH_TERMS` 比 `build_wikilink_index.py` 的清單短，[[微影]]、[[蝕刻]]、[[磊晶]] 目前被當成公司
- 資料問題：`Pilot_Reports/Computer Hardware/` 有兩個 3046 檔 (其一檔名亂碼)、`洋華_3622.md` 檔名順序顛倒 → 這 2 檔未被涵蓋 (926 → 924)
- 6198 瑞築、3150 鈺寶-創 全檔只有 1 個 wikilink，零邊
