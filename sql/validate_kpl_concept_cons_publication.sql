\set ON_ERROR_STOP on
\pset pager off

-- Independent read-only validation for one kpl_concept_cons publication run.
-- Required variables: run_id, expected_rows, expected_partitions,
-- expected_published, expected_empty, start_date, end_date.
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
\if :{?expected_published}
\else
\echo '缺少 -v expected_published=...'
\quit 2
\endif
\if :{?expected_empty}
\else
\echo '缺少 -v expected_empty=...'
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

BEGIN TRANSACTION READ ONLY;

SELECT current_database() AS database_name,
       current_user AS database_user,
       current_setting('transaction_read_only') AS transaction_read_only;

SELECT run_id, source_endpoint, run_mode, status, start_date, end_date,
       request_count, received_row_count, written_row_count,
       published_partition_count, empty_partition_count, failed_partition_count,
       manifest_sha256, started_at, completed_at
FROM limit_event_ingest_runs
WHERE run_id = :'run_id'::uuid;

WITH checks AS (
    SELECT 'run_row_count' AS check_name,
           (SELECT count(*) FROM limit_event_ingest_runs
            WHERE run_id = :'run_id'::uuid)::bigint AS actual,
           1::bigint AS expected
    UNION ALL
    SELECT 'run_is_published',
           (SELECT count(*) FROM limit_event_ingest_runs
            WHERE run_id = :'run_id'::uuid
              AND source_endpoint = 'kpl_concept_cons'
              AND run_mode = 'backfill'
              AND status = 'published'
              AND start_date = :'start_date'
              AND end_date = :'end_date'
              AND written_row_count = :expected_rows
              AND published_partition_count = :expected_published
              AND empty_partition_count = :expected_empty
              AND failed_partition_count = 0),
           1
    UNION ALL
    SELECT 'raw_row_count', count(*), :expected_rows::bigint
    FROM raw_kpl_concept_cons WHERE ingest_run_id = :'run_id'::uuid
    UNION ALL
    SELECT 'raw_unique_business_keys',
           count(DISTINCT (trade_date, ts_code, con_code)),
           :expected_rows::bigint
    FROM raw_kpl_concept_cons WHERE ingest_run_id = :'run_id'::uuid
    UNION ALL
    SELECT 'raw_trade_dates', count(DISTINCT trade_date),
           :expected_published::bigint
    FROM raw_kpl_concept_cons WHERE ingest_run_id = :'run_id'::uuid
    UNION ALL
    SELECT 'raw_date_bounds', count(*), 1
    FROM (
        SELECT min(trade_date) = :'start_date'
               AND max(trade_date) = :'end_date' AS passed
        FROM raw_kpl_concept_cons WHERE ingest_run_id = :'run_id'::uuid
    ) AS bounds WHERE passed
    UNION ALL
    SELECT 'raw_provenance_and_hash', count(*), :expected_rows::bigint
    FROM raw_kpl_concept_cons
    WHERE ingest_run_id = :'run_id'::uuid
      AND source_endpoint = 'kpl_concept_cons'
      AND availability_quality = 'unknown'
      AND available_at IS NULL
      AND history_quality = 'documented_history'
      AND source_row_hash ~ '^[0-9a-f]{64}$'
    UNION ALL
    SELECT 'partition_row_count', count(*), :expected_partitions::bigint
    FROM limit_event_partitions WHERE run_id = :'run_id'::uuid
    UNION ALL
    SELECT 'partition_published_and_hashed', count(*),
           :expected_published::bigint
    FROM limit_event_partitions
    WHERE run_id = :'run_id'::uuid
      AND source_endpoint = 'kpl_concept_cons'
      AND partition_key = 'all_concepts'
      AND status = 'published'
      AND request_parameters_sha256 ~ '^[0-9a-f]{64}$'
      AND partition_sha256 ~ '^[0-9a-f]{64}$'
      AND raw_row_count = validated_row_count
    UNION ALL
    SELECT 'partition_empty_consistent', count(*), :expected_empty::bigint
    FROM limit_event_partitions
    WHERE run_id = :'run_id'::uuid
      AND source_endpoint = 'kpl_concept_cons'
      AND partition_key = 'all_concepts'
      AND status = 'empty'
      AND raw_row_count = 0
      AND validated_row_count = 0
    UNION ALL
    SELECT 'partition_rows_reconcile_raw', count(*), 0
    FROM (
        SELECT trade_date, validated_row_count
        FROM limit_event_partitions WHERE run_id = :'run_id'::uuid
    ) AS partitions
    FULL JOIN (
        SELECT trade_date, count(*)::integer AS raw_rows
        FROM raw_kpl_concept_cons WHERE ingest_run_id = :'run_id'::uuid
        GROUP BY trade_date
    ) AS raw USING (trade_date)
    WHERE partitions.validated_row_count
          IS DISTINCT FROM COALESCE(raw.raw_rows, 0)
    UNION ALL
    SELECT 'foreign_run_rows_in_range', count(*), 0
    FROM raw_kpl_concept_cons
    WHERE trade_date BETWEEN :'start_date' AND :'end_date'
      AND ingest_run_id <> :'run_id'::uuid
)
SELECT check_name, actual, expected, actual = expected AS passed
FROM checks
ORDER BY check_name;

