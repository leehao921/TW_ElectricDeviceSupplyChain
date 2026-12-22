"""news_event_tags: deterministic headline → tickers / industries / themes (no live DB)."""
import scripts.news_entity_tag as nt

CLASSES = {
    "2330": {"name": "台積電", "instrument_type": "stock", "industry_name": "半導體業"},
    "2454": {"name": "聯發科", "instrument_type": "stock", "industry_name": "半導體業"},
    "1459": {"name": "聯發", "instrument_type": "stock", "industry_name": "紡織纖維"},
    "4958": {"name": "臻鼎-KY", "instrument_type": "stock", "industry_name": "電子零組件"},
    "2371": {"name": "大同", "instrument_type": "stock", "industry_name": "電機機械"},
    "0050": {"name": "元大台灣50", "instrument_type": "etf", "industry_name": None},
    "3037": {"name": "欣興", "instrument_type": "stock", "industry_name": "電子零組件"},
}
NAMES = nt.build_name_map(CLASSES)
VOCAB = {"CoWoS", "AI", "矽光子"}


def tag(h):
    return nt.tag_headline(h, NAMES, VOCAB, CLASSES)


def test_company_name_in_headline_gives_ticker_and_industry():
    t = tag("台積電法說報喜 外資喊買")
    assert t["tickers"] == ["2330"] and t["industries"] == ["半導體業"]


def test_longer_name_wins_over_its_substring():
    assert tag("聯發科天璣晶片出貨創高")["tickers"] == ["2454"]


def test_ky_suffix_is_optional_in_headlines():
    assert tag("臻鼎擴產 泰國廠明年量產")["tickers"] == ["4958"]


def test_blocklisted_common_word_names_never_match():
    assert tag("兩岸大同小異 學者這樣看")["tickers"] == []


def test_only_common_stocks_enter_the_name_map():
    assert "元大台灣50" not in NAMES


def test_explicit_code_in_brackets_is_accepted_when_known():
    assert tag("《半導體》某廠(3037)遇跌停")["tickers"] == ["3037"]
    assert tag("去年(2024)營收成長")["tickers"] == []


def test_themes_use_ascii_boundaries():
    assert tag("CoWoS 產能吃緊，矽光子接棒")["themes"] == ["CoWoS", "矽光子"]
    assert tag("FAIRCHILD 併購案")["themes"] == []


def test_several_companies_sorted_and_industries_deduplicated():
    t = tag("欣興、台積電、聯發科同步走弱")
    assert t["tickers"] == ["2330", "2454", "3037"]
    assert t["industries"] == ["半導體業", "電子零組件"]


REVIEW = {
    "5007": {"name": "三星", "instrument_type": "stock", "industry_name": "鋼鐵"},
    "1303": {"name": "南亞", "instrument_type": "stock", "industry_name": "塑膠"},
    "4923": {"name": "力士", "instrument_type": "stock", "industry_name": "半導體業"},
    "4763": {"name": "材料*-KY", "instrument_type": "stock", "industry_name": "化學"},
    "2327": {"name": "國巨*", "instrument_type": "stock", "industry_name": "電子零組件"},
}


def _review_tag(h):
    return nt.tag_headline(h, nt.build_name_map(REVIEW), set(), REVIEW)["tickers"]


def test_names_that_are_everyday_words_are_blocked_after_review():
    assert _review_tag("三星電機拒降價") == []
    assert _review_tag("半導體材料需求回溫") == []


def test_phrases_that_merely_contain_a_company_name_do_not_match():
    assert _review_tag("東南亞中小企業搶進AI") == []
    assert _review_tag("SK海力士擴產") == []
    assert _review_tag("南亞寫近55個月新高") == ["1303"]


def test_star_suffix_is_optional_in_headlines():
    assert _review_tag("國巨漲半根直逼400元") == ["2327"]
