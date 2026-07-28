import pandas as pd
from sqlalchemy import create_engine, text
import datetime

# --- 1. 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def export_exact_excel_template():
    print("🚀 正在获取数据并生成 Excel 模板...")

    # --- A. 确定最近的一个交易日 ---
    with engine.connect() as conn:
        res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1"))
        latest_date = res.scalar()
    
    if not latest_date:
        print("⚠️ 数据库中没有涨停数据。")
        return

    print(f"📅 目标日期: {latest_date}")
    
    # 往前推 15 天以确保覆盖 5 个交易日
    lookback_start = (pd.to_datetime(latest_date) - pd.Timedelta(days=15)).strftime('%Y%m%d')

    # --- B. 获取核心数据 ---
    print("📥 正在读取数据库...")
    sql = f"""
    SELECT 
        dp.trade_date,
        dp.ts_code,
        sb.name,
        sb.industry,
        dp.limit_times,
        dp.is_limit
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date >= '{lookback_start}'
    """
    df_raw = pd.read_sql(sql, engine)
    
    # 筛选出最新日期的涨停股
    df_today = df_raw[(df_raw['trade_date'] == latest_date) & (df_raw['limit_times'] >= 1)].copy()

    if df_today.empty:
        print(f"⚠️ {latest_date} 当天没有涨停股。")
        return

    # --- C. 计算 '5天内涨停次数' ---
    # 获取最近5个交易日
    all_dates = sorted(df_raw['trade_date'].unique(), reverse=True)
    recent_5_days = all_dates[:5]
    
    # 统计这5天内每只股票的涨停次数
    df_5days = df_raw[df_raw['trade_date'].isin(recent_5_days)]
    limit_counts = df_5days[df_5days['is_limit'] == True].groupby('ts_code').size()
    
    # 映射回主表
    df_today['5days_count'] = df_today['ts_code'].map(limit_counts).fillna(0).astype(int)

    # --- D. 构造严格符合模板的 DataFrame ---
    print("🎨 正在对齐 Excel 格式...")

    output_df = pd.DataFrame()
    
    # 1. 股票代码 & 名称
    output_df['股票代码'] = df_today['ts_code']
    output_df['股票名称'] = df_today['name']
    
    # 2. 封单(万) - 本地无数据，留空或填0
    #    (注：之前的 amount 是成交额，填入这里会误导，所以留空)
    output_df['封单(万)'] = "" 
    
    # 3. 时间相关 - 本地无分时数据，留空
    output_df['首次封板时间'] = ""
    output_df['最后封板时间'] = ""
    output_df['打开次数'] = ""
    
    # 4. 涨停数据 - 核心数据
    output_df['连续涨停天数'] = df_today['limit_times']
    output_df['5天内涨停次数'] = df_today['5days_count']
    
    # 5. 板块信息
    output_df['行业板块'] = df_today['industry']
    output_df['概念板块'] = "" # 本地无概念数据，留空

    # --- E. 排序与导出 ---
    # 按照 连板数(降序) -> 5天板数(降序) 排序
    output_df.sort_values(by=['连续涨停天数', '5天内涨停次数'], ascending=[False, False], inplace=True)

    # 文件名
    filename = f"复盘_{latest_date}_板块分析.xlsx"
    
    # 使用 ExcelWriter 导出，无需索引
    output_df.to_excel(filename, index=False)
    
    print(f"\n✅ 成功生成 Excel 文件！")
    print(f"   文件名: {filename}")
    print(f"   包含列: {list(output_df.columns)}")
    print("-" * 50)
    print(output_df.head())

if __name__ == '__main__':
    export_exact_excel_template()
