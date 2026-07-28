import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import time

# --- 配置区域 ---
TOKEN = 'REDACTED'  # <--- ⚠️⚠️ 请务必替换成你的真实 Token
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'

ts.set_token(TOKEN)
pro = ts.pro_api()
engine = create_engine(DB_URI)

def save_daily_basic(date_str):
    print(f"  正在下载 {date_str} 的每日指标(PE/PB/市值)...")
    try:
        # 获取每日指标
        # fields如果不写，默认返回所有字段
        df = pro.daily_basic(trade_date=date_str)
        
        if df.empty:
            print(f"  ⚠️ {date_str} Tushare 未返回数据。")
            return False

        # 入库
        df.to_sql('daily_basic', engine, if_exists='append', index=False, chunksize=1000)
        print(f"  ✅ 入库成功: {len(df)} 条")
        return True

    except Exception as e:
        print(f"  ❌ Error {date_str}: {e}")
        return None

if __name__ == "__main__":
    print("[download_daily_basic.py] --- 启动每日指标同步 ---")
    
    # 1. 智能查找缺口
    # 逻辑：找出 daily_price 有，但 daily_basic 没有的日期
    # 这样无论是补历史，还是更日常，都通用
    with engine.connect() as conn:
        try:
            sql = text("""
                SELECT DISTINCT trade_date 
                FROM daily_price 
                WHERE trade_date NOT IN (SELECT DISTINCT trade_date FROM daily_basic)
                ORDER BY trade_date DESC
            """)
            dates = pd.read_sql(sql, conn)
        except Exception as e:
            print(f"数据库查询出错: {e}")
            exit()
    
    date_list = dates['trade_date'].tolist()
    
    if not date_list:
        print("[download_daily_basic.py] 数据已是最新，无需更新。")
        exit()

    print(f"[download_daily_basic.py] 检测到 {len(date_list)} 个交易日缺口: {date_list}")

    # 2. 循环补全
    for date_str in date_list:
        save_daily_basic(date_str)
        # 稍微休眠防止触发频率限制
        time.sleep(0.3)
        
    print("[download_daily_basic.py] 同步完成！")
