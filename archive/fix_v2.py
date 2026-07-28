import pandas as pd
from mootdx.quotes import Quotes
from sqlalchemy import create_engine, text
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
import re
import datetime
import time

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

def clean_str(s):
    """【核心修复】清洗字符串中的 NUL (\x00) 和多余空格"""
    if not isinstance(s, str):
        return str(s)
    # 替换 NUL 字符，去除首尾空格
    return s.replace('\x00', '').strip()

# ==========================================
# 模块 1: 自动更新指数 (增加容错)
# ==========================================
def sync_indices():
    print("🔄 [1/3] 正在更新大盘指数数据...")
    try:
        client = Quotes.factory(market='std') # 尝试连接
    except:
        print("   ⚠️ 无法连接通达信服务器，跳过指数更新")
        return

    indices_map = [
        ('999999', 1, '000001.SH'), 
        ('399001', 0, '399001.SZ'),
        ('399006', 0, '399006.SZ'),
        ('000688', 1, '000688.SH') 
    ]
    
    all_data = []
    for tdx_code, market, db_code in indices_map:
        try:
            # 尝试获取数据
            df = client.bars(symbol=tdx_code, category=9, offset=0, count=100, market=market)
            if df is not None and not df.empty:
                df['trade_date'] = df['year'].astype(str) + df['month'].astype(str).str.zfill(2) + df['day'].astype(str).str.zfill(2)
                df['ts_code'] = db_code
                df['pct_chg'] = (df['close'] - df['pre_close']) / df['pre_close'] * 100
                all_data.append(df[['trade_date', 'ts_code', 'open', 'close', 'high', 'low', 'vol', 'amount', 'pct_chg']])
        except Exception as e:
            print(f"   ⚠️ 获取指数 {db_code} 失败: {e}")
            continue
    
    if all_data:
        try:
            df_final = pd.concat(all_data)
            min_date = df_final['trade_date'].min()
            with engine.begin() as conn:
                conn.execute(text(f"DELETE FROM index_daily WHERE trade_date >= '{min_date}'"))
            df_final.to_sql('index_daily', engine, if_exists='append', index=False)
            print(f"   ✅ 指数数据已更新 (覆盖至 {df_final['trade_date'].max()})")
        except Exception as e:
            print(f"   ⚠️ 写入指数数据库失败: {e}")
    else:
        print("   ⚠️ 未获取到指数数据，将使用历史数据生成报表")

# ==========================================
# 模块 2: 自动修复板块 (修复 NUL 报错)
# ==========================================
def process_block_data(df, table_name):
    """通用清洗入库函数"""
    if df.empty: return
    
    rows = []
    for _, row in df.iterrows():
        raw_code = str(row['code'])
        if not re.match(r'^[03468]\d{5}$', raw_code): continue
        
        ts_code = format_code(raw_code)
        # 【关键修复】在此处清洗 blockname
        block_name = clean_str(row['blockname'])
        
        # 过滤无效名称
        if len(block_name) < 2: continue
        
        if ts_code: 
            rows.append({'ts_code': ts_code, 'block_name': block_name})
    
    if not rows: return

    df_clean = pd.DataFrame(rows).drop_duplicates()
    
    # 写入数据库
    try:
        df_clean.to_sql(table_name, engine, if_exists='replace', index=False)
        print(f"   ✅ {table_name} 更新成功: {len(df_clean)} 条记录")
    except Exception as e:
        print(f"   ❌ {table_name} 写入失败: {e}")

def sync_blocks():
    print("🔄 [2/3] 正在全量同步通达信板块...")
    try:
        client = Quotes.factory(market='std')
    except:
        print("   ⚠️ 连接失败，无法更新板块数据，将使用旧数据")
        return

    # 1. 行业
    try:
        df_hy = client.block(symbol='', block_type='hy')
        process_block_data(df_hy, 'tdx_industries')
    except Exception as e:
        print(f"   ⚠️ 行业数据下载失败: {e}")

    # 2. 概念
    try:
        df_gn = client.block(symbol='', block_type='gn')
        process_block_data(df_gn, 'tdx_concepts')
    except Exception as e:
        print(f"   ⚠️ 概念数据下载失败: {e}")
        
    # 重建索引
    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tdx_hy_c ON tdx_industries (ts_code)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tdx_gn_c ON tdx_concepts (ts_code)"))

