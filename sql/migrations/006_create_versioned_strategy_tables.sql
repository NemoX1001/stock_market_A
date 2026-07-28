\set ON_ERROR_STOP on

BEGIN;

CREATE TABLE IF NOT EXISTS strategy_backfill_runs (
    run_id UUID PRIMARY KEY,
    strategy_version CHAR(64) NOT NULL,
    code_commit CHAR(40) NOT NULL,
    dry_run_commit CHAR(40) NOT NULL,
    dry_run_manifest_sha256 CHAR(64) NOT NULL,
    start_date VARCHAR(8) NOT NULL,
    end_date VARCHAR(8) NOT NULL,
    trade_date_count INTEGER NOT NULL CHECK (trade_date_count > 0),
    previous_pick_count INTEGER NOT NULL CHECK (previous_pick_count >= 0),
    pick_count INTEGER NOT NULL CHECK (pick_count >= 0),
    added_count INTEGER NOT NULL CHECK (added_count >= 0),
    removed_count INTEGER NOT NULL CHECK (removed_count >= 0),
    generated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (strategy_version, start_date, end_date)
);

CREATE TABLE IF NOT EXISTS strategy_picks_versioned (
    strategy_version CHAR(64) NOT NULL,
    run_id UUID NOT NULL REFERENCES strategy_backfill_runs(run_id),
    trade_date VARCHAR(8) NOT NULL,
    strategy_name VARCHAR(100) NOT NULL,
    ts_code VARCHAR(10) NOT NULL,
    stock_name VARCHAR(50),
    buy_price NUMERIC,
    generated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (strategy_version, trade_date, strategy_name, ts_code)
);

CREATE INDEX IF NOT EXISTS idx_strategy_versioned_date
    ON strategy_picks_versioned (trade_date);
CREATE INDEX IF NOT EXISTS idx_strategy_versioned_run
    ON strategy_picks_versioned (run_id);

COMMIT;
