"""Tests for scripts/kg_extract.py — report text -> typed supply-chain edges."""
from scripts.kg_extract import extract_edges

TICKERS = {"台積電": "2330", "聯電": "2303", "力成": "6239", "矽品": "2325"}

OLD_FORMAT = """# 3711 - [[日月光投控]]投控

## 業務簡介
**板塊:** Technology
**產業:** Semiconductors

[[日月光投控]]投控總部位於台灣[[高雄]]，[[CoWoS]] 技術領先，為 [[Cisco]] 的對手。

## 供應鏈位置
**角色:** 全球最大封測廠。
**上游:** 晶圓代工廠 ([[台積電]]、[[UMC]]等)。
**下游:** 系統廠 ([[Apple]], [[Dell]] 等)。

## 主要客戶及供應商
### 主要客戶
- **ATM (封測):** [[Apple]] (最大客戶), [[Qualcomm]]。

### 競爭對手
- **封測:** Amkor (美), [[力成]]。

## 財務概況 (單位: 百萬台幣, 只有 Margin 為 %)
| x | [[NVIDIA]] |
"""

NEW_FORMAT = """# 2345 - 智邦

## 業務簡介
智邦採用 [[SONiC]]，服務 [[AI 伺服器]] 聚落。

## 供應鏈位置
**上游 (網通晶片與關鍵元件):**
- **交換器晶片:** [[Broadcom]] (Tomahawk)、[[NVIDIA]]
- **基板:** [[銅箔]] 與 [[ABF 載板]]

**中游 (白牌交換器 JDM):**
- **資料中心交換器:** **智邦** 對標 [[Arista]]

**下游（雲端資料中心）：**
- **Hyperscalers：** [[Amazon]] (AWS)、[[Meta]]

## 主要客戶及供應商
### 主要客戶
- **雲端巨頭 (CSP):** [[Amazon]] (AWS)

### 主要供應商 / 合作夥伴
- **交換器晶片:** [[Broadcom]]
- **競爭同業:** [[Edgecore]]

### 分析更新：2026-06-18 (某題材)
- **觀察:** [[Tesla]] 可能導入

## 財務概況
"""


def rel(edges, relation):
    return {e.dst_name for e in edges if e.relation == relation}


def old():
    return extract_edges(OLD_FORMAT, "3711", "日月光投控", TICKERS)


def new():
    return extract_edges(NEW_FORMAT, "2345", "智邦", TICKERS)


def test_old_inline_upstream_becomes_supplied_by():
    assert rel(old(), "SUPPLIED_BY") == {"台積電", "聯電"}


def test_alias_is_canonicalised():
    assert "UMC" not in {e.dst_name for e in old()}


def test_downstream_and_customer_section_become_sells_to():
    assert rel(old(), "SELLS_TO") == {"Apple", "Dell", "Qualcomm"}


def test_competitor_section_becomes_competes_with():
    assert rel(old(), "COMPETES_WITH") == {"力成"}


def test_technology_link_typed_anywhere():
    edges = old()
    assert rel(edges, "USES_TECH") == {"CoWoS"}
    assert [e.context for e in edges if e.dst_name == "CoWoS"] == ["description"]


def test_company_links_in_description_produce_no_edge():
    names = {e.dst_name for e in old()}
    assert "Cisco" not in names and "高雄" not in names


def test_self_link_is_skipped():
    assert "日月光投控" not in {e.dst_name for e in old()}


def test_financial_section_is_ignored():
    assert "NVIDIA" not in {e.dst_name for e in old()}


def test_src_ticker_and_evidence_recorded():
    e = next(e for e in old() if e.dst_name == "Qualcomm")
    assert e.src_ticker == "3711"
    assert e.segment == "ATM (封測)"
    assert "[[Qualcomm]]" in e.evidence
    assert OLD_FORMAT.splitlines()[e.line_no - 1] == e.evidence


def test_dst_type_resolution():
    types = {e.dst_name: e.dst_type for e in old()}
    assert types["台積電"] == "company_tw"
    assert types["Apple"] == "company_intl"
    assert types["CoWoS"] == "technology"


