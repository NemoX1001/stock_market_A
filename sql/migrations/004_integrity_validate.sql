-- Read-only post-migration validation.
BEGIN TRANSACTION READ ONLY;

SELECT indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'public'
  AND indexname IN (
    'uq_daily_price_code_date', 'uq_daily_basic_code_date',
    'uq_stock_basic_code', 'uq_tdx_concepts_code_block',
    'uq_fina_indicator_code_period', 'uq_limit_details_code_date',
    'uq_index_daily_code_date'
  )
ORDER BY indexname;

SELECT 'fina_indicator_duplicate_key' AS check_name, count(*) AS failures
FROM (
  SELECT 1 FROM fina_indicator GROUP BY ts_code, end_date HAVING count(*) > 1
) s
UNION ALL
SELECT 'top_list_exact_duplicate', count(*) FROM (
  SELECT 1 FROM top_list
  GROUP BY trade_date, ts_code, name, p_change, amount, net_buy, reason
  HAVING count(*) > 1
) s;

ROLLBACK;
