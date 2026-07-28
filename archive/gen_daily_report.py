import pandas as pd
from sqlalchemy import create_engine, text
from pyecharts.charts import Bar, Pie, Page, Grid
from pyecharts import options as opts
from pyecharts.components import Table
from pyecharts.globals import ThemeType

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)

# --- 指定日期 ---
TARGET_DATE = '20251219'

def get_prev_trading_day(date_str):
    """获取指定日期的前一个交易日"""
    with engine.connect() as conn:
        sql = text(f"SELECT MAX(trade_date) FROM index_daily WHERE trade_date < '{date_str}'")
        res = conn.execute(sql).scalar()
        return res

def generate_daily_report():
    print(f"🚀 正在生成 {TARGET_DATE} 深度复盘报告...")
    
    prev_date = get_prev_trading_day(TARGET_DATE)
    print(f"   (对比前一交易日: {prev_date})")

    with engine.connect() as conn:
        # ------------------------------------------------------
        # 1. 市场全景 (Indices)
        # ------------------------------------------------------
        print("...[1/5] 计算大盘指数")
        sql_index = text(f"""
            SELECT ts_code, pct_chg, close 
            FROM index_daily 
            WHERE trade_date='{TARGET_DATE}' 
            AND ts_code IN ('000001.SH', '399006.SZ', '000300.SH', '000905.SH')
        """)
        df_index = pd.read_sql(sql_index, conn)
        index_map = {'000001.SH': '上证指数', '399006.SZ': '创业板指', '000300.SH': '沪深300', '000905.SH': '中证500'}
        df_index['name'] = df_index['ts_code'].map(index_map)

        # ------------------------------------------------------
        # 2. 市场情绪 (Sentiment) - 涨跌家数分布
        # ------------------------------------------------------
        print("...[2/5] 统计涨跌家数")
        sql_mood = text(f"SELECT pct_chg FROM daily_price WHERE trade_date='{TARGET_DATE}'")
        df_mood = pd.read_sql(sql_mood, conn)
        
        up_count = len(df_mood[df_mood['pct_chg'] > 0])
        down_count = len(df_mood[df_mood['pct_chg'] < 0])
        flat_count = len(df_mood[df_mood['pct_chg'] == 0])
        limit_up = len(df_mood[df_mood['pct_chg'] > 9.8])   # 涨停(近似)
        limit_down = len(df_mood[df_mood['pct_chg'] < -9.8]) # 跌停(近似)
        median_chg = df_mood['pct_chg'].median()

        # ------------------------------------------------------
        # 3. 板块热度 (Sector) - 涨幅榜 & 资金榜
        # ------------------------------------------------------
        print("...[3/5] 扫描领涨板块")
        sql_sector = text(f"""
            SELECT b.industry, AVG(dp.pct_chg) as avg_chg, 
                   SUM(mf.buy_elg_amount + mf.buy_lg_amount - mf.sell_elg_amount - mf.sell_lg_amount) as net_flow
            FROM daily_price dp
            JOIN stock_basic b ON dp.ts_code = b.ts_code
            LEFT JOIN stock_moneyflow mf ON dp.ts_code = mf.ts_code AND dp.trade_date = mf.trade_date
            WHERE dp.trade_date='{TARGET_DATE}' AND b.industry IS NOT NULL
            GROUP BY b.industry
            ORDER BY avg_chg DESC
            LIMIT 10
        """)
        df_sector = pd.read_sql(sql_sector, conn)

        # ------------------------------------------------------
        # 4. 个股龙虎 (Stock Top) - 主力净买入 Top10
        # ------------------------------------------------------
        print("...[4/5] 挖掘主力爆买个股")
        sql_stock_flow = text(f"""
            SELECT b.name, b.industry,
                   (mf.buy_elg_amount + mf.buy_lg_amount - mf.sell_elg_amount - mf.sell_lg_amount) as net_flow
            FROM stock_moneyflow mf
            JOIN stock_basic b ON mf.ts_code = b.ts_code
            WHERE mf.trade_date='{TARGET_DATE}'
            ORDER BY net_flow DESC
            LIMIT 10
        """)
        df_stock_flow = pd.read_sql(sql_stock_flow, conn)

        # ------------------------------------------------------
        # 5. 北向资金 (Northbound)
        # ------------------------------------------------------
        print("...[5/5] 计算北向资金动向")
        df_hk = pd.DataFrame()
        if prev_date:
            try:
                # 计算当日持仓变动市值
                sql_hk = text(f"""
                    WITH t_today AS (SELECT ts_code, vol FROM hk_hold WHERE trade_date='{TARGET_DATE}'),
                         t_prev  AS (SELECT ts_code, vol FROM hk_hold WHERE trade_date='{prev_date}'),
                         t_price AS (SELECT ts_code, close FROM daily_price WHERE trade_date='{TARGET_DATE}')
                    SELECT b.name, 
                           (t_today.vol - t_prev.vol) * t_price.close / 10000 as flow_wan
                    FROM t_today
                    JOIN t_prev ON t_today.ts_code = t_prev.ts_code
                    JOIN t_price ON t_today.ts_code = t_price.ts_code
                    JOIN stock_basic b ON t_today.ts_code = b.ts_code
                    ORDER BY flow_wan DESC
                    LIMIT 10
                """)
                df_hk = pd.read_sql(sql_hk, conn)
            except Exception as e:
                print(f"⚠️ 北向数据不足，跳过: {e}")

    # ==========================
    # 生成可视化报表
    # ==========================
    
    # 1. 指数柱状图
    bar_idx = (
        Bar()
        .add_xaxis(df_index['name'].tolist())
        .add_yaxis("涨跌幅(%)", [round(x, 2) for x in df_index['pct_chg'].tolist()])
        .set_global_opts(title_opts=opts.TitleOpts(title=f"1. {TARGET_DATE} 大盘表现"))
    )

    # 2. 情绪饼图
    pie_mood = (
        Pie()
        .add("", [("上涨", up_count), ("下跌", down_count), ("平盘", flat_count)])
        .set_colors(["#d62728", "#2ca02c", "#7f7f7f"]) # 红涨绿跌
        .set_global_opts(title_opts=opts.TitleOpts(title=f"2. 市场情绪 (涨:{up_count} 跌:{down_count})"))
        .set_series_opts(label_opts=opts.LabelOpts(formatter="{b}: {c}家 ({d}%)"))
    )

    # 3. 领涨板块
    bar_sector = (
        Bar()
        .add_xaxis(df_sector['industry'].tolist())
        .add_yaxis("涨幅(%)", [round(x, 2) for x in df_sector['avg_chg'].tolist()])
        .set_global_opts(
            title_opts=opts.TitleOpts(title="3. 今日最强板块 TOP10"),
            xaxis_opts=opts.AxisOpts(axislabel_opts=opts.LabelOpts(rotate=45))
        )
    )

    # 4. 个股主力表格
    table_stock = Table()
    headers = ["股票名称", "行业", "主力净买入(万元)"]
    rows = []
    for _, row in df_stock_flow.iterrows():
        rows.append([row['name'], row['industry'], f"{row['net_flow']/10000:.0f}"])
    table_stock.add(headers, rows)
    table_stock.set_global_opts(title_opts=opts.ComponentTitleOpts(title="4. 主力扫货个股 TOP10"))

    # 5. 北向资金表格
    page = Page(layout=Page.SimplePageLayout)
    page.add(bar_idx, pie_mood, bar_sector, table_stock)
    
    if not df_hk.empty:
        table_hk = Table()
        h_headers = ["股票名称", "北向估算净买入(万元)"]
        h_rows = []
        for _, row in df_hk.iterrows():
            h_rows.append([row['name'], f"{row['flow_wan']:.0f}"])
        table_hk.add(h_headers, h_rows)
        table_hk.set_global_opts(title_opts=opts.ComponentTitleOpts(title="5. 北向资金加仓 TOP10"))
        page.add(table_hk)

    out_file = f"daily_report_{TARGET_DATE}.html"
    page.render(out_file)
    print(f"\n✅ 报表生成完毕: {out_file}")

    # ==========================
    # 终端文字简报
    # ==========================
    print("\n" + "="*40)
    print(f"      📅 {TARGET_DATE} A股复盘摘要")
    print("="*40)
    
    print(f"【大盘指数】")
    for _, row in df_index.iterrows():
        print(f"  - {row['name']}: {row['pct_chg']:.2f}%")
        
    print(f"\n【市场情绪】")
    print(f"  🔴 上涨: {up_count} 家 (涨停: {limit_up})")
    print(f"  🟢 下跌: {down_count} 家 (跌停: {limit_down})")
    print(f"  ⚖️ 中位数: {median_chg:.2f}%")
    
    print(f"\n【风口板块】(涨幅前三)")
    for i in range(min(3, len(df_sector))):
        print(f"  {i+1}. {df_sector.iloc[i]['industry']} ({df_sector.iloc[i]['avg_chg']:.2f}%)")
        
    print(f"\n【主力最爱】(净流入前三)")
    for i in range(min(3, len(df_stock_flow))):
        val = df_stock_flow.iloc[i]['net_flow'] / 10000
        print(f"  {i+1}. {df_stock_flow.iloc[i]['name']} ({val:.0f} 万元)")

if __name__ == "__main__":
    generate_daily_report()
