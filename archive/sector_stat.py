import pandas as pd
from sqlalchemy import create_engine, text
from tabulate import tabulate

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)

def analyze():
    print("正在分析数据库中的数据...")

    with engine.connect() as conn:
        # 1. 找出数据库里最近的 15 个交易日
        # 我们不假设今天是哪天，直接问数据库它存了哪些天
        date_sql = text("SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT 15")
        dates_df = pd.read_sql(date_sql, conn)

        if dates_df.empty:
            print("数据库 daily_price 表是空的！请先运行 run_data.py 下载数据。")
            return

        start_date = dates_df['trade_date'].min()
        end_date = dates_df['trade_date'].max()
        days_count = len(dates_df)

        print(f"统计区间: {start_date} 至 {end_date} (共 {days_count} 个交易日)")
        print("正在聚合计算板块资金 (可能需要几秒钟)...")

        # 2. 核心统计 SQL
        # 逻辑：把行情表(price)和基础表(basic)拼起来，按行业(industry)分组求和
        calc_sql = text(f"""
            SELECT 
                t2.industry AS 板块, 
                SUM(t1.amount) AS 总成交额_千元
            FROM daily_price t1
            JOIN stock_basic t2 ON t1.ts_code = t2.ts_code
            WHERE t1.trade_date >= '{start_date}' 
              AND t1.trade_date <= '{end_date}'
              AND t2.industry IS NOT NULL
            GROUP BY t2.industry
            ORDER BY 总成交额_千元 DESC
            LIMIT 20
        """)

        df_result = pd.read_sql(calc_sql, conn)

    # 3. 数据美化
    # 把“千元”换算成“亿元”： / 10000(万) / 10000(亿) * 1000(原单位) -> / 100000
    df_result['总成交额(亿元)'] = df_result['总成交额_千元'] / 100000

    # 计算占比 (可选)
    total_market_money = df_result['总成交额_千元'].sum()
    df_result['占比(%)'] = (df_result['总成交额_千元'] / total_market_money * 100).round(2)

    # 只保留展示列
    final_df = df_result[['板块', '总成交额(亿元)', '占比(%)']]

    # 4. 打印漂亮的表格
    print("\n=== 近15日 A股板块资金活跃度排名 (前20名) ===")
    print(tabulate(final_df, headers='keys', tablefmt='psql', floatfmt=".2f", showindex=False))

if __name__ == "__main__":
    analyze()
