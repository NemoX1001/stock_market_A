\set ON_ERROR_STOP on
\pset pager off

-- Read-only schema and data-contract validation. Add -v expect_empty=1 directly
-- after migration and before any source ingestion.
BEGIN TRANSACTION READ ONLY;

SELECT current_database() AS database_name,
       current_user AS database_user,
       current_setting('transaction_read_only') AS transaction_read_only;

WITH expected(table_name) AS (
    VALUES
        ('limit_event_ingest_runs'),
        ('limit_event_partitions'),
        ('raw_limit_list_d'),
        ('raw_kpl_list'),
        ('raw_kpl_concept_cons'),
        ('raw_stk_auction')
)
SELECT expected.table_name AS missing_table
FROM expected
LEFT JOIN pg_catalog.pg_tables AS actual
  ON actual.schemaname = 'public'
 AND actual.tablename = expected.table_name
WHERE actual.tablename IS NULL
ORDER BY expected.table_name;

WITH expected(table_name) AS (
    VALUES
        ('limit_event_ingest_runs'),
        ('limit_event_partitions'),
        ('raw_limit_list_d'),
        ('raw_kpl_list'),
        ('raw_kpl_concept_cons'),
        ('raw_stk_auction')
)
SELECT (count(*) > 0) AS has_missing_tables
FROM expected
LEFT JOIN pg_catalog.pg_tables AS actual
  ON actual.schemaname = 'public'
 AND actual.tablename = expected.table_name
WHERE actual.tablename IS NULL
\gset

\if :has_missing_tables
\echo '失败：涨停事件原始层目标表不完整'
ROLLBACK;
\quit 3
\endif

WITH expected(table_name, column_name) AS (
    VALUES
        ('limit_event_ingest_runs', 'run_id'),
        ('limit_event_ingest_runs', 'source_endpoint'),
        ('limit_event_ingest_runs', 'manifest_sha256'),
        ('limit_event_ingest_runs', 'quality_summary'),
        ('limit_event_partitions', 'partition_id'),
        ('limit_event_partitions', 'partition_key'),
        ('limit_event_partitions', 'partition_sha256'),
        ('raw_limit_list_d', 'trade_date'),
        ('raw_limit_list_d', 'ts_code'),
        ('raw_limit_list_d', 'limit'),
        ('raw_limit_list_d', 'source_row_hash'),
        ('raw_kpl_list', 'trade_date'),
        ('raw_kpl_list', 'ts_code'),
        ('raw_kpl_list', 'tag'),
        ('raw_kpl_list', 'source_row_hash'),
        ('raw_kpl_concept_cons', 'trade_date'),
        ('raw_kpl_concept_cons', 'ts_code'),
        ('raw_kpl_concept_cons', 'con_code'),
        ('raw_kpl_concept_cons', 'desc'),
        ('raw_kpl_concept_cons', 'source_row_hash'),
        ('raw_stk_auction', 'trade_date'),
        ('raw_stk_auction', 'ts_code'),
        ('raw_stk_auction', 'vol'),
        ('raw_stk_auction', 'float_share'),
        ('raw_stk_auction', 'source_row_hash')
)
SELECT expected.table_name, expected.column_name AS missing_column
FROM expected
LEFT JOIN information_schema.columns AS actual
  ON actual.table_schema = 'public'
 AND actual.table_name = expected.table_name
 AND actual.column_name = expected.column_name
WHERE actual.column_name IS NULL
ORDER BY expected.table_name, expected.column_name;

WITH expected(table_name, column_name) AS (
    VALUES
        ('limit_event_ingest_runs', 'run_id'),
        ('limit_event_ingest_runs', 'manifest_sha256'),
        ('limit_event_partitions', 'partition_id'),
        ('limit_event_partitions', 'partition_sha256'),
        ('raw_limit_list_d', 'limit'),
        ('raw_limit_list_d', 'source_row_hash'),
        ('raw_kpl_list', 'tag'),
        ('raw_kpl_list', 'source_row_hash'),
        ('raw_kpl_concept_cons', 'con_code'),
        ('raw_kpl_concept_cons', 'desc'),
        ('raw_stk_auction', 'vol'),
        ('raw_stk_auction', 'source_row_hash')
)
SELECT (count(*) > 0) AS has_missing_columns
FROM expected
LEFT JOIN information_schema.columns AS actual
  ON actual.table_schema = 'public'
 AND actual.table_name = expected.table_name
 AND actual.column_name = expected.column_name
WHERE actual.column_name IS NULL
\gset

\if :has_missing_columns
\echo '失败：涨停事件原始层关键字段不完整'
ROLLBACK;
\quit 3
\endif

SELECT conrelid::regclass::text AS table_name,
       conname AS constraint_name,
       contype AS constraint_type,
       convalidated AS is_valid
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY (ARRAY[
    'limit_event_ingest_runs'::regclass,
    'limit_event_partitions'::regclass,
    'raw_limit_list_d'::regclass,
    'raw_kpl_list'::regclass,
    'raw_kpl_concept_cons'::regclass,
    'raw_stk_auction'::regclass
])
ORDER BY table_name, constraint_name;

