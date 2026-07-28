import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import time
import datetime

# ===========================
TS_TOKEN = 'REDACTED'
# ===========================

ts.set_token(TS_TOKEN)
pro = ts.pro_api()
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def backfill_limits():
    print("🚀 启动涨停价 (up_limit) 历史回溯补全...")
    conn = engine.connect()

    # 1. 找出哪些日期缺少涨停价数据
    print("   🔍 正在扫描数据库中缺失涨停价的日期...")
    # 逻辑：只要某天有一天股票的 up_limit 是 NULL，我们就认为那天没跑 limit 数据
    # 为了效率，我们只查 distinct trade_date
    sql_check = """
    SELECT DISTINCT trade_date 
    FROM daily_price 
    WHERE up_limit IS NULL 
    ORDER BY trade_date DESC
    """
    dates_df = pd.read_sql(text(sql_check), conn)
    missing_dates = dates_df['trade_date'].tolist()
    
    total_days = len(missing_dates)
    print(f"   📋 发现 {total_days} 个交易日的数据不完整 (缺少涨停价)")
    
    if total_days == 0:
        print("   ✅ 数据完整，无需补全！")
        return

    # 2. 逐日补全
    start_time = time.time()
    
    for i, date in enumerate(missing_dates):
        print(f"   🔄 [{i+1}/{total_days}] 正在补全 {date} 的涨停价...", end="")
        
        try:
            # 获取当天的所有股票涨跌停价
            # limit_type='T' 代表涨停，但stk_limit通常返回 up_limit 和 down_limit
            df_limit = pro.stk_limit(trade_date=date)
            
            if df_limit.empty:
                print(" ⚠️ Tushare 无数据")
                continue
                
            # 3. 写入临时表并批量更新 (比单条更新快100倍)
            # 我们只需要更新 up_limit 和 down_limit
            df_save = df_limit[['ts_code', 'trade_date', 'up_limit', 'down_limit']]
            
            df_save.to_sql('temp_limit_fill', engine, index=False, if_exists='replace', method='multi', chunksize=5000)
            
            # 使用 SQL 进行 JOIN 更新
            update_sql = f"""
            UPDATE daily_price
            SET up_limit = t.up_limit,
                down_limit = t.down_limit
            FROM temp_limit_fill t
            WHERE daily_price.ts_code = t.ts_code 
              AND daily_price.trade_date = '{date}';
            """
            conn.execute(text(update_sql))
            conn.commit()
            
            print(" ✅ 完成")
            
            # 稍微休息一下，防止接口超限 (虽然 stk_limit 额度通常比较大)
            time.sleep(0.3)
            
        except Exception as e:
            print(f" ❌ 失败: {e}")
            time.sleep(1)

    # 清理临时表
    conn.execute(text("DROP TABLE IF EXISTS temp_limit_fill"))
    conn.commit()
    conn.close()
    
    duration = time.time() - start_time
    print(f"\n🎉 历史涨停价补全完成！耗时: {duration/60:.1f} 分钟")

if __name__ == '__main__':
    backfill_limits()
