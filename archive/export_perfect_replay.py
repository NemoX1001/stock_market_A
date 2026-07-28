import pandas as pd
from sqlalchemy import create_engine, text
import datetime
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side

# --- 1. 数据库配置 ---
# 密码预设为 123456
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def get_market_sentiment(conn, date):
    """获取市场情绪数据 (涨跌家数、全A涨幅等)"""
    sql = f"""
    SELECT ts_code, pct_chg, limit_times, amount 
    FROM daily_price 
    WHERE trade_date = '{date}'
    """
    df = pd.read_sql(sql, conn)
    
    stats = {}
    if df.empty:
        return stats
        
    # 涨跌家数
    stats['limit_up'] = len(df[df['limit_times'] >= 1]) # 涨停 (连板数>=1)
    stats['limit_down'] = len(df[df['pct_chg'] <= -9.0]) # 跌停 (近似值)
    stats['up'] = len(df[df['pct_chg'] > 0]) # 红盘
    stats['down'] = len(df[df['pct_chg'] < 0]) # 绿盘
    
    # 全A等权涨幅 (所有股票涨跌幅的平均值)
    stats['avg_chg'] = df['pct_chg'].mean() / 100 # 转为小数，方便Excel显示百分比
    
    # 全市场总成交 (亿) - amount单位是千元
    stats['total_vol'] = (df['amount'].sum() / 100000)
    
    return stats

def get_index_data(conn, date):
    """获取各大指数数据"""
    # 000001.SH=上证, 399001.SZ=深证, 399006.SZ=创业, 000688.SH=科创50, 899050.BJ=北证50
    sql = f"""
    SELECT ts_code, close, pct_chg, amount, open
    FROM index_daily 
    WHERE trade_date = '{date}'
    """
    df = pd.read_sql(sql, conn)
    
    data = {}
    if df.empty:
        return data

    def extract(code):
        row = df[df['ts_code'] == code]
        if row.empty: return None
        return row.iloc[0]

    sh = extract('000001.SH')
    if sh is not None:
        data['sh_close'] = sh['close']
        data['sh_change'] = sh['close'] - sh['open'] # 涨跌点数(近似)
        data['sh_pct'] = sh['pct_chg'] / 100 # 百分比小数
        data['sh_amount'] = sh['amount'] / 100000 # 亿

    # 其他指数涨跌幅
    for code, key in [('399001.SZ', 'sz'), ('399006.SZ', 'cy'), ('000688.SH', 'kc'), ('899050.BJ', 'bz')]:
        idx = extract(code)
        data[f'{key}_pct'] = idx['pct_chg'] / 100 if idx is not None else None
        
    return data

