"""
kg_store.py — Snapshot storage for report-derived supply-chain edges.

Each build is a snapshot. Edges are never deleted:
  first_seen     — when we first wrote the evidence line (git author date),
                   NOT when the real-world relationship began
  last_seen      — last build that still extracted the edge
  invalidated_at — first build that no longer extracted it

Target: Postgres `tw_electronics` (knowledge stack, :5433), schema `kg`.
DSN comes from the KG_DSN environment variable.
"""

import os

SHRINK_THRESHOLD = 0.8

DDL = """
CREATE SCHEMA IF NOT EXISTS kg;

CREATE TABLE IF NOT EXISTS kg.entity (
    entity_id SERIAL PRIMARY KEY,
    name      TEXT NOT NULL UNIQUE,
    etype     TEXT NOT NULL CHECK (etype IN (
                  'company_tw', 'company_intl', 'company_unresolved',
                  'technology', 'material', 'application')),
    ticker    TEXT,
    industry  TEXT
);

CREATE TABLE IF NOT EXISTS kg.edge (
    edge_id        BIGSERIAL PRIMARY KEY,
    src_ticker     TEXT NOT NULL,
    relation       TEXT NOT NULL CHECK (relation IN (
                       'SUPPLIED_BY', 'SELLS_TO', 'COMPETES_WITH',
                       'USES_TECH', 'USES_MATERIAL', 'SERVES_APPLICATION')),
    dst_entity_id  INTEGER NOT NULL REFERENCES kg.entity(entity_id),
    contexts       TEXT[] NOT NULL,
    segments       TEXT[] NOT NULL,
    evidence       TEXT NOT NULL,
    source_file    TEXT NOT NULL,
    first_seen     DATE NOT NULL,
    last_seen      DATE NOT NULL,
    invalidated_at DATE,
    UNIQUE (src_ticker, relation, dst_entity_id)
);
CREATE INDEX IF NOT EXISTS idx_kg_edge_dst ON kg.edge (dst_entity_id, relation);

CREATE TABLE IF NOT EXISTS kg.build_run (
    run_id      SERIAL PRIMARY KEY,
    ran_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    git_head    TEXT,
    scope       TEXT NOT NULL,
    files       INTEGER NOT NULL,
    edges_total INTEGER NOT NULL,
    added       INTEGER NOT NULL,
    invalidated INTEGER NOT NULL,
    unresolved  INTEGER NOT NULL
);

CREATE OR REPLACE VIEW kg.v_edge_active AS
SELECT e.edge_id, e.src_ticker, s.name AS src_name, s.industry AS src_industry,
       e.relation, d.name AS dst_name, d.etype AS dst_type, d.ticker AS dst_ticker,
       e.contexts, e.segments, e.evidence, e.source_file, e.first_seen, e.last_seen
FROM kg.edge e
JOIN kg.entity d ON d.entity_id = e.dst_entity_id
LEFT JOIN kg.entity s ON s.ticker = e.src_ticker AND s.etype = 'company_tw'
WHERE e.invalidated_at IS NULL;
"""


class ShrinkError(RuntimeError):
    """A full build extracted far fewer edges than the last one."""


def merge_edges(edges):
    """Collapse per-occurrence edges into one row per (src, relation, dst)."""
    merged = {}
    for e in edges:
        key = (e.src_ticker, e.relation, e.dst_name)
        row = merged.setdefault(key, {
            "dst_type": e.dst_type, "contexts": set(), "segments": set(),
            "line_no": e.line_no, "evidence": e.evidence,
        })
        if e.context:
            row["contexts"].add(e.context)
        if e.segment:
            row["segments"].add(e.segment)
    for row in merged.values():
        row["contexts"] = sorted(row["contexts"])
        row["segments"] = sorted(row["segments"])
    return merged


def diff_snapshot(active, extracted, scope_tickers=None):
    """Compare active edge keys with this build's keys.
    Returns (add, touch, invalidate). A scoped build only invalidates edges
    whose source ticker is inside the scope."""
    add = extracted - active
    touch = extracted & active
    gone = active - extracted
    if scope_tickers is not None:
        gone = {k for k in gone if k[0] in scope_tickers}
    return add, touch, gone


