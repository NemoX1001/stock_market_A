import pandas as pd
from mootdx.quotes import Quotes
from sqlalchemy import create_engine, text
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
import re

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
# 第一步：重构数据源 (彻底解决数据污染)
# ==========================================
def rebuild_data_sources():
    print("🛠️  正在重构板块数据源...")
    
    # 1. 重建 [行业表] (tdx_industries)
    # 策略：放弃不稳定的 mootdx 行业接口，直接从本地 stock_basic 提取申万行业
    # 这样既保证了数据的稳定性，又绝对不会和“题材”重复
    print("   ⬇️  正在从 stock_basic 提取标准化行业数据...")
    sql_ind = "SELECT ts_code, industry as block_name FROM stock_basic WHERE industry IS NOT NULL"
    df_ind = pd.read_sql(sql_ind, engine)
    
    # 清洗行业名称 (防止空值)
    df_ind = df_ind[df_ind['block_name'].str.len() > 1].copy()
    
    df_ind.to_sql('tdx_industries', engine, if_exists='replace', index=False)
    print(f"   ✅ 行业表已重置: {len(df_ind)} 条 (来源: Stock_Basic)")

    # 2. 重建 [概念表] (tdx_concepts)
    # 策略：使用 mootdx 抓取，但增加强力清洗过滤器
    print("   ⬇️  正在从通达信抓取最新题材概念...")
    try:
        client = Quotes.factory(market='std')
        df_gn = client.block(symbol='', block_type='gn') # gn=概念
        
        if df_gn.empty:
            print("   ⚠️ 通达信返回为空，跳过概念更新")
        else:
            rows = []
            for _, row in df_gn.iterrows():
                # 1. 过滤非股票
                if not re.match(r'^[03468]\d{5}$', str(row['code'])): continue
                
                # 2. 格式化代码
                ts_code = format_code(row['code'])
                if not ts_code: continue
                
                # 3. 【核心修复】强力清洗板块名称
                bname = str(row['blockname']).strip().replace('\x00', '')
                
                # 过滤纯数字 (解决 "Top1变成数字" 的问题)
                if bname.isdigit(): continue
                # 过滤过短或过长的乱码
                if len(bname) < 2 or len(bname) > 20: continue
                # 过滤包含特殊符号的
                if re.search(r'[^\u4e00-\u9fa5a-zA-Z0-9]', bname): continue

                rows.append({'ts_code': ts_code, 'block_name': bname})
            
            df_gn_clean = pd.DataFrame(rows).drop_duplicates()
            df_gn_clean.to_sql('tdx_concepts', engine, if_exists='replace', index=False)
            print(f"   ✅ 概念表已重置: {len(df_gn_clean)} 条 (来源: 通达信在线)")
            
    except Exception as e:
        print(f"   ⚠️ 概念抓取失败: {e}")

    # 重建索引
    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tdx_hy_code_v2 ON tdx_industries (ts_code)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tdx_gn_code_v2 ON tdx_concepts (ts_code)"))
    
    print("🎉 数据源重构完成！行业和题材现在是完全隔离的两套数据。\n")

# ==========================================
# 第二步：生成报表 (逻辑保持不变)
# ==========================================
def get_market_data(conn, date):
    data = {}
    # 尝试获取指数，如果失败则给默认值
    try:
        df_idx = pd.read_sql(f"SELECT * FROM index_daily WHERE trade_date='{date}'", conn)
        if not df_idx.empty:
            sh = df_idx[df_idx['ts_code']=='000001.SH']
            if not sh.empty:
                data['sh_close'] = sh.iloc[0]['close']
                data['sh_change'] = sh.iloc[0]['close'] - sh.iloc[0]['pre_close'] if 'pre_close' in sh.columns else 0
                data['sh_pct'] = sh.iloc[0]['pct_chg']/100
                amt = sh.iloc[0]['amount']
                data['sh_amt'] = amt/100000000 if amt > 10000000000 else amt/100000 # 自动单位适配
                
            for c, k in [('399001.SZ','sz'), ('399006.SZ','cy'), ('000688.SH','kc')]:
                r = df_idx[df_idx['ts_code'] == c]
                data[f'{k}_pct'] = r.iloc[0]['pct_chg']/100 if not r.empty else 0
    except: pass

    # 情绪数据
    df_sent = pd.read_sql(f"SELECT pct_chg, limit_times FROM daily_price WHERE trade_date='{date}'", conn)
    if not df_sent.empty:
        data['limit_up'] = len(df_sent[df_sent['limit_times']>=1])
        data['limit_down'] = len(df_sent[df_sent['pct_chg']<=-9.0])
        data['up'] = len(df_sent[df_sent['pct_chg']>0])
        data['down'] = len(df_sent[df_sent['pct_chg']<0])
        data['avg_chg'] = df_sent['pct_chg'].mean()/100
    return data