def test_unlisted_cjk_company_is_unresolved():
    text = "# 1 - X\n## 供應鏈位置\n**上游:** [[某某材料]]\n## 財務概況\n"
    (e,) = extract_edges(text, "0001", "X", TICKERS)
    assert e.dst_type == "company_unresolved"


def test_new_segmented_upstream_bullets():
    edges = new()
    assert rel(edges, "SUPPLIED_BY") == {"Broadcom", "NVIDIA"}
    e = next(e for e in edges if e.dst_name == "NVIDIA")
    assert (e.context, e.segment) == ("upstream", "交換器晶片")


def test_material_and_application_typed():
    edges = new()
    assert rel(edges, "USES_MATERIAL") == {"銅箔"}
    assert rel(edges, "SERVES_APPLICATION") == {"AI 伺服器"}
    assert "ABF 載板" in rel(edges, "USES_TECH")


def test_midstream_company_links_produce_no_edge():
    assert "Arista" not in {e.dst_name for e in new()}


def test_fullwidth_punctuation_downstream():
    edges = new()
    assert rel(edges, "SELLS_TO") == {"Amazon", "Meta"}
    e = next(e for e in edges if e.dst_name == "Meta")
    assert e.segment == "Hyperscalers"


def test_competitor_bullet_overrides_supplier_heading():
    edges = new()
    assert rel(edges, "COMPETES_WITH") == {"Edgecore"}
    assert "Edgecore" not in rel(edges, "SUPPLIED_BY")


def test_analysis_update_block_is_skipped():
    assert "Tesla" not in {e.dst_name for e in new()}


def test_same_link_in_two_contexts_yields_both_contexts():
    ctx = {e.context for e in new() if e.dst_name == "Amazon"}
    assert ctx == {"downstream", "customers"}


def test_repeated_link_in_same_context_and_segment_deduplicated():
    text = (
        "# 1 - X\n## 供應鏈位置\n**上游:**\n"
        "- **晶圓:** [[台積電]] 與 [[台積電]]\n## 財務概況\n"
    )
    assert len(extract_edges(text, "0001", "X", TICKERS)) == 1


BULLET_STREAM = """# 9999 - X

## 供應鏈位置
*   **上游 (原料):**
    *   **晶圓代工:** [[台積電]]
*   **中游 (本體):** X 對標 [[Arista]]
- **下游:** [[Dell]]
    - **車用:** [[Tesla]]

## 財務概況
"""


def test_stream_label_written_as_bullet_sets_context_for_nested_bullets():
    edges = extract_edges(BULLET_STREAM, "9999", "X", TICKERS)
    assert rel(edges, "SUPPLIED_BY") == {"台積電"}
    assert rel(edges, "SELLS_TO") == {"Dell", "Tesla"}
    e = next(e for e in edges if e.dst_name == "台積電")
    assert (e.context, e.segment) == ("upstream", "晶圓代工")


def test_stream_bullet_label_is_not_recorded_as_segment():
    edges = extract_edges(BULLET_STREAM, "9999", "X", TICKERS)
    assert next(e for e in edges if e.dst_name == "Dell").segment is None


def test_malformed_nested_wikilink_yields_inner_name():
    text = "# 1 - X\n## 業務簡介\n主攻 [[AI[[資料中心]] 市場\n## 財務概況\n"
    (e,) = extract_edges(text, "0001", "X", TICKERS)
    assert e.dst_name == "資料中心"


NESTED_PARENT = """# 9999 - X

## 主要客戶及供應商
- **主要客戶**：
    - **汽車領域**：[[Tesla]]
*   **主要供應商:**
    *   **晶片:** [[NVIDIA]]
- **其他:** [[Dell]]

## 財務概況
"""


def test_parent_bullet_label_gives_context_to_nested_bullets():
    edges = extract_edges(NESTED_PARENT, "9999", "X", TICKERS)
    assert rel(edges, "SELLS_TO") == {"Tesla"}
    assert rel(edges, "SUPPLIED_BY") == {"NVIDIA"}
    assert next(e for e in edges if e.dst_name == "Tesla").segment == "汽車領域"


def test_parent_bullet_context_ends_at_next_top_level_bullet():
    edges = extract_edges(NESTED_PARENT, "9999", "X", TICKERS)
    assert "Dell" not in {e.dst_name for e in edges}
