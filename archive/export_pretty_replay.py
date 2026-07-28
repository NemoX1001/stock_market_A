import pandas as pd
from sqlalchemy import create_engine, text
import datetime
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.utils import get_column_letter

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

# --- 样式定义 ---
# 字体
FONT_HEADER = Font(name='微软雅黑', size=11, bold=True, color='000000')
FONT_NORMAL = Font(name='微软雅黑', size=10)
FONT_RED = Font(name='微软雅黑', size=10, color='FF0000')   # 红
FONT_GREEN = Font(name='微软雅黑', size=10, color='008000') # 绿

# 填充
FILL_HEADER = PatternFill(start_color='E0F7FA', end_color='E0F7FA', fill_type='solid') # 浅蓝
FILL_SUB_HEADER = PatternFill(start_color='F5F5F5', end_color='F5F5F5', fill_type='solid') # 浅灰

# 边框
BORDER_THIN = Border(left=Side(style='thin'), right=Side(style='thin'), 
                     top=Side(style='thin'), bottom=Side(style='thin'))

def get_market_data(conn, date):
    """获取总览页数据"""
    data = {}
    sql_idx = f"SELECT ts_code, close, pct_chg, amount, open FROM index_daily WHERE trade_date = '{date}'"
    df_idx = pd.read_sql(sql_idx, conn)
    
    if not df_idx.empty:
        sh = df_idx[df_idx['ts_code'] == '000001.SH']
        if not sh.empty:
            data['sh_close'] = sh.iloc[0]['close']
            data['sh_change'] = sh.iloc[0]['close'] - sh.iloc[0]['open']
            data['sh_pct'] = sh.iloc[0]['pct_chg'] / 100
            data['sh_amt'] = sh.iloc[0]['amount'] / 100000 
        
        def get_pct(code):
            r = df_idx[df_idx['ts_code'] == code]
            return r.iloc[0]['pct_chg']/100 if not r.empty else 0
            
        data['sz_pct'] = get_pct('399001.SZ')
        data['cy_pct'] = get_pct('399006.SZ')
        data['kc_pct'] = get_pct('000688.SH')
        data['bz_pct'] = get_pct('899050.BJ')

    sql_sent = f"SELECT pct_chg, limit_times FROM daily_price WHERE trade_date = '{date}'"
    df_sent = pd.read_sql(sql_sent, conn)
    
    if not df_sent.empty:
        data['limit_up'] = len(df_sent[df_sent['limit_times'] >= 1])
        data['limit_down'] = len(df_sent[df_sent['pct_chg'] <= -9.0])
        data['up'] = len(df_sent[df_sent['pct_chg'] > 0])
        data['down'] = len(df_sent[df_sent['pct_chg'] < 0])
        data['avg_chg'] = df_sent['pct_chg'].mean() / 100
        
    return data