WITH checks AS (
    SELECT (SELECT count(*) FROM limit_event_ingest_runs
            WHERE run_id = :'run_id'::uuid) = 1 AS passed
    UNION ALL
    SELECT (SELECT count(*) FROM limit_event_ingest_runs
            WHERE run_id = :'run_id'::uuid
              AND source_endpoint = 'kpl_concept_cons'
              AND run_mode = 'backfill'
              AND status = 'published'
              AND start_date = :'start_date'
              AND end_date = :'end_date'
              AND written_row_count = :expected_rows
              AND published_partition_count = :expected_published
              AND empty_partition_count = :expected_empty
              AND failed_partition_count = 0) = 1
    UNION ALL
    SELECT (SELECT count(*) FROM raw_kpl_concept_cons
            WHERE ingest_run_id = :'run_id'::uuid) = :expected_rows::bigint
    UNION ALL
    SELECT (SELECT count(DISTINCT (trade_date, ts_code, con_code))
            FROM raw_kpl_concept_cons
            WHERE ingest_run_id = :'run_id'::uuid) = :expected_rows::bigint
    UNION ALL
    SELECT (SELECT count(*) FROM limit_event_partitions
            WHERE run_id = :'run_id'::uuid) = :expected_partitions::bigint
    UNION ALL
    SELECT (SELECT min(trade_date) = :'start_date'
                   AND max(trade_date) = :'end_date'
            FROM raw_kpl_concept_cons WHERE ingest_run_id = :'run_id'::uuid)
    UNION ALL
    SELECT NOT EXISTS (
        SELECT 1 FROM raw_kpl_concept_cons
        WHERE ingest_run_id = :'run_id'::uuid
          AND (source_endpoint <> 'kpl_concept_cons'
               OR availability_quality <> 'unknown'
               OR available_at IS NOT NULL
               OR history_quality <> 'documented_history'
               OR source_row_hash !~ '^[0-9a-f]{64}$')
    )
    UNION ALL
    SELECT NOT EXISTS (
        SELECT 1 FROM limit_event_partitions
        WHERE run_id = :'run_id'::uuid
          AND NOT (
              (status = 'published'
               AND partition_sha256 IS NOT NULL
               AND request_parameters_sha256 ~ '^[0-9a-f]{64}$')
              OR (status = 'empty'
                  AND raw_row_count = 0
                  AND validated_row_count = 0)
          )
    )
    UNION ALL
    SELECT NOT EXISTS (
        SELECT 1
        FROM (
            SELECT trade_date, validated_row_count
            FROM limit_event_partitions WHERE run_id = :'run_id'::uuid
        ) AS partitions
        FULL JOIN (
            SELECT trade_date, count(*)::integer AS raw_rows
            FROM raw_kpl_concept_cons WHERE ingest_run_id = :'run_id'::uuid
            GROUP BY trade_date
        ) AS raw USING (trade_date)
        WHERE partitions.validated_row_count
              IS DISTINCT FROM COALESCE(raw.raw_rows, 0)
    )
    UNION ALL
    SELECT NOT EXISTS (
        SELECT 1 FROM raw_kpl_concept_cons
        WHERE trade_date BETWEEN :'start_date' AND :'end_date'
          AND ingest_run_id <> :'run_id'::uuid
    )
)
SELECT bool_and(passed) AS all_checks_passed FROM checks
\gset

\if :all_checks_passed
\echo 'kpl_concept_cons 发布独立只读验收通过'
\else
\echo '失败：kpl_concept_cons 发布独立只读验收未通过'
ROLLBACK;
\quit 3
\endif

ROLLBACK;
