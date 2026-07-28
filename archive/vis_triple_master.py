import pandas as pd
from sqlalchemy import create_engine, text
from pyecharts import options as opts
from pyecharts.charts import HeatMap, Page

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)
SHOW_DAYS = 15
ROLLING_WINDOW = 5
TOP_N = 30
CHART_HEIGHT = "800px"

def generate_quad_view():
    print(f"启动【四维监控 V3】(排序:成交额, 重点:当日流向)...")
    
    with engine.connect() as conn:
        limit_days = SHOW_DAYS + 10
        sql = text(f"""
            SELECT 
                mf.trade_date,
                b.industry,
                SUM(mf.buy_elg_amount + mf.buy_lg_amount - mf.sell_elg_amount - mf.sell_lg_amount) as daily_net_flow,
                AVG(dp.pct_chg) as daily_pct_chg,
                SUM(dp.amount) as daily_amount
            FROM stock_moneyflow mf
            JOIN stock_basic b ON mf.ts_code = b.ts_code
            JOIN daily_price dp ON mf.ts_code = dp.ts_code AND mf.trade_date = dp.trade_date
            WHERE mf.trade_date >= (
                SELECT MIN(trade_date) 
                FROM (SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT {limit_days}) as t
            )
            AND b.industry IS NOT NULL
            GROUP BY mf.trade_date, b.industry
            ORDER BY mf.trade_date ASC
        """)
        df = pd.read_sql(sql, conn)

    if df.empty: return

    # Pivot
    df_flow = df.pivot(index='trade_date', columns='industry', values='daily_net_flow').fillna(0)
    df_chg = df.pivot(index='trade_date', columns='industry', values='daily_pct_chg').fillna(0)
    df_amt = df.pivot(index='trade_date', columns='industry', values='daily_amount').fillna(0)

    # Rolling
    df_flow_roll = df_flow.rolling(window=ROLLING_WINDOW).sum()
    df_chg_roll = df_chg.rolling(window=ROLLING_WINDOW).sum()
    df_amt_roll = df_amt.rolling(window=ROLLING_WINDOW).sum()

    # 截取
    df_flow = df_flow.tail(SHOW_DAYS)       # 当日数据
    df_flow_roll = df_flow_roll.tail(SHOW_DAYS) # 累计数据
    df_chg_roll = df_chg_roll.tail(SHOW_DAYS)
    df_amt_roll = df_amt_roll.tail(SHOW_DAYS)

    # 排序：按5日累计成交额
    last_date = df_amt_roll.index[-1]
    top_industries = df_amt_roll.loc[last_date].sort_values(ascending=True).tail(TOP_N).index.tolist()
    
    # 统一列
    df_amt_final = df_amt_roll[top_industries]
    df_flow_day_final = df_flow[top_industries]   # 新增：当日流向
    df_flow_roll_final = df_flow_roll[top_industries]
    df_chg_final = df_chg_roll[top_industries]

    dates = [d[4:] for d in df_amt_final.index.tolist()] 
    industries = top_industries

    def get_data(df, div=1):
        data = []
        for r, date in enumerate(df.index):
            for c, ind in enumerate(industries):
                val = df.at[date, ind] / div
                data.append([r, c, round(val, 2)])
        return data

    # --- 1. 热度 (排序) ---
    c1 = (HeatMap(init_opts=opts.InitOpts(width="100%", height=CHART_HEIGHT))
          .add_xaxis(dates).add_yaxis("成交额(亿)", industries, get_data(df_amt_final, 100000), label_opts=opts.LabelOpts(is_show=True, position="inside", font_size=10))
          .set_global_opts(title_opts=opts.TitleOpts(title="1. 板块热度 (5日成交额)", subtitle="排序基准"),
                           visualmap_opts=opts.VisualMapOpts(pos_left="center", orient="horizontal", min_=0, max_=2000, range_color=["#F5F5F5", "#FFD700", "#FF4500"]),
                           xaxis_opts=opts.AxisOpts(is_show=False)))

    # --- 2. 拐点 (当日流向) ---
    c2 = (HeatMap(init_opts=opts.InitOpts(width="100%", height=CHART_HEIGHT))
          .add_xaxis(dates).add_yaxis("当日净流(亿)", industries, get_data(df_flow_day_final, 10000), label_opts=opts.LabelOpts(is_show=True, position="inside", font_size=10))
          .set_global_opts(title_opts=opts.TitleOpts(title="2. 当日突击 (当日净流入)", subtitle="【重点看】这里变红=主力今天开始买入"),
                           visualmap_opts=opts.VisualMapOpts(pos_left="center", orient="horizontal", min_=-10, max_=20, range_color=["#00AA00", "#F0F0F0", "#FF0000"]),
                           xaxis_opts=opts.AxisOpts(is_show=False)))

    # --- 3. 趋势 (累计流向) ---
    c3 = (HeatMap(init_opts=opts.InitOpts(width="100%", height=CHART_HEIGHT))
          .add_xaxis(dates).add_yaxis("5日吸筹(亿)", industries, get_data(df_flow_roll_final, 10000), label_opts=opts.LabelOpts(is_show=True, position="inside", font_size=10))
          .set_global_opts(title_opts=opts.TitleOpts(title="3. 资金趋势 (5日累计净流入)", subtitle="这里红=主力持续买；这里绿=主力还在填坑"),
                           visualmap_opts=opts.VisualMapOpts(pos_left="center", orient="horizontal", min_=-30, max_=50, range_color=["#00AA00", "#F0F0F0", "#D94E5D"]),
                           xaxis_opts=opts.AxisOpts(is_show=False)))

    # --- 4. 结果 (涨跌幅) ---
    c4 = (HeatMap(init_opts=opts.InitOpts(width="100%", height=CHART_HEIGHT))
          .add_xaxis(dates).add_yaxis("区间涨幅(%)", industries, get_data(df_chg_final, 1), label_opts=opts.LabelOpts(is_show=True, position="inside", font_size=10))
          .set_global_opts(title_opts=opts.TitleOpts(title="4. 赚钱效应 (5日累计涨幅)", subtitle="价格表现"),
                           visualmap_opts=opts.VisualMapOpts(pos_left="center", orient="horizontal", min_=-10, max_=15, range_color=["#00AA00", "#F0F0F0", "#FF0000"]),
                           xaxis_opts=opts.AxisOpts(name="日期")))

    page = Page(layout=Page.SimplePageLayout)
    page.add(c1, c2, c3, c4)
    page.render("quad_monitor_v3.html")
    print("\n✅ V3 报表生成完毕: quad_monitor_v3.html")
    print("看【图2】找 1217 那一列，通信设备绝对是红的！")

if __name__ == "__main__":
    generate_quad_view()