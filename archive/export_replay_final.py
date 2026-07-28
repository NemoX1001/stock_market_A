import pandas as pd
from sqlalchemy import create_engine, text
import datetime
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side

# --- 数据库配置 ---
# 替换你的密码
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def get_market_data(conn, date):
    """获取总览页所需的所有数据"""
    data = {}
    
    # 1. 指数数据 (上证及其他)
    sql_idx = f"SELECT ts_code, close, pct_chg, amount, open FROM index_daily WHERE trade_date = '{date}'"
    df_idx = pd.read_sql(sql_idx, conn)
    
    if not df_idx.empty:
        # 上证
        sh = df_idx[df_idx['ts_code'] == '000001.SH']
        if not sh.empty:
            data['sh_close'] = sh.iloc[0]['close']
            data['sh_change'] = sh.iloc[0]['close'] - sh.iloc[0]['open']
            data['sh_pct'] = sh.iloc[0]['pct_chg'] / 100
            data['sh_amt'] = sh.iloc[0]['amount'] / 100000 # 亿
        
        # 其他指数涨跌幅
        def get_pct(code):
            r = df_idx[df_idx['ts_code'] == code]
            return r.iloc[0]['pct_chg']/100 if not r.empty else 0
            
        data['sz_pct'] = get_pct('399001.SZ')
        data['cy_pct'] = get_pct('399006.SZ')
        data['kc_pct'] = get_pct('000688.SH')
        data['bz_pct'] = get_pct('899050.BJ')

    # 2. 情绪数据 (涨跌家数)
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
    """计算题材资金 Sheet 数据"""
    print(f"📊 计算题材资金 ({date})...")
    
    # 基础数据 + 资金流
    # 注意：这里关联了 stock_moneyflow，如果没有数据会自动处理为0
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

    # 获取资金流 (当日)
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

    # 获取5日数据 (资金+涨幅)
    try:
        dates = pd.read_sql(f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{date}' ORDER BY trade_date DESC LIMIT 5", conn)
        dates_tuple = tuple(dates['trade_date'].tolist())
        if dates_tuple:
            dates_str = str(dates_tuple)
            # 5日资金
            sql_f5 = f"SELECT sb.industry, SUM(mf.net_mf_amount) as flow5 FROM stock_moneyflow mf JOIN stock_basic sb ON mf.ts_code=sb.ts_code WHERE mf.trade_date IN {dates_str} GROUP BY sb.industry"
            df_f5 = pd.read_sql(sql_f5, conn)
            df = pd.merge(df, df_f5, on='industry', how='left')
            # 5日涨幅
            sql_c5 = f"SELECT sb.industry, AVG(dp.pct_chg)*5 as chg5 FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code WHERE dp.trade_date IN {dates_str} GROUP BY sb.industry"
            df_c5 = pd.read_sql(sql_c5, conn)
            df = pd.merge(df, df_c5, on='industry', how='left')
    except:
        pass

    df.fillna(0, inplace=True)
    
    # 格式化
    df_out = pd.DataFrame()
    df_out['板块名称'] = df['industry']
    df_out['涨停家数'] = df['count_limit']
    df_out['最高板'] = df['max_height']
    df_out['封单(万)'] = (df['total_limit_amount'] / 10).astype(int)
    df_out['当日净流入(亿)'] = (df['net_flow'] / 10000).round(2)
    df_out['5日净流入(亿)'] = (df['flow5'] / 10000).round(2)
    df_out['5日涨幅(%)'] = df['chg5'].round(2)
    
    return df_out.sort_values(by=['涨停家数', '当日净流入(亿)'], ascending=[False, False])

def export_replay_final():
    print("🚀 正在生成最终版复盘表 (Match Uploaded Format)...")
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

    # 3. 构建 Sheet 1: 总览 (精简版结构)
    # 辅助：对比格式化
    def fmt_cmp(key):
        curr = d_curr.get(key, 0)
        prev = d_prev.get(key, '-')
        return f"{curr}/{prev}"
        
    sh_amt = d_curr.get('sh_amt', 0)
    prev_amt = d_prev.get('sh_amt', 0)
    amt_diff = sh_amt - prev_amt if prev_amt else 0
    
    overview_rows = [
        ['日期', f"{latest_date}", None, None, None, None, None],
        ['指数', '上证指数', '收盘点数', '涨跌点数', '涨跌幅度', '成交量（亿）', '增减额（亿）'],
        [None, None, d_curr.get('sh_close',''), d_curr.get('sh_change',''), d_curr.get('sh_pct',''), round(sh_amt, 2), round(amt_diff, 2)],
        [None, '其他指数涨跌幅', '全a等权', '深证', '创业', '科创50', '北证50'],
        [None, None, d_curr.get('avg_chg',''), d_curr.get('sz_pct',''), d_curr.get('cy_pct',''), d_curr.get('kc_pct',''), d_curr.get('bz_pct','')],
        ['情绪', '收盘情况', '涨停/昨', '跌停/昨', '炸板/昨', '红盘/昨', '绿盘/昨'],
        [None, None, fmt_cmp('limit_up'), fmt_cmp('limit_down'), '', fmt_cmp('up'), fmt_cmp('down')]
    ]
    df_overview = pd.DataFrame(overview_rows)

    # 4. 构建 Sheet 2: 题材资金
    df_theme = get_sector_analysis(conn, latest_date)

    # 5. 构建 Sheet 3: 板块分析 (个股详情)
    print("📈 生成板块分析...")
    # 获取5天板数
    lookback = (pd.to_datetime(latest_date) - pd.Timedelta(days=15)).strftime('%Y%m%d')
    sql_board = f"SELECT dp.ts_code, dp.trade_date, dp.limit_times, dp.is_limit FROM daily_price dp WHERE dp.trade_date >= '{lookback}'"
    df_raw = pd.read_sql(sql_board, conn)
    dates_5 = sorted(df_raw['trade_date'].unique(), reverse=True)[:5]
    df_5d = df_raw[df_raw['trade_date'].isin(dates_5)]
    cnts = df_5d[df_5d['is_limit']==True].groupby('ts_code').size()
    
    # 当日涨停详情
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

    # 6. 写入 Excel
    filename = f"复盘_{latest_date}_最终版.xlsx"
    print(f"💾 写入文件: {filename}")
    
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        df_overview.to_excel(writer, sheet_name='总览', header=False, index=False)
        df_theme.to_excel(writer, sheet_name='题材资金', index=False)
        df_board.to_excel(writer, sheet_name='板块分析', index=False)
        
        # 简单美化总览
        ws = writer.sheets['总览']
        # 百分比格式: C3(上证), C5~G5(其他)
        ws['E3'].number_format = '0.00%'
        for cell in ws['C5':'G5'][0]:
            cell.number_format = '0.00%'

    print("✅ 完成！格式已对齐。")

if __name__ == '__main__':
    export_replay_final()
