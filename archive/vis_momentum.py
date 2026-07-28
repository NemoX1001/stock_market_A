import pandas as pd
from sqlalchemy import create_engine, text
from pyecharts import options as opts
from pyecharts.charts import HeatMap

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)

def generate_momentum_map():
    print("正在计算板块短期动量 (5日累计涨跌幅)...")
    
    with engine.connect() as conn:
        # 1. 依然先锁定【成交额】最大的前 20 个主流板块
        # (我们不关心冷门板块的涨跌，只看主战场)
        top_sql = text("""
            SELECT t2.industry
            FROM daily_price t1
            JOIN stock_basic t2 ON t1.ts_code = t2.ts_code
            WHERE t1.trade_date >= (SELECT MIN(trade_date) FROM (SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT 15) as t)
            GROUP BY t2.industry
            ORDER BY SUM(t1.amount) DESC
            LIMIT 20
        """)
        top_industries = pd.read_sql(top_sql, conn)['industry'].tolist()
        industry_tuple = tuple(top_industries)

        # 2. 获取这些板块【最近 25 天】的日平均涨跌幅
        # 多取几天是为了计算 Rolling 时的缓冲
        detail_sql = text(f"""
            SELECT 
                t1.trade_date,
                t2.industry,
                AVG(t1.pct_chg) as avg_daily_chg
            FROM daily_price t1
            JOIN stock_basic t2 ON t1.ts_code = t2.ts_code
            WHERE t2.industry IN {industry_tuple}
              AND t1.trade_date >= (SELECT MIN(trade_date) FROM (SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT 25) as t)
            GROUP BY t1.trade_date, t2.industry
            ORDER BY t1.trade_date ASC
        """)
        df = pd.read_sql(detail_sql, conn)

    if df.empty:
        print("无数据")
        return

    # 3. 数据计算：透视 -> 滚动求和 -> 截取
    # 透视：行=日期，列=板块
    df_pivot = df.pivot(index='trade_date', columns='industry', values='avg_daily_chg').fillna(0)
    
    # 核心：计算 5 日滚动累计涨幅
    # 逻辑：今天的数值 = 今天 + 前4天的涨幅之和
    df_rolling = df_pivot.rolling(window=5).sum()
    
    # 截取最近 15 天用于展示
    df_final = df_rolling.tail(15)
    
    # 为了图表好看，按“最新一天的涨幅”对板块进行排序
    last_date = df_final.index[-1]
    sorted_columns = df_final.loc[last_date].sort_values(ascending=False).index.tolist()
    df_final = df_final[sorted_columns]

    # 4. 准备绘图数据
    dates = [d[4:] for d in df_final.index.tolist()] # 简化日期显示 (1201)
    industries = df_final.columns.tolist() # 已经是排好序的板块名
    
    data = []
    # 遍历 DataFrame 填入数据
    for row_idx, date in enumerate(df_final.index):
        for col_idx, industry in enumerate(industries):
            value = df_final.at[date, industry]
            # Pyecharts 要求: [x坐标, y坐标, 值]
            # 这里我们把 x设为日期，y设为板块
            data.append([row_idx, col_idx, round(value, 2)])

    # 5. 生成热力图 (红绿配色)
    heatmap = (
        HeatMap(init_opts=opts.InitOpts(width="1200px", height="700px"))
        .add_xaxis(dates)
        .add_yaxis(
            "5日涨幅(%)",
            industries,
            data,
            label_opts=opts.LabelOpts(is_show=True, position="inside"),
        )
        .set_global_opts(
            title_opts=opts.TitleOpts(title="主流板块 - 5日累计涨跌幅追踪"),
            # 关键设置：VisualMap (颜色映射)
            visualmap_opts=opts.VisualMapOpts(
                is_calculable=True,
                orient="horizontal",
                pos_left="center",
                min_=-10,  # 最小值：跌10% (绿色)
                max_=10,   # 最大值：涨10% (红色)
                range_color=["#00AA00", "#FFFFFF", "#FF0000"], # 绿 -> 白 -> 红
            ),
            tooltip_opts=opts.TooltipOpts(formatter="{b}: {c}%"),
            xaxis_opts=opts.AxisOpts(name="日期 (近15天)"),
            yaxis_opts=opts.AxisOpts(name="板块 (按最新强度排序)"),
        )
    )

    output_file = "sector_momentum.html"
    heatmap.render(output_file)
    print(f"图表已生成: {output_file}")
    print("红色代表近期强势连涨，绿色代表近期持续回调。")

if __name__ == "__main__":
    generate_momentum_map()

