-- Reference schema for a fresh PostgreSQL deployment.
-- Existing databases should be migrated and audited before applying constraints.

CREATE TABLE IF NOT EXISTS stock_basic (
    ts_code VARCHAR(10) PRIMARY KEY,
    symbol VARCHAR(10), name VARCHAR(50), area VARCHAR(50), industry VARCHAR(100),
    market VARCHAR(30), list_date VARCHAR(8)
);

CREATE TABLE IF NOT EXISTS daily_price (
    ts_code VARCHAR(10) NOT NULL, trade_date VARCHAR(8) NOT NULL,
    open NUMERIC, high NUMERIC, low NUMERIC, close NUMERIC,
    pre_close NUMERIC, change NUMERIC, pct_chg NUMERIC,
    vol NUMERIC, amount NUMERIC, adj_factor NUMERIC,
    is_limit BOOLEAN, up_limit NUMERIC, down_limit NUMERIC,
    limit_times INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ts_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_daily_price_date ON daily_price(trade_date);

CREATE TABLE IF NOT EXISTS daily_basic (
    ts_code VARCHAR(10) NOT NULL, trade_date VARCHAR(8) NOT NULL,
    close NUMERIC, turnover_rate NUMERIC, volume_ratio NUMERIC,
    pe NUMERIC, pe_ttm NUMERIC, pb NUMERIC, total_mv NUMERIC, circ_mv NUMERIC,
    PRIMARY KEY (ts_code, trade_date)
);

CREATE TABLE IF NOT EXISTS stock_moneyflow (
    ts_code VARCHAR(10) NOT NULL, trade_date VARCHAR(8) NOT NULL,
    buy_sm_vol NUMERIC, buy_sm_amount NUMERIC, sell_sm_vol NUMERIC, sell_sm_amount NUMERIC,
    buy_md_vol NUMERIC, buy_md_amount NUMERIC, sell_md_vol NUMERIC, sell_md_amount NUMERIC,
    buy_lg_vol NUMERIC, buy_lg_amount NUMERIC, sell_lg_vol NUMERIC, sell_lg_amount NUMERIC,
    buy_elg_vol NUMERIC, buy_elg_amount NUMERIC, sell_elg_vol NUMERIC, sell_elg_amount NUMERIC,
    net_mf_vol NUMERIC, net_mf_amount NUMERIC,
    PRIMARY KEY (ts_code, trade_date)
);

CREATE TABLE IF NOT EXISTS top_list (
    trade_date VARCHAR(8) NOT NULL, ts_code VARCHAR(10) NOT NULL,
    name VARCHAR(50), p_change NUMERIC, amount NUMERIC, net_buy NUMERIC,
    reason TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (trade_date, ts_code, reason)
);

CREATE TABLE IF NOT EXISTS top_list_detail (
    trade_date VARCHAR(8) NOT NULL, ts_code VARCHAR(10) NOT NULL,
    exalter TEXT NOT NULL, buy NUMERIC, buy_rate NUMERIC,
    sell NUMERIC, sell_rate NUMERIC, net_buy NUMERIC, side INTEGER, reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_top_detail_date_code ON top_list_detail(trade_date, ts_code);

CREATE TABLE IF NOT EXISTS index_daily (
    ts_code VARCHAR(10) NOT NULL, trade_date VARCHAR(8) NOT NULL,
    open NUMERIC, high NUMERIC, low NUMERIC, close NUMERIC,
    pre_close NUMERIC, change NUMERIC, pct_chg NUMERIC, vol NUMERIC, amount NUMERIC,
    PRIMARY KEY (ts_code, trade_date)
);

CREATE TABLE IF NOT EXISTS fina_indicator (
    ts_code VARCHAR(10) NOT NULL, end_date VARCHAR(8) NOT NULL,
    ann_date VARCHAR(8), eps NUMERIC, profit_dedt NUMERIC,
    roe NUMERIC, gross_margin NUMERIC,
    netprofit_yoy NUMERIC, tr_yoy NUMERIC, debt_to_assets NUMERIC,
    PRIMARY KEY (ts_code, end_date)
);

CREATE TABLE IF NOT EXISTS tdx_concepts (
    ts_code VARCHAR(10) NOT NULL, block_name VARCHAR(200) NOT NULL,
    PRIMARY KEY (ts_code, block_name)
);

CREATE TABLE IF NOT EXISTS limit_details (
    ts_code VARCHAR(10) NOT NULL, trade_date VARCHAR(8) NOT NULL,
    first_limit_time VARCHAR(8), last_limit_time VARCHAR(8),
    open_times INTEGER, limit_amount NUMERIC, limit_times INTEGER,
    data_source VARCHAR(30),
    PRIMARY KEY (ts_code, trade_date)
);

CREATE TABLE IF NOT EXISTS strategy_picks (
    trade_date VARCHAR(8) NOT NULL, strategy_name VARCHAR(100) NOT NULL,
    ts_code VARCHAR(10) NOT NULL, stock_name VARCHAR(50), buy_price NUMERIC,
    PRIMARY KEY (trade_date, strategy_name, ts_code)
);

CREATE TABLE IF NOT EXISTS strategy_backfill_runs (
    run_id UUID PRIMARY KEY,
    strategy_version CHAR(64) NOT NULL,
    code_commit CHAR(40) NOT NULL,
    dry_run_commit CHAR(40) NOT NULL,
    dry_run_manifest_sha256 CHAR(64) NOT NULL,
    start_date VARCHAR(8) NOT NULL CHECK (start_date ~ '^[0-9]{8}$'),
    end_date VARCHAR(8) NOT NULL CHECK (end_date ~ '^[0-9]{8}$'),
    trade_date_count INTEGER NOT NULL CHECK (trade_date_count > 0),
    previous_pick_count INTEGER NOT NULL CHECK (previous_pick_count >= 0),
    pick_count INTEGER NOT NULL CHECK (pick_count >= 0),
    added_count INTEGER NOT NULL CHECK (added_count >= 0),
    removed_count INTEGER NOT NULL CHECK (removed_count >= 0),
    generated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (start_date <= end_date),
    CHECK (pick_count = previous_pick_count + added_count - removed_count),
    UNIQUE (strategy_version, start_date, end_date),
    UNIQUE (run_id, strategy_version)
);

CREATE TABLE IF NOT EXISTS strategy_picks_versioned (
    strategy_version CHAR(64) NOT NULL,
    run_id UUID NOT NULL,
    trade_date VARCHAR(8) NOT NULL CHECK (trade_date ~ '^[0-9]{8}$'),
    strategy_name VARCHAR(100) NOT NULL,
    ts_code VARCHAR(10) NOT NULL,
    stock_name VARCHAR(50),
    buy_price NUMERIC CHECK (buy_price IS NULL OR buy_price > 0),
    generated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (strategy_version, trade_date, strategy_name, ts_code),
    FOREIGN KEY (run_id, strategy_version)
        REFERENCES strategy_backfill_runs (run_id, strategy_version)
);
CREATE INDEX IF NOT EXISTS idx_strategy_versioned_date
    ON strategy_picks_versioned(trade_date);
CREATE INDEX IF NOT EXISTS idx_strategy_versioned_run
    ON strategy_picks_versioned(run_id);

-- The limit-event raw layer is maintained as one canonical additive module.
-- This reference schema is intended for psql on a fresh database.
\ir migrations/008_create_limit_event_raw_schema.sql
