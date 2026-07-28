import pandas as pd
from sqlalchemy import create_engine, text
import datetime
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

# --- 样式常量 (同前) ---
FONT_HEADER = Font(name='微软雅黑', size=11, bold=True)
FONT_NORMAL = Font(name='微软雅黑', size=10)
FONT_RED = Font(name='微软雅黑', size=10, color='FF0000')
FONT_GREEN = Font(name='微软雅黑', size=10, color='008000')
FILL_HEADER = PatternFill(start_color='E0F7FA', end_color='E0F7FA', fill_type='solid')
BORDER_THIN = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))

def get_market_data(conn, date):
    """获取总览页数据"""
    # ... (此处代码与之前相同，为节省篇幅略去，直接复用逻辑) ...
    # 为了完整运行，请保留之前 export_pretty_replay.py 里的 get_market_data 函数内容
    # 如果你需要我完整写出来，请告诉我，这里我先简写核心逻辑：
    data = {}
    # 获取指数
    df_idx = pd.read_sql(f"SELECT * FROM index_daily WHERE trade_date='{date}'", conn)
    if not df_idx.empty:
        sh = df_idx[df_idx['ts_code']=='000001.SH']
        if not sh.empty:
            data['sh_close'] = sh.iloc[0]['close']
            data['sh_change'] = sh.iloc[0]['close'] - sh.iloc[0]['open']
            data['sh_pct'] = sh.iloc[0]['pct_chg']/100
            data['sh_amt'] = sh.iloc[0]['amount']/100000
    # 获取情绪
    df_sent = pd.read_sql(f"SELECT pct_chg, limit_times FROM daily_price WHERE trade_date='{date}'", conn)
    if not df_sent.empty:
        data['limit_up'] = len(df_sent[df_sent['limit_times']>=1])
        data['limit_down'] = len(df_sent[df_sent['pct_chg']<=-9.0])
        data['up'] = len(df_sent[df_sent['pct_chg']>0])
        data['down'] = len(df_sent[df_sent['pct_chg']<0])
        data['avg_chg'] = df_sent['pct_chg'].mean()/100
    return data

def get_tdx_concept_analysis(conn, date):
    """
    【核心修改】使用 tdx_concepts 表进行聚合
    """
    print(f"📊 计算通达信题材热度 ({date})...")
    
    # 1. 核心聚合：关联 tdx_concepts 表
    # 逻辑：
    # 找到当天涨停的所有股票 (dp)
    # 找到这些股票对应的所有概念 (tc)
    # 按概念分组，统计涨停家数
    sql = f"""
    SELECT 
        tc.concept_name as industry,  -- 这里借用 industry 字段名方便后续处理
        COUNT(dp.ts_code) as count_limit,
        MAX(dp.limit_times) as max_height,
        SUM(dp.amount) as total_limit_amount
    FROM daily_price dp
    JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code
    WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1
    GROUP BY tc.concept_name
    """
    df = pd.read_sql(sql, conn)
    
    if df.empty:
        print("⚠️ 当日无涨停或通达信概念表为空")
        return pd.DataFrame()

    # 2. 资金流向 (需要处理一对多：资金会重复计算，这里按概念聚合是合理的，代表该概念涉及的资金总量)
    try:
        sql_flow = f"""
        SELECT tc.concept_name as industry, SUM(mf.net_mf_amount) as net_flow
        FROM stock_moneyflow mf JOIN tdx_concepts tc ON mf.ts_code = tc.ts_code
        WHERE mf.trade_date = '{date}' GROUP BY tc.concept_name
        """
        df_flow = pd.read_sql(sql_flow, conn)
        df = pd.merge(df, df_flow, on='industry', how='left')
    except:
        df['net_flow'] = 0

    # 3. 5日数据 (略简化，只计算概念涨停热度持续性)
    # 由于计算5日概念涨幅比较慢，这里暂略，保证速度
    
    df.fillna(0, inplace=True)
    
    # 筛选：只保留涨停家数 >= 2 的概念 (过滤杂毛概念)
    # 通达信概念太细了，如果不该滤，会有几百行
    df = df[df['count_limit'] >= 2].copy()

    df_out = pd.DataFrame()
    df_out['板块名称'] = df['industry']
    df_out['涨停家数'] = df['count_limit']
    df_out['最高板'] = df['max_height']
    df_out['封单(万)'] = (df['total_limit_amount'] / 10).astype(int)
    df_out['当日净流入(亿)'] = (df['net_flow'] / 10000).round(2)
    
    # 排序：涨停家数 > 净流入
    return df_out.sort_values(by=['涨停家数', '当日净流入(亿)'], ascending=[False, False])

def get_stock_concepts_string(conn, ts_code):
    """辅助函数：获取一只股票的所有概念，拼成字符串"""
    sql = f"SELECT concept_name FROM tdx_concepts WHERE ts_code = '{ts_code}'"
    df = pd.read_sql(sql, conn)
    if df.empty: return "无概念"
    # 拼成 "华为概念, 算力, 深圳特区"
    return ", ".join(df['concept_name'].tolist())

