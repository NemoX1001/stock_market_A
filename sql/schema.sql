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
