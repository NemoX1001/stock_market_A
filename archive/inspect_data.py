import pandas as pd
from sqlalchemy import create_engine, text

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)

def inspect_raw_data():
    print("--- 正在解剖 stock_moneyflow 表 ---")
    
    with engine.connect() as conn:
        # 1. 看看表里到底有多少行
        count = conn.execute(text("SELECT COUNT(*) FROM stock_moneyflow")).scalar()
        print(f"1. 总行数: {count}")
        
        if count == 0:
            print("❌ 结论：表是空的！请重新运行 download_full_moneyflow.py")
            return

        # 2. 看看最新的日期是哪天？
        # 如果 daily_price 是 2025年，而这里是 2022年，那就是还没下载完
        last_date = conn.execute(text("SELECT MAX(trade_date) FROM stock_moneyflow")).scalar()
        print(f"2. 资金表最新日期: {last_date}")

        # 3. 随机抽查一条【非0】的数据
        # 看看是不是所有列真的都是 0
        print("3. 数据样本抽查 (查找买入额 > 0 的记录)...")
        sql = text("""
            SELECT ts_code, trade_date, buy_elg_amount, buy_lg_amount 
            FROM stock_moneyflow 
            WHERE buy_elg_amount > 0 
            LIMIT 1
        """)
        row = conn.execute(sql).fetchone()
        
        if row:
            print(f"✅ 发现有效数据: 代码={row[0]}, 日期={row[1]}, 超大单买入={row[2]}")
        else:
            print("❌ 警告：表中虽然有行，但所有【buy_elg_amount】都是 0！")
            print("   可能原因：Tushare 权限不足，虽然没报错，但返回了空值被填充为0。")
            
            # 再查一下是不是全是 NULL
            null_check = conn.execute(text("SELECT COUNT(*) FROM stock_moneyflow WHERE buy_elg_amount IS NULL")).scalar()
            print(f"   NULL值行数: {null_check}")

if __name__ == "__main__":
    inspect_raw_data()
