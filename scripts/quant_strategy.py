import pandas as pd
from sqlalchemy import create_engine, text
import datetime
from runtime import get_engine

# 1. 数据库连接配置 (你的配置)
engine = get_engine()

# 设定分析日期 (默认为最近一个交易日)
with engine.connect() as conn:
    # 查询 daily_price 表中最大的 trade_date
    result = conn.execute(text("SELECT MAX(trade_date) FROM daily_price"))
    latest_date = result.scalar()
    
    if latest_date:
        TARGET_DATE = latest_date
        print(f"✅ 自动定位到最新交易日: {TARGET_DATE}")
    else:
        # 如果库是空的，给个默认值
        TARGET_DATE = '20251229'
        print(f"⚠️ 未找到数据，使用默认日期: {TARGET_DATE}")
        
LOOKBACK_DAYS = 365 #以此计算周线和均线

def get_data(sql):
    return pd.read_sql(sql, engine)

def step1_find_top_sectors(date):
    """
    策略第一步：寻找当日涨幅排名前列的板块 (双优之板块优)
    """
    print(f"正在计算 {date} 的强势板块...")
    
    # 关联 daily_price 和 stock_basic，按行业聚合计算平均涨跌幅
    sql = f"""
    SELECT 
        b.industry,
        AVG(p.pct_chg) as avg_chg
    FROM daily_price p
    JOIN stock_basic b ON p.ts_code = b.ts_code
    WHERE p.trade_date = '{date}'
    AND b.industry IS NOT NULL
    GROUP BY b.industry
    ORDER BY avg_chg DESC
    LIMIT 5
    """
    # 这里取前5名作为观察池，策略里说是前2，放宽一点以免漏网
    top_sectors = get_data(sql)
    print("强势板块：")
    print(top_sectors)
    return top_sectors['industry'].tolist()

def step2_filter_stocks(date, top_industries):
    """
    策略第二步 & 第三步：
    1. 个股优：属于强势板块且跑赢大盘 (Alpha > 1)
    2. 形态：站上10日线，且周线布林带收口 (简化版)
    """
    print("正在筛选个股技术形态...")
    
    # 1. 获取大盘指数涨跌幅 (用于计算相对强度)
    # 假设以上证指数 (000001.SH) 为基准
    index_sql = f"SELECT pct_chg FROM index_daily WHERE ts_code = '000001.SH' AND trade_date = '{date}'"
    market_df = get_data(index_sql)
    if market_df.empty:
        print("未找到当日大盘数据，跳过相对强度计算")
        market_chg = 0
    else:
        market_chg = market_df.iloc[0]['pct_chg']

    # 2. 获取强势板块内的所有股票过去一年的数据 (用于计算周线和均线)
    industries_str = "','" .join(top_industries)
    
    sql = f"""
    SELECT p.ts_code, p.trade_date, p.close, p.pct_chg, b.name, b.industry
    FROM daily_price p
    JOIN stock_basic b ON p.ts_code = b.ts_code
    WHERE b.industry IN ('{industries_str}')
    AND p.trade_date <= '{date}'
    AND p.trade_date >= to_char(date '{date}' - interval '1 year', 'YYYYMMDD')
    ORDER BY p.ts_code, p.trade_date
    """
    
    df = get_data(sql)
    
    results = []
    
    # 按个股分组计算技术指标
    for ts_code, group in df.groupby('ts_code'):
        group = group.sort_values('trade_date')
        
        if len(group) < 60: continue # 次新股数据不足跳过
        
        current_price = group.iloc[-1]['close']
        current_chg = group.iloc[-1]['pct_chg']
        
        # --- 策略逻辑 A: 相对强度 (Alpha) ---
        # 简单逻辑：当日个股涨幅 > 大盘涨幅 (更严格可以算3日累计)
        if current_chg <= market_chg:
            continue

        # --- 策略逻辑 B: 10日均线支撑 ---
        ma10 = group['close'].rolling(window=10).mean().iloc[-1]
        if current_price < ma10:
            continue
            
        # --- 策略逻辑 C: 创60日新高 (突破) ---
        # 获取过去60天(不含当天)的最高价
        high_60 = group['close'].iloc[-61:-1].max()
        is_breakout = current_price > high_60
        
        # --- 策略逻辑 D: 周线布林带收口 (核心大招) ---
        # 1. 重采样为周线
        group['trade_date'] = pd.to_datetime(group['trade_date'])
        group.set_index('trade_date', inplace=True)
        weekly_df = group['close'].resample('W').last().dropna()
        
        if len(weekly_df) < 20: continue
        
        # 2. 计算周线布林带 (N=20, K=2)
        std20 = weekly_df.rolling(20).std()
        ma20 = weekly_df.rolling(20).mean()
        upper = ma20 + 2 * std20
        lower = ma20 - 2 * std20
        
        # 3. 计算带宽 (Bandwidth) = (上轨-下轨)/中轨
        # 值越小，代表收口越紧。一般小于 0.10 或 0.15 算极致收口
        bandwidth = ((upper - lower) / ma20).iloc[-1]
        
        # 筛选条件：周线收口 < 0.20 (可调整) 或者 刚突破新高
        if bandwidth < 0.20 or is_breakout:
            results.append({
                '代码': ts_code,
                '名称': group['name'].iloc[0],
                '板块': group['industry'].iloc[0],
                '最新价': current_price,
                '今日涨幅': current_chg,
                '周线布林带宽': round(bandwidth, 3),
                '是否突破60日新高': is_breakout
            })

    return pd.DataFrame(results)

if __name__ == '__main__':
    # 1. 找板块
    top_inds = step1_find_top_sectors(TARGET_DATE)
    
    if top_inds:
        # 2. 选个股
        final_pool = step2_filter_stocks(TARGET_DATE, top_inds)
        
        print("\n====== 最终选股池 (双优 + 形态) ======")
        # 按布林带宽排序，越小越好（爆发潜力越大）
        if not final_pool.empty:
            final_pool = final_pool.sort_values(by='周线布林带宽')
            print(final_pool)
            # 你可以将结果存回数据库或导出CSV
            # final_pool.to_csv(f'strategy_result_{TARGET_DATE}.csv')
        else:
            print("今日无符合条件的双优标的，建议空仓。")