def get_block_stats(conn, date, table_name):
    """统计板块数据"""
    # 1. 关联查询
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

    # 2. 资金流向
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
    
    # 格式化
    df_out = pd.DataFrame()
    df_out['板块名称'] = df['block_name']
    df_out['涨停家数'] = df['count_limit']
    df_out['最高板'] = df['max_height']
    df_out['封单(万)'] = (df['total_amt'] / 10).astype(int)
    df_out['当日净流入(亿)'] = (df['net_flow'] / 10000).round(2)
    
    return df_out.sort_values(by=['涨停家数', '当日净流入(亿)'], ascending=[False, False])

def create_overview_sheet(ws, d_curr, d_prev, date_str):
    def fmt_cmp(key): return f"{d_curr.get(key,0)}/{d_prev.get(key,'-')}"
    sh_amt = d_curr.get('sh_amt', 0)
    
    # 完美还原的模板结构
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
            if isinstance(val, (int, float)) and val != 0 and r_idx not in [2,6]:
                cell.font = FONT_RED if val>0 else FONT_GREEN
            
            # 百分比
            if (r_idx==7 and c_idx==5) or (r_idx==9 and 4<=c_idx<=8):
                cell.number_format = '0.00%'
    
    ws.column_dimensions['B'].width = 16
    for c in ['C','D','E','F','G']: ws.column_dimensions[c].width = 14

def export_report():
    print("📈 正在生成最终报表...")
    conn = engine.connect()
    
    latest_date = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1")).scalar()
    if not latest_date: return
    prev_date = conn.execute(text(f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{latest_date}'")).scalar()
    print(f"   日期: {latest_date}")

    # 1. 准备各部分数据
    d_curr = get_market_data(conn, latest_date)
    d_prev = get_market_data(conn, prev_date) if prev_date else {}
    
    # 行业资金 (用 Stock_Basic 清洗版)
    df_hy = get_block_stats(conn, latest_date, 'tdx_industries')
    # 题材资金 (用 通达信 清洗版)
    df_gn = get_block_stats(conn, latest_date, 'tdx_concepts')
    
    # 个股详情
    print("   正在匹配个股详情...")
    sql_today = f"""
    SELECT dp.ts_code, sb.name, dp.limit_times, dp.amount 
    FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code 
    WHERE dp.trade_date='{latest_date}' AND dp.limit_times>=1
    """
    df_today = pd.read_sql(sql_today, conn)
    
    # 映射字典
    if not df_today.empty:
        codes = "'" + "','".join(df_today['ts_code']) + "'"
        # 行业映射 (1对1)
        hy_map = pd.read_sql(f"SELECT ts_code, block_name FROM tdx_industries WHERE ts_code IN ({codes})", conn)
        dict_hy = hy_map.set_index('ts_code')['block_name'].to_dict()
        
        # 概念映射 (1对多)
        gn_map = pd.read_sql(f"SELECT ts_code, block_name FROM tdx_concepts WHERE ts_code IN ({codes})", conn)
        # 聚合相同代码的多个概念
        dict_gn = gn_map.groupby('ts_code')['block_name'].apply(lambda x: ','.join(set(x))).to_dict()
    else:
        dict_hy, dict_gn = {}, {}

    df_board = pd.DataFrame()
    df_board['代码'] = df_today['ts_code']
    df_board['名称'] = df_today['name']
    df_board['封单(万)'] = (df_today['amount']/10).astype(int)
    df_board['连板'] = df_today['limit_times']
    df_board['行业(申万)'] = df_today['ts_code'].map(dict_hy).fillna('')
    df_board['题材(通达信)'] = df_today['ts_code'].map(dict_gn).fillna('')
    df_board.sort_values(by='连板', ascending=False, inplace=True)

    # 2. 写入
    filename = f"复盘_{latest_date}_最终修复版.xlsx"
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        wb = writer.book
        ws_ov = wb.create_sheet("总览")
        create_overview_sheet(ws_ov, d_curr, d_prev, str(latest_date))
        
        df_hy.to_excel(writer, sheet_name='行业资金', index=False)
        df_gn.to_excel(writer, sheet_name='题材资金', index=False)
        df_board.to_excel(writer, sheet_name='个股详情', index=False)
        
        # 美化表格
        for sname in ['行业资金', '题材资金', '个股详情']:
            ws = writer.sheets[sname]
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = 16
            for row in ws.iter_rows():
                for cell in row:
                    cell.border = BORDER_THIN
                    if cell.row==1: 
                        cell.fill = FILL_HEADER
                        cell.font = FONT_HEADER
                    # 资金列红绿
                    if isinstance(cell.value, (int, float)) and cell.value!=0 and cell.row > 1 and cell.column > 3:
                        cell.font = FONT_RED if cell.value>0 else FONT_GREEN
                        
    print(f"✅ 生成完毕: {filename}")
    print("   提示：行业资金页现在显示申万行业，题材资金页显示通达信概念，且已剔除数字乱码。")

if __name__ == '__main__':
    rebuild_data_sources() # 1. 重构表
    export_report()        # 2. 生成表
