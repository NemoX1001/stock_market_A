import pandas as pd
from sqlalchemy import create_engine, text, inspect
import sys
from runtime import get_engine

# 数据库配置
engine = get_engine()

def calculate_macd(df, close_col='close', fast=12, slow=26, signal=9):
    exp1 = df[close_col].ewm(span=fast, adjust=False).mean()
    exp2 = df[close_col].ewm(span=slow, adjust=False).mean()
    dif = exp1 - exp2
    dea = dif.ewm(span=signal, adjust=False).mean()
    macd = (dif - dea) * 2
    return dif, dea, macd

def check_liquidity(df, threshold_yi=5):
    """
    检查流动性：近5日均成交额 > 5亿
    DB中 amount 单位通常为千元
    """
    if len(df) < 5: return False
    avg_amount = df['amount'].rolling(5).mean().iloc[-1]
    # 5亿 = 500,000,000 元 = 500,000 千元
    threshold = threshold_yi * 10000 * 10 
    return avg_amount > threshold

def check_daily_zero_axis_gold(df):
    """
    检查日线：
    1. 均线多头 (5>10>20>60)
    2. MACD 零轴附近金叉 (空中加油)
    """
    if len(df) < 60: return False
    
    # [修复点] 先计算 MACD，确保 columns 存在
    df['dif'], df['dea'], df['macd'] = calculate_macd(df)
    
    # 1. 均线多头
    ma5 = df['close'].rolling(5).mean().iloc[-1]
    ma10 = df['close'].rolling(10).mean().iloc[-1]
    ma20 = df['close'].rolling(20).mean().iloc[-1]
    ma60 = df['close'].rolling(60).mean().iloc[-1]
    
    is_long = (ma5 > ma10) and (ma10 > ma20) and (ma20 > ma60)
    if not is_long: return False
    
    # [修复点] 在计算完所有指标后，再提取 curr 和 prev
    curr = df.iloc[-1]
    prev = df.iloc[-2]
    
    # 2. MACD 零轴金叉
    # 金叉动作
    cross = (prev['dif'] <= prev['dea']) and (curr['dif'] > curr['dea'])
    # 或者 刚金叉不久且发散
    expanding = (curr['dif'] > curr['dea']) and (curr['macd'] > prev['macd']) and (curr['macd'] > 0)
    
    if not (cross or expanding): return False
    
    # 零轴附近 (DIF 不能太低，也不能太高)
    is_zero_axis = curr['dea'] > -0.5
    
    return is_zero_axis

def check_weekly_gold(df_daily):
    """周线金叉"""
    try:
        df_daily['trade_date'] = pd.to_datetime(df_daily['trade_date'].astype(str))
        df_w = df_daily.set_index('trade_date').resample('W-FRI').agg({'close':'last'}).dropna()
        if len(df_w) < 12: return False
        
        dif, dea, macd = calculate_macd(df_w)
        # 周线只要是金叉状态即可 (DIF > DEA)
        return dif.iloc[-1] > dea.iloc[-1]
    except: return False

def check_monthly_divergence(df_daily):
    """月线底背驰 (动能向好)"""
    try:
        df_m = df_daily.set_index('trade_date').resample('ME').agg({'close':'last'}).dropna()
        if len(df_m) < 15: return False
        
        dif, dea, macd = calculate_macd(df_m)
        curr_macd = macd.iloc[-1]
        prev_macd = macd.iloc[-2]
        
        return curr_macd > prev_macd
    except: return False

