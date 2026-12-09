"""Tests for the pure snapshot logic in scripts/kg_store.py (no database)."""
import pytest

from scripts.kg_extract import Edge
from scripts.kg_store import ShrinkError, check_shrink, diff_snapshot, merge_edges


def edge(dst, relation="SELLS_TO", context="downstream", segment=None, line=5,
         src="2345", dst_type="company_intl"):
    return Edge(src, relation, dst, dst_type, context, segment, line, f"line {line}")


def test_merge_collapses_same_pair_across_contexts():
    merged = merge_edges([
        edge("Amazon", context="downstream", segment="Hyperscalers", line=5),
        edge("Amazon", context="customers", segment="CSP", line=9),
    ])
    (row,) = merged.values()
    assert row["contexts"] == ["customers", "downstream"]
    assert row["segments"] == ["CSP", "Hyperscalers"]


def test_merge_keeps_first_evidence_line():
    merged = merge_edges([edge("Amazon", line=5), edge("Amazon", context="customers", line=9)])
    (row,) = merged.values()
    assert (row["line_no"], row["evidence"]) == (5, "line 5")


def test_merge_keeps_different_relations_apart():
    merged = merge_edges([edge("Dell"), edge("Dell", relation="COMPETES_WITH", context="competitors")])
    assert set(merged) == {("2345", "SELLS_TO", "Dell"), ("2345", "COMPETES_WITH", "Dell")}


def test_merge_ignores_missing_segment():
    (row,) = merge_edges([edge("Dell", segment=None)]).values()
    assert row["segments"] == []


A = ("2345", "SELLS_TO", "Amazon")
B = ("2345", "SELLS_TO", "Meta")
C = ("3711", "SELLS_TO", "Apple")


def test_diff_new_edge_is_added():
    add, touch, invalidate = diff_snapshot(active={A}, extracted={A, B})
    assert (add, touch, invalidate) == ({B}, {A}, set())


def test_diff_missing_edge_is_invalidated():
    add, touch, invalidate = diff_snapshot(active={A, B}, extracted={A})
    assert (add, touch, invalidate) == (set(), {A}, {B})


def test_diff_scoped_build_leaves_other_tickers_alone():
    _, _, invalidate = diff_snapshot(active={A, B, C}, extracted={A}, scope_tickers={"2345"})
    assert invalidate == {B}


def test_shrink_guard_aborts_when_full_build_loses_too_many_edges():
    with pytest.raises(ShrinkError):
        check_shrink(prev_total=1000, new_total=799)


def test_shrink_guard_allows_normal_variation_and_first_build():
    check_shrink(prev_total=1000, new_total=800)
    check_shrink(prev_total=0, new_total=0)
