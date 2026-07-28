import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
from datetime import datetime, timedelta
import time
from tqdm import tqdm  # 引入进度条，因为现在要循环很多次

# --- 配置 ---
TOKEN = 'REDACTED'  # <--- ⚠️ 记得替换 Token
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'

ts.set_token(TOKEN)
pro = ts.pro_api()
engine = create_engine(DB_URI)

# --- 工具函数 ---
def get_all_stock_codes():
    """从数据库获取所有股票代码"""
    try:
        with engine.connect() as conn:
            df = pd.read_sql("SELECT ts_code FROM stock_basic", conn)
            return df['ts_code'].tolist()
    except Exception as e:
        print(f"获取股票列表失败: {e}")
        return []

def check_exists(table, date_col, date_val):
    try:
        sql = text(f"SELECT 1 FROM {table} WHERE {date_col}='{date_val}' LIMIT 1")
        with engine.connect() as conn:
            return conn.execute(sql).fetchone() is not None
    except:
        return False

# ==========================================
# 1. 财务指标 (修复版：分批下载)
# ==========================================
def update_financial_indicator():
    print("--- [1/3] 更新财务指标 (fina_indicator) ---")
    
    # 1. 获取所有股票代码
    all_codes = get_all_stock_codes()
    if not all_codes:
        print("  ⚠️ 无法获取股票代码，请先运行 update_basic.py")
        return

    print(f"  共获取到 {len(all_codes)} 只股票，准备分批同步...")

    # 2. 定义要下载的财报期 (最近几期)
    # 你可以根据需要增加更多日期，格式 YYYYMMDD
    periods = ['20240930', '20240630', '20231231'] 
    
    for end_date in periods:
        print(f"\n  📥 开始处理 {end_date} 财报...")
        
        # 简单去重检查：如果该季度数据量已经很大(比如>4000)，说明下载过了
        try:
            with engine.connect() as conn:
                count = conn.execute(text(f"SELECT COUNT(*) FROM fina_indicator WHERE end_date='{end_date}'")).scalar()
            if count and count > 4500:
                print(f"     ✅ {end_date} 数据已完整 ({count}条)，跳过。")
                continue
        except:
            pass # 表不存在，继续

        # 3. 分批循环 (每次 80 只)
        batch_size = 80
        total_batches = len(all_codes) // batch_size + 1
        
        # 使用 tqdm 显示进度条
        for i in tqdm(range(0, len(all_codes), batch_size), desc=f"同步 {end_date}"):
            batch_codes = all_codes[i : i + batch_size]
            codes_str = ",".join(batch_codes) # 拼成 "000001.SZ,000002.SZ..."
            
            try:
                # 显式指定 ts_code，解决 "必填参数" 报错
                df = pro.fina_indicator(ts_code=codes_str, period=end_date)
                
                if not df.empty:
                    df.to_sql('fina_indicator', engine, if_exists='append', index=False)
                
                # 稍微休眠，保护接口频率
                time.sleep(0.3)
                
            except Exception as e:
                print(f"     Batch Error: {e}")
                time.sleep(1) # 出错多歇会儿

# ==========================================
# 2. 指数日线 (保持不变)
# ==========================================
def update_index_daily():
    print("--- [2/3] 更新指数日线 (index_daily) ---")
    indices = {'000001.SH': '上证指数', '399006.SZ': '创业板指', '000300.SH': '沪深300', '000905.SH': '中证500'}
    now_date = datetime.now().strftime('%Y%m%d')
    start_date = '20200101'
    
    try:
        with engine.connect() as conn:
            last = conn.execute(text("SELECT MAX(trade_date) FROM index_daily")).scalar()
            if last: start_date = last
    except: pass

    if start_date >= now_date:
        print("  ✅ 指数数据已是最新。")
        return

    for code, name in indices.items():
        try:
            df = pro.index_daily(ts_code=code, start_date=start_date, end_date=now_date)
            if df.empty: continue
            
            # 简单去重
            exist_dates = []
            try:
                with engine.connect() as conn:
                    rows = conn.execute(text(f"SELECT trade_date FROM index_daily WHERE ts_code='{code}' AND trade_date>='{start_date}'")).fetchall()
                    exist_dates = [r[0] for r in rows]
            except: pass
            
            df = df[~df['trade_date'].isin(exist_dates)]
            
            if not df.empty:
                df.to_sql('index_daily', engine, if_exists='append', index=False)
                print(f"     {name}: 新增 {len(df)} 条")
        except Exception as e:
            print(f"     {name} 错误: {e}")

# ==========================================
# 3. 北向资金持仓 (保持不变)
# ==========================================
def update_hk_hold(limit_days=5):
    print("--- [3/3] 更新北向资金持仓 (hk_hold) ---")
    with engine.connect() as conn:
        try:
            dates = pd.read_sql(text(f"SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT {limit_days}"), conn)
            date_list = dates['trade_date'].tolist()
        except: return

    for date_str in date_list:
        if check_exists('hk_hold', 'trade_date', date_str):
            continue
        try:
            print(f"  📥 下载 {date_str} 北向持仓...")
            df = pro.hk_hold(trade_date=date_str)
            if not df.empty:
                df.to_sql('hk_hold', engine, if_exists='append', index=False, chunksize=1000)
                time.sleep(0.8) 
        except Exception as e:
            print(f"     错误: {e}")

if __name__ == "__main__":
    print("[Expansion] 启动高阶数据同步 (Fix版)...")
    
    # 调整顺序：先跑容易的，最后跑最慢的财务数据
    update_index_daily()
    update_hk_hold(limit_days=3)
    update_financial_indicator() # <--- 最耗时，放最后
    
    print("[Expansion] 完成。")