def style_worksheet(ws):
    """样式函数 (同前)"""
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = 18
    for row in ws.iter_rows():
        for cell in row:
            cell.border = BORDER_THIN
            cell.font = FONT_NORMAL
            cell.alignment = Alignment(horizontal='center', vertical='center')
            if cell.row == 1:
                cell.font = FONT_HEADER
                cell.fill = FILL_HEADER
            if isinstance(cell.value, (int, float)):
                 # 简单判断，如果是涨幅或资金列
                if cell.column_letter in ['E', 'F', 'G'] and cell.row > 1:
                    if cell.value > 0: cell.font = FONT_RED
                    elif cell.value < 0: cell.font = FONT_GREEN

def export_replay_tdx():
    print("🚀 正在生成 [通达信版] 复盘表...")
    conn = engine.connect()
    
    # 1. 日期
    res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1"))
    latest_date = res.scalar()
    if not latest_date: return
    print(f"📅 日期: {latest_date}")
    
    # 获取上个交易日
    res_prev = conn.execute(text(f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{latest_date}'"))
    prev_date = res_prev.scalar()

    # 2. Sheet 1: 总览 (保持不变)
    d_curr = get_market_data(conn, latest_date)
    d_prev = get_market_data(conn, prev_date) if prev_date else {}
    
    def fmt_cmp(key): return f"{d_curr.get(key,0)}/{d_prev.get(key,'-')}"
    sh_amt = d_curr.get('sh_amt', 0)
    
    overview_rows = [
        ['日期', f"{latest_date}", '', '', '', '', ''],
        ['指数', '上证指数', '收盘点数', '涨跌点数', '涨跌幅度', '成交量（亿）', '增减额（亿）'],
        ['', '', d_curr.get('sh_close'), d_curr.get('sh_change'), d_curr.get('sh_pct'), round(sh_amt,2), ''],
        ['', '其他指数涨跌幅', '全a等权', '深证', '创业', '科创50', '北证50'],
        ['', '', d_curr.get('avg_chg'), d_curr.get('sz_pct'), d_curr.get('cy_pct'), d_curr.get('kc_pct'), d_curr.get('bz_pct')],
        ['情绪', '收盘情况', '涨停/昨', '跌停/昨', '炸板/昨', '红盘/昨', '绿盘/昨'],
        ['', '', fmt_cmp('limit_up'), fmt_cmp('limit_down'), '', fmt_cmp('up'), fmt_cmp('down')]
    ]
    df_overview = pd.DataFrame(overview_rows)

    # 3. Sheet 2: 题材资金 (使用通达信概念!)
    df_theme = get_tdx_concept_analysis(conn, latest_date)

    # 4. Sheet 3: 板块分析 (个股详情，增加"概念板块"列)
    print("📈 生成个股详情...")
    sql_today = f"""
    SELECT dp.ts_code, sb.name, sb.industry, dp.limit_times, dp.amount 
    FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code 
    WHERE dp.trade_date='{latest_date}' AND dp.limit_times>=1
    """
    df_today = pd.read_sql(sql_today, conn)
    
    # 这里比较慢，因为要给每只涨停股查概念
    # 优化：批量查不如一条SQL快，但为了简单，这里用 apply
    print("   正在匹配每只股票的通达信概念 (稍慢)...")
    # 提取所有涨停股代码
    codes = df_today['ts_code'].tolist()
    if codes:
        codes_str = "'" + "','".join(codes) + "'"
        # 一次性查出所有映射
        sql_map = f"SELECT ts_code, concept_name FROM tdx_concepts WHERE ts_code IN ({codes_str})"
        df_map = pd.read_sql(sql_map, conn)
        # 聚合
        concept_map = df_map.groupby('ts_code')['concept_name'].apply(lambda x: ', '.join(x)).to_dict()
    else:
        concept_map = {}

    df_board = pd.DataFrame()
    df_board['股票代码'] = df_today['ts_code']
    df_board['股票名称'] = df_today['name']
    df_board['封单(万)'] = (df_today['amount'] / 10).astype(int)
    df_board['连续涨停天数'] = df_today['limit_times']
    df_board['行业板块'] = df_today['industry'] # 还是保留申万行业作为参考
    df_board['概念板块'] = df_today['ts_code'].map(concept_map).fillna("无") # 填入通达信概念！

    df_board.sort_values(by=['连续涨停天数'], ascending=[False], inplace=True)

    # 5. 写入
    filename = f"复盘_{latest_date}_TDX版.xlsx"
    print(f"💾 写入文件: {filename}")
    
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        df_overview.to_excel(writer, sheet_name='总览', header=False, index=False)
        df_theme.to_excel(writer, sheet_name='题材资金', index=False)
        df_board.to_excel(writer, sheet_name='板块分析', index=False)
        
        style_worksheet(writer.sheets['题材资金'])
        style_worksheet(writer.sheets['板块分析'])
        
        # 简单美化总览
        ws = writer.sheets['总览']
        for r, c in [(3,5), (5,3), (5,4), (5,5), (5,6), (5,7)]:
            cell = ws.cell(row=r, column=c)
            if cell.value:
                cell.number_format = '0.00%'
                if isinstance(cell.value, (int, float)):
                    cell.font = FONT_RED if cell.value > 0 else FONT_GREEN

    print("✅ 完成！")

if __name__ == '__main__':
    export_replay_tdx()
