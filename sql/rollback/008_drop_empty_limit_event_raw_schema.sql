\set ON_ERROR_STOP on
\pset pager off

-- DESTRUCTIVE: this rollback only permits dropping an entirely empty stage-B
-- schema. If any table contains rows, stop and design a separately backed-up
-- data rollback. Never run without explicit user approval.
\if :{?confirm}
\else
\echo '必须通过 -v confirm=DROP_EMPTY_LIMIT_EVENT_SCHEMA 显式确认'
\quit 2
\endif

SELECT :'confirm' = 'DROP_EMPTY_LIMIT_EVENT_SCHEMA' AS rollback_confirmed
\gset

\if :rollback_confirmed
\else
\echo '确认值不匹配，拒绝删除任何表'
\quit 2
\endif

BEGIN;

DO $rollback_guard$
DECLARE
    nonempty_tables text;
BEGIN
    SELECT string_agg(table_name, ', ' ORDER BY table_name)
    INTO nonempty_tables
    FROM (
        SELECT 'limit_event_ingest_runs' AS table_name
        WHERE EXISTS (SELECT 1 FROM limit_event_ingest_runs)
        UNION ALL
        SELECT 'limit_event_partitions'
        WHERE EXISTS (SELECT 1 FROM limit_event_partitions)
        UNION ALL
        SELECT 'raw_limit_list_d'
        WHERE EXISTS (SELECT 1 FROM raw_limit_list_d)
        UNION ALL
        SELECT 'raw_kpl_list'
        WHERE EXISTS (SELECT 1 FROM raw_kpl_list)
        UNION ALL
        SELECT 'raw_kpl_concept_cons'
        WHERE EXISTS (SELECT 1 FROM raw_kpl_concept_cons)
        UNION ALL
        SELECT 'raw_stk_auction'
        WHERE EXISTS (SELECT 1 FROM raw_stk_auction)
    ) AS nonempty;

    IF nonempty_tables IS NOT NULL THEN
        RAISE EXCEPTION
            '目标表包含数据，空结构回滚被拒绝: %', nonempty_tables;
    END IF;
END
$rollback_guard$;

DROP TABLE raw_stk_auction;
DROP TABLE raw_kpl_concept_cons;
DROP TABLE raw_kpl_list;
DROP TABLE raw_limit_list_d;
DROP TABLE limit_event_partitions;
DROP TABLE limit_event_ingest_runs;

\if :{?dry_run}
\echo 'dry_run 已启用：回滚本次删除，目标表仍然保留'
ROLLBACK;
\else
COMMIT;
\endif
