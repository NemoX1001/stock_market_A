import pandas as pd
from sqlalchemy import create_engine, text
import datetime
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.utils import get_column_letter

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

# --- 样式常量定义 ---
FONT_HEADER = Font(name='微软雅黑', size=11, bold=True, color='000000')
FONT_NORMAL = Font(name='微软雅黑', size=10)
FONT_RED = Font(name='微软雅黑', size=10, color='FF0000')   # 红
FONT_GREEN = Font(name='微软雅黑', size=10, color='008000') # 绿
FILL_HEADER = PatternFill(start_color='E0F7FA', end_color='E0F7FA', fill_type='solid') # 浅蓝表头
BORDER_THIN = Border(left=Side(style='thin'), right=Side(style='thin'), 
                     top=Side(style='thin'), bottom=Side(style='thin'))

def get_market_data(conn, date):
    """获取总览数据"""
    data = {}
    # 指数
    df_idx = pd.read_sql(f"SELECT * FROM index_daily WHERE trade_date='{date}'", conn)
    if not df_idx.empty:
        sh = df_idx[df_idx['ts_code']=='000001.SH']
        if not sh.empty:
            data['sh_close'] = sh.iloc[0]['close']
            data['sh_change'] = sh.iloc[0]['close'] - sh.iloc[0]['open']
            data['sh_pct'] = sh.iloc[0]['pct_chg']/100
            data['sh_amt'] = sh.iloc[0]['amount']/100000
        
        # 其他指数
        for code, key in [('399001.SZ','sz'), ('399006.SZ','cy'), ('000688.SH','kc'), ('899050.BJ','bz')]:
            r = df_idx[df_idx['ts_code'] == code]
            data[f'{key}_pct'] = r.iloc[0]['pct_chg']/100 if not r.empty else 0

    # 情绪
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
    【核心修改】获取通达信概念数据
    1. 移除数量限制，显示全部数据。
    2. 包含资金流向。
    """
    print(f"📊 计算通达信题材数据 ({date})...")
    
    # 1. 基础聚合 (涨停数、封单)
    sql = f"""
    SELECT 
        tc.concept_name as industry, 
        COUNT(dp.ts_code) as count_limit,
        MAX(dp.limit_times) as max_height,
        SUM(dp.amount) as total_limit_amount
    FROM daily_price dp
    JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code
    WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1
    GROUP BY tc.concept_name
    """
    df = pd.read_sql(sql, conn)
    if df.empty: return pd.DataFrame()

    # 2. 资金流向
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

    # 3. 5日资金
    try:
        dates = pd.read_sql(f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{date}' ORDER BY trade_date DESC LIMIT 5", conn)
        dates_str = str(tuple(dates['trade_date'].tolist()))
        sql_f5 = f"SELECT tc.concept_name as industry, SUM(mf.net_mf_amount) as flow5 FROM stock_moneyflow mf JOIN tdx_concepts tc ON mf.ts_code=tc.ts_code WHERE mf.trade_date IN {dates_str} GROUP BY tc.concept_name"
        df_f5 = pd.read_sql(sql_f5, conn)
        df = pd.merge(df, df_f5, on='industry', how='left')
    except:
        df['flow5'] = 0

    df.fillna(0, inplace=True)

    # ⚠️【关键修改】移除 "count_limit >= 2" 的限制，显示所有板块
    # df = df[df['count_limit'] >= 2] <--- 已删除此行

    df_out = pd.DataFrame()
    df_out['板块名称'] = df['industry']
    df_out['涨停家数'] = df['count_limit']
    df_out['最高板'] = df['max_height']
    df_out['封单(万)'] = (df['total_limit_amount'] / 10).astype(int)
    df_out['当日净流入(亿)'] = (df['net_flow'] / 10000).round(2)
    df_out['5日净流入(亿)'] = (df['flow5'] / 10000).round(2)
    
    # 排序：涨停数降序 -> 净流入降序
    return df_out.sort_values(by=['涨停家数', '当日净流入(亿)'], ascending=[False, False])

def beautify_sheet(ws, sheet_type='standard'):
    """
    通用美化函数
    sheet_type: 'standard' (标准表) / 'overview' (总览表)
    """
    # 1. 自动调整列宽
    for col in ws.columns:
        max_length = 0
        column = col[0].column_letter
        for cell in col:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except: pass
        # 稍微加宽一点
        adjusted_width = (max_length + 2) * 1.2
        # 限制最大最小宽度
        if adjusted_width < 10: adjusted_width = 10
        if adjusted_width > 50: adjusted_width = 50
        ws.column_dimensions[column].width = adjusted_width

    # 2. 遍历单元格应用样式
    for row in ws.iter_rows():
        for cell in row:
            cell.border = BORDER_THIN
            cell.alignment = Alignment(horizontal='center', vertical='center')
            cell.font = FONT_NORMAL
            
            # 表头样式
            if cell.row == 1 and sheet_type == 'standard':
                cell.fill = FILL_HEADER
                cell.font = FONT_HEADER

            # --- 红涨绿跌逻辑 ---
            val = cell.value
            if isinstance(val, (int, float)):
                # 判断列名 (通过第一行)
                header = ws.cell(row=1, column=cell.column).value
                header_str = str(header) if header else ""
                
                # 需要标色的字段关键词
                color_keywords = ['净流入', '涨幅', '涨跌', '增减']
                
                # 总览页的特殊处理 (没有标准表头，按坐标或上下文)
                if sheet_type == 'overview':
                    # 比如第3行是上证数据，第5行是其他指数
                    if cell.row in [3, 5] and cell.column_letter in ['D', 'E', 'G', 'C', 'F']: 
                         # C~G列通常是数据列
                         if val > 0: cell.font = FONT_RED
                         elif val < 0: cell.font = FONT_GREEN
                         # 百分比格式
                         if cell.row == 5 or (cell.row == 3 and cell.column_letter == 'E'):
                             cell.number_format = '0.00%'

                # 标准页的处理
                elif sheet_type == 'standard':
                    if any(k in header_str for k in color_keywords):
                        if val > 0: cell.font = FONT_RED
                        elif val < 0: cell.font = FONT_GREEN
                    
                    # 百分比格式
                    if '涨幅' in header_str or 'pct' in header_str:
                        cell.number_format = '0.00%'

def export_replay_beauty():
    print("🚀 正在生成美化版复盘表...")
    conn = engine.connect()
    
    # 1. 确定日期
    res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1"))
    latest_date = res.scalar()
    if not latest_date: return
    print(f"📅 日期: {latest_date}")
    
    # 对比日
    res_prev = conn.execute(text(f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{latest_date}'"))
    prev_date = res_prev.scalar()

    # 2. 获取 Sheet1: 总览 数据
    d_curr = get_market_data(conn, latest_date)
    d_prev = get_market_data(conn, prev_date) if prev_date else {}
    def fmt_cmp(key): return f"{d_curr.get(key,0)}/{d_prev.get(key,'-')}"
    sh_amt = d_curr.get('sh_amt', 0)
    prev_amt = d_prev.get('sh_amt', 0)
    
    overview_rows = [
        ['日期', f"{latest_date}", '', '', '', '', ''],
        ['指数', '上证指数', '收盘点数', '涨跌点数', '涨跌幅度', '成交量（亿）', '增减额（亿）'],
        ['', '', d_curr.get('sh_close'), d_curr.get('sh_change'), d_curr.get('sh_pct'), round(sh_amt,2), round(sh_amt-prev_amt,2)],
        ['', '其他指数涨跌幅', '全a等权', '深证', '创业', '科创50', '北证50'],
        ['', '', d_curr.get('avg_chg'), d_curr.get('sz_pct'), d_curr.get('cy_pct'), d_curr.get('kc_pct'), d_curr.get('bz_pct')],
        ['情绪', '收盘情况', '涨停/昨', '跌停/昨', '炸板/昨', '红盘/昨', '绿盘/昨'],
        ['', '', fmt_cmp('limit_up'), fmt_cmp('limit_down'), '', fmt_cmp('up'), fmt_cmp('down')]
    ]
    df_overview = pd.DataFrame(overview_rows)

    # 3. 获取 Sheet2: 题材资金 (完整版)
    df_theme = get_tdx_concept_analysis(conn, latest_date)

    # 4. 获取 Sheet3: 板块分析 (个股详情)
    print("📈 生成个股详情...")
    sql_today = f"""
    SELECT dp.ts_code, sb.name, sb.industry, dp.limit_times, dp.amount 
    FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code 
    WHERE dp.trade_date='{latest_date}' AND dp.limit_times>=1
    """
    df_today = pd.read_sql(sql_today, conn)
    
    # 匹配通达信概念
    codes_str = "'" + "','".join(df_today['ts_code'].tolist()) + "'"
    if df_today.empty:
        concept_map = {}
    else:
        sql_map = f"SELECT ts_code, concept_name FROM tdx_concepts WHERE ts_code IN ({codes_str})"
        df_map = pd.read_sql(sql_map, conn)
        concept_map = df_map.groupby('ts_code')['concept_name'].apply(lambda x: ', '.join(x)).to_dict()

    df_board = pd.DataFrame()
    df_board['股票代码'] = df_today['ts_code']
    df_board['股票名称'] = df_today['name']
    df_board['封单(万)'] = (df_today['amount'] / 10).astype(int)
    df_board['连续涨停天数'] = df_today['limit_times']
    # df_board['行业板块'] = df_today['industry'] # 可选：是否保留申万行业
    df_board['概念板块'] = df_today['ts_code'].map(concept_map).fillna("无")
    df_board.sort_values(by=['连续涨停天数'], ascending=[False], inplace=True)

    # 5. 写入 Excel 并应用美化
    filename = f"复盘_{latest_date}_美化版.xlsx"
    print(f"💾 写入文件: {filename}")
    
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        df_overview.to_excel(writer, sheet_name='总览', header=False, index=False)
        df_theme.to_excel(writer, sheet_name='题材资金', index=False)
        df_board.to_excel(writer, sheet_name='板块分析', index=False)
        
        # 应用样式
        beautify_sheet(writer.sheets['总览'], sheet_type='overview')
        beautify_sheet(writer.sheets['题材资金'], sheet_type='standard')
        beautify_sheet(writer.sheets['板块分析'], sheet_type='standard')

        # 总览页的特殊调整 (表头加粗等)
        ws = writer.sheets['总览']
        for r in [2, 4, 6]: # 标题行
            for c in range(1, 8):
                cell = ws.cell(row=r, column=c)
                cell.fill = FILL_HEADER
                cell.font = FONT_HEADER

    print("✅ 大功告成！已生成美观且数据完整的复盘表。")

if __name__ == '__main__':
    export_replay_beauty()
