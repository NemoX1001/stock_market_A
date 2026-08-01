\set ON_ERROR_STOP on
\pset pager off

-- Independent read-only validation for one limit_list_d publication run.
-- Required variables: run_id, expected_rows, expected_partitions,
-- start_date, end_date, expected_reversed, expected_zero_time,
-- expected_zero_market, expected_fallback_partitions, expected_retries,
-- expected_request_count.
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
\if :{?expected_partitions}
\else
\echo '缺少 -v expected_partitions=...'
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
\if :{?expected_reversed}
\else
\echo '缺少 -v expected_reversed=...'
\quit 2
\endif
\if :{?expected_zero_time}
\else
\echo '缺少 -v expected_zero_time=...'
\quit 2
\endif
\if :{?expected_zero_market}
\else
\echo '缺少 -v expected_zero_market=...'
\quit 2
\endif
\if :{?expected_fallback_partitions}
\else
\echo '缺少 -v expected_fallback_partitions=...'
\quit 2
\endif
\if :{?expected_retries}
\else
\echo '缺少 -v expected_retries=...'
\quit 2
\endif
\if :{?expected_request_count}
\else
\echo '缺少 -v expected_request_count=...'
\quit 2
\endif

BEGIN TRANSACTION READ ONLY;

SELECT current_database() AS database_name,
       current_user AS database_user,
       current_setting('transaction_read_only') AS transaction_read_only;

SELECT run_id, source_endpoint, run_mode, status, start_date, end_date,
       request_count, received_row_count, written_row_count,
       published_partition_count, failed_partition_count,
       quality_summary, manifest_sha256, started_at, completed_at
FROM limit_event_ingest_runs
WHERE run_id = :'run_id'::uuid;

