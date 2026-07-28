import pandas as pd
from mootdx.quotes import Quotes
from sqlalchemy import create_engine, text
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
import re
import datetime

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

# --- 样式定义 ---
FONT_HEADER = Font(name='微软雅黑', size=10, bold=True)
FONT_NORMAL = Font(name='微软雅黑', size=10)
FONT_RED = Font(name='微软雅黑', size=10, color='FF0000')
FONT_GREEN = Font(name='微软雅黑', size=10, color='008000')
FILL_HEADER = PatternFill(start_color='E0F7FA', end_color='E0F7FA', fill_type='solid')
BORDER_THIN = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))

def format_code(code):
    c = str(code)
    if c.startswith('6'): return c + '.SH'
    if c.startswith('4') or c.startswith('8'): return c + '.BJ'
    if c.startswith('0') or c.startswith('3'): return c + '.SZ'
    return None

# ==========================================
# 模块 1: 自动更新指数 (解决指数为空的问题)
# ==========================================
def sync_indices():
    print("🔄 [1/3] 正在更新大盘指数数据 (Mootdx)...")
    client = Quotes.factory(market='std')
    
    # 映射关系: (TDX代码, 市场ID 0=SZ/1=SH, 存入库的代码)
    # 999999=上证, 399001=深证, 399006=创业, 000688=科创50
    indices_map = [
        ('999999', 1, '000001.SH'), 
        ('399001', 0, '399001.SZ'),
        ('399006', 0, '399006.SZ'),
        ('000688', 1, '000688.SH') 
    ]
    
    all_data = []
    for tdx_code, market, db_code in indices_map:
        # category=9 代表日线
        df = client.bars(symbol=tdx_code, category=9, offset=0, count=100, market=market)
        if df is not None and not df.empty:
            # 整理格式
            df['trade_date'] = df['year'].astype(str) + df['month'].astype(str).str.zfill(2) + df['day'].astype(str).str.zfill(2)
            df['ts_code'] = db_code
            df['pct_chg'] = (df['close'] - df['pre_close']) / df['pre_close'] * 100 # 计算涨跌幅
            # 存入列表
            sub_df = df[['trade_date', 'ts_code', 'open', 'close', 'high', 'low', 'vol', 'amount', 'pct_chg']]
            all_data.append(sub_df)
    
    if all_data:
        df_final = pd.concat(all_data)
        # 存入数据库 (追加模式，防止覆盖历史)
        # 为了避免重复，先删除最近的数据再插入
        min_date = df_final['trade_date'].min()
        with engine.begin() as conn:
            conn.execute(text(f"DELETE FROM index_daily WHERE trade_date >= '{min_date}'"))
        
        df_final.to_sql('index_daily', engine, if_exists='append', index=False)
        print(f"   ✅ 指数数据已更新! (覆盖至 {df_final['trade_date'].max()})")
    else:
        print("   ⚠️ 指数更新失败，请检查网络")

# ==========================================
# 模块 2: 自动修复板块 (解决板块一样/少的问题)
# ==========================================
def sync_blocks():
    print("🔄 [2/3] 正在全量同步通达信板块...")
    client = Quotes.factory(market='std')
    
    # 1. 行业
    df_hy = client.block(symbol='', block_type='hy')
    if not df_hy.empty:
        rows = []
        for _, row in df_hy.iterrows():
            if not re.match(r'^[03468]\d{5}$', str(row['code'])): continue
            tcode = format_code(row['code'])
            if tcode: rows.append({'ts_code': tcode, 'block_name': row['blockname']})
        
        df_hy_clean = pd.DataFrame(rows).drop_duplicates()
        df_hy_clean.to_sql('tdx_industries', engine, if_exists='replace', index=False)
        print(f"   ✅ 行业表(hy)已重置: 共 {len(df_hy_clean)} 条记录")

    # 2. 概念
    df_gn = client.block(symbol='', block_type='gn')
    if not df_gn.empty:
        rows = []
        for _, row in df_gn.iterrows():
            if not re.match(r'^[03468]\d{5}$', str(row['code'])): continue
            tcode = format_code(row['code'])
            if tcode: rows.append({'ts_code': tcode, 'block_name': row['blockname']})
            
        df_gn_clean = pd.DataFrame(rows).drop_duplicates()
        df_gn_clean.to_sql('tdx_concepts', engine, if_exists='replace', index=False)
        print(f"   ✅ 概念表(gn)已重置: 共 {len(df_gn_clean)} 条记录")
        
    # 建立索引
    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tdx_hy_c ON tdx_industries (ts_code)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tdx_gn_c ON tdx_concepts (ts_code)"))

