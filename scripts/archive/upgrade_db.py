from sqlalchemy import create_engine, text

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def upgrade_db_schema():
    print("🚀 开始升级数据库结构...")
    conn = engine.connect()
    
    # 1. 给 daily_price 增加 OHLC 和 涨停价 字段
    # 如果列已存在会报错，所以我们要用 safe 的方式（或者你手动去数据库加也行）
    # 这里为了简单，我们尝试直接加，如果报错说明已经加过了
    alter_cmds = [
        "ALTER TABLE daily_price ADD COLUMN IF NOT EXISTS high FLOAT",
        "ALTER TABLE daily_price ADD COLUMN IF NOT EXISTS low FLOAT",
        "ALTER TABLE daily_price ADD COLUMN IF NOT EXISTS open FLOAT",
        "ALTER TABLE daily_price ADD COLUMN IF NOT EXISTS pre_close FLOAT",
        "ALTER TABLE daily_price ADD COLUMN IF NOT EXISTS up_limit FLOAT",  # 涨停价(用于算炸板)
        "ALTER TABLE daily_price ADD COLUMN IF NOT EXISTS down_limit FLOAT"
    ]
    
    print("   👉 正在修改 daily_price 表结构...")
    for cmd in alter_cmds:
        try:
            conn.execute(text(cmd))
            conn.commit()
        except Exception as e:
            print(f"      ⚠️ 提示: {e} (可能列已存在，忽略)")

    # 2. 新建 moneyflow_hsgt (北向资金表)
    print("   👉 正在创建 moneyflow_hsgt (北向资金) 表...")
    sql_hsgt = """
    CREATE TABLE IF NOT EXISTS moneyflow_hsgt (
        trade_date VARCHAR(8),
        hgt        FLOAT,  -- 沪股通净买入
        sgt        FLOAT,  -- 深股通净买入
        north_money FLOAT  -- 北向合计
    );
    """
    conn.execute(text(sql_hsgt))
    conn.commit()

    # 3. 新建 top_list (龙虎榜表)
    print("   👉 正在创建 top_list (龙虎榜) 表...")
    sql_top = """
    CREATE TABLE IF NOT EXISTS top_list (
        trade_date VARCHAR(8),
        ts_code    VARCHAR(10),
        name       VARCHAR(20),
        p_change   FLOAT,   -- 当日涨跌幅
        amount     FLOAT,   -- 成交额
        net_buy    FLOAT,   -- 净买入额 (万)
        reason     VARCHAR(255) -- 上榜理由
    );
    """
    conn.execute(text(sql_top))
    conn.commit()

    print("✅ 数据库升级完成！")
    conn.close()

if __name__ == '__main__':
    upgrade_db_schema()