# ==========================================
# 模块 3: 生成报表
# ==========================================
def get_market_data(conn, date):
    data = {}
    # 指数 (如果指数没更新，这里可能查不到当天的，但代码不会崩)
    df_idx = pd.read_sql(f"SELECT * FROM index_daily WHERE trade_date='{date}'", conn)
    if not df_idx.empty:
        sh = df_idx[df_idx['ts_code']=='000001.SH']
        if not sh.empty:
            data['sh_close'] = sh.iloc[0]['close']
            change = sh.iloc[0]['close'] - sh.iloc[0]['pre_close'] if 'pre_close' in sh.columns else (sh.iloc[0]['close'] - sh.iloc[0]['open'])
            data['sh_change'] = change
            data['sh_pct'] = sh.iloc[0]['pct_chg']/100
            amt = sh.iloc[0]['amount']
            # 自动判断单位：如果很大说明是元，很小说明是千元/万元
            if amt > 10000000000: # 100亿以上，通常是元
                data['sh_amt'] = amt / 100000000
            elif amt > 10000000: # 千元
                data['sh_amt'] = amt / 100000
            else: # 可能是亿元
                data['sh_amt'] = amt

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
    # 检查表是否存在
    try:
        conn.execute(text(f"SELECT 1 FROM {table_name} LIMIT 1"))
    except:
        return pd.DataFrame() # 表不存在直接返回空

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
                
            if (r_idx==7 and c_idx==5) or (r_idx==9 and 4<=c_idx<=8):
                cell.number_format = '0.00%'
    
    ws.column_dimensions['B'].width = 16
    for c in ['C','D','E','F','G']: ws.column_dimensions[c].width = 14

def export_final():
    print("📈 [3/3] 正在生成 Excel...")
    conn = engine.connect()
    try:
        latest_date = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1")).scalar()
        if not latest_date: 
            print("⚠️ 数据库中没有涨停数据，无法生成。")
            return
        
        prev_date = conn.execute(text(f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{latest_date}'")).scalar()
        print(f"   目标日期: {latest_date}")

        d_curr = get_market_data(conn, latest_date)
        d_prev = get_market_data(conn, prev_date) if prev_date else {}

        df_hy = get_block_data(conn, latest_date, 'tdx_industries')
        df_gn = get_block_data(conn, latest_date, 'tdx_concepts')

        sql_today = f"""
        SELECT dp.ts_code, sb.name, dp.limit_times, dp.amount 
        FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code 
        WHERE dp.trade_date='{latest_date}' AND dp.limit_times>=1
        """
        df_today = pd.read_sql(sql_today, conn)
        
        hy_map, gn_map = {}, {}
        if not df_today.empty:
            codes = "'" + "','".join(df_today['ts_code']) + "'"
            # 安全读取映射
            try:
                df_hy_map = pd.read_sql(f"SELECT ts_code, block_name FROM tdx_industries WHERE ts_code IN ({codes})", conn)
                hy_map = df_hy_map.set_index('ts_code')['block_name'].to_dict()
            except: pass
            
            try:
                df_gn_map = pd.read_sql(f"SELECT ts_code, block_name FROM tdx_concepts WHERE ts_code IN ({codes})", conn)
                # 使用 clean_str 清洗聚合过程中的潜在问题
                gn_map = df_gn_map.groupby('ts_code')['block_name'].apply(lambda x: ','.join(set(x))).to_dict()
            except: pass

        df_board = pd.DataFrame()
        df_board['代码'] = df_today['ts_code']
        df_board['名称'] = df_today['name']
        df_board['封单(万)'] = (df_today['amount']/10).astype(int)
        df_board['连板'] = df_today['limit_times']
        df_board['行业(TDX)'] = df_today['ts_code'].map(hy_map).fillna('')
        df_board['概念(TDX)'] = df_today['ts_code'].map(gn_map).fillna('')
        df_board.sort_values(by='连板', ascending=False, inplace=True)

        filename = f"复盘_{latest_date}_修复完美版.xlsx"
        with pd.ExcelWriter(filename, engine='openpyxl') as writer:
            wb = writer.book
            ws = wb.create_sheet("总览")
            create_full_overview(ws, d_curr, d_prev, str(latest_date))
            
            df_hy.to_excel(writer, sheet_name='行业资金(TDX)', index=False)
            df_gn.to_excel(writer, sheet_name='题材资金(TDX)', index=False)
            df_board.to_excel(writer, sheet_name='个股详情', index=False)
            
            for sheet in ['行业资金(TDX)', '题材资金(TDX)', '个股详情']:
                ws = writer.sheets[sheet]
                for col in ws.columns:
                    ws.column_dimensions[col[0].column_letter].width = 16
                for row in ws.iter_rows():
                    for cell in row:
                        cell.border = BORDER_THIN
                        if cell.row==1: 
                            cell.fill=FILL_HEADER
                            cell.font=FONT_HEADER
                        if isinstance(cell.value, (int, float)) and cell.value!=0 and cell.row > 1 and cell.column > 3:
                            cell.font = FONT_RED if cell.value>0 else FONT_GREEN

        print(f"🎉 成功！请查看文件: {filename}")
        
    except Exception as e:
        print(f"❌ 生成报表时出错: {e}")
        import traceback
        traceback.print_exc()

if __name__ == '__main__':
    sync_indices() # 1. 更新指数
    sync_blocks()  # 2. 修复板块 (含NUL清洗)
    export_final() # 3. 导出
