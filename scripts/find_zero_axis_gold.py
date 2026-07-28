import pandas as pd
from sqlalchemy import create_engine, text
import sys
from runtime import get_engine

# 数据库配置
engine = get_engine()

def calculate_macd(df, close_col='close', fast=12, slow=26, signal=9):
    """计算 MACD"""
    exp1 = df[close_col].ewm(span=fast, adjust=False).mean()
    exp2 = df[close_col].ewm(span=slow, adjust=False).mean()
    dif = exp1 - exp2
    dea = dif.ewm(span=signal, adjust=False).mean()
    macd = (dif - dea) * 2
    return dif, dea, macd

def check_liquidity(df, threshold_yi=5):
    """
    检查流动性：近5日均成交额 > 5亿
    假设 DB 中 amount 单位为千元
    """
    if len(df) < 5: return False
    # 计算5日均成交额
    avg_amount = df['amount'].rolling(5).mean().iloc[-1]
    
    # 5亿 = 500,000,000 元
    # DB单位是千元 -> 500,000 千元
    threshold = threshold_yi * 10000 * 10  # 5 * 10000(万) * 10(千) = 500,000
    
    return avg_amount > threshold

def check_daily_zero_axis_cross(df):
    """
    检查日线：
    1. 均线多头排列
    2. 零轴附近金叉 (或水上金叉)
    """
    if len(df) < 60: return False
    
    # 1. 均线多头
    ma5 = df['close'].rolling(5).mean().iloc[-1]
    ma10 = df['close'].rolling(10).mean().iloc[-1]
    ma20 = df['close'].rolling(20).mean().iloc[-1]
    ma60 = df['close'].rolling(60).mean().iloc[-1]
    
    is_long = (ma5 > ma10) and (ma10 > ma20) and (ma20 > ma60)
    if not is_long: return False
    
    # 2. MACD 零轴金叉
    # 逻辑：最近3天内发生金叉，且金叉位置 DEA 比较靠近 0 轴 (或者是正数)
    # 所谓“零轴金叉”通常指拒绝下跌，空中加油
    df['dif'], df['dea'], df['macd'] = calculate_macd(df)
    
    curr = df.iloc[-1]
    prev = df.iloc[-2]
    prev2 = df.iloc[-3]
    
    # 检查最近3天是否有金叉动作 (DIF 上穿 DEA)
    cross_day1 = (prev['dif'] <= prev['dea']) and (curr['dif'] > curr['dea'])
    cross_day2 = (prev2['dif'] <= prev2['dea']) and (prev['dif'] > prev['dea'])
    
    has_cross = cross_day1 or cross_day2
    
    # 或者是刚刚金叉后发散（红柱变长）
    is_expanding = (curr['dif'] > curr['dea']) and (curr['macd'] > prev['macd']) and (curr['macd'] > 0)
    
    if not (has_cross or is_expanding): return False
    
    # 零轴判断：DEA 不能太低 (不能是深水金叉，要是零轴或水上)
    # 且不能太高 (太高是顶背离风险) -> 也就是“贴着零轴”或“水上起飞”
    # 这里放宽一点：DEA > -0.5 (不是深水)
    is_near_zero = curr['dea'] > -0.5
    
    return is_near_zero

def check_weekly_trend(df_daily):
    """检查周线金叉"""
    try:
        df_daily['trade_date'] = pd.to_datetime(df_daily['trade_date'].astype(str))
        df_w = df_daily.set_index('trade_date').resample('W-FRI').agg({'close':'last'}).dropna()
        if len(df_w) < 12: return False
        
        dif, dea, macd = calculate_macd(df_w)
        
        # 周线金叉状态 (DIF > DEA)
        return dif.iloc[-1] > dea.iloc[-1]
    except: return False

def check_monthly_divergence(df_daily):
    """检查月线底背驰逻辑 (趋势向上但位置不高)"""
    try:
        df_m = df_daily.set_index('trade_date').resample('ME').agg({'close':'last'}).dropna()
        if len(df_m) < 15: return False
        
        dif, dea, macd = calculate_macd(df_m)
        
        # 简单逻辑：月线动能向好 (MACD红柱 或者 绿柱缩短)
        curr_macd = macd.iloc[-1]
        prev_macd = macd.iloc[-2]
        
        return curr_macd > prev_macd
    except: return False

def main():
    print("🚀 启动 [空中加油] 选股脚本...")
    print("   条件：5亿成交 + 日线零轴金叉/多头 + 周线金叉 + 月线背驰")
    
    with engine.connect() as conn:
        stocks = pd.read_sql(text("SELECT ts_code, name, industry FROM stock_basic"), conn)
        print(f"   📦 扫描全市场 {len(stocks)} 只股票...")
        
        # 加载最近 400 天数据
        print("   📥 加载历史行情...")
        sql_daily = """
        SELECT ts_code, trade_date, close, open, amount 
        FROM daily_price 
        WHERE trade_date >= '20241001' 
        ORDER BY ts_code, trade_date
        """
        df_all = pd.read_sql(text(sql_daily), conn)
        
        results = []
        grouped = df_all.groupby('ts_code')
        
        print("   🔍 开始筛选...")
        processed = 0
        
        for ts_code, df_stock in grouped:
            processed += 1
            if processed % 1000 == 0: print(f"   ...进度 {processed}")
            
            if len(df_stock) < 60: continue
            
            # 1. 过滤成交额 (最快)
            if not check_liquidity(df_stock, threshold_yi=5): continue
            
            # 2. 日线形态
            if not check_daily_zero_axis_cross(df_stock): continue
            
            # 3. 周线/月线
            if not check_weekly_trend(df_stock): continue
            if not check_monthly_divergence(df_stock): continue
            
            # 记录
            info = stocks[stocks['ts_code'] == ts_code]
            name = info['name'].values[0] if not info.empty else ts_code
            ind = info['industry'].values[0] if not info.empty else ""
            
            # 计算一下最新成交额(亿)
            last_amt = df_stock['amount'].iloc[-1] / 10000 # 换算成亿
            
            results.append({
                '代码': ts_code, 
                '名称': name, 
                '行业': ind,
                '成交额(亿)': round(last_amt, 2)
            })
            
        print(f"\n✅ 选股完成！共发现 {len(results)} 只标的。")
        
        if results:
            df_res = pd.DataFrame(results).sort_values(by='成交额(亿)', ascending=False)
            print(df_res.to_string(index=False))
            df_res.to_csv('reports/zero_axis_gold_stocks.csv', index=False)
            print(f"\n📂 结果已保存至: reports/zero_axis_gold_stocks.csv")
        else:
            print("   暂无符合条件的股票。")

if __name__ == '__main__':
    main()
