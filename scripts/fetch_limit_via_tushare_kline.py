import pandas as pd
from sqlalchemy import create_engine, text
import datetime
import sys
from runtime import get_engine

# 数据库连接
engine = get_engine()

def fetch_limit_via_tushare_kline(date_str=None):
    """
    [Plan B: 纯本地推演版]
    因 Tushare 积分限制，不再获取分钟线。
    通过日线数据推演：
    1. 一字板 (Low=High) -> 09:25:00
    2. 换手板 -> 09:30:00
    3. 量比 -> 今日金额/昨日金额
    """
    if date_str is None:
        date_str = datetime.datetime.now().strftime('%Y%m%d')

    print(f"⚡ [纯本地模式] 正在通过日线推演 {date_str} 的情绪数据...")

    with engine.connect() as conn:
        # 1. 拿到今天的涨停股
        sql = f"""
        SELECT ts_code, open, close, high, low, amount, limit_times 
        FROM daily_price 
        WHERE trade_date = '{date_str}' AND limit_times >= 1
        """
        try:
            df_today = pd.read_sql(text(sql), conn)
        except Exception as e:
            print(f"   ⚠️ 数据库查询失败: {e}")
            return

        if df_today.empty:
            print(f"   ⚠️ 当日无涨停记录。")
            return

        # 2. 拿到昨天的成交额 (用于计算量比)
        codes = tuple(df_today['ts_code'].tolist())
        if len(codes) == 1:
            codes_sql = f"('{codes[0]}')"
        else:
            codes_sql = str(codes)
            
        sql_prev = f"""
        SELECT ts_code, amount as prev_amount
        FROM daily_price 
        WHERE ts_code IN {codes_sql} 
          AND trade_date < '{date_str}'
        ORDER BY trade_date DESC
        """
        # 获取历史数据
        df_history = pd.read_sql(text(sql_prev), conn)
        # 每个股票只保留最近的一条（即昨日）
        df_prev = df_history.drop_duplicates(subset=['ts_code'], keep='first')

    # 合并今天和昨天
    df_merge = pd.merge(df_today, df_prev, on='ts_code', how='left')
    
    results = []
    print(f"   📋 正在计算 {len(df_merge)} 只涨停股的量价逻辑...")
    
    for idx, row in df_merge.iterrows():
        ts_code = row['ts_code']
        low_p = float(row['low'])
        high_p = float(row['high'])
        amount = float(row['amount']) if row['amount'] else 0
        prev_amount = float(row['prev_amount']) if pd.notnull(row['prev_amount']) else 0
        
        # === 核心推演逻辑 ===
        
        # 1. 时间推演
        if low_p == high_p:
            first_time = "09:25:00" # 一字板
        else:
            first_time = "09:30:00" # 换手板 (统一设为开盘时间)
            
        # 2. 量比计算
        vol_ratio = round(amount / prev_amount, 2) if prev_amount > 0 else 1.0
        
        # 3. 烂板标记 (简单逻辑：如果 high > close 且 close=limit，说明有回封，但这里只取了 limit_times>=1 的，所以 close肯定=limit)
        # 本地数据很难精确判断炸板次数，暂时设为0
        open_times = 0 

        results.append({
            'ts_code': ts_code,
            'trade_date': date_str,
            'first_limit_time': first_time,
            'last_limit_time': first_time, 
            'open_times': open_times,
            'limit_amount': vol_ratio, # 存量比
            'limit_times': row['limit_times']
        })

    # 入库
    if results:
        df_save = pd.DataFrame(results)
        with engine.connect() as conn:
            # 建表防报错
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS limit_details (
                    ts_code TEXT, trade_date TEXT, first_limit_time TEXT,
                    last_limit_time TEXT, open_times INT, limit_amount FLOAT, limit_times INT
                )
            """))
            # 删旧插新
            conn.execute(text(f"DELETE FROM limit_details WHERE trade_date = '{date_str}'"))
            conn.commit()
            
        df_save.to_sql('limit_details', engine, if_exists='append', index=False)
        print(f"   ✅ 推演成功！已生成 {len(df_save)} 条情绪数据 (含缩量/爆量判定)。")

if __name__ == "__main__":
    if len(sys.argv) > 1:
        fetch_limit_via_tushare_kline(sys.argv[1])
    else:
        fetch_limit_via_tushare_kline()
