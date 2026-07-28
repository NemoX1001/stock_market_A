from sqlalchemy import create_engine, text

# 数据库配置
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def create_missing_tables():
    conn = engine.connect()
    print("🛠️ 正在修复数据库表结构...")

    # SQL: 创建 top_list_detail 表 (用于存储龙虎榜营业部明细)
    # 包含：日期、代码、营业部名称(exalter)、买入额、卖出额
    sql_create = """
    CREATE TABLE IF NOT EXISTS top_list_detail (
        trade_date VARCHAR(20),
        ts_code VARCHAR(20),
        name VARCHAR(50),
        exalter VARCHAR(255),
        buy FLOAT,
        sell FLOAT,
        net FLOAT,
        reason VARCHAR(255)
    );
    """
    
    # SQL: 创建索引 (加快查询速度)
    sql_index = """
    CREATE INDEX IF NOT EXISTS idx_top_detail_date ON top_list_detail (trade_date);
    CREATE INDEX IF NOT EXISTS idx_top_detail_code ON top_list_detail (ts_code);
    """

    try:
        conn.execute(text(sql_create))
        print("   ✅ 表 [top_list_detail] 创建成功")
        conn.execute(text(sql_index))
        print("   ✅ 索引创建成功")
        conn.commit()
    except Exception as e:
        print(f"   ❌ 创建失败: {e}")
    
    conn.close()
    print("🏁 修复完成。")

if __name__ == '__main__':
    create_missing_tables()

