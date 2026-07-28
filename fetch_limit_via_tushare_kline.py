import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import datetime
import time
import sys
from scripts.runtime import get_engine, get_tushare_pro

# ==========================================
# 🔑 您的 Tushare Token (必须正确!)
# ==========================================
MY_TOKEN = None
# ==========================================

# 数据库连接
engine = get_engine()

# ⏳ 时光机 (虚拟2026 -> 真实2025)
OFFSET_YEARS = -1 

def get_real_date(date_str, offset):
    if offset == 0: return date_str
    try:
        dt = datetime.datetime.strptime(date_str, '%Y%m%d')
        real_year = dt.year + offset
        real_date = dt.replace(year=real_year)
        return real_date.strftime('%Y%m%d')
    except: return date_str

def fetch_limit_via_tushare_kline(date_str=None):
    """
    [VIP 终极版] 使用 Tushare 分钟线反推封板时间
    """
    if date_str is None:
        date_str = datetime.datetime.now().strftime('%Y%m%d')

    real_date = get_real_date(date_str, OFFSET_YEARS)
    print(f"💎 [Tushare VIP] 目标: {date_str} (查K线: {real_date})")

    # 1. 准备工作
    pro = get_tushare_pro()

    # 2. 从数据库拿当天的涨停股
    with engine.connect() as conn:
        # 需要获取 ts_code 和 当日涨停价(close)
        sql = f"""
        SELECT ts_code, close as limit_price, limit_times 
        FROM daily_price 
        WHERE trade_date = '{date_str}' AND limit_times >= 1
        """
        try:
            candidates = pd.read_sql(text(sql), conn)
        except Exception as e:
            print(f"   ⚠️ 数据库查询失败: {e}")
            return

    if candidates.empty:
        print(f"   ⚠️ 当日无涨停记录，跳过。")
        return

    print(f"   📋 待处理: {len(candidates)} 只 (预计耗时 {len(candidates)*0.2:.1f} 秒)")
    
    results = []
    
    # 3. 循环查询分钟线
    for idx, row in candidates.iterrows():
        ts_code = row['ts_code']
        limit_price = float(row['limit_price'])
        
        # 打印进度条
        print(f"\r   ⏳ 进度: {idx+1}/{len(candidates)} [{ts_code}]...", end="", flush=True)
        
        try:
            # 调用 Tushare 分钟线接口
            # start_date 和 end_date 必须是 YYYY-MM-DD HH:MM:SS 格式，或者 YYYYMMDD
            # 我们只需要当天的数据
            df_min = pro.stk_mins(ts_code=ts_code, start_date=f'{real_date} 09:30:00', 
                                  end_date=f'{real_date} 15:00:00', freq='1min')
            
            if df_min is empty: # 可能返回None
                 pass
            
            # Tushare 返回的 columns: ts_code, trade_time, open, close, high, low, ...
            # 找到第一个 close >= limit_price 的时间
            if df_min is not None and not df_min.empty:
                # 价格比较时保留2位小数防止浮点误差
                df_min['close'] = df_min['close'].astype(float).round(2)
                limit_price = round(limit_price, 2)
                
                # 筛选出封板的K线
                limit_minutes = df_min[df_min['close'] >= limit_price].sort_values('trade_time')
                
                if not limit_minutes.empty:
                    # 获取时间 "2025-01-27 09:30:00" -> "09:30:00"
                    first_time_str = limit_minutes.iloc[0]['trade_time']
                    first_time = first_time_str.split(' ')[1]
                    
                    # 估算炸板次数: high到了涨停价，但close没封住
                    # open_minutes = df_min[(df_min['high'] >= limit_price) & (df_min['close'] < limit_price)]
                    open_times = 0 # 简单处理
                    
                    results.append({
                        'ts_code': ts_code,
                        'trade_date': date_str,
                        'first_limit_time': first_time,
                        'last_limit_time': first_time,
                        'open_times': open_times,
                        'limit_amount': 0,
                        'limit_times': row['limit_times']
                    })
            
            # Tushare 接口限制：每分钟 500 次，我们不用 sleep 太久，稍微停一下即可
            time.sleep(0.05) 

        except Exception as e:
            # 偶尔报错不影响整体
            continue

    print(f"\n   ✅ 成功获取 {len(results)} 条精准时间数据")

    # 4. 入库
    if results:
        df_save = pd.DataFrame(results)
        with engine.connect() as conn:
            conn.execute(text(f"DELETE FROM limit_details WHERE trade_date = '{date_str}'"))
            conn.commit()
            
        df_save.to_sql('limit_details', engine, if_exists='append', index=False)

if __name__ == "__main__":
    if len(sys.argv) > 1:
        fetch_limit_via_tushare_kline(sys.argv[1])
    else:
        fetch_limit_via_tushare_kline()
