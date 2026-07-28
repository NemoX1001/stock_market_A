import pandas as pd
from sqlalchemy import create_engine, text
import datetime
from openpyxl import Workbook
from openpyxl.utils.dataframe import dataframe_to_rows

# --- 1. 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def get_market_stats(conn, date):
    """获取某日的市场统计数据"""
    if not date:
        return None
    
    # 获取当日所有个股数据
    sql = f"""
    SELECT ts_code, pct_chg, limit_times, amount 
    FROM daily_price 
    WHERE trade_date = '{date}'
    """
    df = pd.read_sql(sql, conn)
    
    if df.empty:
        return None
        
    stats = {}
    stats['limit_up'] = len(df[df['limit_times'] >= 1]) # 涨停数
    stats['limit_down'] = len(df[df['pct_chg'] <= -9.8]) # 跌停数(近似)
    stats['up'] = len(df[df['pct_chg'] > 0]) # 红盘
    stats['down'] = len(df[df['pct_chg'] < 0]) # 绿盘
    stats['vol_total'] = (df['amount'].sum() / 100000).round(2) # 总成交额(亿)
    stats['avg_chg'] = df['pct_chg'].mean().round(4) # 全A等权涨幅
    
    return stats

def export_full_replay():
    print("🚀 正在生成全套复盘表格 (总览 + 板块分析)...")
    
    conn = engine.connect()
    
    # --- A. 确定日期 ---
    # 找最近的一个有涨停数据的交易日
    res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1"))
    latest_date = res.scalar()
    
    if not latest_date:
        print("⚠️ 无数据。")
        return

    # 找上一个交易日 (用于计算 "今日/昨日" 对比)
    res_prev = conn.execute(text(f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{latest_date}'"))
    prev_date = res_prev.scalar()
    
    print(f"📅 目标日期: {latest_date} (对比日: {prev_date})")

    # --- B. 准备数据: Sheet 2 (板块分析) ---
    print("📊 正在处理 [板块分析] 数据...")
    
    lookback_start = (pd.to_datetime(latest_date) - pd.Timedelta(days=15)).strftime('%Y%m%d')
    sql_board = f"""
    SELECT dp.trade_date, dp.ts_code, sb.name, sb.industry, dp.limit_times, dp.is_limit
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date >= '{lookback_start}'
    """
    df_raw = pd.read_sql(sql_board, conn)
    
    # 筛选当日涨停
    df_today_limit = df_raw[(df_raw['trade_date'] == latest_date) & (df_raw['limit_times'] >= 1)].copy()
    
    # 计算5天板数
    all_dates = sorted(df_raw['trade_date'].unique(), reverse=True)
    recent_5_days = all_dates[:5]
    df_5days = df_raw[df_raw['trade_date'].isin(recent_5_days)]
    limit_counts = df_5days[df_5days['is_limit'] == True].groupby('ts_code').size()
    df_today_limit['5days_count'] = df_today_limit['ts_code'].map(limit_counts).fillna(0).astype(int)
    
    # 构造板块分析 DataFrame
    df_board = pd.DataFrame()
    df_board['股票代码'] = df_today_limit['ts_code']
    df_board['股票名称'] = df_today_limit['name']
    df_board['封单(万)'] = "" 
    df_board['首次封板时间'] = ""
    df_board['最后封板时间'] = ""
    df_board['打开次数'] = ""
    df_board['连续涨停天数'] = df_today_limit['limit_times']
    df_board['5天内涨停次数'] = df_today_limit['5days_count']
    df_board['行业板块'] = df_today_limit['industry']
    df_board['概念板块'] = ""
    
    df_board.sort_values(by=['连续涨停天数', '5天内涨停次数'], ascending=[False, False], inplace=True)


    # --- C. 准备数据: Sheet 1 (总览) ---
    print("📈 正在处理 [总览] 仪表盘...")
    
    # 计算统计数据
    stats_today = get_market_stats(conn, latest_date)
    stats_prev = get_market_stats(conn, prev_date) if prev_date else None
    
    # 构建复杂的 Dashboard 结构 (列表的列表)
    # 我们尽量还原那个 CSV 的布局
    
    # 格式化日期字符串
    date_display = f"{latest_date} (星期{pd.to_datetime(latest_date).dayofweek + 1})"
    
    # 准备对比数据 (今日/昨日)
    def fmt_cmp(key):
        curr = stats_today.get(key, 0)
        prev = stats_prev.get(key, 0) if stats_prev else '-'
        return f"{curr}/{prev}"

    limit_cmp = fmt_cmp('limit_up')     # 涨停对比
    down_cmp = fmt_cmp('limit_down')    # 跌停对比
    up_cmp = fmt_cmp('up')              # 红盘对比
    green_cmp = fmt_cmp('down')         # 绿盘对比
    
    total_vol = stats_today['vol_total']
    index_chg_mock = f"{stats_today['avg_chg']:.2f}%" # 全A等权

    # 构造行数据 (空字符串代表空单元格)
    overview_rows = [
        ['日期', date_display, '', '', '', '', '', '', '', '', ''],
        ['指数', '收盘情况', '压力位', '日k', '', '支撑位', '日k', '', '上证走势及预期', '', ''],
        ['', '', '', '', '', '', '', '', '昨日预案（上/下）', '预案（压力/支撑）', '今日开点数'],
        ['', '', '', '周k', '', '', '周k', '', '', '', ''],
        ['', '', '', '', '', '', '', '', '', '', ''],
        ['', '', '收盘点数', '涨跌点数', '涨跌幅度', '成交量（亿）', '增减额（亿）', '增减幅度', '', '', ''],
        ['', '上证指数', '', '', '', total_vol, '', '', '', '', ''], # 填入全市场成交额
        ['', '', '其他指数涨跌幅', '全a等权', '深证', '创业', '科创50', '北证50', '', '', ''],
        ['', '', '', index_chg_mock, '', '', '', '', '', '', ''], # 填入全A涨幅
        ['', '次日预案', '', '', '', '', '预案修正', '', '', '', ''],
        ['情绪', '集合竞价', '时间', '最大封单及题材', '', '多/空风标/情绪', '', '', '封单亿以上数', '前排题材', '竞价三一票'],
        ['', '', '09：15', '', '', '', '', '', '', '', ''],
        ['', '', '09：25', '', '', '', '', '', '', '', ''],
        ['', '', '15：00', '', '', '', '', '', '', '', ''],
        ['', '收盘情况', '一字强度/昨', '涨停/昨', '跌停/昨', '炸板/昨', '红盘/昨', '绿盘/昨', '连板溢价/昨', '昨涨停一家/昨', '其他'],
        ['', '', '', limit_cmp, down_cmp, '', up_cmp, green_cmp, '', '', ''], # 填入核心情绪数据
        ['', '今日情绪', '', '', '', '次日风标', '', '', '风标修正', '', ''],
        ['题材', '今日热点', '板块及梯队', '', '', '', '', '逻辑以及预案', '', '', '']
    ]
    
    # 转换为 DataFrame (仅用于临时存储结构)
    df_overview = pd.DataFrame(overview_rows)

    # --- D. 写入 Excel (多 Sheet) ---
    print("💾 正在写入 Excel 文件...")
    filename = f"复盘_{latest_date}_完整版.xlsx"
    
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        # 1. 写入 总览 (不带 header，不带 index)
        df_overview.to_excel(writer, sheet_name='总览', header=False, index=False)
        
        # 2. 写入 板块分析 (带 header，不带 index)
        df_board.to_excel(writer, sheet_name='板块分析', index=False)
        
    conn.close()
    print(f"\n✅ 全套复盘文件已生成！")
    print(f"   文件名: {filename}")
    print("   包含 Sheet: [总览, 板块分析]")
    print(f"   总览数据: 涨停 {limit_cmp}, 红盘 {up_cmp}, 全A涨幅 {index_chg_mock}")

if __name__ == '__main__':
    export_full_replay()
