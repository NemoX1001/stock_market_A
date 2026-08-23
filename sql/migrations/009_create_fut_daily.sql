\set ON_ERROR_STOP on
\pset pager off

-- MUTATING WHEN COMMITTED: additive schema migration only. This file does not
-- ingest source rows or modify any existing table. Use -v dry_run=1 first.
--
-- 新增 `fut_daily`：趋势/主升浪线的商品周期真值表（沪金/沪铜主力连续日线）。
-- 字段对齐 tushare `fut_daily` 接口返回列；`settle` 为结算价，`oi`/`oi_chg`
-- 为持仓量与持仓量变化（源端可能为 NULL）。业务键 (ts_code, trade_date)。
BEGIN;

DO $migration_guard$
DECLARE
    existing_tables text;
BEGIN
    SELECT string_agg(c.relname, ', ' ORDER BY c.relname)
    INTO existing_tables
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relkind IN ('r', 'p')
      AND c.relname = ANY (ARRAY['fut_daily']);

    IF existing_tables IS NOT NULL THEN
        RAISE EXCEPTION
            '趋势线期货表已存在，拒绝创建不确定的半套结构: %',
            existing_tables;
    END IF;
END
$migration_guard$;

CREATE TABLE fut_daily (
    ts_code     VARCHAR(20) NOT NULL,
    trade_date  VARCHAR(8)  NOT NULL,
    pre_close   NUMERIC,
    pre_settle  NUMERIC,
    open        NUMERIC,
    high        NUMERIC,
    low         NUMERIC,
    close       NUMERIC,
    settle      NUMERIC,
    change1     NUMERIC,
    change2     NUMERIC,
    vol         NUMERIC,
    amount      NUMERIC,
    oi          NUMERIC,
    oi_chg      NUMERIC,
    PRIMARY KEY (ts_code, trade_date)
);

CREATE INDEX IF NOT EXISTS idx_fut_daily_date ON fut_daily(trade_date);

COMMENT ON TABLE fut_daily IS
    'Tushare fut_daily 商品期货主力连续日线（AU.SHF 沪金 / CU.SHF 沪铜）；'
    'change1=close-pre_close，change2=close-pre_settle；oi 持仓量、oi_chg 持仓量变化可为 NULL';

\if :{?dry_run}
\echo 'dry_run 已启用：回滚 fut_daily 建表迁移'
ROLLBACK;
\else
COMMIT;
\endif
