from sqlalchemy import create_engine, text

# 数据库配置
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def reset_table():
    conn = engine.connect()
    print("🛠️ 正在重构 [top_list_detail] 表结构...")

    # 1. 先彻底删除旧表
    try:
        conn.execute(text("DROP TABLE IF EXISTS top_list_detail"))
        conn.commit()
        print("   🗑️ 旧表已删除")
    except Exception as e:
        print(f"   ⚠️ 删除失败 (可能表不存在): {e}")

    # 2. 创建新表 (包含 Tushare 返回的所有字段)
    # 根据报错日志补充缺失列: buy_rate, sell_rate, net_buy, side
    sql_create = """
    CREATE TABLE top_list_detail (
        trade_date VARCHAR(20),
        ts_code VARCHAR(20),
        name VARCHAR(50),
        exalter VARCHAR(255),
        buy FLOAT,
        buy_rate FLOAT,      -- 新增
        sell FLOAT,
        sell_rate FLOAT,     -- 新增
        net_buy FLOAT,       -- 修正: 之前叫 net
        side VARCHAR(10),    -- 新增
        reason VARCHAR(500)
    );
    """
    
    # 3. 创建索引
    sql_index = """
    CREATE INDEX idx_top_detail_date ON top_list_detail (trade_date);
    CREATE INDEX idx_top_detail_code ON top_list_detail (ts_code);
    """

    try:
        conn.execute(text(sql_create))
        print("   ✅ 新表创建成功 (包含所有扩展字段)")
        conn.execute(text(sql_index))
        print("   ✅ 索引重建成功")
        conn.commit()
    except Exception as e:
        print(f"   ❌ 创建失败: {e}")
    
    conn.close()
    print("🏁 修复完成，请重新运行下载脚本。")

if __name__ == '__main__':
    reset_table()
