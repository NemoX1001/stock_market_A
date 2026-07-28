\set ON_ERROR_STOP on
\pset pager off

\if :{?start_date}
\else
\echo '必须通过 -v start_date=YYYYMMDD 指定开始日期'
\quit 2
\endif

\if :{?end_date}
\else
\echo '必须通过 -v end_date=YYYYMMDD 指定结束日期'
\quit 2
\endif

BEGIN;

CREATE TEMP TABLE rebuild_parameters AS
SELECT :'start_date'::text AS start_date,
       :'end_date'::text AS end_date;

DO $migration_guard$
DECLARE
    start_value text;
    end_value text;
BEGIN
    SELECT start_date, end_date
    INTO start_value, end_value
    FROM rebuild_parameters;

    IF start_value !~ '^\d{8}$'
       OR end_value !~ '^\d{8}$'
       OR to_char(to_date(start_value, 'YYYYMMDD'), 'YYYYMMDD') <> start_value
       OR to_char(to_date(end_value, 'YYYYMMDD'), 'YYYYMMDD') <> end_value
       OR start_value > end_value THEN
        RAISE EXCEPTION '非法日期范围: % - %', start_value, end_value;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM daily_price, rebuild_parameters
        WHERE trade_date BETWEEN start_date AND end_date
          AND up_limit IS NULL
          AND is_limit IS NULL
    ) THEN
        RAISE EXCEPTION '范围内同时缺少 up_limit 和 is_limit，无法安全重算';
    END IF;
END
$migration_guard$;

CREATE TEMP TABLE recalculated_limit_streaks AS
WITH base AS (
    SELECT DISTINCT ON (dp.ts_code)
           dp.ts_code,
           coalesce(dp.limit_times, 0) AS base_streak
    FROM daily_price AS dp, rebuild_parameters AS params
    WHERE dp.trade_date < params.start_date
    ORDER BY dp.ts_code, dp.trade_date DESC
),
flags AS (
    SELECT dp.ts_code,
           dp.trade_date,
           dp.is_limit AS old_is_limit,
           dp.limit_times AS old_streak,
           CASE
               WHEN dp.up_limit IS NOT NULL AND dp.up_limit > 0
                   THEN dp.close >= dp.up_limit - 0.01
               ELSE coalesce(dp.is_limit, false)
           END AS new_is_limit,
           coalesce(base.base_streak, 0) AS base_streak
    FROM daily_price AS dp
    CROSS JOIN rebuild_parameters AS params
    LEFT JOIN base USING (ts_code)
    WHERE dp.trade_date BETWEEN params.start_date AND params.end_date
),
grouped AS (
    SELECT *,
           sum((NOT new_is_limit)::integer) OVER (
               PARTITION BY ts_code
               ORDER BY trade_date
               ROWS UNBOUNDED PRECEDING
           ) AS reset_group
    FROM flags
)
SELECT ts_code,
       trade_date,
       old_is_limit,
       old_streak,
       new_is_limit,
       CASE
           WHEN new_is_limit THEN (
               sum(new_is_limit::integer) OVER (
                   PARTITION BY ts_code, reset_group
                   ORDER BY trade_date
                   ROWS UNBOUNDED PRECEDING
               ) + CASE WHEN reset_group = 0 THEN base_streak ELSE 0 END
           )::integer
           ELSE 0
       END AS new_streak
FROM grouped;

CREATE UNIQUE INDEX ON recalculated_limit_streaks (ts_code, trade_date);
ANALYZE recalculated_limit_streaks;

SELECT count(*) AS rows_scanned,
       count(*) FILTER (
           WHERE old_is_limit IS DISTINCT FROM new_is_limit
       ) AS is_limit_changes,
       count(*) FILTER (
           WHERE old_streak IS DISTINCT FROM new_streak
       ) AS streak_changes
FROM recalculated_limit_streaks;

UPDATE daily_price AS dp
SET is_limit = rebuilt.new_is_limit,
    limit_times = rebuilt.new_streak
FROM recalculated_limit_streaks AS rebuilt
WHERE dp.ts_code = rebuilt.ts_code
  AND dp.trade_date = rebuilt.trade_date
  AND (
      dp.is_limit IS DISTINCT FROM rebuilt.new_is_limit
      OR dp.limit_times IS DISTINCT FROM rebuilt.new_streak
  );

DO $migration_validate$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM daily_price, rebuild_parameters
        WHERE trade_date BETWEEN start_date AND end_date
          AND up_limit IS NOT NULL
          AND (limit_times >= 1) IS DISTINCT FROM (close >= up_limit - 0.01)
    ) THEN
        RAISE EXCEPTION '迁移后 limit_times 与官方涨停价仍不一致';
    END IF;
END
$migration_validate$;

SELECT dp.trade_date,
       count(*) FILTER (WHERE dp.limit_times >= 1) AS limit_count,
       max(dp.limit_times) AS max_streak
FROM daily_price AS dp, rebuild_parameters AS params
WHERE dp.trade_date = params.end_date
GROUP BY dp.trade_date;

\if :{?dry_run}
\echo 'dry_run 已启用：回滚本次连板重算'
ROLLBACK;
\else
COMMIT;
\endif
