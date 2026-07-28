import pandas as pd
from sqlalchemy import create_engine, inspect
from runtime import get_engine

# 配置
engine = get_engine()

def inspect_database():
    print("🔍 正在扫描数据库结构...")
    insp = inspect(engine)
    
    # 1. 获取所有表名
    tables = insp.get_table_names()
    print(f"📚 发现 {len(tables)} 张表: {tables}")
    print("-" * 50)
    
    # 2. 详细列出每张表的字段
    for table in tables:
        columns = insp.get_columns(table)
        print(f"📋 表名: [{table}]")
        print(f"   字段数: {len(columns)}")
        
        # 提取字段名和类型
        col_summary = []
        for c in columns:
            col_type = str(c['type'])
            col_summary.append(f"{c['name']} ({col_type})")
            
        print(f"   字段列表: {', '.join(col_summary)}")
        
        # 检查是否有数据
        try:
            with engine.connect() as conn:
                count = conn.execute(f"SELECT count(*) FROM {table}").scalar()
                print(f"   数据量: {count} 条")
        except:
            print("   数据量: (查询失败)")
            
        print("-" * 50)

if __name__ == '__main__':
    inspect_database()
