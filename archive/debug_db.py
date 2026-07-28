import pandas as pd
from sqlalchemy import create_engine, text

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)

def check_health():
    print("--- 数据库健康度体检 ---")
    
    with engine.connect() as conn:
        # 1. 检查各表数据量
        print("\n[1. 数据量检查]")
        for table in ['daily_price', 'stock_moneyflow', 'stock_basic']:
            try:
                count = conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
                print(f"  - {table}: {count} 行")
            except Exception as e:
                print(f"  - {table}: 表不存在或无法读取 ({e})")

        # 2. 检查日期覆盖范围
        print("\n[2. 日期范围检查 (最近5天)]")
        for table in ['daily_price', 'stock_moneyflow']:
            try:
                dates = pd.read_sql(text(f"SELECT DISTINCT trade_date FROM {table} ORDER BY trade_date DESC LIMIT 5"), conn)
                date_list = dates['trade_date'].tolist()
                print(f"  - {table} 最新日期: {date_list}")
            except:
                pass
        
        # 3. 检查能否关联 (JOIN)
        print("\n[3. 关联性测试]")
        # 尝试找一天，看两张表是否都有数据
        sql = text("""
            SELECT a.trade_date, COUNT(*) 
            FROM daily_price a 
            JOIN stock_moneyflow b ON a.ts_code = b.ts_code AND a.trade_date = b.trade_date
            GROUP BY a.trade_date
            ORDER BY a.trade_date DESC
            LIMIT 5
        """)
        try:
            df = pd.read_sql(sql, conn)
            if df.empty:
                print("  ❌ 警告：daily_price 和 stock_moneyflow 没有重合的日期！")
                print("     原因可能是：行情表更新了，但资金流向表没更新。")
            else:
                print("  ✅ 关联成功！发现以下日期有交集数据：")
                print(df)
        except Exception as e:
            print(f"  ❌ 关联查询失败: {e}")

if __name__ == "__main__":
    check_health()
