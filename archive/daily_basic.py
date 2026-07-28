import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import time
from tqdm import tqdm

# --- 配置 ---
TOKEN = 'REDACTED'
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'

ts.set_token(TOKEN)
pro = ts.pro_api()
engine = create_engine(DB_URI)

def save_daily_basic(date_str):
    try:
        # 获取每日指标
        # fields 参数可以指定需要的列，不写则返回所有
        df = pro.daily_basic(trade_date=date_str)
        
        if df.empty:
            return False

        # 入库
        df.to_sql('daily_basic', engine, if_exists='append', index=False, chunksize=1000)
        return True

    except Exception as e:
        print(f"Error {date_str}: {e}")
        return None

if __name__ == "__main__":
    print("--- 启动【每日估值与市值】数据仓库同步 ---")
    
    # 1. 获取日期范围 (和 daily_price 保持一致)
    with engine.connect() as conn:
        dates = pd.read_sql(text("SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT 15"), conn)
    
    date_list = dates['trade_date'].tolist()
    
    # 2. 倒序下载
    for date_str in tqdm(date_list):
        # 幂等性检查
        try:
            check_sql = text(f"SELECT 1 FROM daily_basic WHERE trade_date='{date_str}' LIMIT 1")
            with engine.connect() as conn:
                exists = conn.execute(check_sql).fetchone()
            if exists: continue
        except:
            pass

        save_daily_basic(date_str)
        # 每日指标数据量较小，请求快，但还是稍微休眠一下
        time.sleep(0.3)
