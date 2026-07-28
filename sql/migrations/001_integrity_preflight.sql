-- Read-only preflight. The known financial duplicate result becomes 0 after 002;
-- every other result must already be 0 before any mutating migration is run.
BEGIN TRANSACTION READ ONLY;

SELECT 'daily_price_null_key' AS check_name, count(*) AS failures
FROM daily_price WHERE ts_code IS NULL OR trade_date IS NULL
UNION ALL
SELECT 'daily_price_duplicate_key', count(*) FROM (
  SELECT 1 FROM daily_price GROUP BY ts_code, trade_date HAVING count(*) > 1
) s
UNION ALL
SELECT 'daily_basic_null_key', count(*)
FROM daily_basic WHERE ts_code IS NULL OR trade_date IS NULL
UNION ALL
SELECT 'daily_basic_duplicate_key', count(*) FROM (
  SELECT 1 FROM daily_basic GROUP BY ts_code, trade_date HAVING count(*) > 1
) s
UNION ALL
SELECT 'stock_basic_null_key', count(*) FROM stock_basic WHERE ts_code IS NULL
UNION ALL
SELECT 'stock_basic_duplicate_key', count(*) FROM (
  SELECT 1 FROM stock_basic GROUP BY ts_code HAVING count(*) > 1
) s
UNION ALL
SELECT 'tdx_concepts_null_key', count(*)
FROM tdx_concepts WHERE ts_code IS NULL OR block_name IS NULL
UNION ALL
SELECT 'tdx_concepts_duplicate_key', count(*) FROM (
  SELECT 1 FROM tdx_concepts GROUP BY ts_code, block_name HAVING count(*) > 1
) s
UNION ALL
SELECT 'fina_indicator_null_key', count(*)
FROM fina_indicator WHERE ts_code IS NULL OR end_date IS NULL
UNION ALL
SELECT 'fina_indicator_duplicate_key', count(*) FROM (
  SELECT 1 FROM fina_indicator GROUP BY ts_code, end_date HAVING count(*) > 1
) s
UNION ALL
SELECT 'limit_details_null_key', count(*)
FROM limit_details WHERE ts_code IS NULL OR trade_date IS NULL
UNION ALL
SELECT 'limit_details_duplicate_key', count(*) FROM (
  SELECT 1 FROM limit_details GROUP BY ts_code, trade_date HAVING count(*) > 1
) s
UNION ALL
SELECT 'index_daily_null_key', count(*)
FROM index_daily WHERE ts_code IS NULL OR trade_date IS NULL
UNION ALL
SELECT 'index_daily_duplicate_key', count(*) FROM (
  SELECT 1 FROM index_daily GROUP BY ts_code, trade_date HAVING count(*) > 1
) s;

ROLLBACK;
