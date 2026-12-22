#!/usr/bin/env python3
"""新聞實體標記 news_event_tags (tw_electronics): news_events 標題 → 個股代號、
官方產業、供應鏈題材。確定性字典比對 (公司名 + kg 題材實體), 非 LLM。

    python scripts/news_entity_tag.py [--retag] [--sample N]

預設只標還沒標過的新聞; --retag 全部重標 (改 blocklist 後用)。
--sample N 隨機列出 N 則有命中個股的標題供人工檢視精確率。
需先跑 symbol_class_build.py。topic / direction 仍在 news_labels(_session), 這裡不重做。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.news_pulse import NAME_BLOCKLIST, THEME_BLOCKLIST, extract_themes  # noqa: E402

METHOD = "dict-v1"
THEME_ETYPES = ("technology", "material", "application")
# 公司名同時是常用詞 / 其他公司名的一部分 → 不比對 (誤報 > 漏報)
# 2026-12-22 人工檢視命中次數前 260 名後加入; 之後的長尾尚未檢視。
EXTRA_NAME_BLOCKLIST = set(
    "三星 聯合 世界 材料 全台 新興 台南 綠電 全國 冠軍 數字 大量 國產 再生 新建 新產 傳奇 "
    "動力 資通 中華 互動 安心 大地 佳能 海灣 大中 大華 卓越 中台 信義 東洋 時報 鳳凰 正文 "
    "泰山 精確 世紀 南港 宏偉 國建 惠普 騰勢 大成 星通".split())
# 含公司名但不是該公司的詞 (東南亞 ≠ 南亞): 比對前先遮掉
MASK_PHRASES = ("東南亞", "海力士", "林佳龍", "衛星通訊", "達新台幣", "達新臺幣", "金聯成",
                "捷立康", "擴大亞", "統一期貨", "統一投顧", "統一投信", "統一發票")
_MASK = re.compile("|".join(map(re.escape, MASK_PHRASES)))
_SUFFIX = re.compile(r"(-KY|-DR|\*)+$")
_CODE = re.compile(r"[（(]([1-9]\d{3})[)）]")


def build_name_map(classes: dict[str, dict]) -> dict[str, str]:
    """{標題中會出現的公司名: 代號}, 只收普通股; 「臻鼎-KY」另收「臻鼎」。"""
    blocked = NAME_BLOCKLIST | EXTRA_NAME_BLOCKLIST
    out: dict[str, str] = {}
    for symbol, c in classes.items():
        if c.get("instrument_type") != "stock" or not c.get("name"):
            continue
        for name in {c["name"], _SUFFIX.sub("", c["name"])}:
            if len(name) >= 2 and name not in blocked:
                out.setdefault(name, symbol)
    return out


def name_regex(name_map: dict[str, str]) -> re.Pattern:
    """長名優先的單一 alternation: 「聯發科」不會同時命中「聯發」。"""
    return re.compile("|".join(re.escape(n) for n in sorted(name_map, key=len, reverse=True)))


def tag_headline(headline, name_map, theme_vocab, classes, rx: re.Pattern | None = None) -> dict:
    text = headline or ""
    rx = rx or name_regex(name_map)
    tickers = {name_map[m.group(0)] for m in rx.finditer(_MASK.sub("　", text))}
    tickers |= {c for c in _CODE.findall(text)
                if classes.get(c, {}).get("instrument_type") == "stock"}
    industries = {classes[t]["industry_name"] for t in tickers
                  if classes.get(t, {}).get("industry_name")}
    themes = extract_themes(text, None, theme_vocab - THEME_BLOCKLIST)
    return {"tickers": sorted(tickers), "industries": sorted(industries),
            "themes": sorted(themes)}


def load_theme_vocab(dst) -> set[str]:
    with dst.cursor() as cur:
        cur.execute("SELECT name FROM kg.entity WHERE etype = ANY(%s)", (list(THEME_ETYPES),))
        return {r[0] for r in cur.fetchall()}


def run(src, dst, retag: bool = False) -> dict:
    from scripts import label_store
    classes = label_store.load_symbol_class(dst)
    name_map, vocab = build_name_map(classes), load_theme_vocab(dst)
    rx = name_regex(name_map)
    done: set[str] = set()
    if not retag:
        with dst.cursor() as cur:
            cur.execute("SELECT news_id FROM news_event_tags")
            done = {r[0] for r in cur.fetchall()}
    with src.cursor() as cur:
        cur.execute("SELECT id::text, ts_utc, headline FROM news_events")
        todo = [r for r in cur.fetchall() if r[0] not in done]
    rows = [{"news_id": i, "event_ts": ts, "method": METHOD,
             **tag_headline(h, name_map, vocab, classes, rx)} for i, ts, h in todo]
    if rows:
        label_store.upsert_news_tags(dst, rows)
    return {"tagged": len(rows),
            "with_ticker": sum(1 for r in rows if r["tickers"]),
            "with_theme": sum(1 for r in rows if r["themes"])}


def sample(src, dst, n: int) -> None:
    with dst.cursor() as cur:
        cur.execute("""SELECT news_id, tickers FROM news_event_tags
                       WHERE cardinality(tickers) > 0 ORDER BY random() LIMIT %s""", (n,))
        picked = dict(cur.fetchall())
        cur.execute("SELECT symbol, name FROM symbol_class WHERE symbol = ANY(%s)",
                    (sorted({t for ts in picked.values() for t in ts}),))
        names = dict(cur.fetchall())
    with src.cursor() as cur:
        cur.execute("SELECT id::text, headline FROM news_events WHERE id::text = ANY(%s)",
                    (list(picked),))
        for nid, headline in cur.fetchall():
            print(",".join(f"{t}{names.get(t, '')}" for t in picked[nid]), "|", headline)


def main() -> int:
    from scripts import label_store
    ap = argparse.ArgumentParser()
    ap.add_argument("--retag", action="store_true")
    ap.add_argument("--sample", type=int)
    a = ap.parse_args()
    src, dst = label_store.source_conn(), label_store.dest_conn()
    try:
        if a.sample:
            sample(src, dst, a.sample)
        else:
            print("news_event_tags", run(src, dst, a.retag))
    finally:
        src.close()
        dst.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
