import pandas as pd
from sqlalchemy import create_engine, text
from pyecharts.charts import Bar, Grid, Page  # <--- 移除了 Table
from pyecharts import options as opts
from pyecharts.components import Table        # <--- 这里才是 Table 的正确位置
from pyecharts.globals import ThemeType

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)

def get_trading_days(limit=5):
    """获取最近 N 个交易日"""
    with engine.connect() as conn:
        try:
            # 以指数表为准，获取最近的日期
            sql = text(f"SELECT DISTINCT trade_date FROM index_daily ORDER BY trade_date DESC LIMIT {limit}")
            df = pd.read_sql(sql, conn)
            dates = df['trade_date'].tolist()
            dates.sort() # 从早到晚排序
            return dates
        except:
            return []

def generate_report():
    print("🚀 正在生成周度复盘报告...")
    
    # 1. 确定时间范围 (取最近 5 个交易日作为一周)
    dates = get_trading_days(5)
    if len(dates) < 2:
        print("❌ 数据不足，无法计算周度变化 (至少需要2天数据)")
        return

    start_date = dates[0]
    end_date = dates[-1]
    print(f"📅 报告周期: {start_date} -> {end_date}")

    with engine.connect() as conn:
        # --- A. 大盘表现 (Index) ---
        print("...计算指数表现")
        sql_index = text(f"""
            SELECT ts_code, 
                   MAX(CASE WHEN trade_date='{end_date}' THEN close END) as end_close,
                   MAX(CASE WHEN trade_date='{start_date}' THEN close END) as start_close
            FROM index_daily
            WHERE trade_date IN ('{start_date}', '{end_date}')
            AND ts_code IN ('000001.SH', '399006.SZ', '000300.SH', '000905.SH')
            GROUP BY ts_code
        """)
        df_index = pd.read_sql(sql_index, conn)
        
        # 防止数据不全导致计算出错
        if df_index.empty or df_index['start_close'].isnull().any():
            print("⚠️ 指数数据不全，跳过指数分析。")
            df_index = pd.DataFrame(columns=['name', 'pct_chg'])
        else:
            df_index['pct_chg'] = (df_index['end_close'] - df_index['start_close']) / df_index['start_close'] * 100
            index_map = {'000001.SH': '上证指数', '399006.SZ': '创业板指', '000300.SH': '沪深300', '000905.SH': '中证500'}
            df_index['name'] = df_index['ts_code'].map(index_map)

        # --- B. 领涨板块 (Sector Price) ---
        print("...计算板块涨幅")
        sql_sector = text(f"""
            SELECT b.industry, AVG(dp.pct_chg) as avg_chg
            FROM daily_price dp
            JOIN stock_basic b ON dp.ts_code = b.ts_code
            WHERE dp.trade_date >= '{start_date}' AND dp.trade_date <= '{end_date}'
            AND b.industry IS NOT NULL
            GROUP BY b.industry
            ORDER BY avg_chg DESC
            LIMIT 10
        """)
        df_sector_top = pd.read_sql(sql_sector, conn)

        # --- C. 资金流向 (Smart Money) ---
        print("...计算主力资金")
        sql_flow = text(f"""
            SELECT b.industry, 
                   SUM(mf.buy_elg_amount + mf.buy_lg_amount - mf.sell_elg_amount - mf.sell_lg_amount) as net_flow
            FROM stock_moneyflow mf
            JOIN stock_basic b ON mf.ts_code = b.ts_code
            WHERE mf.trade_date >= '{start_date}' AND mf.trade_date <= '{end_date}'
            AND b.industry IS NOT NULL
            GROUP BY b.industry
            ORDER BY net_flow DESC
            LIMIT 10
        """)
        df_flow_top = pd.read_sql(sql_flow, conn)

        # --- D. 北向掘金 (HK Hold) ---
        print("...计算北向加仓")
        # 增加异常处理，防止 hk_hold 表为空时报错
        try:
            sql_hk = text(f"""
                WITH t_start AS (SELECT ts_code, vol FROM hk_hold WHERE trade_date='{start_date}'),
                     t_end   AS (SELECT ts_code, vol FROM hk_hold WHERE trade_date='{end_date}'),
                     t_price AS (SELECT ts_code, close FROM daily_price WHERE trade_date='{end_date}')
                SELECT b.name, 
                       (t_end.vol - t_start.vol) * t_price.close / 10000 as est_net_buy_wan
                FROM t_end
                JOIN t_start ON t_end.ts_code = t_start.ts_code
                JOIN t_price ON t_end.ts_code = t_price.ts_code
                JOIN stock_basic b ON t_end.ts_code = b.ts_code
                ORDER BY est_net_buy_wan DESC
                LIMIT 10
            """)
            df_hk_top = pd.read_sql(sql_hk, conn)
        except Exception as e:
            print(f"⚠️ 北向数据计算跳过: {e}")
            df_hk_top = pd.DataFrame()

    # --- 绘图部分 ---
    
    # 图1：大盘指数涨跌
    bar_index = (
        Bar()
        .add_xaxis(df_index['name'].tolist() if not df_index.empty else [])
        .add_yaxis("周涨跌幅(%)", [round(x, 2) for x in df_index['pct_chg'].tolist()] if not df_index.empty else [])
        .set_global_opts(title_opts=opts.TitleOpts(title="1. 主要指数周度表现"))
    )

    # 图2：领涨板块
    bar_sector = (
        Bar()
        .add_xaxis(df_sector_top['industry'].tolist())
        .add_yaxis("平均涨幅(%)", [round(x, 2) for x in df_sector_top['avg_chg'].tolist()])
        .set_global_opts(
            title_opts=opts.TitleOpts(title="2. 本周领涨板块 TOP10"),
            xaxis_opts=opts.AxisOpts(axislabel_opts=opts.LabelOpts(rotate=45))
        )
    )

    # 图3：资金流入板块
    bar_flow = (
        Bar()
        .add_xaxis(df_flow_top['industry'].tolist())
        .add_yaxis("净流入(万元)", [round(x/10000, 0) for x in df_flow_top['net_flow'].tolist()])
        .set_global_opts(
            title_opts=opts.TitleOpts(title="3. 主力资金抢筹板块 TOP10"),
            xaxis_opts=opts.AxisOpts(axislabel_opts=opts.LabelOpts(rotate=45)),
            visualmap_opts=opts.VisualMapOpts(is_show=False)
        )
    )

    page = Page(layout=Page.SimplePageLayout)
    page.add(bar_index, bar_sector, bar_flow)

    # 如果有北向数据，加个表格
    if not df_hk_top.empty:
        # 使用 pyecharts.components.Table
        table = Table()
        headers = ["股票名称", "北向估算净买入(万元)"]
        rows = []
        for _, row in df_hk_top.iterrows():
            rows.append([row['name'], f"{row['est_net_buy_wan']:.0f}"])
        table.add(headers, rows)
        table.set_global_opts(title_opts=opts.ComponentTitleOpts(title="4. 北向资金扫货个股 TOP10"))
        page.add(table)

    output_file = "weekly_report.html"
    page.render(output_file)
    print(f"\n✅ 报告已生成: {output_file}")
    
    # --- 终端打印简报 ---
    print("\n" + "="*30)
    print("      📈 A股周度复盘摘要      ")
    print("="*30)
    if not df_index.empty:
        print(f"【大盘】")
        for _, row in df_index.iterrows():
            print(f"  - {row['name']}: {row['pct_chg']:.2f}%")
    
    print(f"\n【风口板块】(涨幅前三)")
    for i in range(min(3, len(df_sector_top))):
        print(f"  {i+1}. {df_sector_top.iloc[i]['industry']} (+{df_sector_top.iloc[i]['avg_chg']:.2f}%)")

    print(f"\n【资金去向】(流入前三)")
    for i in range(min(3, len(df_flow_top))):
        print(f"  {i+1}. {df_flow_top.iloc[i]['industry']}")

if __name__ == "__main__":
    generate_report()