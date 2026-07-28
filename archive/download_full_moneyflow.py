import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import time
from tqdm import tqdm
from datetime import datetime, timedelta

# --- 配置区域 ---
# ⚠️⚠️⚠️ 请务必在这里填入你的真实 Token，否则无法运行！
TOKEN = 'REDACTED'  
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'

ts.set_token(TOKEN)
pro = ts.pro_api()
engine = create_engine(DB_URI)

def save_full_moneyflow(date_str):
    try:
        # 下载数据
        df = pro.moneyflow(trade_date=date_str)
        
        if df.empty:
            return False

        # 填充空值
        df = df.fillna(0)
        
        # 入库
        df.to_sql('stock_moneyflow', engine, if_exists='append', index=False, chunksize=1000)
        return True

    except Exception as e:
        print(f"Error {date_str}: {e}")
        return None

if __name__ == "__main__":
    print("[download_full_moneyflow.py] --- 启动资金流向同步(智能增量版) ---")
    
    # 1. 计算 3 年前的日期 (只下载近3年)
    now = datetime.now()
    three_years_ago = now - timedelta(days=365*3)
    start_date_str = three_years_ago.strftime('%Y%m%d')
    print(f"[download_full_moneyflow.py] 目标范围: {start_date_str} 至今")

    # 2. 获取所有潜在的交易日期
    with engine.connect() as conn:
        try:
            # 只关心最近3年，且 daily_price 里存在的日期
            sql = text(f"""
                SELECT DISTINCT trade_date 
                FROM daily_price 
                WHERE trade_date >= '{start_date_str}'
                ORDER BY trade_date DESC
            """)
            dates = pd.read_sql(sql, conn)
        except Exception as e:
            print(f"读取行情日期失败: {e}")
            exit()
    
    if dates.empty:
        print("未找到符合日期的行情数据。")
        exit()

    date_list = dates['trade_date'].tolist()
    print(f"[download_full_moneyflow.py] 扫描到 {len(date_list)} 个交易日。")

    # 3. 循环检查并下载
    skip_count = 0
    download_count = 0

    # 使用 tqdm 显示进度
    for date_str in tqdm(date_list, desc="同步进度"):
        
        # --- 【核心修复】智能跳过逻辑 ---
        try:
            # 查一下数据库里这一天有没有数据
            check_sql = text(f"SELECT 1 FROM stock_moneyflow WHERE trade_date='{date_str}' LIMIT 1")
            with engine.connect() as conn:
                exists = conn.execute(check_sql).fetchone()
            
            if exists:
                # 如果有，直接跳过，不做任何操作
                skip_count += 1
                continue 
        except Exception as e:
            print(f"检查数据存在性时出错: {e}")
            pass 

        # --- 只有不存在时，才执行下载 ---
        status = save_full_moneyflow(date_str)
        
        if status:
            download_count += 1
            # 只有真的发生了下载才需要休眠，保护 Token
            time.sleep(0.5)
        else:
            # 当日无数据或下载失败
            pass

    print(f"\n[download_full_moneyflow.py] 同步完成！")
    print(f"   - 跳过已存在: {skip_count} 天")
    print(f"   - 新增下载:   {download_count} 天")