import pandas as pd
from sqlalchemy import create_engine, inspect

# --- 数据库配置 ---
# 密码预设为 123456
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def check_database_schema():
    print("🔍 正在连接数据库检查 Schema (表结构)...")
    
    try:
        insp = inspect(engine)
        table_names = insp.get_table_names()
    except Exception as e:
        print(f"❌ 连接失败: {e}")
        return

    if not table_names:
        print("⚠️ 数据库是空的，没有发现任何表。")
        return

    print(f"✅ 发现 {len(table_names)} 张表: {table_names}")

    # 遍历打印每张表的字段
    for table in table_names:
        print(f"\n" + "="*40)
        print(f"📋 表名: 【 {table} 】")
        print("="*40)
        
        columns = insp.get_columns(table)
        
        # 用 Pandas 整理显示，好看一点
        df_cols = pd.DataFrame(columns)
        
        # 只显示 字段名(name) 和 类型(type)
        if not df_cols.empty:
            print(df_cols[['name', 'type']].to_string(index=False))
        else:
            print("(空表结构)")
            
    print("\n" + "="*40)
    print("检查完毕。")

if __name__ == '__main__':
    check_database_schema()

