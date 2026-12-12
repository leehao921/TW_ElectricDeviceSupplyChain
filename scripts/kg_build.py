"""
kg_build.py — Build the typed supply-chain edge table from ticker reports.

Usage:
    python scripts/kg_build.py --dry-run            # stats only, no database
    python scripts/kg_build.py                      # full snapshot -> Postgres
    python scripts/kg_build.py 2330 2345            # scoped (same syntax as other scripts)
    python scripts/kg_build.py --dry-run --list-empty --list-unresolved

Needs KG_DSN (postgresql://…@localhost:5433/tw_electronics) unless --dry-run.
Zero LLM: relations come from report section structure. See
docs/plans/2026-12-09-findkg-p1-report-edges.md.
"""

import os
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from utils import (  # noqa: E402
    PROJECT_ROOT, find_ticker_files, get_ticker_from_filename,
    parse_scope_args, setup_stdout,
)
import kg_store  # noqa: E402
from kg_extract import scan_links  # noqa: E402

TPE = timezone(timedelta(hours=8))
FLAGS = ("--dry-run", "--list-empty", "--list-unresolved")


def parse_blame(porcelain):
    """`git blame --line-porcelain` output -> {line text: earliest author date}."""
    dates, current = {}, None
    for line in porcelain.splitlines():
        if line.startswith("author-time "):
            current = datetime.fromtimestamp(int(line.split()[1]), TPE).date()
        elif line.startswith("\t") and current:
            text = line[1:]
            if text not in dates or current < dates[text]:
                dates[text] = current
    return dates


def blame_dates(filepath):
    out = subprocess.run(
        ["git", "blame", "--line-porcelain", "HEAD", "--", filepath],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    )
    return parse_blame(out.stdout) if out.returncode == 0 else {}


def load_companies():
    """{ticker: (name, industry, relative path)} for every report."""
    companies = {}
    for ticker, fp in find_ticker_files().items():
        _, name = get_ticker_from_filename(fp)
        industry = os.path.basename(os.path.dirname(fp))
        companies[ticker] = (name, industry, os.path.relpath(fp, PROJECT_ROOT))
    return companies


def main():
    setup_stdout()
    flags = {a for a in sys.argv[1:] if a in FLAGS}
    tickers, sector, desc = parse_scope_args([a for a in sys.argv[1:] if a not in FLAGS])

    companies = load_companies()
    ticker_by_name = {name: t for t, (name, _, _) in companies.items()}
    files = find_ticker_files(tickers, sector)
    scope_tickers = None if (tickers is None and sector is None) else set(files)

    edges, untyped, empty = [], 0, []
    for ticker, fp in sorted(files.items()):
        with open(fp, encoding="utf-8") as fh:
            text = fh.read()
        links = list(scan_links(text, ticker, companies[ticker][0], ticker_by_name))
        typed = [e for e in links if e.relation]
        untyped += len(links) - len(typed)
        if not typed:
            empty.append(companies[ticker][2])
        edges.extend(typed)

    merged = kg_store.merge_edges(edges)
    by_rel = Counter(rel for _, rel, _ in merged)
    by_type = Counter(r["dst_type"] for r in merged.values())
    unresolved = Counter(
        dst for (_, _, dst), r in merged.items() if r["dst_type"] == "company_unresolved"
    )

    print(f"Scope: {desc} — {len(files)} files")
    print(f"Edges: {len(merged)} (from {len(edges)} typed link occurrences; "
          f"{untyped} company mentions without direction skipped)")
    for rel, n in by_rel.most_common():
        print(f"  {rel:<20}{n:>7}")
    print("Destination types: " + ", ".join(f"{t}={n}" for t, n in by_type.most_common()))
    print(f"Files with zero edges: {len(empty)}")
    print(f"Unresolved CJK names: {len(unresolved)} distinct")
    if "--list-empty" in flags:
        print("\n".join(f"  {p}" for p in empty))
    if "--list-unresolved" in flags:
        print("\n".join(f"  {n:>4}  {name}" for name, n in unresolved.most_common()))

    if "--dry-run" in flags:
        return

    today = date.today()
    first_seen = {}
    for ticker in sorted({k[0] for k in merged}):
        dates = blame_dates(companies[ticker][2])
        for key, row in merged.items():
            if key[0] == ticker:
                first_seen[key] = dates.get(row["evidence"], today)

    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT,
                          capture_output=True, text=True).stdout.strip()
    conn = kg_store.connect()
    try:
        result = kg_store.sync(conn, merged, companies, first_seen, today,
                               scope_tickers=scope_tickers, scope_desc=desc,
                               git_head=head, files=len(files))
    finally:
        conn.close()
    print(f"Synced: +{result['added']} added, {result['touched']} still seen, "
          f"{result['invalidated']} invalidated")


if __name__ == "__main__":
    main()
