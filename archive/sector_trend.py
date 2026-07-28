import pandas as pd
from sqlalchemy import create_engine, text
from tabulate import tabulate

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)

def analyze_trend():
    print("正在计算板块资金日级趋势...")

    with engine.connect() as conn:
        # 1. 先找出【成交额总量】排名前 15 的板块 (作为我们的观察对象)
        # 我们不想看几百个板块，只看资金最扎堆的“核心战场”
        top_sql = text("""
            SELECT t2.industry
            FROM daily_price t1
            JOIN stock_basic t2 ON t1.ts_code = t2.ts_code
            WHERE t1.trade_date >= (SELECT MIN(trade_date) FROM (SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT 15) as t)
            GROUP BY t2.industry
            ORDER BY SUM(t1.amount) DESC
            LIMIT 15
        """)
        top_industries = pd.read_sql(top_sql, conn)['industry'].tolist()
        
        # 把列表转成 SQL 能识别的格式 ('半导体', '银行', ...)
        industry_tuple = tuple(top_industries)

        # 2. 获取这 15 个板块，每天的详细成交额
        # 查最近 15 天的数据
        detail_sql = text(f"""
            SELECT 
                t1.trade_date,
                t2.industry,
                SUM(t1.amount) as daily_amount
            FROM daily_price t1
            JOIN stock_basic t2 ON t1.ts_code = t2.ts_code
            WHERE t2.industry IN {industry_tuple}
              AND t1.trade_date >= (SELECT MIN(trade_date) FROM (SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT 15) as t)
            GROUP BY t1.trade_date, t2.industry
            ORDER BY t1.trade_date ASC
        """)
        
        df = pd.read_sql(detail_sql, conn)

    if df.empty:
        print("无数据。")
        return

    # 3. 数据透视 (Pivot) —— 关键步骤
    # 行是行业，列是日期，值是成交额
    df_pivot = df.pivot(index='industry', columns='trade_date', values='daily_amount')

    # 4. 数据清洗与美化
    # 填充空值 (防止某些天没交易显示 NaN)
    df_pivot = df_pivot.fillna(0)
    
    # 单位换算：千元 -> 亿元
    df_pivot = df_pivot / 100000
    
    # 按照“最近一天”的成交额倒序排列，方便看当下的热点
    last_date = df_pivot.columns[-1]
    df_pivot = df_pivot.sort_values(by=last_date, ascending=False)

    # 为了终端显示不换行，我们将列名(日期)简化，只保留 "月-日"
    # 例如 '20231201' -> '12-01'
    new_columns = [d[4:6] + '-' + d[6:] for d in df_pivot.columns]
    df_pivot.columns = new_columns

    # 5. 打印输出
    print(f"\n=== 近15日 核心板块资金流向矩阵 (单位: 亿元) ===")
    print("行: 板块 | 列: 日期 (从左到右为时间推移)")
    
    # 使用 tabulate 打印网格，numalign="right" 让数字右对齐方便对比
    print(tabulate(df_pivot, headers='keys', tablefmt='grid', floatfmt=".1f", numalign="right"))

if __name__ == "__main__":
    analyze_trend()
