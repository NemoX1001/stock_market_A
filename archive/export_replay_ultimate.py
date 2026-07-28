import pandas as pd
from sqlalchemy import create_engine, text
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side

# --- 配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

# --- 样式定义 ---
FONT_HEADER = Font(name='微软雅黑', size=11, bold=True)
FONT_NORMAL = Font(name='微软雅黑', size=10)
FONT_RED = Font(name='微软雅黑', size=10, color='FF0000')
FONT_GREEN = Font(name='微软雅黑', size=10, color='008000')
FILL_HEADER = PatternFill(start_color='E0F7FA', end_color='E0F7FA', fill_type='solid')
BORDER_THIN = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))

def get_market_data(conn, date):
    # (简写，保持原有逻辑)
    data = {}
    df_idx = pd.read_sql(f"SELECT * FROM index_daily WHERE trade_date='{date}'", conn)
    if not df_idx.empty:
        sh = df_idx[df_idx['ts_code']=='000001.SH']
        if not sh.empty:
            data['sh_close'] = sh.iloc[0]['close']
            data['sh_pct'] = sh.iloc[0]['pct_chg']/100
            data['sh_amt'] = sh.iloc[0]['amount']/100000
    df_sent = pd.read_sql(f"SELECT pct_chg, limit_times FROM daily_price WHERE trade_date='{date}'", conn)
    if not df_sent.empty:
        data['limit_up'] = len(df_sent[df_sent['limit_times']>=1])
        data['limit_down'] = len(df_sent[df_sent['pct_chg']<=-9.0])
        data['up'] = len(df_sent[df_sent['pct_chg']>0])
        data['down'] = len(df_sent[df_sent['pct_chg']<0])
    return data

def get_block_analysis(conn, date, table_name):
    """通用板块分析函数 (支持行业表和概念表)"""
    print(f"📊 计算板块数据 ({table_name})...")
    
    # 关联指定表 (tdx_industries 或 tdx_concepts)
    sql = f"""
    SELECT 
        tb.block_name, 
        COUNT(dp.ts_code) as count_limit,
        MAX(dp.limit_times) as max_height,
        SUM(dp.amount) as total_amt
    FROM daily_price dp
    JOIN {table_name} tb ON dp.ts_code = tb.ts_code
    WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1
    GROUP BY tb.block_name
    """
    df = pd.read_sql(sql, conn)
    if df.empty: return pd.DataFrame()

    # 资金流
    try:
        sql_flow = f"""
        SELECT tb.block_name, SUM(mf.net_mf_amount) as net_flow
        FROM stock_moneyflow mf JOIN {table_name} tb ON mf.ts_code = tb.ts_code
        WHERE mf.trade_date = '{date}' GROUP BY tb.block_name
        """
        df_flow = pd.read_sql(sql_flow, conn)
        df = pd.merge(df, df_flow, on='block_name', how='left')
    except:
        df['net_flow'] = 0
        
    df.fillna(0, inplace=True)
    
    df_out = pd.DataFrame()
    df_out['板块名称'] = df['block_name']
    df_out['涨停家数'] = df['count_limit']
    df_out['最高板'] = df['max_height']
    df_out['封单(万)'] = (df['total_amt'] / 10).astype(int)
    df_out['当日净流入(亿)'] = (df['net_flow'] / 10000).round(2)
    
    # 概念表只看至少2个涨停的(减少杂音)，行业表看全部
    if table_name == 'tdx_concepts':
        df_out = df_out[df_out['涨停家数'] >= 2]

    return df_out.sort_values(by=['涨停家数', '当日净流入(亿)'], ascending=[False, False])

