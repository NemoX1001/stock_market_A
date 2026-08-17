-- 资金流/龙虎榜形态方向的只读数据盘点（0 写库）。
-- 用途：为 C 方向“资金流形态 × board_ladder v2 叠加 / 席位明细”确认覆盖率与字段可用性。
-- 运行前会开启只读事务；请勿修改本文件中的写操作。
\set ON_ERROR_STOP on
BEGIN;
SET TRANSACTION READ ONLY;
SET default_transaction_read_only = on;

\echo '=== 1. 目标表行数与日期覆盖 ==='
SELECT 'stock_moneyflow' AS table_name, count(*) AS rows, min(trade_date) AS min_date, max(trade_date) AS max_date, count(DISTINCT trade_date) AS trade_days FROM stock_moneyflow
UNION ALL
SELECT 'top_list', count(*), min(trade_date), max(trade_date), count(DISTINCT trade_date) FROM top_list
UNION ALL
SELECT 'top_list_detail', count(*), min(trade_date), max(trade_date), count(DISTINCT trade_date) FROM top_list_detail
UNION ALL
SELECT 'daily_price', count(*), min(trade_date), max(trade_date), count(DISTINCT trade_date) FROM daily_price
UNION ALL
SELECT 'daily_basic', count(*), min(trade_date), max(trade_date), count(DISTINCT trade_date) FROM daily_basic
UNION ALL
SELECT 'index_daily', count(*), min(trade_date), max(trade_date), count(DISTINCT trade_date) FROM index_daily;

\echo '=== 2. 关键字段非空率（20250116..20260814） ==='
SELECT 'stock_moneyflow.net_mf_amount' AS field_name,
       count(*) FILTER (WHERE net_mf_amount IS NOT NULL) AS non_null,
       count(*) AS total
FROM stock_moneyflow WHERE trade_date BETWEEN '20250116' AND '20260814'
UNION ALL
SELECT 'stock_moneyflow.buy_lg_amount', count(*) FILTER (WHERE buy_lg_amount IS NOT NULL), count(*) FROM stock_moneyflow WHERE trade_date BETWEEN '20250116' AND '20260814'
UNION ALL
SELECT 'stock_moneyflow.sell_lg_amount', count(*) FILTER (WHERE sell_lg_amount IS NOT NULL), count(*) FROM stock_moneyflow WHERE trade_date BETWEEN '20250116' AND '20260814'
UNION ALL
SELECT 'stock_moneyflow.buy_elg_amount', count(*) FILTER (WHERE buy_elg_amount IS NOT NULL), count(*) FROM stock_moneyflow WHERE trade_date BETWEEN '20250116' AND '20260814'
UNION ALL
SELECT 'stock_moneyflow.sell_elg_amount', count(*) FILTER (WHERE sell_elg_amount IS NOT NULL), count(*) FROM stock_moneyflow WHERE trade_date BETWEEN '20250116' AND '20260814'
UNION ALL
SELECT 'top_list.net_buy', count(*) FILTER (WHERE net_buy IS NOT NULL), count(*) FROM top_list WHERE trade_date BETWEEN '20250116' AND '20260814'
UNION ALL
SELECT 'top_list_detail.net_buy', count(*) FILTER (WHERE net_buy IS NOT NULL), count(*) FROM top_list_detail WHERE trade_date BETWEEN '20250116' AND '20260814'
UNION ALL
SELECT 'top_list_detail.side', count(*) FILTER (WHERE side IS NOT NULL), count(*) FROM top_list_detail WHERE trade_date BETWEEN '20250116' AND '20260814';

\echo '=== 3. 资金流与涨停首板事件 join 覆盖（T 日首板） ==='
WITH fb AS (
    SELECT trade_date, ts_code
    FROM daily_price
    WHERE trade_date BETWEEN '20250116' AND '20260814'
      AND is_limit AND limit_times = 1
)
SELECT 'first_board_days' AS metric, count(*) AS n FROM (SELECT DISTINCT trade_date, ts_code FROM fb) x
UNION ALL
SELECT 'first_board_with_flow', count(*) FROM (
    SELECT DISTINCT fb.trade_date, fb.ts_code
    FROM fb JOIN stock_moneyflow mf ON fb.trade_date=mf.trade_date AND fb.ts_code=mf.ts_code
) y
UNION ALL
SELECT 'first_board_on_top_list', count(*) FROM (
    SELECT DISTINCT fb.trade_date, fb.ts_code
    FROM fb JOIN top_list t ON fb.trade_date=t.trade_date AND fb.ts_code=t.ts_code
) z;

\echo '=== 4. 席位明细字段抽样（最近 20 条，只看结构） ==='
SELECT trade_date, ts_code, exalter, buy, sell, net_buy, side, reason
FROM top_list_detail
ORDER BY trade_date DESC, ts_code
LIMIT 20;

\echo '=== 5. 相关字段清单（information_schema） ==='
SELECT table_name, column_name, data_type, ordinal_position
FROM information_schema.columns
WHERE table_schema='public'
  AND table_name IN ('stock_moneyflow','top_list','top_list_detail','daily_basic','daily_price','index_daily')
ORDER BY table_name, ordinal_position;

ROLLBACK;