WITH parsed_times AS (
    SELECT first_time, last_time,
           CASE
             WHEN first_time IS NULL OR first_time = '' OR first_time = '0'
               THEN NULL
             WHEN first_time LIKE '%:%'
               THEN split_part(first_time, ':', 1)::integer * 3600
                  + split_part(first_time, ':', 2)::integer * 60
                  + split_part(first_time, ':', 3)::integer
             ELSE substring(lpad(first_time, 6, '0'), 1, 2)::integer * 3600
                + substring(lpad(first_time, 6, '0'), 3, 2)::integer * 60
                + substring(lpad(first_time, 6, '0'), 5, 2)::integer
           END AS first_seconds,
           CASE
             WHEN last_time IS NULL OR last_time = '' OR last_time = '0'
               THEN NULL
             WHEN last_time LIKE '%:%'
               THEN split_part(last_time, ':', 1)::integer * 3600
                  + split_part(last_time, ':', 2)::integer * 60
                  + split_part(last_time, ':', 3)::integer
             ELSE substring(lpad(last_time, 6, '0'), 1, 2)::integer * 3600
                + substring(lpad(last_time, 6, '0'), 3, 2)::integer * 60
                + substring(lpad(last_time, 6, '0'), 5, 2)::integer
           END AS last_seconds
    FROM raw_limit_list_d
    WHERE ingest_run_id = :'run_id'::uuid
), checks AS (
    SELECT 'run_row_count' AS check_name,
           (SELECT count(*) FROM limit_event_ingest_runs
            WHERE run_id = :'run_id'::uuid)::bigint AS actual,
           1::bigint AS expected
    UNION ALL
    SELECT 'run_is_published',
           (SELECT count(*) FROM limit_event_ingest_runs
            WHERE run_id = :'run_id'::uuid
              AND source_endpoint = 'limit_list_d'
              AND run_mode = 'backfill'
              AND status = 'published'
              AND start_date = :'start_date'
              AND end_date = :'end_date'
              AND written_row_count = :expected_rows
              AND published_partition_count = :expected_partitions
              AND request_count = :expected_request_count
              AND failed_partition_count = 0),
           1
    UNION ALL
    SELECT 'run_quality_summary', count(*), 1
    FROM limit_event_ingest_runs
    WHERE run_id = :'run_id'::uuid
      AND (quality_summary #>> '{source_quality_counts,first_time_after_last_time_rows}')::bigint
          = :expected_reversed::bigint
      AND (quality_summary #>> '{source_quality_counts,zero_time_sentinel_rows}')::bigint
          = :expected_zero_time::bigint
      AND (quality_summary #>> '{source_quality_counts,zero_market_placeholder_rows}')::bigint
          = :expected_zero_market::bigint
      AND quality_summary @> '{"zero_market_placeholder_excluded_from_research": true}'::jsonb
    UNION ALL
    SELECT 'raw_row_count', count(*), :expected_rows::bigint
    FROM raw_limit_list_d WHERE ingest_run_id = :'run_id'::uuid
    UNION ALL
    SELECT 'raw_unique_business_keys',
           count(DISTINCT (trade_date, ts_code, "limit")), :expected_rows::bigint
    FROM raw_limit_list_d WHERE ingest_run_id = :'run_id'::uuid
    UNION ALL
    SELECT 'raw_trade_dates', count(DISTINCT trade_date), :expected_partitions::bigint
    FROM raw_limit_list_d WHERE ingest_run_id = :'run_id'::uuid
    UNION ALL
    SELECT 'raw_date_bounds', count(*), 1
    FROM (
        SELECT min(trade_date) = :'start_date'
               AND max(trade_date) = :'end_date' AS passed
        FROM raw_limit_list_d WHERE ingest_run_id = :'run_id'::uuid
    ) AS bounds WHERE passed
    UNION ALL
    SELECT 'raw_provenance_and_hash', count(*), :expected_rows::bigint
    FROM raw_limit_list_d
    WHERE ingest_run_id = :'run_id'::uuid
      AND source_endpoint = 'limit_list_d'
      AND availability_quality = 'unknown'
      AND available_at IS NULL
      AND history_quality = CASE WHEN trade_date < '20200101'
            THEN 'pre_documented_history' ELSE 'documented_history' END
      AND source_row_hash ~ '^[0-9a-f]{64}$'
    UNION ALL
    SELECT 'raw_zero_time_sentinel', count(*), :expected_zero_time::bigint
    FROM raw_limit_list_d
    WHERE ingest_run_id = :'run_id'::uuid
      AND (first_time = '0' OR last_time = '0')
    UNION ALL
    SELECT 'raw_zero_market_placeholder', count(*), :expected_zero_market::bigint
    FROM raw_limit_list_d
    WHERE ingest_run_id = :'run_id'::uuid
      AND close = 0 AND pct_chg = -100
      AND (amount IS NULL OR amount = 0)
      AND (limit_amount IS NULL OR limit_amount = 0)
      AND (float_mv IS NULL OR float_mv = 0)
      AND (total_mv IS NULL OR total_mv = 0)
      AND (turnover_ratio IS NULL OR turnover_ratio = 0)
      AND (fd_amount IS NULL OR fd_amount = 0)
    UNION ALL
    SELECT 'raw_first_time_after_last_time', count(*), :expected_reversed::bigint
    FROM parsed_times
    WHERE first_seconds IS NOT NULL AND last_seconds IS NOT NULL
      AND first_seconds > last_seconds
    UNION ALL
    SELECT 'partition_row_count', count(*), :expected_partitions::bigint
    FROM limit_event_partitions WHERE run_id = :'run_id'::uuid
    UNION ALL
    SELECT 'partition_published_and_hashed', count(*), :expected_partitions::bigint
    FROM limit_event_partitions
    WHERE run_id = :'run_id'::uuid
      AND source_endpoint = 'limit_list_d'
      AND partition_key = 'all_limit_types'
      AND status = 'published'
      AND request_parameters_sha256 ~ '^[0-9a-f]{64}$'
      AND partition_sha256 ~ '^[0-9a-f]{64}$'
      AND raw_row_count = validated_row_count
    UNION ALL
    SELECT 'partition_exchange_fallbacks', count(*),
           :expected_fallback_partitions::bigint
    FROM limit_event_partitions
    WHERE run_id = :'run_id'::uuid AND hit_source_limit
    UNION ALL
    SELECT 'partition_retry_count', coalesce(sum(retry_count), 0),
           :expected_retries::bigint
    FROM limit_event_partitions WHERE run_id = :'run_id'::uuid
    UNION ALL
    SELECT 'partition_rows_reconcile_raw', count(*), 0
    FROM (
        SELECT trade_date, validated_row_count
        FROM limit_event_partitions WHERE run_id = :'run_id'::uuid
    ) AS partitions
    FULL JOIN (
        SELECT trade_date, count(*)::integer AS raw_rows
        FROM raw_limit_list_d WHERE ingest_run_id = :'run_id'::uuid
        GROUP BY trade_date
    ) AS raw USING (trade_date)
    WHERE partitions.validated_row_count IS DISTINCT FROM raw.raw_rows
    UNION ALL
    SELECT 'foreign_run_rows_in_range', count(*), 0
    FROM raw_limit_list_d
    WHERE trade_date BETWEEN :'start_date' AND :'end_date'
      AND ingest_run_id <> :'run_id'::uuid
)
SELECT check_name, actual, expected, actual = expected AS passed
FROM checks
ORDER BY check_name;

WITH parsed_times AS (
    SELECT CASE
             WHEN first_time IS NULL OR first_time = '' OR first_time = '0'
               THEN NULL
             WHEN first_time LIKE '%:%'
               THEN split_part(first_time, ':', 1)::integer * 3600
                  + split_part(first_time, ':', 2)::integer * 60
                  + split_part(first_time, ':', 3)::integer
             ELSE substring(lpad(first_time, 6, '0'), 1, 2)::integer * 3600
                + substring(lpad(first_time, 6, '0'), 3, 2)::integer * 60
                + substring(lpad(first_time, 6, '0'), 5, 2)::integer
           END AS first_seconds,
           CASE
             WHEN last_time IS NULL OR last_time = '' OR last_time = '0'
               THEN NULL
             WHEN last_time LIKE '%:%'
               THEN split_part(last_time, ':', 1)::integer * 3600
                  + split_part(last_time, ':', 2)::integer * 60
                  + split_part(last_time, ':', 3)::integer
             ELSE substring(lpad(last_time, 6, '0'), 1, 2)::integer * 3600
                + substring(lpad(last_time, 6, '0'), 3, 2)::integer * 60
                + substring(lpad(last_time, 6, '0'), 5, 2)::integer
           END AS last_seconds
    FROM raw_limit_list_d WHERE ingest_run_id = :'run_id'::uuid
), checks AS (
    SELECT (SELECT count(*) FROM limit_event_ingest_runs
            WHERE run_id = :'run_id'::uuid
              AND source_endpoint = 'limit_list_d'
              AND status = 'published'
              AND written_row_count = :expected_rows
              AND published_partition_count = :expected_partitions
              AND request_count = :expected_request_count) = 1 AS passed
    UNION ALL
    SELECT (SELECT count(*) FROM limit_event_ingest_runs
            WHERE run_id = :'run_id'::uuid
              AND (quality_summary #>> '{source_quality_counts,first_time_after_last_time_rows}')::bigint
                  = :expected_reversed::bigint
              AND (quality_summary #>> '{source_quality_counts,zero_time_sentinel_rows}')::bigint
                  = :expected_zero_time::bigint
              AND (quality_summary #>> '{source_quality_counts,zero_market_placeholder_rows}')::bigint
                  = :expected_zero_market::bigint
              AND quality_summary @> '{"zero_market_placeholder_excluded_from_research": true}'::jsonb) = 1
    UNION ALL
    SELECT (SELECT count(*) FROM raw_limit_list_d
            WHERE ingest_run_id = :'run_id'::uuid) = :expected_rows::bigint
    UNION ALL
    SELECT (SELECT count(DISTINCT (trade_date, ts_code, "limit"))
            FROM raw_limit_list_d
            WHERE ingest_run_id = :'run_id'::uuid) = :expected_rows::bigint
    UNION ALL
    SELECT NOT EXISTS (
        SELECT 1 FROM raw_limit_list_d
        WHERE ingest_run_id = :'run_id'::uuid
          AND (source_endpoint <> 'limit_list_d'
               OR availability_quality <> 'unknown'
               OR available_at IS NOT NULL
               OR history_quality <> CASE WHEN trade_date < '20200101'
                    THEN 'pre_documented_history'
                    ELSE 'documented_history' END
               OR source_row_hash !~ '^[0-9a-f]{64}$')
    )
    UNION ALL
    SELECT (SELECT count(*) FROM raw_limit_list_d
            WHERE ingest_run_id = :'run_id'::uuid
              AND (first_time = '0' OR last_time = '0'))
           = :expected_zero_time::bigint
    UNION ALL
    SELECT (SELECT count(*) FROM raw_limit_list_d
            WHERE ingest_run_id = :'run_id'::uuid
              AND close = 0 AND pct_chg = -100
              AND (amount IS NULL OR amount = 0)
              AND (limit_amount IS NULL OR limit_amount = 0)
              AND (float_mv IS NULL OR float_mv = 0)
              AND (total_mv IS NULL OR total_mv = 0)
              AND (turnover_ratio IS NULL OR turnover_ratio = 0)
              AND (fd_amount IS NULL OR fd_amount = 0))
           = :expected_zero_market::bigint
    UNION ALL
    SELECT (SELECT count(*) FROM parsed_times
            WHERE first_seconds IS NOT NULL AND last_seconds IS NOT NULL
              AND first_seconds > last_seconds) = :expected_reversed::bigint
    UNION ALL
    SELECT (SELECT count(*) FROM limit_event_partitions
            WHERE run_id = :'run_id'::uuid
              AND source_endpoint = 'limit_list_d'
              AND partition_key = 'all_limit_types'
              AND status = 'published') = :expected_partitions::bigint
    UNION ALL
    SELECT (SELECT count(*) FROM limit_event_partitions
            WHERE run_id = :'run_id'::uuid AND hit_source_limit)
           = :expected_fallback_partitions::bigint
    UNION ALL
    SELECT (SELECT coalesce(sum(retry_count), 0)
            FROM limit_event_partitions WHERE run_id = :'run_id'::uuid)
           = :expected_retries::bigint
    UNION ALL
    SELECT NOT EXISTS (
        SELECT 1
        FROM (
            SELECT trade_date, validated_row_count
            FROM limit_event_partitions WHERE run_id = :'run_id'::uuid
        ) AS partitions
        FULL JOIN (
            SELECT trade_date, count(*)::integer AS raw_rows
            FROM raw_limit_list_d WHERE ingest_run_id = :'run_id'::uuid
            GROUP BY trade_date
        ) AS raw USING (trade_date)
        WHERE partitions.validated_row_count IS DISTINCT FROM raw.raw_rows
    )
    UNION ALL
    SELECT NOT EXISTS (
        SELECT 1 FROM raw_limit_list_d
        WHERE trade_date BETWEEN :'start_date' AND :'end_date'
          AND ingest_run_id <> :'run_id'::uuid
    )
)
SELECT bool_and(passed) AS all_checks_passed FROM checks
\gset

\if :all_checks_passed
\echo 'limit_list_d 发布独立只读验收通过'
\else
\echo '失败：limit_list_d 发布独立只读验收未通过'
ROLLBACK;
\quit 3
\endif

ROLLBACK;
