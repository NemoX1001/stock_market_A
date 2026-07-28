import pandas as pd
from sqlalchemy import create_engine, text
import sys
from runtime import get_engine

# --- 数据库配置 ---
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

def run_batch_fix(start_date, end_date):
    print(f"🚜 启动 [连板高度] 批量修复推土机...")
    print(f"📅 目标区间: {start_date} 到 {end_date}")
    print("⚠️ 正在按时间【正序】严格推演，请勿中断...")
    
    conn = engine.connect()
    
    # 1. 拿到这段时间所有的交易日 (必须是从小到大正序排列！)
    sql_dates = f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date >= '{start_date}' AND trade_date <= '{end_date}' ORDER BY trade_date ASC"
    dates = pd.read_sql(text(sql_dates), conn)['trade_date'].tolist()
    
    if not dates:
        print("❌ 未在指定区间找到交易日数据！")
        return

    for today in dates:
        # 找到 today 的前一个真实交易日
        sql_yes = f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{today}'"
        yesterday = conn.execute(text(sql_yes)).scalar()
        
        print(f"\n👉 正在重铸: {today} (参照昨日: {yesterday})")
        
        # 读取今日数据
        sql_today = f"""
        SELECT dp.ts_code, sb.name, dp.close, dp.up_limit, dp.pct_chg, dp.limit_times 
        FROM daily_price dp
        LEFT JOIN stock_basic sb ON dp.ts_code = sb.ts_code
        WHERE dp.trade_date='{today}'
        """
        df_today = pd.read_sql(text(sql_today), conn)
        
        # 读取昨日连板状态
        dict_yes = {}
        if yesterday:
            sql_yes_data = f"SELECT ts_code, limit_times FROM daily_price WHERE trade_date='{yesterday}' AND limit_times > 0"
            df_yes = pd.read_sql(text(sql_yes_data), conn)
            dict_yes = df_yes.set_index('ts_code')['limit_times'].to_dict()
            
        updates = []
        for _, row in df_today.iterrows():
            code = row['ts_code']
            
            # 核心判定
            is_limit = is_limit_up(row)
            
            # 连锁反应计算
            if is_limit:
                new_limit = dict_yes.get(code, 0) + 1
            else:
                new_limit = 0
                
            if new_limit != row['limit_times']:
                updates.append({'ts_code': code, 'limit_times': new_limit})
                
        # 写入更新
        if updates:
            temp_df = pd.DataFrame(updates)
            temp_df.to_sql('temp_streak_fix', engine, index=False, if_exists='replace', method='multi')
            
            sql_upd = f"""
            UPDATE daily_price
            SET limit_times = t.limit_times
            FROM temp_streak_fix t
            WHERE daily_price.ts_code = t.ts_code AND daily_price.trade_date = '{today}'
            """
            conn.execute(text(sql_upd))
            conn.commit()
            print(f"   ✅ 修复了 {len(updates)} 只个股。最高连板: {temp_df['limit_times'].max()}")
        else:
            print("   ✅ 数据完美，无需修改。")

    conn.close()
    print("\n🎉 批量重铸完毕！所有的连板数据已如钢钉般准确！")

if __name__ == '__main__':
    if len(sys.argv) == 3:
        run_batch_fix(sys.argv[1], sys.argv[2])
    else:
        print("\n❌ 参数错误！")
        print("💡 正确用法: python scripts/batch_fix_streak.py [开始日期] [结束日期]")
        print("💡 举个例子: python scripts/batch_fix_streak.py 20260301 20260331")