def beautify(ws):
    """通用美化"""
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = 16
    for row in ws.iter_rows():
        for cell in row:
            cell.border = BORDER_THIN
            cell.font = FONT_NORMAL
            cell.alignment = Alignment(horizontal='center', vertical='center')
            if cell.row == 1:
                cell.font = FONT_HEADER
                cell.fill = FILL_HEADER
            if isinstance(cell.value, (int, float)) and cell.row > 1:
                if cell.value > 0: cell.font = FONT_RED
                elif cell.value < 0: cell.font = FONT_GREEN

def export_replay_ultimate():
    print("🚀 生成终极复盘表...")
    conn = engine.connect()
    res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1"))
    latest_date = res.scalar()
    if not latest_date: return
    print(f"📅 日期: {latest_date}")

    # 1. 准备数据
    d_curr = get_market_data(conn, latest_date)
    
    # 行业数据 (Broad)
    df_hy = get_block_analysis(conn, latest_date, 'tdx_industries')
    # 概念数据 (Detail)
    df_gn = get_block_analysis(conn, latest_date, 'tdx_concepts')
    
    # 个股详情
    print("📈 生成个股详情...")
    sql_today = f"""
    SELECT dp.ts_code, sb.name, dp.limit_times, dp.amount 
    FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code 
    WHERE dp.trade_date='{latest_date}' AND dp.limit_times>=1
    """
    df_today = pd.read_sql(sql_today, conn)
    
    # 批量获取映射
    if not df_today.empty:
        codes = "'" + "','".join(df_today['ts_code']) + "'"
        # 获取通达信行业 (一对一)
        df_hy_map = pd.read_sql(f"SELECT ts_code, block_name FROM tdx_industries WHERE ts_code IN ({codes})", conn)
        hy_map = df_hy_map.set_index('ts_code')['block_name'].to_dict()
        # 获取通达信概念 (一对多)
        df_gn_map = pd.read_sql(f"SELECT ts_code, block_name FROM tdx_concepts WHERE ts_code IN ({codes})", conn)
        gn_map = df_gn_map.groupby('ts_code')['block_name'].apply(lambda x: ','.join(x)).to_dict()
    else:
        hy_map, gn_map = {}, {}

    df_board = pd.DataFrame()
    df_board['代码'] = df_today['ts_code']
    df_board['名称'] = df_today['name']
    df_board['封单(万)'] = (df_today['amount']/10).astype(int)
    df_board['连板'] = df_today['limit_times']
    # 这里的关键点：用刚刚抓取的通达信数据替换原来的 industry
    df_board['TDX行业'] = df_today['ts_code'].map(hy_map).fillna('')
    df_board['TDX概念'] = df_today['ts_code'].map(gn_map).fillna('')
    df_board.sort_values(by='连板', ascending=False, inplace=True)

    # 2. 写入 Excel
    filename = f"复盘_{latest_date}_终极版.xlsx"
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        # Sheet 1: 总览 (略简写)
        pd.DataFrame([['日期', f"{latest_date}"], ['涨停数', d_curr.get('limit_up')]]).to_excel(writer, sheet_name='总览', header=False)
        
        # Sheet 2: 行业资金 (TDX)
        df_hy.to_excel(writer, sheet_name='行业资金(TDX)', index=False)
        beautify(writer.sheets['行业资金(TDX)'])
        
        # Sheet 3: 题材资金 (TDX)
        df_gn.to_excel(writer, sheet_name='题材资金(TDX)', index=False)
        beautify(writer.sheets['题材资金(TDX)'])
        
        # Sheet 4: 个股详情
        df_board.to_excel(writer, sheet_name='个股详情', index=False)
        beautify(writer.sheets['个股详情'])
        
        # 个股详情页列宽特调
        ws = writer.sheets['个股详情']
        ws.column_dimensions['E'].width = 15 # 行业宽一点
        ws.column_dimensions['F'].width = 50 # 概念非常宽

    print(f"✅ 完成！文件：{filename}")
    print("💡 提示：'行业资金'页对应通达信左侧列表，'题材资金'页对应热点板块。")

if __name__ == '__main__':
    export_replay_ultimate()