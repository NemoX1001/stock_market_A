import pandas as pd
from sqlalchemy import create_engine, text
import datetime

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def get_limit_threshold(ts_code):
    """根据代码判断涨跌停阈值"""
    # 北交所 (30cm)
    if ts_code.endswith('.BJ'):
        return 29.5
    # 创业板/科创板 (20cm)
    elif ts_code.startswith('30') or ts_code.startswith('68'):
        return 19.5
    # 主板 (10cm)
    else:
        return 9.5

def fix_limit_status():
    print("🔨 [Fix Limit] 正在根据板块规则 [双向] 修正涨停状态...")
    conn = engine.connect()
    
    try:
        date = conn.execute(text("SELECT MAX(trade_date) FROM daily_price")).scalar()
        if not date: return
    except: return

    print(f"   📅 处理日期: {date}")

    sql = f"SELECT ts_code, close, up_limit, pct_chg, limit_times FROM daily_price WHERE trade_date='{date}'"
    df = pd.read_sql(text(sql), conn)
    
    updates = []
    cnt_fix_miss = 0
    cnt_fix_wrong = 0
    
    for _, row in df.iterrows():
        code = row['ts_code']
        pct = row['pct_chg'] if row['pct_chg'] else 0
        close = row['close']
        up_limit = row['up_limit']
        curr_limit = row['limit_times']
        
        is_limit = False
        
        # --- 严格判断逻辑 ---
        if up_limit is not None and up_limit > 0:
            # 有涨停价数据，精确匹配
            if close >= (up_limit - 0.01):
                is_limit = True
        else:
            # 无涨停价数据，用阈值兜底
            threshold = get_limit_threshold(code)
            if pct >= threshold:
                is_limit = True
        
        # --- 双向修正 ---
        
        # 1. 漏网之鱼：实际涨停，但记录为0 -> 改为 1
        if is_limit and curr_limit == 0:
            updates.append({'ts_code': code, 'limit_times': 1})
            cnt_fix_miss += 1
            
        # 2. 冒充之徒：实际未涨停(如创业板涨10%)，但记录为涨停 -> 改为 0 (清洗脏数据)
        elif not is_limit and curr_limit > 0:
            updates.append({'ts_code': code, 'limit_times': 0})
            cnt_fix_wrong += 1

    if updates:
        print(f"   🔍 发现问题数据: 漏标 {cnt_fix_miss} 家, 误标 {cnt_fix_wrong} 家")
        print(f"   ⚡ 正在批量写入数据库...")
        
        temp_df = pd.DataFrame(updates)
        temp_df.to_sql('temp_limit_fix', engine, index=False, if_exists='replace', method='multi')
        
        sql_upd = f"""
        UPDATE daily_price
        SET limit_times = t.limit_times
        FROM temp_limit_fix t
        WHERE daily_price.ts_code = t.ts_code AND daily_price.trade_date = '{date}'
        """
        conn.execute(text(sql_upd))
        conn.commit()
        print("   ✅ 修正完毕！")
    else:
        print("   ✅ 数据完美，无需修正")

    conn.close()

if __name__ == '__main__':
    fix_limit_status()