import pandas as pd
from sqlalchemy import create_engine, text
from datetime import datetime

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def check_db_status():
    print(f"🕒 当前系统时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)
    print(f"{'数据表名':<20} | {'最新日期 (trade_date)':<20} | {'记录总数':<10} | {'状态'}")
    print("-" * 60)

    # 1. 检查带日期的动态表 (行情/资金/指数)
    dynamic_tables = [
        'daily_price',      # 个股行情 (最核心)
        'index_daily',      # 指数行情
        'stock_moneyflow'   # 资金流向
    ]

    with engine.connect() as conn:
        for table in dynamic_tables:
            try:
                # 获取最新日期
                max_date = conn.execute(text(f"SELECT MAX(trade_date) FROM {table}")).scalar()
                # 获取总行数
                count = conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
                
                # 判断状态 (简单判断: 是否是今天)
                today_str = datetime.now().strftime('%Y%m%d')
                status = "✅ 最新" if max_date == today_str else "⚠️ 待更新"
                
                print(f"{table:<20} | {str(max_date):<20} | {count:<10} | {status}")
            except Exception as e:
                print(f"{table:<20} | {'(表不存在或错误)':<20} | {'-':<10} | ❌")

        print("-" * 60)
        
        # 2. 检查静态映射表 (板块)
        static_tables = ['tdx_concepts', 'tdx_industries', 'stock_basic']
        for table in static_tables:
            try:
                count = conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
                status = "✅ 正常" if count > 0 else "❌ 空表"
                print(f"{table:<20} | {'(无日期字段)':<20} | {count:<10} | {status}")
            except:
                print(f"{table:<20} | {'(表不存在)':<20} | {'-':<10} | ❌")

    print("=" * 60)
    print("💡 提示:")
    print("1. 如果 [daily_price] 的日期是今天，说明收盘数据已入库。")
    print("2. 如果 [stock_moneyflow] 落后，说明资金流数据还没跑完。")
    print("3. 周末/节假日显示上一个交易日是正常的。")

if __name__ == '__main__':
    check_db_status()