def get_growth_stocks(conn):
    """
    获取业绩双增股 (自动适配字段名)
    """
    print("   📊 正在智能匹配业绩字段...")
    
    # 1. 确定表名
    insp = inspect(conn)
    tables = insp.get_table_names()
    table = 'fina_indicator' if 'fina_indicator' in tables else 'income'
    
    # 2. 确定日期 (优先20251231，否则20250930)
    target_date = '20251231'
    sql_check = f"SELECT COUNT(*) FROM {table} WHERE end_date = '{target_date}'"
    count = conn.execute(text(sql_check)).scalar()
    
    if count < 10:
        print(f"   ⚠️ 2025年报(Q4)数据稀缺 (仅{count}家)，自动降级筛选 2025三季报(Q3)...")
        target_date = '20250930'
    
    print(f"   📅 锁定财报期: {target_date} ({table}表)")
    
    # 3. 自动侦测字段名
    cols = [c['name'] for c in insp.get_columns(table)]
    
    # 找“同比”字段
    yoy_candidates = ['q_dtprofit_yoy', 'netprofit_yoy', 'dt_netprofit_yoy', 'profit_yoy']
    yoy_col = next((c for c in yoy_candidates if c in cols), None)
    
    # 找“环比”字段
    qoq_candidates = ['q_dtprofit_qoq', 'q_netprofit_qoq', 'qoq_dtprofit', 'qoq_netprofit']
    qoq_col = next((c for c in qoq_candidates if c in cols), None)
    
    print(f"   🔍 字段匹配结果: 同比=[{yoy_col}], 环比=[{qoq_col}]")
    
    try:
        if table == 'fina_indicator' and yoy_col:
            # 构建 SQL
            where_clause = f"end_date = '{target_date}' AND {yoy_col} > 0"
            if qoq_col:
                where_clause += f" AND {qoq_col} > 0"
            else:
                print("   ⚠️ 未找到环比字段，将只筛选同比增长。")
            
            sql = f"SELECT ts_code FROM {table} WHERE {where_clause}"
        else:
            print("   ⚠️ 使用 income 表或未找到增长字段，降级为筛选盈利股。")
            sql = f"SELECT ts_code FROM {table} WHERE end_date = '{target_date}' AND n_income_attr_p_parent > 0"
            
        df = pd.read_sql(text(sql), conn)
        print(f"   ✅ 业绩筛选入围: {len(df)} 家")
        return set(df['ts_code'].tolist()), target_date
    except Exception as e:
        print(f"   ❌ 业绩筛选失败: {e}")
        return set(), "未知"

def main():
    print("🚀 启动 [完美风暴 v2.1] 修复版...")
    print("   条件：5亿大票 + 日线空中加油 + 周线金叉 + 月线背驰 + 业绩增长")
    
    with engine.connect() as conn:
        # 1. 业绩筛选
        growth_codes, period = get_growth_stocks(conn)
        
        if not growth_codes:
            print("   ❌ 没有找到符合业绩要求的股票，请检查数据库。")
            # 兜底逻辑：如果业绩筛选失败，是否继续？建议暂停检查
            return 
        
        stocks = pd.read_sql(text("SELECT ts_code, name, industry FROM stock_basic"), conn)
        
        # 2. 加载行情
        print("   📥 加载历史行情...")
        if growth_codes:
            code_list_str = "'" + "','".join(list(growth_codes)) + "'"
            # 限制一次查询数量
            if len(growth_codes) > 2000:
                 sql_daily = "SELECT ts_code, trade_date, close, open, amount FROM daily_price WHERE trade_date >= '20241001' ORDER BY ts_code, trade_date"
            else:
                 sql_daily = f"SELECT ts_code, trade_date, close, open, amount FROM daily_price WHERE trade_date >= '20241001' AND ts_code IN ({code_list_str}) ORDER BY ts_code, trade_date"
        else:
             sql_daily = "SELECT ts_code, trade_date, close, open, amount FROM daily_price WHERE trade_date >= '20241001' ORDER BY ts_code, trade_date"

        df_all = pd.read_sql(text(sql_daily), conn)
        
        if growth_codes and len(growth_codes) > 2000:
             df_all = df_all[df_all['ts_code'].isin(growth_codes)]
        
        results = []
        grouped = df_all.groupby('ts_code')
        
        print(f"   🔍 开始共振扫描 ({len(grouped)}只)...")
        
        processed = 0
        for ts_code, df_stock in grouped:
            processed += 1
            if processed % 100 == 0: print(f"   ...已分析 {processed} 只")
            
            if len(df_stock) < 60: continue
            
            # 1. 流动性
            if not check_liquidity(df_stock, threshold_yi=5): continue
            
            # 2. 日线 (已修复 KeyError)
            if not check_daily_zero_axis_gold(df_stock): continue
            
            # 3. 周/月
            if not check_weekly_gold(df_stock): continue
            if not check_monthly_divergence(df_stock): continue
            
            # 记录
            info = stocks[stocks['ts_code'] == ts_code]
            name = info['name'].values[0] if not info.empty else ts_code
            ind = info['industry'].values[0] if not info.empty else ""
            last_amt = df_stock['amount'].iloc[-1] / 10000
            
            results.append({
                '代码': ts_code,
                '名称': name,
                '行业': ind,
                '财报期': period,
                '成交额(亿)': round(last_amt, 2)
            })
            
        print(f"\n🐲 [完美风暴] 最终精选 ({len(results)}只):")
        
        if results:
            df_res = pd.DataFrame(results).sort_values(by='成交额(亿)', ascending=False)
            print(df_res.to_string(index=False))
            df_res.to_csv('reports/super_growth_trend.csv', index=False)
            print(f"\n📂 结果已保存至: reports/super_growth_trend.csv")
        else:
            print("   ⚠️ 暂无符合条件的标的。建议放宽成交额限制重试。")

if __name__ == '__main__':
    main()
