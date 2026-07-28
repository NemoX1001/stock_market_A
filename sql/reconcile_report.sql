\set ON_ERROR_STOP on
\pset pager off

\if :{?trade_date}
\else
\echo '必须通过 -v trade_date=YYYYMMDD 指定报表日期'
\quit 2
\endif

BEGIN TRANSACTION READ ONLY;

SELECT :'trade_date' AS trade_date,
       (SELECT count(*) FROM daily_price WHERE trade_date = :'trade_date') AS daily_price_rows,
       (SELECT count(*) FROM daily_basic WHERE trade_date = :'trade_date') AS daily_basic_rows,
       (SELECT count(*) FROM stock_moneyflow WHERE trade_date = :'trade_date') AS moneyflow_rows,
       (SELECT count(*) FROM top_list WHERE trade_date = :'trade_date') AS top_list_event_rows,
       (SELECT count(DISTINCT ts_code) FROM top_list WHERE trade_date = :'trade_date') AS top_list_report_rows,
       (SELECT count(*) FROM top_list_detail WHERE trade_date = :'trade_date') AS top_list_detail_rows,
       (SELECT count(*) FROM limit_details WHERE trade_date = :'trade_date') AS limit_detail_rows,
       (SELECT count(*) FROM strategy_picks WHERE trade_date = :'trade_date') AS strategy_rows;

WITH metrics AS (
    SELECT count(*) FILTER (WHERE limit_times >= 1) AS limit_count,
           count(*) FILTER (WHERE close >= up_limit - 0.01) AS sealed_count,
           count(*) FILTER (
               WHERE high >= up_limit - 0.01
                 AND close < up_limit - 0.01
           ) AS broken_count
    FROM daily_price
    WHERE trade_date = :'trade_date'
)
SELECT limit_count,
       sealed_count,
       broken_count,
       round(100.0 * broken_count / nullif(sealed_count + broken_count, 0), 6)
           AS broken_rate_pct
FROM metrics;

SELECT strategy_name,
       count(*) AS row_count,
       count(DISTINCT ts_code) AS stock_count
FROM strategy_picks
WHERE trade_date = :'trade_date'
GROUP BY strategy_name
ORDER BY strategy_name;

SELECT 'daily_price_duplicate_keys' AS check_name,
       count(*) AS failure_count
FROM (
    SELECT 1 FROM daily_price
    WHERE trade_date = :'trade_date'
    GROUP BY ts_code, trade_date
    HAVING count(*) > 1
) AS failures
UNION ALL
SELECT 'daily_basic_duplicate_keys', count(*)
FROM (
    SELECT 1 FROM daily_basic
    WHERE trade_date = :'trade_date'
    GROUP BY ts_code, trade_date
    HAVING count(*) > 1
) AS failures
UNION ALL
SELECT 'top_list_exact_duplicate_rows', COALESCE(sum(row_count - 1), 0)
FROM (
    SELECT count(*) AS row_count
    FROM top_list
    WHERE trade_date = :'trade_date'
    GROUP BY trade_date, ts_code, name, p_change, amount, net_buy, reason
    HAVING count(*) > 1
) AS failures
UNION ALL
SELECT 'strategy_duplicate_keys', count(*)
FROM (
    SELECT 1 FROM strategy_picks
    WHERE trade_date = :'trade_date'
    GROUP BY strategy_name, ts_code
    HAVING count(*) > 1
) AS failures
UNION ALL
SELECT 'strategy_missing_buy_price', count(*)
FROM strategy_picks
WHERE trade_date = :'trade_date'
  AND (buy_price IS NULL OR buy_price <= 0);

ROLLBACK;
