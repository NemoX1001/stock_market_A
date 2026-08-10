\set ON_ERROR_STOP on
\pset pager off

-- Independent read-only validation for one stk_auction availability backfill run.
-- Required variables: run_id, expected_rows, expected_trade_dates,
-- start_date, end_date.
-- Optional: expected_quality (default documented), expected_time (default 09:29:00),
-- expected_timezone (default Asia/Shanghai).
\if :{?run_id}
\else
\echo '缺少 -v run_id=...'
\quit 2
\endif
\if :{?expected_rows}
\else
\echo '缺少 -v expected_rows=...'
\quit 2
\endif
\if :{?expected_trade_dates}
\else
\echo '缺少 -v expected_trade_dates=...'
\quit 2
\endif
\if :{?start_date}
\else
\echo '缺少 -v start_date=YYYYMMDD'
\quit 2
\endif
\if :{?end_date}
\else
\echo '缺少 -v end_date=YYYYMMDD'
\quit 2
\endif
\if :{?expected_quality}
\else
\set expected_quality 'documented'
\endif
\if :{?expected_time}
\else
\set expected_time '09:29:00'
\endif
\if :{?expected_timezone}
\else
\set expected_timezone 'Asia/Shanghai'
\endif

BEGIN TRANSACTION READ ONLY;

SELECT current_database() AS database_name,
       current_user AS database_user,
       current_setting('transaction_read_only') AS transaction_read_only;

SELECT run_id, source_endpoint, run_mode, status, start_date, end_date,
       request_count, received_row_count, written_row_count,
       published_partition_count, empty_partition_count, failed_partition_count,
       manifest_sha256, source_parameters->>'operation' AS operation,
       started_at, completed_at
FROM limit_event_ingest_runs
WHERE run_id = :'run_id'::uuid;

WITH checks AS (
    SELECT 'run_record' AS check_name,
           EXISTS (
               SELECT 1 FROM limit_event_ingest_runs
               WHERE run_id = :'run_id'::uuid
                 AND source_endpoint = 'stk_auction'
                 AND run_mode = 'backfill'
                 AND status = 'published'
                 AND start_date = :'start_date'
                 AND end_date = :'end_date'
                 AND written_row_count = :expected_rows
                 AND received_row_count = :expected_rows
                 AND request_count = 0
                 AND published_partition_count = 0
                 AND empty_partition_count = 0
                 AND failed_partition_count = 0
                 AND source_parameters->>'operation'
                     = 'availability_quality_backfill'
           ) AS passed
    UNION ALL
    SELECT 'raw_row_count',
           (SELECT count(*) FROM raw_stk_auction) = :expected_rows::bigint
    UNION ALL
    SELECT 'raw_unique_business_keys',
           (SELECT count(DISTINCT (trade_date, ts_code))
            FROM raw_stk_auction) = :expected_rows::bigint
    UNION ALL
    SELECT 'raw_trade_dates',
           (SELECT count(DISTINCT trade_date)
            FROM raw_stk_auction) = :expected_trade_dates::bigint
    UNION ALL
    SELECT 'raw_date_bounds',
           (SELECT min(trade_date) = :'start_date'
                   AND max(trade_date) = :'end_date'
            FROM raw_stk_auction)
    UNION ALL
    SELECT 'unknown_residue',
           (SELECT count(*) FROM raw_stk_auction
            WHERE availability_quality = 'unknown'
               OR available_at IS NULL) = 0
    UNION ALL
    SELECT 'documented_count',
           (SELECT count(*) FROM raw_stk_auction
            WHERE availability_quality = :'expected_quality')
               = :expected_rows::bigint
    UNION ALL
    SELECT 'available_at_rule',
           (SELECT count(*) FROM raw_stk_auction
            WHERE availability_quality = :'expected_quality'
              AND available_at IS DISTINCT FROM
                  (to_date(trade_date, 'YYYYMMDD') + TIME :'expected_time')
                  AT TIME ZONE :'expected_timezone') = 0
    UNION ALL
    SELECT 'source_row_hash_format',
           (SELECT count(*) FROM raw_stk_auction
            WHERE source_row_hash !~ '^[0-9a-f]{64}$') = 0
    UNION ALL
    SELECT 'history_quality_preserved',
           (SELECT count(*) FROM raw_stk_auction
            WHERE history_quality <> 'documented_history') = 0
)
SELECT check_name, passed FROM checks ORDER BY check_name;

WITH checks AS (
    SELECT 'run_record' AS check_name,
           EXISTS (
               SELECT 1 FROM limit_event_ingest_runs
               WHERE run_id = :'run_id'::uuid
                 AND source_endpoint = 'stk_auction'
                 AND run_mode = 'backfill'
                 AND status = 'published'
                 AND start_date = :'start_date'
                 AND end_date = :'end_date'
                 AND written_row_count = :expected_rows
                 AND received_row_count = :expected_rows
                 AND request_count = 0
                 AND published_partition_count = 0
                 AND empty_partition_count = 0
                 AND failed_partition_count = 0
                 AND source_parameters->>'operation'
                     = 'availability_quality_backfill'
           ) AS passed
    UNION ALL
    SELECT 'raw_row_count',
           (SELECT count(*) FROM raw_stk_auction) = :expected_rows::bigint
    UNION ALL
    SELECT 'raw_unique_business_keys',
           (SELECT count(DISTINCT (trade_date, ts_code))
            FROM raw_stk_auction) = :expected_rows::bigint
    UNION ALL
    SELECT 'raw_trade_dates',
           (SELECT count(DISTINCT trade_date)
            FROM raw_stk_auction) = :expected_trade_dates::bigint
    UNION ALL
    SELECT 'raw_date_bounds',
           (SELECT min(trade_date) = :'start_date'
                   AND max(trade_date) = :'end_date'
            FROM raw_stk_auction)
    UNION ALL
    SELECT 'unknown_residue',
           (SELECT count(*) FROM raw_stk_auction
            WHERE availability_quality = 'unknown'
               OR available_at IS NULL) = 0
    UNION ALL
    SELECT 'documented_count',
           (SELECT count(*) FROM raw_stk_auction
            WHERE availability_quality = :'expected_quality')
               = :expected_rows::bigint
    UNION ALL
    SELECT 'available_at_rule',
           (SELECT count(*) FROM raw_stk_auction
            WHERE availability_quality = :'expected_quality'
              AND available_at IS DISTINCT FROM
                  (to_date(trade_date, 'YYYYMMDD') + TIME :'expected_time')
                  AT TIME ZONE :'expected_timezone') = 0
    UNION ALL
    SELECT 'source_row_hash_format',
           (SELECT count(*) FROM raw_stk_auction
            WHERE source_row_hash !~ '^[0-9a-f]{64}$') = 0
    UNION ALL
    SELECT 'history_quality_preserved',
           (SELECT count(*) FROM raw_stk_auction
            WHERE history_quality <> 'documented_history') = 0
)
SELECT bool_and(passed) AS all_checks_passed FROM checks
\gset

\if :all_checks_passed
\echo 'stk_auction 竞价 available_at 回填独立只读验收通过'
\else
\echo '失败：stk_auction 竞价 available_at 回填独立只读验收未通过'
ROLLBACK;
\quit 3
\endif

ROLLBACK;
