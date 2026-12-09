"""Tests for the pure helpers in scripts/kg_build.py."""
from datetime import date

from scripts.kg_build import parse_blame

PORCELAIN = (
    "aaaa 1 1 1\nauthor x\nauthor-time 1772323200\nsummary s\nfilename f\n"
    "\t**上游:** [[台積電]]\n"
    "bbbb 2 2 1\nauthor x\nauthor-time 1782864000\nsummary s\nfilename f\n"
    "\t- **客戶:** [[Apple]]\n"
    "cccc 9 3 1\nauthor x\nauthor-time 1790000000\nsummary s\nfilename f\n"
    "\t**上游:** [[台積電]]\n"
)


def test_parse_blame_maps_line_text_to_author_date():
    dates = parse_blame(PORCELAIN)
    assert dates["- **客戶:** [[Apple]]"] == date(2026, 7, 1)


def test_parse_blame_keeps_earliest_date_for_duplicate_lines():
    assert parse_blame(PORCELAIN)["**上游:** [[台積電]]"] == date(2026, 3, 1)