# ==========================================
# 模块 3: 生成报表 (修复总览模板)
# ==========================================
def get_market_data(conn, date):
    data = {}
    # 指数
    df_idx = pd.read_sql(f"SELECT * FROM index_daily WHERE trade_date='{date}'", conn)
    if not df_idx.empty:
        sh = df_idx[df_idx['ts_code']=='000001.SH']
        if not sh.empty:
            data['sh_close'] = sh.iloc[0]['close']
            # 计算涨跌额
            change = sh.iloc[0]['close'] - sh.iloc[0]['pre_close'] if 'pre_close' in sh.columns else (sh.iloc[0]['close'] - sh.iloc[0]['open'])
            data['sh_change'] = change
            data['sh_pct'] = sh.iloc[0]['pct_chg']/100
            data['sh_amt'] = sh.iloc[0]['amount']/100000 if sh.iloc[0]['amount'] > 100000000 else sh.iloc[0]['amount']/100000000 # 简单的单位判断
            # 如果是从mootdx拉下来的amount可能是元，Tushare是千元，这里假设mootdx是元 -> 亿
            # 修正：mootdx amount通常是元
            if data['sh_amt'] < 10: data['sh_amt'] *= 1000 # 修正数量级
            
        for c, k in [('399001.SZ','sz'), ('399006.SZ','cy'), ('000688.SH','kc')]:
            r = df_idx[df_idx['ts_code'] == c]
            data[f'{k}_pct'] = r.iloc[0]['pct_chg']/100 if not r.empty else 0

    # 情绪
    df_sent = pd.read_sql(f"SELECT pct_chg, limit_times FROM daily_price WHERE trade_date='{date}'", conn)
    if not df_sent.empty:
        data['limit_up'] = len(df_sent[df_sent['limit_times']>=1])
        data['limit_down'] = len(df_sent[df_sent['pct_chg']<=-9.0])
        data['up'] = len(df_sent[df_sent['pct_chg']>0])
        data['down'] = len(df_sent[df_sent['pct_chg']<0])
        data['avg_chg'] = df_sent['pct_chg'].mean()/100
    return data

def get_block_data(conn, date, table_name):
    # 移除所有 limit count 限制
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
    
    return df_out.sort_values(by=['涨停家数', '当日净流入(亿)'], ascending=[False, False])

