import pandas as pd
from sqlalchemy import create_engine, text
import datetime
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

# --- 数据库配置 ---
# 密码预设为 123456
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def get_sector_analysis(conn, date):
    """
    计算板块(行业)维度的核心指标：
    1. 梯队(涨停家数, 最高板)
    2. 资金(当日净流入, 5日净流入)
    3. 涨幅(5日涨幅)
    """
    print(f"📊 正在计算题材/板块数据 ({date})...")
    
    # 1. 基础聚合：涨停数、封单(成交额替代)、最高板
    sql_basic = f"""
    SELECT 
        sb.industry,
        COUNT(dp.ts_code) as count_limit,  -- 涨停家数
        MAX(dp.limit_times) as max_height, -- 最高连板
        SUM(dp.amount) as total_limit_amount -- 涨停股总成交(千元)
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1
    GROUP BY sb.industry
    """
    df_sector = pd.read_sql(sql_basic, conn)
    
    if df_sector.empty:
        return pd.DataFrame()

    # 2. 资金流向聚合 (当日)
    # 尝试查询 stock_moneyflow，如果表为空或不存在则跳过
    try:
        sql_flow = f"""
        SELECT 
            sb.industry,
            SUM(mf.net_mf_amount) as net_flow_today -- 当日净流入(万元)
        FROM stock_moneyflow mf
        JOIN stock_basic sb ON mf.ts_code = sb.ts_code
        WHERE mf.trade_date = '{date}'
        GROUP BY sb.industry
        """
        df_flow = pd.read_sql(sql_flow, conn)
        # 合并到主表
        df_sector = pd.merge(df_sector, df_flow, on='industry', how='left')
    except Exception as e:
        print("⚠️ 无法获取当日资金流 (stock_moneyflow 表可能为空):", e)
        df_sector['net_flow_today'] = 0

    # 3. 资金流向聚合 (5日累积) & 涨幅聚合 (5日)
    start_date = (pd.to_datetime(date) - pd.Timedelta(days=10)).strftime('%Y%m%d') # 往前多取点确保覆盖5交易日
    try:
        # 获取最近5个交易日日期
        dates_df = pd.read_sql(f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{date}' ORDER BY trade_date DESC LIMIT 5", conn)
        recent_5_dates = tuple(dates_df['trade_date'].tolist())
        
        if recent_5_dates:
            dates_str = str(recent_5_dates) # 转为 SQL tuple 格式 ('20230101', '...')
            
            # 5日资金流
            sql_flow_5 = f"""
            SELECT sb.industry, SUM(mf.net_mf_amount) as net_flow_5d
            FROM stock_moneyflow mf JOIN stock_basic sb ON mf.ts_code = sb.ts_code
            WHERE mf.trade_date IN {dates_str}
            GROUP BY sb.industry
            """
            df_flow_5 = pd.read_sql(sql_flow_5, conn)
            df_sector = pd.merge(df_sector, df_flow_5, on='industry', how='left')

            # 5日涨幅 (板块内个股涨幅平均值的累积，近似表达)
            sql_chg_5 = f"""
            SELECT sb.industry, AVG(dp.pct_chg) * 5 as pct_chg_5d
            FROM daily_price dp JOIN stock_basic sb ON dp.ts_code = sb.ts_code
            WHERE dp.trade_date IN {dates_str}
            GROUP BY sb.industry
            """
            df_chg_5 = pd.read_sql(sql_chg_5, conn)
            df_sector = pd.merge(df_sector, df_chg_5, on='industry', how='left')
            
    except Exception as e:
        print("⚠️ 无法计算5日数据:", e)
        
    # 4. 清洗与格式化
    df_sector.fillna(0, inplace=True)
    
    # 单位换算
    # total_limit_amount (千元) -> (万元)
    df_sector['封单(万)'] = (df_sector['total_limit_amount'] / 10).astype(int)
    
    # net_flow (万元) -> (亿元)
    df_sector['净流入(亿)'] = (df_sector['net_flow_today'] / 10000).round(2)
    df_sector['5日净流入(亿)'] = (df_sector['net_flow_5d'] / 10000).round(2)
    
    df_sector['5日涨幅(%)'] = df_sector['pct_chg_5d'].round(2)

    # 5. 构造最终输出表
    # 列: 板块名称, 涨停家数, 最高连板, 封单(万), 净流入(亿), 5日净流入(亿), 5日涨幅(%)
    output_cols = ['industry', 'count_limit', 'max_height', '封单(万)', '净流入(亿)', '5日净流入(亿)', '5日涨幅(%)']
    df_final = df_sector[output_cols].copy()
    
    df_final.columns = ['板块名称', '涨停家数', '最高板', '封单(万)', '当日净流入(亿)', '5日净流入(亿)', '5日涨幅(%)']
    
    # 排序：优先按涨停家数(热度)，其次按净流入(真金白银)
    df_final.sort_values(by=['涨停家数', '当日净流入(亿)'], ascending=[False, False], inplace=True)
    
    return df_final

# --- (以下是复用之前的逻辑，为了完整性我合并在了一起) ---

def get_market_overview(conn, date):
    """获取当日大盘指数数据"""
    sql = f"SELECT ts_code, close, pct_chg, amount, open FROM index_daily WHERE trade_date = '{date}'"
    df = pd.read_sql(sql, conn)
    stats = {}
    if df.empty: return stats
    
    def extract(code):
        row = df[df['ts_code'] == code]
        return row.iloc[0] if not row.empty else None

    sh = extract('000001.SH')
    if sh is not None:
        stats['sh_close'] = sh['close']
        stats['sh_chg_val'] = sh['close'] - sh['open']
        stats['sh_chg_pct'] = sh['pct_chg']/100
        stats['sh_amount'] = sh['amount']/100000 # 亿
        
    for c, k in [('399001.SZ','sz'), ('399006.SZ','cy'), ('000688.SH','kc'), ('899050.BJ','bz')]:
        r = extract(c)
        stats[f'{k}_pct'] = r['pct_chg']/100 if r is not None else 0
    return stats

def get_sentiment(conn, date):
    sql = f"SELECT pct_chg, limit_times, amount FROM daily_price WHERE trade_date = '{date}'"
    df = pd.read_sql(sql, conn)
    stats = {}
    if df.empty: return stats
    stats['limit_up'] = len(df[df['limit_times']>=1])
    stats['limit_down'] = len(df[df['pct_chg']<=-9.0])
    stats['up'] = len(df[df['pct_chg']>0])
    stats['down'] = len(df[df['pct_chg']<0])
    stats['avg_chg'] = df['pct_chg'].mean()/100
    return stats

def export_replay_pro():
    print("🚀 正在生成 Pro 版复盘表 (含题材资金流)...")
    conn = engine.connect()
    
    # 1. 确定日期
    res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE limit_times >= 1"))
    latest_date = res.scalar()
    if not latest_date: return
    
    res_prev = conn.execute(text(f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{latest_date}'"))
    prev_date = res_prev.scalar()
    
    print(f"📅 日期: {latest_date}")

    # 2. 获取各部分数据
    idx_today = get_market_overview(conn, latest_date)
    idx_prev = get_market_overview(conn, prev_date)
    sent_today = get_sentiment(conn, latest_date)
    sent_prev = get_sentiment(conn, prev_date) if prev_date else {}

    # 3. 生成 Sheet 3: 题材资金 (New!)
    df_sector = get_sector_analysis(conn, latest_date)

    # 4. 生成 Sheet 2: 板块分析 (Old)
    lookback = (pd.to_datetime(latest_date) - pd.Timedelta(days=15)).strftime('%Y%m%d')
    sql_board = f"""
    SELECT dp.ts_code, sb.name, sb.industry, dp.limit_times, dp.amount, dp.trade_date, dp.is_limit
    FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code
    WHERE dp.trade_date >= '{lookback}'
    """
    df_raw = pd.read_sql(sql_board, conn)
    
    # 计算5天板
    dates_desc = sorted(df_raw['trade_date'].unique(), reverse=True)[:5]
    df_5d = df_raw[df_raw['trade_date'].isin(dates_desc)]
    cnts = df_5d[df_5d['is_limit']==True].groupby('ts_code').size()
    
    df_today_limit = df_raw[(df_raw['trade_date']==latest_date) & (df_raw['limit_times']>=1)].copy()
    df_export_board = pd.DataFrame()
    df_export_board['股票代码'] = df_today_limit['ts_code']
    df_export_board['股票名称'] = df_today_limit['name']
    df_export_board['封单(万)'] = (df_today_limit['amount']/10).astype(int)
    df_export_board['首次封板时间'] = ""
    df_export_board['最后封板时间'] = ""
    df_export_board['打开次数'] = ""
    df_export_board['连续涨停天数'] = df_today_limit['limit_times']
    df_export_board['5天内涨停次数'] = df_today_limit['ts_code'].map(cnts).fillna(0).astype(int)
    df_export_board['行业板块'] = df_today_limit['industry']
    df_export_board['概念板块'] = ""
    df_export_board.sort_values(by=['连续涨停天数', '5天内涨停次数'], ascending=[False, False], inplace=True)

    # 5. 生成 Sheet 1: 总览 (Old)
    def fmt(k): return f"{sent_today.get(k,0)}/{sent_prev.get(k,'-')}"
    
    sh_amt = idx_today.get('sh_amount', 0)
    amt_diff = sh_amt - idx_prev.get('sh_amount', 0) if idx_prev else ''

    overview_data = [
        ['日期', f"{latest_date}", None, None, None, None, None, None, None, None, None],
        ['指数', '收盘情况', '压力位', '日k', None, '支撑位', '日k', None, '上证走势及预期', None, None],
        [None, None, None, None, None, None, None, None, '昨日预案（上/下）', '预案（压力/支撑）', '今日开点数'],
        [None, None, None, '周k', None, None, '周k', None, None, None, None],
        [None, None, None, None, None, None, None, None, None, None, None],
        [None, None, '收盘点数', '涨跌点数', '涨跌幅度', '成交量（亿）', '增减额（亿）', '增减幅度', None, None, None],
        [None, '上证指数', idx_today.get('sh_close',''), idx_today.get('sh_chg_val',''), idx_today.get('sh_chg_pct',''), round(sh_amt,2), round(amt_diff,2) if amt_diff!='' else '', '', None, None, None],
        [None, None, '其他指数涨跌幅', '全a等权', '深证', '创业', '科创50', '北证50', None, None, None],
        [None, None, None, sent_today.get('avg_chg',''), idx_today.get('sz_pct',''), idx_today.get('cy_pct',''), idx_today.get('kc_pct',''), idx_today.get('bz_pct',''), None, None, None],
        [None, '次日预案', None, None, None, None, '预案修正', None, None, None, None],
        ['情绪', '集合竞价', '时间', '最大封单及题材', None, '多头/空头/情绪', None, None, '封单亿以上数', '前排题材', '竞价三一票'],
        [None, None, '09：15', None, None, None, None, None, None, None, None],
        [None, None, '09：25', None, None, None, None, None, None, None, None],
        [None, None, '15：00', None, None, None, None, None, None, None, None],
        [None, '收盘情况', '一字强度/昨', '涨停/昨', '跌停/昨', '炸板/昨', '红盘/昨', '绿盘/昨', '连板溢价/昨', '昨涨停一家/昨', '其他'],
        [None, None, None, fmt('limit_up'), fmt('limit_down'), '', fmt('up'), fmt('down'), None, None, None],
        [None, '今日情绪', None, None, None, '次日风标', None, None, '风标修正', None, None],
        ['题材', '今日热点', '板块及梯队', None, None, None, None, '逻辑以及预案', None, None, None]
    ]
    df_ov = pd.DataFrame(overview_data)

    # 6. 写入 Excel
    filename = f"复盘_{latest_date}_Pro版.xlsx"
    print(f"💾 写入文件: {filename}")
    
    with pd.ExcelWriter(filename, engine='openpyxl') as writer:
        df_ov.to_excel(writer, sheet_name='总览', header=False, index=False)
        df_export_board.to_excel(writer, sheet_name='板块分析', index=False)
        df_sector.to_excel(writer, sheet_name='题材资金', index=False)
        
        # 美化总览页百分比
        ws = writer.sheets['总览']
        for r, c in [(7,5), (9,4), (9,5), (9,6), (9,7), (9,8)]:
            ws.cell(row=r, column=c).number_format = '0.00%'

    print("✅ Pro 版复盘表生成完毕！")
    print("   包含 Sheet: [总览, 板块分析, 题材资金]")

if __name__ == '__main__':
    export_replay_pro()