def check_shrink(prev_total, new_total, threshold=SHRINK_THRESHOLD):
    """Refuse to proceed when a full build loses too many edges — more likely
    a broken parser than 20% of the supply chain disappearing overnight."""
    if prev_total and new_total < prev_total * threshold:
        raise ShrinkError(
            f"extracted {new_total} edges vs {prev_total} active "
            f"(< {threshold:.0%}); nothing was invalidated"
        )


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def connect():
    import psycopg2

    dsn = os.environ.get("KG_DSN")
    if not dsn:
        raise SystemExit("KG_DSN is not set (postgresql://…@localhost:5433/tw_electronics)")
    return psycopg2.connect(dsn)


def sync(conn, merged, companies, first_seen, today, scope_tickers=None,
         scope_desc="ALL tickers", git_head=None, files=0):
    """Apply one snapshot in a single transaction.

    merged      — output of merge_edges()
    companies   — {ticker: (name, industry, source_file)} for every covered report
    first_seen  — {edge_key: date}
    Returns dict(added=…, touched=…, invalidated=…, total=…).
    """
    from psycopg2.extras import execute_values

    with conn, conn.cursor() as cur:
        cur.execute(DDL)

        cur.execute(
            "SELECT e.src_ticker, e.relation, d.name FROM kg.edge e "
            "JOIN kg.entity d ON d.entity_id = e.dst_entity_id "
            "WHERE e.invalidated_at IS NULL"
        )
        active = set(cur.fetchall())
        extracted = set(merged)
        if scope_tickers is None:
            check_shrink(len(active), len(extracted))
        add, touch, gone = diff_snapshot(active, extracted, scope_tickers)

        # Entities: every covered company, then every edge destination.
        ticker_by_name = {name: t for t, (name, _, _) in companies.items()}
        entities = {
            name: ("company_tw", t, industry)
            for t, (name, industry, _) in companies.items()
            if scope_tickers is None or t in scope_tickers
        }
        for (_, _, dst), row in merged.items():
            entities.setdefault(dst, (row["dst_type"], ticker_by_name.get(dst), None))
        execute_values(cur, """
            INSERT INTO kg.entity (name, etype, ticker, industry) VALUES %s
            ON CONFLICT (name) DO UPDATE SET
                etype = EXCLUDED.etype,
                ticker = COALESCE(EXCLUDED.ticker, kg.entity.ticker),
                industry = COALESCE(EXCLUDED.industry, kg.entity.industry)
        """, [(n, *v) for n, v in entities.items()])
        cur.execute("SELECT name, entity_id FROM kg.entity")
        entity_id = dict(cur.fetchall())

        # Upsert revives a previously invalidated edge but keeps its first_seen.
        execute_values(cur, """
            INSERT INTO kg.edge (src_ticker, relation, dst_entity_id, contexts,
                                 segments, evidence, source_file, first_seen, last_seen)
            VALUES %s
            ON CONFLICT (src_ticker, relation, dst_entity_id) DO UPDATE SET
                contexts = EXCLUDED.contexts, segments = EXCLUDED.segments,
                evidence = EXCLUDED.evidence, source_file = EXCLUDED.source_file,
                last_seen = EXCLUDED.last_seen, invalidated_at = NULL
        """, [
            (src, rel, entity_id[dst], row["contexts"], row["segments"],
             row["evidence"], companies[src][2], first_seen[(src, rel, dst)], today)
            for (src, rel, dst), row in merged.items()
        ])

        if gone:
            cur.executemany(
                "UPDATE kg.edge SET invalidated_at = %s WHERE src_ticker = %s "
                "AND relation = %s AND dst_entity_id = %s AND invalidated_at IS NULL",
                [(today, src, rel, entity_id[dst]) for src, rel, dst in gone],
            )

        unresolved = sum(1 for r in merged.values() if r["dst_type"] == "company_unresolved")
        cur.execute(
            "INSERT INTO kg.build_run (git_head, scope, files, edges_total, added, "
            "invalidated, unresolved) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (git_head, scope_desc, files, len(extracted), len(add), len(gone), unresolved),
        )

    return {"added": len(add), "touched": len(touch),
            "invalidated": len(gone), "total": len(extracted)}
