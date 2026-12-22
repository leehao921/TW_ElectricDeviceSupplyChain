"""標記層的儲存: symbol_class / flow_group_daily / news_event_tags (tw_electronics)。

來源 trading-timescaledb 只讀; 所有寫入都在 tw_electronics。
"""
from __future__ import annotations

import os

import psycopg2
from psycopg2.extras import execute_values

from scripts.fundamentals_db import PG_NEWS_DSN

DDL = """
CREATE TABLE IF NOT EXISTS symbol_class (
  symbol text PRIMARY KEY, name text, market text, instrument_type text NOT NULL,
  industry_code text, industry_name text, report_industry text,
  themes text[] NOT NULL DEFAULT '{}', legacy_chain text,
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_symbol_class_themes ON symbol_class USING gin (themes);
CREATE TABLE IF NOT EXISTS flow_group_daily (
  date date NOT NULL, group_type text NOT NULL, group_name text NOT NULL,
  foreign_value bigint NOT NULL, trust_value bigint NOT NULL,
  dealer_value bigint NOT NULL, total_value bigint NOT NULL, stock_count integer NOT NULL,
  PRIMARY KEY (date, group_type, group_name));
CREATE TABLE IF NOT EXISTS news_event_tags (
  news_id text PRIMARY KEY, event_ts timestamptz, tickers text[] NOT NULL DEFAULT '{}',
  industries text[] NOT NULL DEFAULT '{}', themes text[] NOT NULL DEFAULT '{}',
  method text NOT NULL, tagged_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_news_event_tags_tickers ON news_event_tags USING gin (tickers);
CREATE INDEX IF NOT EXISTS idx_news_event_tags_themes ON news_event_tags USING gin (themes);
CREATE INDEX IF NOT EXISTS idx_news_event_tags_ts ON news_event_tags (event_ts DESC);
"""


def source_conn():
    """trading-timescaledb, 只讀 session。"""
    conn = psycopg2.connect(
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", "5432")),
        user="tmf", password=os.environ.get("DB_PASSWORD", "tmf_dev_2026"),
        dbname="tmf_market_data")
    conn.set_session(readonly=True, autocommit=True)
    return conn


def dest_conn():
    conn = psycopg2.connect(PG_NEWS_DSN)
    with conn.cursor() as cur:
        cur.execute(DDL)
    conn.commit()
    return conn


def upsert_symbol_class(conn, rows: list[dict]) -> None:
    cols = ("symbol", "name", "market", "instrument_type", "industry_code",
            "industry_name", "report_industry", "themes", "legacy_chain")
    with conn.cursor() as cur:
        execute_values(cur, f"""INSERT INTO symbol_class ({", ".join(cols)}) VALUES %s
            ON CONFLICT (symbol) DO UPDATE SET
              {", ".join(f"{c}=EXCLUDED.{c}" for c in cols[1:])}, updated_at=now()""",
            [tuple(r[c] for c in cols) for r in rows], page_size=2000)
    conn.commit()


def load_symbol_class(conn) -> dict[str, dict]:
    with conn.cursor() as cur:
        cur.execute("""SELECT symbol, name, instrument_type, industry_name,
                              report_industry, themes FROM symbol_class""")
        return {s: {"name": n, "instrument_type": t, "industry_name": i,
                    "report_industry": r, "themes": th}
                for s, n, t, i, r, th in cur.fetchall()}


def upsert_flow_groups(conn, rows: list[dict]) -> None:
    cols = ("date", "group_type", "group_name", "foreign_value", "trust_value",
            "dealer_value", "total_value", "stock_count")
    with conn.cursor() as cur:
        execute_values(cur, f"""INSERT INTO flow_group_daily ({", ".join(cols)}) VALUES %s
            ON CONFLICT (date, group_type, group_name) DO UPDATE SET
              {", ".join(f"{c}=EXCLUDED.{c}" for c in cols[3:])}""",
            [tuple(r[c] for c in cols) for r in rows], page_size=2000)
    conn.commit()


def upsert_news_tags(conn, rows: list[dict]) -> None:
    cols = ("news_id", "event_ts", "tickers", "industries", "themes", "method")
    with conn.cursor() as cur:
        execute_values(cur, f"""INSERT INTO news_event_tags ({", ".join(cols)}) VALUES %s
            ON CONFLICT (news_id) DO UPDATE SET
              {", ".join(f"{c}=EXCLUDED.{c}" for c in cols[1:])}, tagged_at=now()""",
            [tuple(r[c] for c in cols) for r in rows], page_size=2000)
    conn.commit()
