-- Harden the already-published versioned strategy schema without changing data.
BEGIN;

ALTER TABLE strategy_backfill_runs
    ADD CONSTRAINT strategy_backfill_runs_date_format_check
    CHECK (start_date ~ '^[0-9]{8}$' AND end_date ~ '^[0-9]{8}$') NOT VALID,
    ADD CONSTRAINT strategy_backfill_runs_date_order_check
    CHECK (start_date <= end_date) NOT VALID,
    ADD CONSTRAINT strategy_backfill_runs_count_reconciliation_check
    CHECK (pick_count = previous_pick_count + added_count - removed_count) NOT VALID,
    ADD CONSTRAINT uq_strategy_backfill_run_version
    UNIQUE (run_id, strategy_version);

ALTER TABLE strategy_backfill_runs
    VALIDATE CONSTRAINT strategy_backfill_runs_date_format_check;
ALTER TABLE strategy_backfill_runs
    VALIDATE CONSTRAINT strategy_backfill_runs_date_order_check;
ALTER TABLE strategy_backfill_runs
    VALIDATE CONSTRAINT strategy_backfill_runs_count_reconciliation_check;

ALTER TABLE strategy_picks_versioned
    DROP CONSTRAINT strategy_picks_versioned_run_id_fkey,
    ADD CONSTRAINT strategy_picks_versioned_date_format_check
    CHECK (trade_date ~ '^[0-9]{8}$') NOT VALID,
    ADD CONSTRAINT strategy_picks_versioned_buy_price_check
    CHECK (buy_price IS NULL OR buy_price > 0) NOT VALID,
    ADD CONSTRAINT fk_strategy_versioned_run_version
    FOREIGN KEY (run_id, strategy_version)
    REFERENCES strategy_backfill_runs (run_id, strategy_version);

ALTER TABLE strategy_picks_versioned
    VALIDATE CONSTRAINT strategy_picks_versioned_date_format_check;
ALTER TABLE strategy_picks_versioned
    VALIDATE CONSTRAINT strategy_picks_versioned_buy_price_check;

COMMIT;
