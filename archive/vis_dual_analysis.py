import pandas as pd
from sqlalchemy import create_engine, text
from pyecharts import options as opts
from pyecharts.charts import HeatMap, Page
from pyecharts.commons.utils import JsCode

# --- 配置区域 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)
SHOW_DAYS = 15     # 展示最近多少天
ROLLING_WINDOW = 5 # 计算几日累计

def generate_dual_charts():
    print("正在进行【量价双维】全市场扫描...")
    
    with engine.connect() as conn:
        # 1. 扩大取数范围，确保有足够数据做 Rolling 计算
        # 预取 SHOW_DAYS + 10 天的数据
        limit_days = SHOW_DAYS + 10
        
        # 2. 一次性查出：日期、板块、成交额总和、涨跌幅平均值
        sql = text(f"""
            SELECT 
                t1.trade_date,
                t2.industry,
                SUM(t1.amount) as total_amt,
                AVG(t1.pct_chg) as avg_chg
            FROM daily_price t1
            JOIN stock_basic t2 ON t1.ts_code = t2.ts_code
            WHERE t1.trade_date >= (
                SELECT MIN(trade_date) 
                FROM (SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT {limit_days}) as t
            )
            AND t2.industry IS NOT NULL
            GROUP BY t1.trade_date, t2.industry
            ORDER BY t1.trade_date ASC
        """)
        df = pd.read_sql(sql, conn)

    if df.empty:
        print("数据库无数据")
        return

    print("正在计算滚动指标...")

    # 3. 数据透视 (Pivot)
    # 资金表
    df_amt = df.pivot(index='trade_date', columns='industry', values='total_amt').fillna(0)
    # 涨跌幅表
    df_chg = df.pivot(index='trade_date', columns='industry', values='avg_chg').fillna(0)

    # 4. 滚动计算 (Rolling Sum)
    # 5日累计成交额
    df_amt_roll = df_amt.rolling(window=ROLLING_WINDOW).sum()
    # 5日累计涨跌幅
    df_chg_roll = df_chg.rolling(window=ROLLING_WINDOW).sum()

    # 5. 截取最近 N 天用于展示
    df_amt_final = df_amt_roll.tail(SHOW_DAYS)
    df_chg_final = df_chg_roll.tail(SHOW_DAYS)

    # 6. 【关键步骤】确定排序标准
    # 我们要筛选出目前资金最强的 TOP 20 板块，并以此排序
    last_date = df_amt_final.index[-1]
    
    # 拿到最后一天各板块的累计成交额，倒序排
    top_series = df_amt_final.loc[last_date].sort_values(ascending=True) # Ascending=True 在图表Y轴是从下往上排
    
    # 只取前 20 名
    top_20_industries = top_series.tail(20).index.tolist()
    
    # 对两个表都只保留这 20 个板块，并按照资金大小统一列顺序
    df_amt_final = df_amt_final[top_20_industries]
    df_chg_final = df_chg_final[top_20_industries]

    # 7. 准备绘图数据
    dates = [d[4:] for d in df_amt_final.index.tolist()] # 简化日期
    industries = top_20_industries # Y轴标签

    # --- 制作图表 1：5日累计成交额 ---
    data_amt = []
    max_amt = 0
    for row_idx, date in enumerate(df_amt_final.index):
        for col_idx, ind in enumerate(industries):
            val = df_amt_final.at[date, ind] / 100000 # 转亿元
            if val > max_amt: max_amt = val
            data_amt.append([row_idx, col_idx, round(val, 1)])

    hm_amt = (
        HeatMap(init_opts=opts.InitOpts(width="100%", height="500px"))
        .add_xaxis(dates)
        .add_yaxis(
            "累计金额(亿)", 
            industries, 
            data_amt,
            label_opts=opts.LabelOpts(is_show=True, position="inside", font_size=10)
        )
        .set_global_opts(
            title_opts=opts.TitleOpts(title=f"图1: 板块{ROLLING_WINDOW}日累计成交额 (按资金强度排序)", subtitle="颜色越深资金越强"),
            visualmap_opts=opts.VisualMapOpts(
                min_=0, max_=max_amt * 0.8, # 稍微压低上限，让中间梯队颜色更明显
                pos_left="center", orient="horizontal",
                range_color=["#F5F5F5", "#FFD700", "#FF4500"] # 灰 -> 金 -> 红
            ),
            tooltip_opts=opts.TooltipOpts(formatter="{b} <br/>{c} 亿元"),
            xaxis_opts=opts.AxisOpts(name="日期"),
        )
    )

    # --- 制作图表 2：5日累计涨跌幅 ---
    data_chg = []
    for row_idx, date in enumerate(df_chg_final.index):
        for col_idx, ind in enumerate(industries):
            val = df_chg_final.at[date, ind]
            data_chg.append([row_idx, col_idx, round(val, 1)])

    hm_chg = (
        HeatMap(init_opts=opts.InitOpts(width="100%", height="500px"))
        .add_xaxis(dates)
        .add_yaxis(
            "累计涨幅(%)", 
            industries, 
            data_chg,
            label_opts=opts.LabelOpts(is_show=True, position="inside", font_size=10)
        )
        .set_global_opts(
            title_opts=opts.TitleOpts(title=f"图2: 板块{ROLLING_WINDOW}日累计涨跌幅 (对应上方板块)", subtitle="红涨绿跌"),
            visualmap_opts=opts.VisualMapOpts(
                min_=-15, max_=15,
                pos_left="center", orient="horizontal",
                is_piecewise=False,
                range_color=["#00AA00", "#F0F0F0", "#FF0000"] # 绿 -> 灰白 -> 红
            ),
            tooltip_opts=opts.TooltipOpts(formatter="{b} <br/>{c} %"),
            xaxis_opts=opts.AxisOpts(name="日期"),
        )
    )

    # 8. 组合页面
    page = Page(layout=Page.SimplePageLayout)
    page.add(hm_amt, hm_chg)
    
    output_file = "market_dual_analysis.html"
    page.render(output_file)
    print(f"\n报告已生成: {output_file}")
    print("【使用指南】：")
    print("1. 请上下对照看图。")
    print("2. 上图看‘钱在哪’(深色)，下图看‘赚钱效应’(红色)。")
    print("3. 如果上图深色(有钱) + 下图绿色(亏钱) = 主力出货，警惕！")

if __name__ == "__main__":
    generate_dual_charts()