def get_sector_analysis(conn, date):
    """获取题材资金数据"""
    sql = f"""
    SELECT 
        sb.industry,
        COUNT(dp.ts_code) as count_limit,
        MAX(dp.limit_times) as max_height,
        SUM(dp.amount) as total_limit_amount
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1
    GROUP BY sb.industry
    """
    df = pd.read_sql(sql, conn)
    if df.empty: return pd.DataFrame()

    try:
        sql_flow = f"""
        SELECT sb.industry, SUM(mf.net_mf_amount) as net_flow
        FROM stock_moneyflow mf JOIN stock_basic sb ON mf.ts_code = sb.ts_code
        WHERE mf.trade_date = '{date}' GROUP BY sb.industry
        """
        df_flow = pd.read_sql(sql_flow, conn)
        df = pd.merge(df, df_flow, on='industry', how='left')
    except:
        df['net_flow'] = 0

    try:
        dates = pd.read_sql(f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{date}' ORDER BY trade_date DESC LIMIT 5", conn)
        dates_tuple = tuple(dates['trade_date'].tolist())
        if dates_tuple:
            dates_str = str(dates_tuple)
            sql_f5 = f"SELECT sb.industry, SUM(mf.net_mf_amount) as flow5 FROM stock_moneyflow mf JOIN stock_basic sb ON mf.ts_code=sb.ts_code WHERE mf.trade_date IN {dates_str} GROUP BY sb.industry"
            df_f5 = pd.read_sql(sql_f5, conn)
            df = pd.merge(df, df_f5, on='industry', how='left')
            sql_c5 = f"SELECT sb.industry, AVG(dp.pct_chg)*5 as chg5 FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code WHERE dp.trade_date IN {dates_str} GROUP BY sb.industry"
            df_c5 = pd.read_sql(sql_c5, conn)
            df = pd.merge(df, df_c5, on='industry', how='left')
    except:
        pass

    df.fillna(0, inplace=True)
    
    df_out = pd.DataFrame()
    df_out['板块名称'] = df['industry']
    df_out['涨停家数'] = df['count_limit']
    df_out['最高板'] = df['max_height']
    df_out['封单(万)'] = (df['total_limit_amount'] / 10).astype(int)
    df_out['当日净流入(亿)'] = (df['net_flow'] / 10000).round(2)
    df_out['5日净流入(亿)'] = (df['flow5'] / 10000).round(2)
    df_out['5日涨幅(%)'] = (df['chg5'] / 100).round(4) # 转为小数方便百分比格式
    
    return df_out.sort_values(by=['涨停家数', '当日净流入(亿)'], ascending=[False, False])

def style_worksheet(ws):
    """通用表格美化函数"""
    # 1. 自动列宽
    for col in ws.columns:
        max_length = 0
        column = col[0].column_letter # Get the column name
        for cell in col:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except:
                pass
        adjusted_width = (max_length + 2) * 1.2
        ws.column_dimensions[column].width = adjusted_width if adjusted_width < 30 else 30

    # 2. 遍历所有单元格加边框和字体
    for row in ws.iter_rows():
        for cell in row:
            cell.border = BORDER_THIN
            cell.font = FONT_NORMAL
            cell.alignment = Alignment(horizontal='center', vertical='center')
            
            # 首行表头样式
            if cell.row == 1:
                cell.font = FONT_HEADER
                cell.fill = FILL_HEADER

            # 数字颜色处理 (红涨绿跌)
            # 适用于：净流入, 涨幅, 涨跌额
            if isinstance(cell.value, (int, float)):
                # 如果是列名包含这些关键词的列
                header_val = ws.cell(row=1, column=cell.column).value
                if header_val and any(x in str(header_val) for x in ['净流入', '涨幅', '增减', '涨跌']):
                    if cell.value > 0:
                        cell.font = FONT_RED
                    elif cell.value < 0:
                        cell.font = FONT_GREEN
                    
                    # 百分比格式
                    if '涨幅' in str(header_val) or 'pct' in str(header_val):
                        cell.number_format = '0.00%'

def export_pretty_replay():
    print("🚀 正在生成美化版复盘表...")
    conn = engine.connect()
    
    # 1. 日期确定
    res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1"))
    latest_date = res.scalar()
    if not latest_date: return
    
    res_prev = conn.execute(text(f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{latest_date}'"))
    prev_date = res_prev.scalar()
    print(f"📅 日期: {latest_date}")

    # 2. 获取数据
    d_curr = get_market_data(conn, latest_date)
    d_prev = get_market_data(conn, prev_date) if prev_date else {}

    # --- Sheet 1: 总览 ---
    def fmt_cmp(key):
        curr = d_curr.get(key, 0)
        prev = d_prev.get(key, '-')
        return f"{curr}/{prev}"
        
    sh_amt = d_curr.get('sh_amt', 0)
    prev_amt = d_prev.get('sh_amt', 0)
    amt_diff = sh_amt - prev_amt if prev_amt else 0
    
    overview_rows = [
        ['日期', f"{latest_date}", '', '', '', '', ''],
        ['指数', '上证指数', '收盘点数', '涨跌点数', '涨跌幅度', '成交量（亿）', '增减额（亿）'],
        ['', '', d_curr.get('sh_close'), d_curr.get('sh_change'), d_curr.get('sh_pct'), sh_amt, amt_diff],
        ['', '其他指数涨跌幅', '全a等权', '深证', '创业', '科创50', '北证50'],
        ['', '', d_curr.get('avg_chg'), d_curr.get('sz_pct'), d_curr.get('cy_pct'), d_curr.get('kc_pct'), d_curr.get('bz_pct')],
        ['情绪', '收盘情况', '涨停/昨', '跌停/昨', '炸板/昨', '红盘/昨', '绿盘/昨'],
        ['', '', fmt_cmp('limit_up'), fmt_cmp('limit_down'), '', fmt_cmp('up'), fmt_cmp('down')]
    ]
    df_overview = pd.DataFrame(overview_rows)

    # --- Sheet 2: 题材资金 ---
    df_theme = get_sector_analysis(conn, latest_date)

    # --- Sheet 3: 板块分析 ---
    print("📈 生成板块分析...")
    lookback = (pd.to_datetime(latest_date) - pd.Timedelta(days=15)).strftime('%Y%m%d')
    sql_board = f"SELECT dp.ts_code, dp.trade_date, dp.limit_times, dp.is_limit FROM daily_price dp WHERE dp.trade_date >= '{lookback}'"
    df_raw = pd.read_sql(sql_board, conn)
    dates_5 = sorted(df_raw['trade_date'].unique(), reverse=True)[:5]
    df_5d = df_raw[df_raw['trade_date'].isin(dates_5)]
    cnts = df_5d[df_5d['is_limit']==True].groupby('ts_code').size()
    
    sql_today = f"""
    SELECT dp.ts_code, sb.name, sb.industry, dp.limit_times, dp.amount 
    FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code 
    WHERE dp.trade_date='{latest_date}' AND dp.limit_times>=1
    """
    df_today = pd.read_sql(sql_today, conn)
    
    df_board = pd.DataFrame()
    df_board['股票代码'] = df_today['ts_code']
    df_board['股票名称'] = df_today['name']
    df_board['封单(万)'] = (df_today['amount'] / 10).astype(int)
    df_board['首次封板时间'] = ""
    df_board['最后封板时间'] = ""
    df_board['打开次数'] = ""
    df_board['连续涨停天数'] = df_today['limit_times']
    df_board['5天内涨停次数'] = df_today['ts_code'].map(cnts).fillna(0).astype(int)
    df_board['行业板块'] = df_today['industry']
    df_board['概念板块'] = ""
    df_board.sort_values(by=['连续涨停天数', '5天内涨停次数'], ascending=[False, False], inplace=True)

    # --- 写入 Excel ---
    filename = f"复盘_{latest_date}_美化版.xlsx"
    print(f"💾 写入文件: {filename}")
    
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        df_overview.to_excel(writer, sheet_name='总览', header=False, index=False)
        df_theme.to_excel(writer, sheet_name='题材资金', index=False)
        df_board.to_excel(writer, sheet_name='板块分析', index=False)
        
        # --- 对每个 Sheet 应用样式 ---
        # 1. 题材资金 & 板块分析 (标准表格)
        style_worksheet(writer.sheets['题材资金'])
        style_worksheet(writer.sheets['板块分析'])

        # 2. 总览 (特殊布局，手动优化)
        ws = writer.sheets['总览']
        
        # 基础样式
        for row in ws.iter_rows():
            for cell in row:
                cell.font = FONT_NORMAL
                cell.border = BORDER_THIN
                cell.alignment = Alignment(horizontal='center', vertical='center')
        
        # 标题行高亮 (第2, 4, 6行)
        for r in [2, 4, 6]:
            for col in range(1, 8):
                ws.cell(row=r, column=col).fill = FILL_HEADER
                ws.cell(row=r, column=col).font = FONT_HEADER

        # 设置颜色和百分比 (第3, 5行)
        # 上证数据 (Row 3): D(涨跌点), E(涨幅), G(增减额)
        for r, c, is_pct in [(3, 4, False), (3, 5, True), (3, 7, False)]:
            cell = ws.cell(row=r, column=c)
            if cell.value and isinstance(cell.value, (int, float)):
                cell.font = FONT_RED if cell.value > 0 else FONT_GREEN
                if is_pct: cell.number_format = '0.00%'

        # 其他指数 (Row 5): C~G (都是百分比)
        for c in range(3, 8):
            cell = ws.cell(row=5, column=c)
            if cell.value and isinstance(cell.value, (int, float)):
                cell.font = FONT_RED if cell.value > 0 else FONT_GREEN
                cell.number_format = '0.00%'

        # 列宽调整
        ws.column_dimensions['B'].width = 16
        for c in ['C', 'D', 'E', 'F', 'G']:
            ws.column_dimensions[c].width = 14

    print("✅ 美化完成！快打开看看吧。")

if __name__ == '__main__':
    export_pretty_replay()
