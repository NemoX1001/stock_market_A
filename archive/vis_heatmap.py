import pandas as pd
from sqlalchemy import create_engine, text
from pyecharts import options as opts
from pyecharts.charts import HeatMap

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)

def generate_heatmap():
    print("正在准备热力图数据...")
    
    with engine.connect() as conn:
        # 1. 还是先找 Top 15 板块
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
        industry_tuple = tuple(top_industries)

        # 2. 获取详细数据
        detail_sql = text(f"""
            SELECT t1.trade_date, t2.industry, SUM(t1.amount) as daily_amount
            FROM daily_price t1
            JOIN stock_basic t2 ON t1.ts_code = t2.ts_code
            WHERE t2.industry IN {industry_tuple}
              AND t1.trade_date >= (SELECT MIN(trade_date) FROM (SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT 15) as t)
            GROUP BY t1.trade_date, t2.industry
            ORDER BY t1.trade_date ASC
        """)
        df = pd.read_sql(detail_sql, conn)

    # 3. 数据转换
    # Pyecharts 的热力图需要 [[col_idx, row_idx, value], ...] 这样的格式
    dates = sorted(df['trade_date'].unique().tolist())
    industries = top_industries # 保持我们想要的排序
    
    data = []
    # 单位换算为亿元，并保留1位小数
    for _, row in df.iterrows():
        try:
            x_index = dates.index(row['trade_date'])
            y_index = industries.index(row['industry'])
            value = round(row['daily_amount'] / 100000, 1) # 亿元
            data.append([x_index, y_index, value])
        except ValueError:
            continue

    # 4. 绘图
    heatmap = (
        HeatMap(init_opts=opts.InitOpts(width="1000px", height="600px"))
        .add_xaxis(dates)
        .add_yaxis(
            "成交额(亿元)",
            industries,
            data,
            label_opts=opts.LabelOpts(is_show=True, position="inside"),
        )
        .set_global_opts(
            title_opts=opts.TitleOpts(title="近15日板块资金热力图"),
            visualmap_opts=opts.VisualMapOpts(
                is_calculable=True,
                orient="horizontal",
                pos_left="center",
                min_=0,
                max_=df['daily_amount'].max() / 100000, # 自动设置最大值颜色
            ),
            tooltip_opts=opts.TooltipOpts(formatter="{b}: {c} 亿元"), # 鼠标悬停显示
        )
    )

    # 5. 保存为 HTML
    output_file = "sector_heatmap.html"
    heatmap.render(output_file)
    print(f"图表已生成: {output_file}")
    print("请在 Windows 资源管理器中打开该文件查看。")

if __name__ == "__main__":
    generate_heatmap()

