\set ON_ERROR_STOP on
\pset pager off

BEGIN TRANSACTION READ ONLY;

SELECT current_database() AS database_name,
       current_user AS database_user,
       pg_size_pretty(pg_database_size(current_database())) AS database_size,
       current_setting('server_version') AS server_version;

SELECT tablename
FROM pg_catalog.pg_tables
WHERE schemaname = 'public'
ORDER BY tablename;

SELECT format(
           'SELECT %L AS table_name, count(*)::bigint AS row_count FROM %I.%I;',
           tablename,
           schemaname,
           tablename
       )
FROM pg_catalog.pg_tables
WHERE schemaname = 'public'
ORDER BY tablename
\gexec

SELECT 'daily_price' AS table_name,
       min(trade_date) AS min_date,
       max(trade_date) AS max_date
FROM daily_price
UNION ALL
SELECT 'daily_basic', min(trade_date), max(trade_date)
FROM daily_basic
UNION ALL
SELECT 'stock_moneyflow', min(trade_date), max(trade_date)
FROM stock_moneyflow
UNION ALL
SELECT 'top_list', min(trade_date), max(trade_date)
FROM top_list
UNION ALL
SELECT 'top_list_detail', min(trade_date), max(trade_date)
FROM top_list_detail
UNION ALL
SELECT 'strategy_picks', min(trade_date), max(trade_date)
FROM strategy_picks
UNION ALL
SELECT 'limit_details', min(trade_date), max(trade_date)
FROM limit_details
UNION ALL
SELECT 'fina_indicator', min(end_date), max(end_date)
FROM fina_indicator
ORDER BY table_name;

SELECT conrelid::regclass::text AS table_name,
       conname AS constraint_name,
       contype AS constraint_type,
       convalidated AS is_valid
FROM pg_catalog.pg_constraint
WHERE connamespace = 'public'::regnamespace
ORDER BY table_name, constraint_name;

SELECT tablename AS table_name,
       indexname AS index_name,
       indexdef
FROM pg_catalog.pg_indexes
WHERE schemaname = 'public'
ORDER BY tablename, indexname;

SELECT count(*) AS fina_duplicate_groups,
       coalesce(sum(group_size - 1), 0)::bigint AS fina_duplicate_rows
FROM (
    SELECT count(*) AS group_size
    FROM fina_indicator
    GROUP BY ts_code, end_date
    HAVING count(*) > 1
) AS duplicates;

SELECT count(*) AS top_list_exact_duplicate_groups,
       coalesce(sum(group_size - 1), 0)::bigint AS top_list_exact_duplicate_rows
FROM (
    SELECT count(*) AS group_size
    FROM top_list
    GROUP BY ts_code, trade_date, name, reason, net_buy, amount
    HAVING count(*) > 1
) AS duplicates;

ROLLBACK;