def export_perfect_replay():
    print("🚀 正在生成完美复盘表...")
    conn = engine.connect()
    
    # --- A. 确定最近两个交易日 ---
    # 使用 daily_price 确定有数据的最近日期
    res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1"))
    latest_date = res.scalar()
    
    if not latest_date:
        print("⚠️ 数据库无数据。")
        return

    res_prev = conn.execute(text(f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{latest_date}'"))
    prev_date = res_prev.scalar()
    
    print(f"📅 目标日期: {latest_date} (对比日: {prev_date})")

    # --- B. 获取两日数据 ---
    sent_today = get_market_sentiment(conn, latest_date)
    sent_prev = get_market_sentiment(conn, prev_date) if prev_date else {}
    
    idx_today = get_index_data(conn, latest_date)
    idx_prev = get_index_data(conn, prev_date) if prev_date else {}

    # --- C. 构造 Sheet 1: 总览 (Overview) ---
    print("📊 正在拼装 [总览] 页面...")
    
    # 辅助函数：生成 "今天/昨天" 格式字符串
    def fmt_cmp(key):
        curr = sent_today.get(key, 0)
        prev = sent_prev.get(key, '-')
        return f"{curr}/{prev}"

    # 准备填入单元格的数据
    date_display = f"{latest_date}"
    
    # 上证指数相关
    sh_close = idx_today.get('sh_close', '')
    sh_change_val = idx_today.get('sh_change', '')
    sh_change_pct = idx_today.get('sh_pct', '')
    sh_vol = idx_today.get('sh_amount', 0)
    sh_vol_prev = idx_prev.get('sh_amount', 0)
    vol_diff = sh_vol - sh_vol_prev if sh_vol and sh_vol_prev else ''
    
    # 涨跌幅对比
    avg_chg = sent_today.get('avg_chg', '')
    sz_pct = idx_today.get('sz_pct', '')
    cy_pct = idx_today.get('cy_pct', '')
    kc_pct = idx_today.get('kc_pct', '')
    bz_pct = idx_today.get('bz_pct', '')

    # 构造 Rows (None 代表空单元格)
    overview_data = [
        ['日期', date_display, None, None, None, None, None, None, None, None, None],
        ['指数', '收盘情况', '压力位', '日k', None, '支撑位', '日k', None, '上证走势及预期', None, None],
        [None, None, None, None, None, None, None, None, '昨日预案（上/下）', '预案（压力/支撑）', '今日开点数'],
        [None, None, None, '周k', None, None, '周k', None, None, None, None],
        [None, None, None, None, None, None, None, None, None, None, None],
        [None, None, '收盘点数', '涨跌点数', '涨跌幅度', '成交量（亿）', '增减额（亿）', '增减幅度', None, None, None],
        [None, '上证指数', sh_close, sh_change_val, sh_change_pct, round(sh_vol, 2), round(vol_diff, 2) if vol_diff!='' else '', '', None, None, None],
        [None, None, '其他指数涨跌幅', '全a等权', '深证', '创业', '科创50', '北证50', None, None, None],
        [None, None, None, avg_chg, sz_pct, cy_pct, kc_pct, bz_pct, None, None, None],
        [None, '次日预案', None, None, None, None, '预案修正', None, None, None, None],
        ['情绪', '集合竞价', '时间', '最大封单个股以及所属题材', None, '多头风标/空头封标/市场情绪', None, None, '封单额亿元以上个股数', '前排题材', '竞价三一票'],
        [None, None, '09：15', None, None, None, None, None, None, None, None],
        [None, None, '09：20', None, None, None, None, None, None, None, None],
        [None, None, '09：25', None, None, None, None, None, None, None, None],
        [None, None, '15：00', None, None, None, None, None, None, None, None],
        [None, '收盘情况', '一字强度/昨', '涨停/昨', '跌停/昨', '炸板/昨', '红盘/昨', '绿盘/昨', '连板溢价/昨', '昨涨停一家/昨', '其他'],
        [None, None, None, fmt_cmp('limit_up'), fmt_cmp('limit_down'), '', fmt_cmp('up'), fmt_cmp('down'), None, None, None],
        [None, '今日情绪', None, None, None, '次日风标', None, None, '风标修正', None, None],
        ['题材', '今日热点题材', '板块及梯队（封单 / 万、涨停时间、涨停数）', None, None, None, None, '逻辑以及预案', None, None, None]
    ]

    # --- D. 构造 Sheet 2: 板块分析 (Board Analysis) ---
    print("📈 正在拼装 [板块分析] 页面...")
    
    # 1. 基础查询
    start_lookback = (pd.to_datetime(latest_date) - pd.Timedelta(days=15)).strftime('%Y%m%d')
    sql_board = f"""
    SELECT dp.trade_date, dp.ts_code, sb.name, sb.industry, dp.limit_times, dp.is_limit, dp.amount
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date >= '{start_lookback}'
    """
    df_raw = pd.read_sql(sql_board, conn)
    
    # 2. 计算 "5天内涨停次数"
    all_dates = sorted(df_raw['trade_date'].unique(), reverse=True)
    recent_5_days = all_dates[:5]
    df_5days = df_raw[df_raw['trade_date'].isin(recent_5_days)]
    limit_counts = df_5days[df_5days['is_limit'] == True].groupby('ts_code').size()
    
    # 3. 筛选当日涨停股
    df_today = df_raw[(df_raw['trade_date'] == latest_date) & (df_raw['limit_times'] >= 1)].copy()
    
    # 4. 组装数据
    df_export = pd.DataFrame()
    df_export['股票代码'] = df_today['ts_code']
    df_export['股票名称'] = df_today['name']
    # 本地库只有amount(千元)，模板要封单(万)。用 amount/10 近似为万元成交额
    df_export['封单(万)'] = (df_today['amount'] / 10).round(0) 
    df_export['首次封板时间'] = "" # 本地无
    df_export['最后封板时间'] = "" # 本地无
    df_export['打开次数'] = ""   # 本地无
    df_export['连续涨停天数'] = df_today['limit_times']
    # 映射计算好的5天次数
    df_export['5天内涨停次数'] = df_today['ts_code'].map(limit_counts).fillna(0).astype(int)
    df_export['行业板块'] = df_today['industry']
    df_export['概念板块'] = ""   # 本地无

    # 排序
    df_export.sort_values(by=['连续涨停天数', '5天内涨停次数'], ascending=[False, False], inplace=True)

    # --- E. 写入 Excel (样式美化) ---
    print("💾 正在写入 Excel...")
    filename = f"复盘_{latest_date}_完美版.xlsx"
    
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        # Sheet 1
        df_ov = pd.DataFrame(overview_data)
        df_ov.to_excel(writer, sheet_name='总览', header=False, index=False)
        
        # Sheet 2
        df_export.to_excel(writer, sheet_name='板块分析', index=False)
        
        # --- 美化 Sheet 1 ---
        ws1 = writer.sheets['总览']
        
        # 设置百分比格式 (第7行的E列, 第9行的D-H列)
        # openpyxl 行列是从1开始
        percent_cells = [
            (7, 5), # 上证涨跌幅
            (9, 4), (9, 5), (9, 6), (9, 7), (9, 8) # 其他指数
        ]
        for r, c in percent_cells:
            cell = ws1.cell(row=r, column=c)
            cell.number_format = '0.00%'
            
        # 设置列宽稍微宽一点
        ws1.column_dimensions['B'].width = 15
        
    print(f"✅ 大功告成！文件已生成: {filename}")
    print(f"   今日上证收盘: {sh_close}, 涨停家数: {sent_today.get('limit_up', 0)}")

if __name__ == '__main__':
    export_perfect_replay()
