import pandas as pd
from sqlalchemy import create_engine, text
import datetime

# --- 1. 数据库配置 ---
# 替换你的密码
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def export_board_analysis_template():
    print("🚀 正在获取最近交易日数据...")

    # --- A. 确定最近的一个交易日 ---
    with engine.connect() as conn:
        # 找数据库里最新的有涨停数据的日期
        res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1"))
        latest_date = res.scalar()
    
    if not latest_date:
        print("⚠️ 数据库中没有涨停数据。")
        return

    print(f"📅 目标日期: {latest_date}")
    
    # 计算5天前的日期（用于计算"5天内涨停次数"）
    # 这里简单处理，取日历日-10天肯定够覆盖5个交易日，然后在 Pandas 里精准过滤
    lookback_start = (pd.to_datetime(latest_date) - pd.Timedelta(days=15)).strftime('%Y%m%d')

    # --- B. 获取核心数据 (Join Stock Basic) ---
    print("📥 正在读取数据并计算指标...")
    
    # 1. 获取最近 N 天的所有涨停记录 (为了算 5天内次数)
    sql = f"""
    SELECT 
        dp.trade_date,
        dp.ts_code,
        sb.name,
        sb.industry,
        dp.limit_times,
        dp.is_limit,
        dp.amount
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date >= '{lookback_start}'
    """
    df_raw = pd.read_sql(sql, engine)
    
    # 2. 筛选出目标日期的数据 (作为主表)
    df_today = df_raw[df_raw['trade_date'] == latest_date].copy()
    # 只要涨停的 (根据模板语境，通常只看涨停股，或者你有全部需求可注释这行)
    df_today = df_today[df_today['limit_times'] >= 1].copy()

    if df_today.empty:
        print(f"⚠️ {latest_date} 当天没有涨停股。")
        return

    # --- C. 计算 '5天内涨停次数' ---
    # 这是一个很有用的指标， identifying "妖股回头" 或 "趋势容量"
    
    # 获取最近5个交易日的日期列表
    all_dates = sorted(df_raw['trade_date'].unique(), reverse=True)
    # 包含今天在内的最近5天
    recent_5_days = all_dates[:5] 
    print(f"   计算窗口: {recent_5_days[-1]} - {recent_5_days[0]}")

    # 过滤出这5天的数据
    df_5days = df_raw[df_raw['trade_date'].isin(recent_5_days)]
    
    # 分组计算涨停次数 (True=1, False=0)
    # is_limit 在数据库是 boolean，但在计算时转为 int 方便 sum
    limit_counts = df_5days[df_5days['is_limit'] == True].groupby('ts_code').size()
    
    # 映射回主表
    df_today['5days_limit_count'] = df_today['ts_code'].map(limit_counts).fillna(0).astype(int)

    # --- D. 格式化为目标模板 ---
    print("🎨 正在对齐模板列名...")

    # 1. 构造缺失列 (本地没有分时数据)
    df_today['first_time'] = '--'   # 首次封板时间
    df_today['last_time'] = '--'    # 最后封板时间
    df_today['open_counts'] = '--'  # 打开次数
    
    # 2. 封单金额处理
    # 数据库 amount 单位是 千元。模板要求 "封单(万)"
    # 注意：我们用 "全天成交额" 作为替代参考
    # 换算：千元 -> 万元 (除以 10)
    df_today['amount_wan'] = (df_today['amount'] / 10).round(0).astype(int)

    # 3. 构造最终 DataFrame
    # 模板列: 股票代码,股票名称,封单(万),首次封板时间,最后封板时间,打开次数,连续涨停天数,5天内涨停次数,行业板块,概念板块
    
    df_export = pd.DataFrame()
    df_export['股票代码'] = df_today['ts_code']
    df_export['股票名称'] = df_today['name']
    df_export['封单(万)'] = df_today['amount_wan']  # 注：实为成交额
    df_export['首次封板时间'] = df_today['first_time']
    df_export['最后封板时间'] = df_today['last_time']
    df_export['打开次数'] = df_today['open_counts']
    df_export['连续涨停天数'] = df_today['limit_times']
    df_export['5天内涨停次数'] = df_today['5days_limit_count']
    df_export['行业板块'] = df_today['industry']
    # 概念板块本地没有，暂时用行业填充，或者留空
    df_export['概念板块'] = df_today['industry'] 

    # 排序：按连板数降序
    df_export.sort_values(by='连续涨停天数', ascending=False, inplace=True)

    # --- E. 导出 ---
    filename = f"复盘_{latest_date}_板块分析.csv"
    df_export.to_csv(filename, index=False, encoding='utf-8-sig')
    
    print(f"\n✅ 成功生成模板文件！")
    print(f"   文件名: {filename}")
    print("-" * 50)
    print(df_export.head())

if __name__ == '__main__':
    export_board_analysis_template()
