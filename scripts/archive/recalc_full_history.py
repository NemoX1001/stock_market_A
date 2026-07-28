import pandas as pd
from sqlalchemy import create_engine, text
import time
import numpy as np

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

# 每次处理多少只股票 (内存小可以调小，比如 200)
BATCH_SIZE = 500 

def get_threshold_vec(ts_code_series):
    conditions = [
        ts_code_series.str.endswith('.BJ'),
        ts_code_series.str.startswith('30'),
        ts_code_series.str.startswith('68')
    ]
    choices = [29.5, 19.5, 19.5]
    return np.select(conditions, choices, default=9.5)

def process_batch(conn, codes, batch_idx, total_batches):
    """处理一批股票的核心逻辑"""
    codes_tuple = tuple(codes)
    # SQL 加上 WHERE ts_code IN (...)
    sql = f"""
    SELECT ts_code, trade_date, close, up_limit, pct_chg 
    FROM daily_price 
    WHERE ts_code IN {codes_tuple}
    ORDER BY ts_code, trade_date
    """
    df = pd.read_sql(text(sql), conn)
    
    if df.empty: return

    # --- 1. 识别涨停 ---
    df['threshold'] = get_threshold_vec(df['ts_code'])
    df['is_limit'] = False
    
    cond_price = (df['up_limit'].notnull()) & (df['up_limit'] > 0) & (df['close'] >= df['up_limit'] - 0.01)
    cond_pct = (df['up_limit'].isnull() | (df['up_limit'] == 0)) & (df['pct_chg'] >= df['threshold'])
    df.loc[cond_price | cond_pct, 'is_limit'] = True

    # --- 2. 滚雪球算连板 ---
    # 涨停=0, 非涨停=1 -> cumsum 分组
    df['grp'] = (df['is_limit'] == False).astype(int).groupby(df['ts_code']).cumsum()
    df['limit_times'] = 0
    
    mask_limit = df['is_limit'] == True
    df.loc[mask_limit, 'limit_times'] = df[mask_limit].groupby(['ts_code', 'grp']).cumcount() + 1

    # --- 3. 写入临时表 ---
    df_save = df[['ts_code', 'trade_date', 'limit_times']]
    
    # 第一批时 'replace' (重建表)，后面 'append' (追加)
    mode = 'replace' if batch_idx == 0 else 'append'
    df_save.to_sql('temp_history_fix', engine, index=False, if_exists=mode, method='multi', chunksize=5000)
    
    print(f"   Batch {batch_idx+1}/{total_batches}: 已处理 {len(codes)} 只股票 -> 写入 {len(df)} 行数据")

def recalc_history():
    start_time = time.time()
    print("🚀 启动 [历史连板数据] 分批内存优化版...")
    conn = engine.connect()

    # 1. 获取所有股票代码
    print("📋 [1/3] 获取股票列表...")
    all_codes = pd.read_sql("SELECT DISTINCT ts_code FROM stock_basic", conn)['ts_code'].tolist()
    total_stocks = len(all_codes)
    print(f"   共发现 {total_stocks} 只股票")

    # 2. 分批循环
    print(f"\n⚙️ [2/3] 开始分批计算 (每批 {BATCH_SIZE} 只)...")
    
    # 将代码列表切片
    batches = [all_codes[i:i + BATCH_SIZE] for i in range(0, total_stocks, BATCH_SIZE)]
    
    for i, batch_codes in enumerate(batches):
        try:
            process_batch(conn, batch_codes, i, len(batches))
        except Exception as e:
            print(f"   ❌ Batch {i+1} 出错: {e}")

    # 3. 数据库更新
    print("\n💾 [3/3] 正在执行 SQL 覆盖更新 (请耐心等待)...")
    
    # 创建索引以加速更新 (非常重要)
    print("   Creating index on temp table...")
    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_temp_fix ON temp_history_fix (ts_code, trade_date)"))
    
    sql_update = """
    UPDATE daily_price
    SET limit_times = t.limit_times
    FROM temp_history_fix t
    WHERE daily_price.ts_code = t.ts_code 
      AND daily_price.trade_date = t.trade_date
      AND daily_price.limit_times != t.limit_times; 
    """
    
    result = conn.execute(text(sql_update))
    conn.commit()
    
    # 清理
    conn.execute(text("DROP TABLE temp_history_fix"))
    conn.commit()
    
    print(f"   ✅ 数据库更新完毕！修正了 {result.rowcount} 行历史数据")
    
    conn.close()
    duration = time.time() - start_time
    print(f"\n🎉 历史数据洗白完成！总耗时: {duration:.2f} 秒")

if __name__ == '__main__':
    recalc_history()