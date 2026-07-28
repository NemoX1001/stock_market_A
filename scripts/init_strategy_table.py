from sqlalchemy import create_engine, text
from runtime import get_engine

# ==========================================
# 配置
# ==========================================
engine = get_engine()

def init_table():
    print("🛠️ 正在初始化 [strategy_picks] 策略结果表...")
    
    # DDL: 建表语句 (包含字段定义和注释)
    sql_create = """
    CREATE TABLE IF NOT EXISTS strategy_picks (
        trade_date      VARCHAR(8)  NOT NULL,       -- 交易日期 (20260119)
        strategy_name   VARCHAR(50) NOT NULL,       -- 战法名称 (👹 主力控盘)
        ts_code         VARCHAR(10) NOT NULL,       -- 股票代码
        stock_name      VARCHAR(20),                -- 股票名称
        buy_price       NUMERIC(10, 2),             -- 入选价格 (保留2位小数)
        
        -- 联合主键 (防止同一天、同一策略、同一只票重复)
        -- 注意：如果不需要强约束，可以去掉 PRIMARY KEY，只建索引
        CONSTRAINT pk_strategy_picks UNIQUE (trade_date, strategy_name, ts_code)
    );
    
    -- 创建索引 (加速按日期和策略查询)
    CREATE INDEX IF NOT EXISTS idx_strategy_date ON strategy_picks (trade_date);
    CREATE INDEX IF NOT EXISTS idx_strategy_name ON strategy_picks (strategy_name);
    """
    
    try:
        with engine.connect() as conn:
            conn.execute(text(sql_create))
            conn.commit()
            print("✅ 表结构初始化完成！(已包含唯一约束和索引)")
            
    except Exception as e:
        print(f"❌ 初始化失败: {e}")

if __name__ == '__main__':
    init_table()
