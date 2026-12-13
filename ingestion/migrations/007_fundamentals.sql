-- Fundamentals store: daily valuation (P/E, P/B, yield) + monthly revenue.
-- Whole market (TWSE + TPEx), not just the electronics universe, so any
-- cross-sectional study can read straight from here.

CREATE TABLE IF NOT EXISTS valuation_daily (
  ticker         TEXT NOT NULL,
  trade_date     DATE NOT NULL,
  market         TEXT NOT NULL,            -- 'TWSE' | 'TPEX'
  pe             NUMERIC,                  -- NULL = 虧損 / 交易所未提供
  pb             NUMERIC,
  dividend_yield NUMERIC,                  -- 百分比, 1.49 = 1.49%
  ingested_at    TIMESTAMPTZ DEFAULT now(),
  PRIMARY KEY (ticker, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_valuation_daily_date ON valuation_daily (trade_date);

-- One row per (market, weekday) we asked the exchange about. n_rows = 0 means
-- the exchange had no data (holiday). A weekday missing from this table has
-- never been fetched — that is how gaps are detected without a holiday calendar.
CREATE TABLE IF NOT EXISTS valuation_fetch_log (
  market     TEXT NOT NULL,
  trade_date DATE NOT NULL,
  n_rows     INT  NOT NULL,
  fetched_at TIMESTAMPTZ DEFAULT now(),
  PRIMARY KEY (market, trade_date)
);

-- finmind_fundamentals predates this migration and stays the storage table
-- for monthly revenue (元). The MOPS bulk collector writes it for the whole market.
ALTER TABLE finmind_fundamentals ADD COLUMN IF NOT EXISTS market      TEXT;
ALTER TABLE finmind_fundamentals ADD COLUMN IF NOT EXISTS source      TEXT;
ALTER TABLE finmind_fundamentals ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMPTZ DEFAULT now();
CREATE INDEX IF NOT EXISTS idx_finmind_fundamentals_month ON finmind_fundamentals (report_month);

-- Read-side name. available_date is the point-in-time rule: revenue for month M
-- is due by the 10th of M+1, so treat it as usable from the 11th.
CREATE OR REPLACE VIEW monthly_revenue AS
SELECT ticker,
       report_month,
       monthly_revenue,
       yoy_pct,
       mom_pct,
       market,
       source,
       (report_month + INTERVAL '1 month' + INTERVAL '10 days')::date AS available_date
  FROM finmind_fundamentals;
