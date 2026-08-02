-- READ ONLY: one source row per (trade_date, ts_code). This query does not
-- create temporary objects and does not write any database table.
WITH kpl_aggregated AS (
    SELECT
        trade_date,
        ts_code,
        array_agg(DISTINCT tag ORDER BY tag) AS kpl_tags,
        bool_or(tag IN ('涨停', '自然涨停')) AS kpl_has_u,
        bool_or(tag = '跌停') AS kpl_has_d,
        bool_or(tag = '炸板') AS kpl_has_z,
        bool_or(tag = '竞价') AS kpl_has_auction,
        array_agg(DISTINCT name ORDER BY name)
            FILTER (WHERE name IS NOT NULL AND name <> '') AS kpl_names,
        array_agg(DISTINCT theme ORDER BY theme)
            FILTER (WHERE theme IS NOT NULL AND theme <> '') AS kpl_themes,
        array_agg(DISTINCT lu_desc ORDER BY lu_desc)
            FILTER (WHERE lu_desc IS NOT NULL AND lu_desc <> '') AS kpl_lu_descs,
        array_agg(DISTINCT status ORDER BY status)
            FILTER (WHERE status IS NOT NULL AND status <> '') AS kpl_statuses,
        array_agg(DISTINCT lu_time ORDER BY lu_time)
            FILTER (WHERE lu_time IS NOT NULL AND lu_time <> '') AS kpl_lu_times,
        array_agg(DISTINCT ld_time ORDER BY ld_time)
            FILTER (WHERE ld_time IS NOT NULL AND ld_time <> '') AS kpl_ld_times,
        array_agg(DISTINCT open_time ORDER BY open_time)
            FILTER (WHERE open_time IS NOT NULL AND open_time <> '') AS kpl_open_times,
        array_agg(DISTINCT last_time ORDER BY last_time)
            FILTER (WHERE last_time IS NOT NULL AND last_time <> '') AS kpl_last_times,
        array_agg(DISTINCT pct_chg::text ORDER BY pct_chg::text)
            FILTER (WHERE pct_chg IS NOT NULL) AS kpl_pct_chg_values,
        array_agg(DISTINCT amount::text ORDER BY amount::text)
            FILTER (WHERE amount IS NOT NULL) AS kpl_amount_values,
        array_agg(DISTINCT turnover_rate::text ORDER BY turnover_rate::text)
            FILTER (WHERE turnover_rate IS NOT NULL) AS kpl_turnover_rate_values,
        array_agg(DISTINCT ingest_run_id::text ORDER BY ingest_run_id::text)
            AS kpl_ingest_run_ids,
        array_agg(DISTINCT source_row_hash ORDER BY source_row_hash)
            AS kpl_source_row_hashes,
        min(fetched_at) AS kpl_fetched_at_min,
        max(fetched_at) AS kpl_fetched_at_max,
        array_agg(DISTINCT availability_quality ORDER BY availability_quality)
            AS kpl_availability_qualities,
        array_agg(DISTINCT history_quality ORDER BY history_quality)
            AS kpl_history_qualities,
        bool_and(
            availability_quality = 'observed'
            AND history_quality = 'observed_forward'
            AND available_at IS NOT NULL
        ) AS kpl_all_observed_forward
    FROM raw_kpl_list
    WHERE trade_date BETWEEN :start_date AND :end_date
    GROUP BY trade_date, ts_code
    HAVING bool_or(tag IN ('涨停', '自然涨停', '跌停', '炸板'))
),
limit_events AS (
    SELECT *
    FROM raw_limit_list_d
    WHERE trade_date BETWEEN :start_date AND :end_date
)
SELECT
    COALESCE(l.trade_date, k.trade_date) AS trade_date,
    COALESCE(l.ts_code, k.ts_code) AS ts_code,
    l."limit" AS ll_limit,
    l.industry AS ll_industry,
    l.name AS ll_name,
    l.close AS ll_close,
    l.pct_chg AS ll_pct_chg,
    l.amount AS ll_amount,
    l.limit_amount AS ll_limit_amount,
    l.float_mv AS ll_float_mv,
    l.total_mv AS ll_total_mv,
    l.turnover_ratio AS ll_turnover_ratio,
    l.fd_amount AS ll_fd_amount,
    l.first_time AS ll_first_time,
    l.last_time AS ll_last_time,
    l.open_times AS ll_open_times,
    l.up_stat AS ll_up_stat,
    l.limit_times AS ll_limit_times,
    l.ingest_run_id::text AS ll_ingest_run_id,
    l.source_row_hash AS ll_source_row_hash,
    l.fetched_at AS ll_fetched_at,
    l.availability_quality AS ll_availability_quality,
    l.history_quality AS ll_history_quality,
    k.kpl_tags,
    k.kpl_has_u,
    k.kpl_has_d,
    k.kpl_has_z,
    k.kpl_has_auction,
    k.kpl_names,
    k.kpl_themes,
    k.kpl_lu_descs,
    k.kpl_statuses,
    k.kpl_lu_times,
    k.kpl_ld_times,
    k.kpl_open_times,
    k.kpl_last_times,
    k.kpl_pct_chg_values,
    k.kpl_amount_values,
    k.kpl_turnover_rate_values,
    k.kpl_ingest_run_ids,
    k.kpl_source_row_hashes,
    k.kpl_fetched_at_min,
    k.kpl_fetched_at_max,
    k.kpl_availability_qualities,
    k.kpl_history_qualities,
    k.kpl_all_observed_forward
FROM limit_events AS l
FULL OUTER JOIN kpl_aggregated AS k
  ON k.trade_date = l.trade_date
 AND k.ts_code = l.ts_code
ORDER BY trade_date, ts_code