SELECT (count(*) > 0) AS has_invalid_constraints
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY (ARRAY[
    'limit_event_ingest_runs'::regclass,
    'limit_event_partitions'::regclass,
    'raw_limit_list_d'::regclass,
    'raw_kpl_list'::regclass,
    'raw_kpl_concept_cons'::regclass,
    'raw_stk_auction'::regclass
])
  AND NOT convalidated
\gset

\if :has_invalid_constraints
\echo '失败：存在尚未验证的约束'
ROLLBACK;
\quit 3
\endif

WITH expected(index_name) AS (
    VALUES
        ('idx_limit_event_partitions_source_date'),
        ('idx_limit_event_partitions_status'),
        ('idx_raw_limit_list_d_code_date'),
        ('idx_raw_limit_list_d_run'),
        ('idx_raw_kpl_list_code_date'),
        ('idx_raw_kpl_list_run'),
        ('idx_raw_kpl_concept_stock_date'),
        ('idx_raw_kpl_concept_theme_date'),
        ('idx_raw_kpl_concept_run'),
        ('idx_raw_stk_auction_code_date'),
        ('idx_raw_stk_auction_run')
)
SELECT expected.index_name AS missing_index
FROM expected
LEFT JOIN pg_catalog.pg_indexes AS actual
  ON actual.schemaname = 'public'
 AND actual.indexname = expected.index_name
WHERE actual.indexname IS NULL
ORDER BY expected.index_name;

WITH expected(index_name) AS (
    VALUES
        ('idx_limit_event_partitions_source_date'),
        ('idx_limit_event_partitions_status'),
        ('idx_raw_limit_list_d_code_date'),
        ('idx_raw_limit_list_d_run'),
        ('idx_raw_kpl_list_code_date'),
        ('idx_raw_kpl_list_run'),
        ('idx_raw_kpl_concept_stock_date'),
        ('idx_raw_kpl_concept_theme_date'),
        ('idx_raw_kpl_concept_run'),
        ('idx_raw_stk_auction_code_date'),
        ('idx_raw_stk_auction_run')
)
SELECT (count(*) > 0) AS has_missing_indexes
FROM expected
LEFT JOIN pg_catalog.pg_indexes AS actual
  ON actual.schemaname = 'public'
 AND actual.indexname = expected.index_name
WHERE actual.indexname IS NULL
\gset

\if :has_missing_indexes
\echo '失败：涨停事件原始层索引不完整'
ROLLBACK;
\quit 3
\endif

SELECT 'limit_event_ingest_runs' AS table_name, count(*)::bigint AS row_count
FROM limit_event_ingest_runs
UNION ALL
SELECT 'limit_event_partitions', count(*) FROM limit_event_partitions
UNION ALL
SELECT 'raw_limit_list_d', count(*) FROM raw_limit_list_d
UNION ALL
SELECT 'raw_kpl_list', count(*) FROM raw_kpl_list
UNION ALL
SELECT 'raw_kpl_concept_cons', count(*) FROM raw_kpl_concept_cons
UNION ALL
SELECT 'raw_stk_auction', count(*) FROM raw_stk_auction
ORDER BY table_name;

SELECT 'raw_limit_list_d' AS table_name,
       min(trade_date) AS min_date, max(trade_date) AS max_date
FROM raw_limit_list_d
UNION ALL
SELECT 'raw_kpl_list', min(trade_date), max(trade_date) FROM raw_kpl_list
UNION ALL
SELECT 'raw_kpl_concept_cons', min(trade_date), max(trade_date)
FROM raw_kpl_concept_cons
UNION ALL
SELECT 'raw_stk_auction', min(trade_date), max(trade_date) FROM raw_stk_auction
ORDER BY table_name;

SELECT 'raw_limit_list_d_source_mismatch' AS check_name, count(*) AS failures
FROM raw_limit_list_d WHERE source_endpoint <> 'limit_list_d'
UNION ALL
SELECT 'raw_kpl_list_source_mismatch', count(*)
FROM raw_kpl_list WHERE source_endpoint <> 'kpl_list'
UNION ALL
SELECT 'raw_kpl_concept_cons_source_mismatch', count(*)
FROM raw_kpl_concept_cons WHERE source_endpoint <> 'kpl_concept_cons'
UNION ALL
SELECT 'raw_stk_auction_source_mismatch', count(*)
FROM raw_stk_auction WHERE source_endpoint <> 'stk_auction'
UNION ALL
SELECT 'published_partition_without_hash', count(*)
FROM limit_event_partitions
WHERE status IN ('validated', 'published', 'no_change')
  AND partition_sha256 IS NULL;

\if :{?expect_empty}
SELECT (
    (SELECT count(*) FROM limit_event_ingest_runs)
    + (SELECT count(*) FROM limit_event_partitions)
    + (SELECT count(*) FROM raw_limit_list_d)
    + (SELECT count(*) FROM raw_kpl_list)
    + (SELECT count(*) FROM raw_kpl_concept_cons)
    + (SELECT count(*) FROM raw_stk_auction)
    > 0
) AS has_unexpected_rows
\gset

\if :has_unexpected_rows
\echo '失败：迁移后、回补前的目标表并非全空'
ROLLBACK;
\quit 3
\endif
\endif

ROLLBACK;
