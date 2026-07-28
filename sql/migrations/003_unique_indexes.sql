-- MUTATING: execute each statement outside an explicit transaction.
-- CONCURRENTLY reduces blocking, but daily_price/daily_basic may take minutes
-- and require substantial temporary disk space.

CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_daily_price_code_date
  ON daily_price (ts_code, trade_date);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_daily_basic_code_date
  ON daily_basic (ts_code, trade_date);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_stock_basic_code
  ON stock_basic (ts_code);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_tdx_concepts_code_block
  ON tdx_concepts (ts_code, block_name);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_fina_indicator_code_period
  ON fina_indicator (ts_code, end_date);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_limit_details_code_date
  ON limit_details (ts_code, trade_date);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_index_daily_code_date
  ON index_daily (ts_code, trade_date);
