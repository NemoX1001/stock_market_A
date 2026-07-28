import pandas as pd
from sqlalchemy import text
import sys

from runtime import get_engine, latest_stored_trade_date, validate_trade_date

engine = get_engine()

def is_limit_up(row):
    """
    🌟 终极涨停判定逻辑 (完美对齐A股现行交易制度)
    """
    close_p = row['close']
    pct_chg = row['pct_chg'] if pd.notnull(row['pct_chg']) else 0
    up_limit = row['up_limit']
    
    # 1. 绝对优先：官方涨停价 (容忍 0.01 元的挂单滑点)
    if pd.notnull(up_limit) and up_limit > 0:
        if close_p >= (up_limit - 0.01):
            return True
            
    # 2. 智能兜底：如果 Tushare 没给涨停价，根据板块和 ST 状态推算
    name = str(row.get('name', ''))
    ts_code = str(row['ts_code'])
    
    is_st = 'ST' in name
    is_kc_cy = ts_code.startswith('688') or ts_code.startswith('300')
    is_bj = ts_code.endswith('.BJ') or ts_code.startswith('8') or ts_code.startswith('4')
    
    # 🌟 核心修复：按 A 股真实制度排布优先级
    if is_bj: 
        threshold = 29.5  # 北交所：一律 30%
    elif is_kc_cy: 
        threshold = 19.5  # 创业板/科创板：即使被 ST，依然保持 20%
    elif is_st: 
        threshold = 4.8   # 只有主板的 ST 股，才是 5%
    else: 
        threshold = 9.5   # 主板正常股：10%
        
    return pct_chg >= threshold

def deep_fix_limit_streak(target_date=None):
    print("🧬 正在执行 [个股连板高度] 深度修复 (已装配ST防断板引擎)...")
    today = validate_trade_date(target_date) if target_date else latest_stored_trade_date(engine)
    with engine.connect() as conn:
        yesterday = conn.execute(
            text("SELECT MAX(trade_date) FROM daily_price WHERE trade_date < :today"),
            {"today": today},
        ).scalar()
    if not yesterday:
        raise RuntimeError(f"{today} 之前没有历史交易日，无法计算连板")
    print(f"   📅 今日: {today} | 昨日: {yesterday}")
    
    # 2. 获取数据 (🌟 核心修复：JOIN stock_basic 获取 name)
    sql_today = f"""
    SELECT dp.ts_code, sb.name, dp.close, dp.up_limit, dp.pct_chg, dp.limit_times 
    FROM daily_price dp
    LEFT JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date='{today}'
    """
    with engine.connect() as conn:
        df_today = pd.read_sql(text(sql_today), conn)
        # 取昨日连板数
        sql_yes = f"SELECT ts_code, limit_times FROM daily_price WHERE trade_date='{yesterday}' AND limit_times > 0"
        df_yes = pd.read_sql(text(sql_yes), conn)
    if df_today.empty:
        raise RuntimeError(f"daily_price 中不存在目标日期 {today}")
    dict_yes = df_yes.set_index('ts_code')['limit_times'].to_dict()
    
    updates = []
    
    # 3. 遍历今日计算
    for _, row in df_today.iterrows():
        code = row['ts_code']
        
        # --- 调用终极涨停判定逻辑 ---
        is_limit = is_limit_up(row)
            
        # --- 计算连板 ---
        new_limit = 0
        if is_limit:
            prev_streak = dict_yes.get(code, 0)
            new_limit = prev_streak + 1
        
        # 只有当计算结果与数据库不一致时才更新
        if new_limit != row['limit_times']:
            updates.append({'ts_code': code, 'limit_times': new_limit})
            
    # 4. 写入数据库
    if updates:
        print(f"   ⚡ 识别并更新 {len(updates)} 只个股的连板数据...")
        temp_df = pd.DataFrame(updates)
        sql_upd = text("""
        UPDATE daily_price
        SET limit_times = :limit_times
        WHERE ts_code = :ts_code AND trade_date = :trade_date
        """)
        payload = [
            {**row, "trade_date": today}
            for row in updates
        ]
        with engine.begin() as conn:
            conn.execute(sql_upd, payload)
        
        # 获取最高板
        max_h = temp_df['limit_times'].max()
        print(f"   ✅ 修复完成！今日市场最高板: {max_h} 连板")
    else:
        print("   ✅ 连板数据准确，无需更新")
        
if __name__ == '__main__':
    deep_fix_limit_streak(sys.argv[1] if len(sys.argv) > 1 else None)
