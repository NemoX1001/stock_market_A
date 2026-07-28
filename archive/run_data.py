import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import time
from datetime import datetime
from tqdm import tqdm  # 进度条库

# --- 配置区域 ---
TOKEN = 'REDACTED'  # 记得替换！
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
START_DATE_DEFAULT = '19901219'  # A股由此开始 (上交所开业)

# --- 初始化 ---
ts.set_token(TOKEN)
pro = ts.pro_api()
engine = create_engine(DB_URI)

def get_last_date():
    """
    查询数据库中目前存储的【最新】交易日期
    """
    try:
        # 使用 text() 包装 SQL 语句以兼容新版 SQLAlchemy
        sql = text("SELECT MAX(trade_date) FROM daily_price")
        with engine.connect() as conn:
            result = conn.execute(sql).scalar()
        return result
    except Exception as e:
        print(f"查询数据库失败或表为空: {e}")
        return None

def save_daily_data(date_str):
    """
    下载并存储单日数据
    返回: True(有数据并存储), False(无数据或休市), None(出错)
    """
    try:
        # 1. 获取行情
        df = pro.daily(trade_date=date_str)
        
        # Tushare 返回空 DataFrame 表示当日休市或无数据
        if df.empty:
            return False

        # 2. 获取复权因子
        adj = pro.adj_factor(trade_date=date_str)
        
        # 3. 合并数据
        if not adj.empty:
            df = pd.merge(df, adj[['ts_code', 'trade_date', 'adj_factor']], 
                          on=['ts_code', 'trade_date'], how='left')
        
        # 4. 存入数据库
        df.to_sql('daily_price', engine, if_exists='append', index=False, chunksize=1000)
        return True

    except Exception as e:
        print(f"\n[Error] {date_str} 下载失败: {e}")
        return None

if __name__ == "__main__":
    print("--- 启动全量历史数据同步 ---")
    
    # 1. 确定开始日期
    last_date = get_last_date()
    
    if last_date:
        print(f"检测到数据库已有数据，最新日期为: {last_date}")
        # 从数据库最新日期的【下一天】开始
        start_dt = pd.to_datetime(last_date) + pd.Timedelta(days=1)
        start_date_str = start_dt.strftime('%Y%m%d')
    else:
        print("数据库为空，从 A 股早荒时代 (1990-12-19) 开始下载")
        start_date_str = START_DATE_DEFAULT

    # 2. 确定结束日期 (今天)
    end_date_str = datetime.now().strftime('%Y%m%d')
    
    # 3. 生成日期列表 (使用 Business Day 'B' 排除大部分周末)
    # 注意：Tushare 的数据虽然能排除周末，但用 'B' 可以少生成点日期对象
    if start_date_str > end_date_str:
        print("数据已是最新，无需更新。")
        exit()
        
    dates = pd.date_range(start=start_date_str, end=end_date_str, freq='B')
    print(f"计划下载范围: {start_date_str} -> {end_date_str} (共 {len(dates)} 个工作日)")
    
    # 4. 循环下载 (带进度条)
    # tqdm(dates) 会显示一个漂亮的进度条
    for date in tqdm(dates, desc="同步进度", unit="day"):
        date_str = date.strftime('%Y%m%d')
        
        status = save_daily_data(date_str)
        
        if status is True:
            # 如果成功下载了数据，稍微停顿一下，防止触发 Tushare 频率限制
            # 免费用户建议 0.3s - 0.5s，积分多的用户可以改小
            time.sleep(0.3)
        elif status is False:
            # 如果是休市日（无数据），不需要 sleep，直接跑下一天
            pass
        else:
            # 如果报错（status is None），根据需要决定是否中断
            # 这里选择打印错误但继续尝试下一天
            time.sleep(1) 

    print("\n所有数据同步完成！")