def create_full_overview(ws, d_curr, d_prev, date_str):
    """还原复杂模板"""
    def fmt_cmp(key): return f"{d_curr.get(key,0)}/{d_prev.get(key,'-')}"
    sh_amt = d_curr.get('sh_amt', 0)
    
    rows = [
        ['日期', date_str, None, None, None, None, None, None, None, None, None],
        ['指数', '收盘情况', '压力位', '日k', None, '支撑位', '日k', None, '上证走势及预期', None, None],
        [None, None, None, None, None, None, None, None, '昨日预案（上/下）', '预案（压力/支撑）', '今日开点数'],
        [None, None, None, '周k', None, None, '周k', None, None, None, None],
        [None, None, None, None, None, None, None, None, None, None, None],
        [None, None, '收盘点数', '涨跌点数', '涨跌幅度', '成交量（亿）', '增减额（亿）', '增减幅度', None, None, None],
        [None, '上证指数', d_curr.get('sh_close'), d_curr.get('sh_change'), d_curr.get('sh_pct'), round(sh_amt,2), '', '', None, None, None],
        [None, None, '其他指数涨跌幅', '全a等权', '深证', '创业', '科创50', '北证50', None, None, None],
        [None, None, None, d_curr.get('avg_chg'), d_curr.get('sz_pct'), d_curr.get('cy_pct'), d_curr.get('kc_pct'), 0, None, None, None],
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

    for r_idx, row_data in enumerate(rows, 1):
        for c_idx, val in enumerate(row_data, 1):
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            cell.border = BORDER_THIN
            cell.font = FONT_NORMAL
            cell.alignment = Alignment(horizontal='center', vertical='center')
            if r_idx in [2,6,11,16,19] and val:
                cell.fill = FILL_HEADER
                cell.font = FONT_HEADER
            if isinstance(val, (int, float)) and val != 0:
                if val > 0: cell.font = FONT_RED
                elif val < 0: cell.font = FONT_GREEN
            
            # 百分比
            if (r_idx==7 and c_idx==5) or (r_idx==9 and 4<=c_idx<=8):
                cell.number_format = '0.00%'

    # 列宽
    ws.column_dimensions['B'].width = 16
    for c in ['C','D','E','F','G']: ws.column_dimensions[c].width = 14

def export_final():
    print("📈 [3/3] 正在生成 Excel...")
    conn = engine.connect()
    latest_date = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1")).scalar()
    if not latest_date: return
    
    prev_date = conn.execute(text(f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{latest_date}'")).scalar()
    print(f"   目标日期: {latest_date}")

    d_curr = get_market_data(conn, latest_date)
    d_prev = get_market_data(conn, prev_date) if prev_date else {}

    df_hy = get_block_data(conn, latest_date, 'tdx_industries')
    df_gn = get_block_data(conn, latest_date, 'tdx_concepts')

    # 个股详情
    sql_today = f"""
    SELECT dp.ts_code, sb.name, dp.limit_times, dp.amount 
    FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code 
    WHERE dp.trade_date='{latest_date}' AND dp.limit_times>=1
    """
    df_today = pd.read_sql(sql_today, conn)
    codes = "'" + "','".join(df_today['ts_code']) + "'"
    
    # 映射
    hy_map = pd.read_sql(f"SELECT ts_code, block_name FROM tdx_industries WHERE ts_code IN ({codes})", conn).set_index('ts_code')['block_name'].to_dict()
    gn_map = pd.read_sql(f"SELECT ts_code, block_name FROM tdx_concepts WHERE ts_code IN ({codes})", conn).groupby('ts_code')['block_name'].apply(lambda x: ','.join(x)).to_dict()

    df_board = pd.DataFrame()
    df_board['代码'] = df_today['ts_code']
    df_board['名称'] = df_today['name']
    df_board['封单(万)'] = (df_today['amount']/10).astype(int)
    df_board['连板'] = df_today['limit_times']
    df_board['行业(TDX)'] = df_today['ts_code'].map(hy_map).fillna('')
    df_board['概念(TDX)'] = df_today['ts_code'].map(gn_map).fillna('')
    df_board.sort_values(by='连板', ascending=False, inplace=True)

    filename = f"复盘_{latest_date}_超级版.xlsx"
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        wb = writer.book
        ws = wb.create_sheet("总览")
        create_full_overview(ws, d_curr, d_prev, str(latest_date))
        
        df_hy.to_excel(writer, sheet_name='行业资金(TDX)', index=False)
        df_gn.to_excel(writer, sheet_name='题材资金(TDX)', index=False)
        df_board.to_excel(writer, sheet_name='个股详情', index=False)
        
        # 简单美化其他表
        for sheet in ['行业资金(TDX)', '题材资金(TDX)', '个股详情']:
            ws = writer.sheets[sheet]
            for row in ws.iter_rows():
                for cell in row:
                    cell.border = BORDER_THIN
                    if cell.row==1: 
                        cell.fill=FILL_HEADER
                        cell.font=FONT_HEADER
                    if isinstance(cell.value, (int, float)) and cell.value!=0:
                        cell.font = FONT_RED if cell.value>0 else FONT_GREEN

    print(f"🎉 成功！请查看文件: {filename}")

if __name__ == '__main__':
    # 1. 更新指数
    sync_indices()
    # 2. 修复板块
    sync_blocks()
    # 3. 导出
    export_final()
