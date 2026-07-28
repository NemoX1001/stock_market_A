import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import time
from tqdm import tqdm

# --- 配置 ---
TOKEN = 'REDACTED'  # <--- 替换这里
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'

ts.set_token(TOKEN)
pro = ts.pro_api()
engine = create_engine(DB_URI)

def save_daily_basic(date_str):
    try:
        # 下载当日全市场所有股票的基本指标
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
    print("--- 启动【全量每日指标】补全计划 ---")
    
    # 1. 获取 daily_price 里所有的交易日期
    # 这样能保证我们不下载休市的日子，也不下载没有行情的日子
    print("正在扫描行情表中的所有日期...")
    with engine.connect() as conn:
        try:
            # 查出 daily_price 有，但 daily_basic 没有的日期 (差集)
            # 这样即使你中断了，下次跑也会自动接着断点继续，超级快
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
        print("太棒了！你的 daily_basic 数据已经是全量的，无需补全。")
        exit()

    print(f"检测到 {len(date_list)} 个交易日缺少基本面数据。")
    print(f"补全范围: {min(date_list)} -> {max(date_list)}")
    print("开始下载... (这可能需要一段时间，建议挂机)")

    # 2. 循环下载
    # 使用 tqdm 显示进度条
    for date_str in tqdm(date_list):
        status = save_daily_basic(date_str)
        
        if status:
            # Tushare 单次请求量大时，建议稍微多休眠一点
            # 0.3秒比较安全，如果你的积分很高，可以改成 0.1
            time.sleep(0.3)
        else:
            # 某些早期日期可能确实没有 PE/PB 数据，这是正常的
            pass

    print("\n所有历史基本面数据补全完成！")
