"""
kg_extract.py — Parse a ticker report into typed supply-chain edges (zero LLM).

Pure functions, no I/O. The relation of a [[wikilink]] is decided by
(a) what the link is (technology / material / application / company) and
(b) for companies, where it appears (上游 / 下游 / 主要客戶 / 主要供應商 / 競爭).

Company links in 業務簡介 / 中游 / 角色 carry no direction, so they yield no edge.
See docs/plans/2026-12-09-findkg-p1-report-edges.md.
"""

import re
from collections import namedtuple

try:
    from scripts.utils import WIKILINK_ALIASES, classify_wikilink
except ImportError:  # run as a script from scripts/
    from utils import WIKILINK_ALIASES, classify_wikilink

Edge = namedtuple(
    "Edge",
    "src_ticker relation dst_name dst_type context segment line_no evidence",
)

RELATIONS = (
    "SUPPLIED_BY", "SELLS_TO", "COMPETES_WITH",
    "USES_TECH", "USES_MATERIAL", "SERVES_APPLICATION",
)

_COMPANY_RELATION = {
    "upstream": "SUPPLIED_BY",
    "suppliers": "SUPPLIED_BY",
    "downstream": "SELLS_TO",
    "customers": "SELLS_TO",
    "competitors": "COMPETES_WITH",
}
_CLASS_RELATION = {
    "technology": "USES_TECH",
    "material": "USES_MATERIAL",
    "application": "SERVES_APPLICATION",
}
_STREAM = {"上游": "upstream", "中游": "midstream", "下游": "downstream", "角色": "role"}

_WIKILINK = re.compile(r"\[\[([^\[\]|]+)(?:\|[^\[\]]*)?\]\]")
_STREAM_LABEL = re.compile(r"^\s*(?:[-*]\s+)?\*\*(上游|中游|下游|角色)")
_BULLET_LABEL = re.compile(r"^\s*[-*]\s+\*\*(.+?)\*\*")


def _heading_context(title):
    """Context implied by a heading or bullet label, or None."""
    if "競爭" in title:
        return "competitors"
    if "供應商" in title:
        return "suppliers"
    if "客戶" in title:
        return "customers"
    return None


def _dst_type(name, ticker_by_name):
    cls = classify_wikilink(name)
    if cls in _CLASS_RELATION:
        return cls
    if name in ticker_by_name:
        return "company_tw"
    return "company_unresolved" if cls == "taiwan_company" else "company_intl"


def scan_links(text, ticker, name, ticker_by_name=None):
    """Yield an Edge for every wikilink before 財務概況; relation is None when
    the link is a company mention with no directional context."""
    ticker_by_name = ticker_by_name or {}
    self_names = {name}
    h2 = stream = h3 = parent = None
    skipping = False
    seen = set()

    for line_no, line in enumerate(text.splitlines(), 1):
        if line.startswith("# "):
            self_names.update(_WIKILINK.findall(line))
            continue
        if line.startswith("## "):
            if "財務概況" in line:
                return
            h2, stream, h3, parent, skipping = line[3:].strip(), None, None, None, False
            continue
        if line.startswith("### "):
            skipping = "分析更新" in line
            h3, stream, parent = _heading_context(line), None, None
            continue
        if skipping or not line.strip():
            continue
        nested = line[0] in " \t"
        if not nested:
            parent = None

        is_stream_label = _STREAM_LABEL.match(line)
        if is_stream_label:
            stream = _STREAM[is_stream_label.group(1)]

        segment, override = None, None
        m = None if is_stream_label else _BULLET_LABEL.match(line)
        if m:
            segment = m.group(1).strip().rstrip(":：").strip()
            override = _heading_context(segment)
            if override and not nested:
                # "- **主要客戶:**" with the names in nested bullets below
                parent = override

        context = override or (parent if nested else None) or h3 or stream
        if context is None and h2 and "業務簡介" in h2:
            context = "description"

        for raw in _WIKILINK.findall(line):
            dst = WIKILINK_ALIASES.get(raw.strip(), raw.strip())
            if dst in self_names:
                continue
            dst_type = _dst_type(dst, ticker_by_name)
            relation = _CLASS_RELATION.get(dst_type) or _COMPANY_RELATION.get(context)
            key = (relation, dst, context, segment)
            if key in seen:
                continue
            seen.add(key)
            yield Edge(ticker, relation, dst, dst_type, context, segment, line_no, line)


def extract_edges(text, ticker, name, ticker_by_name=None):
    """Typed edges only (links with a resolvable relation)."""
    return [e for e in scan_links(text, ticker, name, ticker_by_name) if e.relation]
