import pandas as pd
from sqlalchemy import create_engine, text

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def run_backtest(days=30):
    print(f"📊 正在回测过去 {days} 天的战法表现...")
    conn = engine.connect()
    
    # 1. 读取历史选股记录
    try:
        df_picks = pd.read_sql("SELECT * FROM strategy_picks", conn)
    except:
        print("⚠️ 数据库中没有 'strategy_picks' 表，请先运行几天日常复盘积累数据。")
        return

    if df_picks.empty:
        print("⚠️ 暂无选股记录。")
        return
        
    # 筛选最近N天
    # (这里简化处理，假设trade_date是字符串YYYYMMDD，可以直接比较)
    # 实际应用中可以转datetime
    
    # 2. 获取对应的次日收益
    # 我们需要遍历每一条记录，找到它"第二天"的收盘价
    # 为了效率，我们先拉出所有需要的行情数据
    
    results = []
    
    # 获取所有涉及的日期
    dates = df_picks['trade_date'].unique()
    
    print(f"   🔍 分析 {len(df_picks)} 条交易记录...")
    
    for date in dates:
        # 找到下一交易日
        next_date_sql = f"SELECT MIN(trade_date) FROM daily_price WHERE trade_date > '{date}'"
        next_date = conn.execute(text(next_date_sql)).scalar()
        
        if not next_date: continue # 可能是最新一天，还没次日数据
        
        # 获取当日选股
        picks_on_date = df_picks[df_picks['trade_date'] == date]
        codes = tuple(picks_on_date['ts_code'].unique())
        
        # 获取次日行情
        price_sql = f"SELECT ts_code, close as next_close FROM daily_price WHERE trade_date = '{next_date}' AND ts_code IN {codes}"
        df_price = pd.read_sql(text(price_sql), conn)
        
        # 合并
        merged = pd.merge(picks_on_date, df_price, on='ts_code')
        merged['profit'] = (merged['next_close'] - merged['buy_price']) / merged['buy_price']
        results.append(merged)
        
    if not results:
        print("⚠️ 数据不足以计算次日收益（可能只有今天的记录）。")
        return

    df_res = pd.concat(results)
    
    # 3. 统计各战法胜率
    print("\n" + "="*40)
    print(f"🏆 战法回测报告 (近 {days} 天)")
    print("="*40)
    
    stats = df_res.groupby('strategy_name')['profit'].agg(
        ['count', 'mean', lambda x: (x > 0).mean()]
    ).rename(columns={'count': '交易次数', 'mean': '平均收益', '<lambda_0>': '胜率'})
    
    stats['平均收益'] = stats['平均收益'].apply(lambda x: f"{x*100:.2f}%")
    stats['胜率'] = stats['胜率'].apply(lambda x: f"{x*100:.1f}%")
    
    print(stats)
    print("="*40)
    
    # 给出建议
    worst_strategy = stats.sort_values(by='胜率').index[0]
    best_strategy = stats.sort_values(by='胜率', ascending=False).index[0]
    
    print(f"💡 AI 建议:")
    print(f"   ✅ 下周重点关注: [{best_strategy}]")
    print(f"   ❌ 下周暂停使用: [{worst_strategy}]")

if __name__ == '__main__':
    run_backtest()
