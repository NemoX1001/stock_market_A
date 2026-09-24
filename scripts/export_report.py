from business_rules import at_price_limit, limit_sql
import pandas as pd
import numpy as np
import os
import sys
from sqlalchemy import create_engine, text, inspect
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.utils import get_column_letter
from openpyxl.chart import LineChart, BarChart, Reference, Series

# =========================================================
# 0. 配置与常量
# =========================================================
from runtime import get_engine, validate_trade_date
from report_quality import missing_daily_sources, source_gap_warning

engine = get_engine()

# [核心心法] 父级题材聚合字典 (模糊匹配版)
THEME_AGGREGATION = {
    '🛡️ 国防军工': ['军工', '国防', '卫星', '大飞机', '无人机', '航天', '航空', '船舶', '军民', '航母', '通航', '低空', '北斗', '商业航天'],
    '⚡ 新能源/光伏': ['新能源', '光伏', 'HJT', 'TOPCON', '钙钛矿', '储能', '绿电', '风能', '虚拟电厂', '电池', '电气设备', '电源设备', '光伏设备'],
    '🚗 汽车产业链': ['汽车', '特斯拉', '锂电', '固态', '无人驾驶', '华为汽车', '一体化', '飞行汽车', '智能驾驶', '汽配', '整车', '胎'],
    '🤖 人工智能': ['人工', 'AI', 'GPT', '算力', 'CPO', '英伟达', '数据', '信创', '国资云', '智慧', '大模型', '软件服务', '通信设备', '半导体', '元器件', 'IT设备'],
    '💊 医药医疗': ['医药', '医疗', '减肥', '创新药', 'CRO', '中药', '新冠', '器械', '辅助生殖', '生物', '化学制药', '生物制品']
}

# [全域] 垃圾题材黑名单
GLOBAL_IGNORE_CONCEPTS = [
    '融资', '融券', '深股通', '沪股通', '标普', '富时', 'MSCI', 'HS300', 
    '证金', '央视', '同花顺', '大盘', '中盘', '小盘', '高价', '低价', '百元', 
    '参股', '预盈', '预增', '指数', '上证', '创业', '中证', 
    'AB股', 'AH股', '含H', '含B', 'QFII', '基金', '社保', '债转股',
    '深圳特区', '广东板块', '江苏板块', '浙江板块', '北京板块', '山东板块', '安徽板块'
]

# 样式定义
FONT_TITLE_BIG = Font(name='微软雅黑', size=18, bold=True, color='333333') 
FONT_SUBTITLE = Font(name='微软雅黑', size=12, bold=True, color='555555')
FONT_HEADER = Font(name='微软雅黑', size=10, bold=True, color='FFFFFF')
FONT_DATA = Font(name='Consolas', size=10)
FONT_DATA_BOLD = Font(name='Consolas', size=10, bold=True)
FONT_RED = Font(name='Consolas', size=10, color='C00000', bold=True)
FONT_GREEN = Font(name='Consolas', size=10, color='008000', bold=True)
FONT_PURPLE = Font(name='Consolas', size=10, color='7030A0', bold=True)
FONT_GOLD = Font(name='Consolas', size=10, color='FFC000', bold=True)
FONT_BLUE = Font(name='Consolas', size=10, color='0070C0', bold=True) 

BORDER_THIN = Border(left=Side(style='thin', color='D9D9D9'), right=Side(style='thin', color='D9D9D9'), top=Side(style='thin', color='D9D9D9'), bottom=Side(style='thin', color='D9D9D9'))
FILL_LIGHT_GRAY = PatternFill(start_color='F8F9FA', end_color='F8F9FA', fill_type='solid')
FILL_WARN = PatternFill(start_color='FFF2CC', end_color='FFF2CC', fill_type='solid')
FILL_HEADER_10 = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid') 
FILL_HEADER_20 = PatternFill(start_color='ED7D31', end_color='ED7D31', fill_type='solid') 
FILL_HEADER_30 = PatternFill(start_color='C00000', end_color='C00000', fill_type='solid') 
FILL_HEADER_ACC = PatternFill(start_color='7030A0', end_color='7030A0', fill_type='solid') 
FILL_HEADER_FORCE = PatternFill(start_color='C00000', end_color='C00000', fill_type='solid') 

FMT_PCT = '0.00%'
FMT_AMT = '#,##0.0'
FMT_NUM = '#,##0.00'

# =========================================================
# 1. 辅助函数
# =========================================================

def style_range(ws, cell_range, font=FONT_DATA, align='center', border=True):
    for row in ws[cell_range]:
        for cell in row:
            cell.font = font; cell.alignment = Alignment(horizontal=align, vertical='center')
            if border: cell.border = BORDER_THIN

def deduplicate_codes(ts_codes):
    """Remove repeated stock codes while preserving their first-seen order."""
    return list(dict.fromkeys(ts_codes))

def get_board_type(ts_code):
    if ts_code.endswith('.BJ'): return 30
    elif ts_code.startswith('30') or ts_code.startswith('68'): return 20
    else: return 10

def tag_broker(name):
    if not name: return ""
    name_clean = name.replace("证券股份有限公司", "").replace("证券有限责任公司", "").replace("证券营业部", "").strip()
    
    tags = []
    
    # 1. 机构与量化 (🤖)
    if '机构专用' in name_clean: 
        tags.append("🤖") # 机构
    elif any(k in name_clean for k in ['总部', '分公司', '交易单元', '沪股通', '深股通', '中金', '高盛', 'UBS', '摩根']): 
        tags.append("🤖") # 量化
    
    # 2. 散户大本营 (⚠️)
    elif '拉萨' in name_clean: 
        tags.append("⚠️")
    
    # 3. 顶级游资 (★) - 您的核心关注
    elif any(k in name_clean for k in [
        '中信西安朱雀', '方新侠', 
        '国泰君安上海江苏', '章盟主', 
        '华泰北京东三环', '呼家楼',
        '国泰君安上海分', '养家',
        '中信上海溧阳', '孙哥', '六一中路'
    ]): 
        tags.append("★")
    
    # 4. 砸盘王 (💀) - 新增优化
    elif any(k in name_clean for k in ['上塘路', '体育馆', '湖里大道']): 
        tags.append("💀")
    
    return "".join(tags)

def is_garbage_concept(name):
    if not isinstance(name, str): return True
    for kw in GLOBAL_IGNORE_CONCEPTS:
        if kw in name: return True
    return False

def match_main_theme(concepts_str, industry_str):
    search_text = str(concepts_str) + " " + str(industry_str)
    matched = set()
    for parent, keywords in THEME_AGGREGATION.items():
        for kw in keywords:
            if kw in search_text:
                matched.add(parent)
                break
    return " | ".join(sorted(matched)) if matched else ""

# =========================================================
# 2. 数据获取逻辑
# =========================================================

def get_latest_date(conn):
    try:
        sql = "SELECT MAX(trade_date) FROM daily_price WHERE up_limit IS NOT NULL"
        d = conn.execute(text(sql)).scalar()
        return d if d else '20250101', True
    except: return '20250101', False

def get_fundamental_data(conn, date, ts_codes):
    """
    [V13.7 新增] 基本面数据透视
    获取 PE(TTM), 流通市值(亿), ROE, 净利增速
    """
    if not ts_codes: return pd.DataFrame()
    ts_codes = deduplicate_codes(ts_codes)
    codes_str = "','" .join(ts_codes)
    
    # 1. 估值 (daily_basic: circ_mv单位是万元 -> 除以10000转亿)
    sql_val = f"""
    SELECT ts_code, circ_mv/10000 as circ_mv_val, pe_ttm 
    FROM daily_basic 
    WHERE trade_date = '{date}' AND ts_code IN ('{codes_str}')
    """
    try: df_val = pd.read_sql(text(sql_val), conn)
    except: df_val = pd.DataFrame(columns=['ts_code', 'circ_mv_val', 'pe_ttm'])

    # 2. 财务 (fina_indicator)
    # 取最新一期财报
    sql_fina = f"""
    SELECT DISTINCT ON (ts_code) ts_code, roe, gross_margin, netprofit_yoy 
    FROM fina_indicator 
    WHERE ts_code IN ('{codes_str}')
      AND COALESCE(ann_date, end_date) <= '{date}'
    ORDER BY ts_code, end_date DESC, ann_date DESC
    """
    try: df_fina = pd.read_sql(text(sql_fina), conn)
    except: df_fina = pd.DataFrame(columns=['ts_code', 'roe', 'gross_margin', 'netprofit_yoy'])
    
    df_res = pd.DataFrame({'ts_code': ts_codes})
    if not df_val.empty: df_res = pd.merge(df_res, df_val, on='ts_code', how='left')
    if not df_fina.empty: df_res = pd.merge(df_res, df_fina, on='ts_code', how='left')
    
    return df_res.fillna(0)

def get_market_indices(conn, date):
    target_indices = {'399001.SZ': '深证成指', '399006.SZ': '创业板指', '000688.SH': '科创50', '899050.BJ': '北证50'}
    codes_str = "','" .join(target_indices.keys())
    sql_idx = f"SELECT ts_code, close, pct_chg, amount FROM index_daily WHERE trade_date = '{date}' AND ts_code IN ('{codes_str}')"
    try: df_idx = pd.read_sql(sql_idx, conn)
    except: df_idx = pd.DataFrame()
    sql_all = f"SELECT AVG(pct_chg), SUM(amount) FROM daily_price WHERE trade_date = '{date}'"
    try: res_all = conn.execute(text(sql_all)).fetchone()
    except: res_all = [0, 0]
    avg_pct = res_all[0] if res_all and res_all[0] else 0.0
    
    # [修正] 指数amount单位也是千元 -> 除以100000转亿
    total_amt = res_all[1] if res_all and res_all[1] else 0.0
    result = []
    result.append({'指数': '全A平均', '点位': 0, '涨幅': avg_pct / 100, '成交(亿)': total_amt / 100000})
    
    for code in ['399001.SZ', '399006.SZ', '000688.SH', '899050.BJ']:
        row = df_idx[df_idx['ts_code'] == code] if not df_idx.empty else pd.DataFrame()
        if not row.empty:
            result.append({'指数': target_indices[code], '点位': row.iloc[0]['close'], '涨幅': row.iloc[0]['pct_chg'] / 100, '成交(亿)': row.iloc[0]['amount'] / 100000})
        else:
            result.append({'指数': target_indices.get(code,'-'), '点位':0, '涨幅':0, '成交(亿)':0})
    return pd.DataFrame(result)

def get_market_trend_5d(conn, end_date):
    print(f"   📊 正在计算大盘5日趋势...")
    dates_df = pd.read_sql(f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{end_date}' ORDER BY trade_date DESC LIMIT 5", conn)
    if dates_df.empty: return pd.DataFrame()
    dates = sorted(dates_df['trade_date'].tolist())
    dates_str = str(tuple(dates))
    
    target_indices = {'000001.SH': '上证指数', '399001.SZ': '深证成指', '399006.SZ': '创业板指', '000688.SH': '科创50', '899050.BJ': '北证50'}
    codes_str = "','" .join(target_indices.keys())
    
    sql_idx = f"SELECT trade_date, ts_code, pct_chg FROM index_daily WHERE ts_code IN ('{codes_str}') AND trade_date IN {dates_str}"
    try: df_idx = pd.read_sql(text(sql_idx), conn)
    except: df_idx = pd.DataFrame()
    if not df_idx.empty: df_idx['name'] = df_idx['ts_code'].map(target_indices)
    
    sql_all = f"SELECT trade_date, AVG(pct_chg) as pct_chg FROM daily_price WHERE trade_date IN {dates_str} GROUP BY trade_date"
    try: df_all = pd.read_sql(text(sql_all), conn)
    except: df_all = pd.DataFrame()
    if not df_all.empty: df_all['name'] = '全A平均'; df_all['ts_code'] = 'ALL'
    
    df_final = pd.concat([df_all, df_idx], ignore_index=True)
    if df_final.empty: return pd.DataFrame()
    
    df_pivot = df_final.pivot(index='name', columns='trade_date', values='pct_chg')
    sort_order = ['全A平均', '上证指数', '深证成指', '创业板指', '科创50', '北证50']
    df_pivot = df_pivot.reindex(sort_order)
    
    new_columns = []
    for d in df_pivot.columns:
        s_d = str(d)
        if len(s_d) == 8: new_columns.append(f"{s_d[4:6]}-{s_d[6:]}")
        else: new_columns.append(s_d)
    df_pivot.columns = new_columns
    return df_pivot

def get_sentiment_pk(conn, today_date):
    prev_sql = f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{today_date}'"
    prev_date = conn.execute(text(prev_sql)).scalar()
    if not prev_date: return pd.DataFrame()
    data = []
    for d in [prev_date, today_date]:
        sql = f"""SELECT COUNT(CASE WHEN limit_times >= 1 THEN 1 END), COUNT(CASE WHEN {limit_sql('close', 'down_limit', down=True)} THEN 1 END), COUNT(CASE WHEN pct_chg > 0 THEN 1 END), COUNT(CASE WHEN pct_chg < 0 THEN 1 END) FROM daily_price WHERE trade_date = '{d}'"""
        res = conn.execute(text(sql)).fetchone()
        data.append({'日期': d, '涨停': res[0], '跌停': res[1], '红盘': res[2], '绿盘': res[3]})
    df = pd.DataFrame(data).set_index('日期').T
    df.columns = ['昨日', '今日']; df['变化'] = df['今日'] - df['昨日']
    return df

def get_index_anatomy(conn, date):
    """
    获取指数深度解剖数据 (修复百分比单位问题)
    """
    print(f"   🔬 正在执行指数深度解剖 ({date})...")
    sql = f"""
    SELECT dp.ts_code, sb.name, sb.industry, 
           dp.pct_chg, dp.close, dp.amount,
           db.circ_mv 
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    LEFT JOIN daily_basic db ON dp.ts_code = db.ts_code AND db.trade_date = '{date}'
    WHERE dp.trade_date = '{date}'
    AND db.circ_mv IS NOT NULL
    """
    try:
        df = pd.read_sql(text(sql), conn)
    except: return None
    if df.empty: return None

    # 1. 计算贡献度 (依然用原始 pct_chg 计算，保证相对大小正确)
    df['impact'] = df['pct_chg'] * df['circ_mv']

    res = {}
    
    # --- A. 市场体温 (修复：除以 100) ---
    res['median_chg'] = df['pct_chg'].median() / 100  # <--- 修复点
    res['up_count'] = len(df[df['pct_chg'] > 0])
    res['down_count'] = len(df[df['pct_chg'] < 0])
    
    # --- B. 风格暗战 (修复：除以 100) ---
    big_caps = df.nlargest(50, 'circ_mv')
    small_caps = df.nsmallest(2000, 'circ_mv')
    
    big_mean = big_caps['pct_chg'].mean()
    small_mean = small_caps['pct_chg'].mean()
    
    res['big_mean'] = big_mean / 100    # <--- 修复点
    res['small_mean'] = small_mean / 100 # <--- 修复点
    
    # 定性逻辑用原始值判断比较直观 (5.69 > 0.5)
    if big_mean > 0.5 and small_mean < -0.2:
        res['style_msg'] = "⚠️ 赚指数亏个股 (掩护出货)"
        res['style_color'] = 'GREEN'
    elif big_mean < 0 and small_mean > 0:
        res['style_msg'] = "✅ 题材唱戏 (短线黄金期)"
        res['style_color'] = 'RED'
    elif big_mean > 1 and small_mean > 1:
        res['style_msg'] = "🚀 共振普涨 (牛市气息)"
        res['style_color'] = 'RED'
    elif big_mean < -1 and small_mean < -1:
        res['style_msg'] = "❄️ 泥沙俱下 (空仓保平安)"
        res['style_color'] = 'GREEN'
    else:
        res['style_msg'] = "⚖️ 震荡分化 (局部行情)"
        res['style_color'] = 'BLACK'

    # --- C. 指数杠杆 (保持原始值，在写入时除以100) ---
    res['pullers'] = df.sort_values(by='impact', ascending=False).head(5)[['name', 'industry', 'pct_chg']].to_dict('records')
    res['draggers'] = df.sort_values(by='impact', ascending=True).head(5)[['name', 'industry', 'pct_chg']].to_dict('records')

    # --- D. 板块合力 ---
    sector_impact = df.groupby('industry')['impact'].sum().sort_values(ascending=False)
    res['sector_up'] = [{'name': i, 'val': v} for i, v in sector_impact.head(3).items()]
    res['sector_down'] = [{'name': i, 'val': v} for i, v in sector_impact.tail(3).sort_values().items()]

    return res

def get_overview_memo(conn, date):
    sql = f"""SELECT COUNT(CASE WHEN limit_times>=1 THEN 1 END), COUNT(CASE WHEN {limit_sql('high')} AND NOT {limit_sql()} THEN 1 END) FROM daily_price WHERE trade_date='{date}'"""
    res = conn.execute(text(sql)).fetchone()
    zt, broken = res[0] or 0, res[1] or 0
    prev_sql = f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{date}'"
    prev_date = conn.execute(text(prev_sql)).scalar()
    
    promotion_rate = 0
    repair_rate = 0
    
    if prev_date:
        # 🌟 修复1: 加上 NULLIF(COUNT(*), 0) 防止 PostgreSQL 报除以零的致命错误
        sql_promo = f"""WITH prev_zt AS (SELECT ts_code FROM daily_price WHERE trade_date='{prev_date}' AND limit_times=1) SELECT COUNT(CASE WHEN dp.limit_times >= 2 THEN 1 END) * 1.0 / NULLIF(COUNT(*), 0) FROM daily_price dp JOIN prev_zt p ON dp.ts_code = p.ts_code WHERE dp.trade_date='{date}'"""
        try: 
            promotion_rate = conn.execute(text(sql_promo)).scalar() or 0
        except Exception as e: 
            conn.rollback() # 🌟 修复2: 发生意外强制释放连接
            
        sql_repair = f"""WITH prev_broken AS (SELECT ts_code FROM daily_price WHERE trade_date='{prev_date}' AND {limit_sql('high')} AND NOT {limit_sql()}) SELECT COUNT(CASE WHEN dp.pct_chg > 0 THEN 1 END) * 1.0 / NULLIF(COUNT(*), 0) FROM daily_price dp JOIN prev_broken p ON dp.ts_code = p.ts_code WHERE dp.trade_date='{date}'"""
        try: 
            repair_rate = conn.execute(text(sql_repair)).scalar() or 0
        except Exception as e: 
            conn.rollback()

    dragon = "无"
    # 这里就是刚才一直当替罪羊崩溃的第323行，现在前面安全了，它绝对不会再报错了
    d_res = conn.execute(text(f"SELECT sb.name, dp.limit_times FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code WHERE dp.trade_date='{date}' ORDER BY dp.limit_times DESC LIMIT 1")).fetchone()
    if d_res: dragon = f"{d_res[0]} ({d_res[1]}板)"
    
    advice = "观察"
    if zt > 60 and promotion_rate > 0.2: advice = "🔥 积极做多 (晋级强)"
    elif promotion_rate < 0.1 and broken > 30: advice = "❄️ 退潮冰点 (慎接力)"
    elif repair_rate > 0.5: advice = "🌤️ 修复回暖 (做反包)"
    else: advice = "⚖️ 震荡轮动"
    
    # 🌟 补丁3：大盘量能监控
    try:
        sql_vol = f"SELECT SUM(amount) FROM index_daily WHERE trade_date='{date}' AND ts_code IN ('000001.SH', '399001.SZ')"
        total_amt_yi = (conn.execute(text(sql_vol)).scalar() or 0) / 100000
        if total_amt_yi > 0 and total_amt_yi < 8500:
             advice += f" ⚠️ [警报：全市场仅{total_amt_yi:.0f}亿！严重缩量，防次日分歧砸盘]"
        elif total_amt_yi >= 10000:
             advice += f" 🌊 [万亿巨量：{total_amt_yi:.0f}亿，主线核心可大胆格局]"
    except:
        pass
    
    return {'zt': zt, 'broken_cnt': broken, 'dragon': dragon, 'advice': advice, 'promo': promotion_rate, 'repair': repair_rate}
def get_sentiment_trend(conn, end_date):
    print(f"   📊 正在计算历史情绪周期 (30天)...")
    dates_df = pd.read_sql(f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{end_date}' ORDER BY trade_date DESC LIMIT 30", conn)
    if dates_df.empty: return pd.DataFrame()
    dates = sorted(dates_df['trade_date'].tolist()); dates_str = str(tuple(dates))
    sql = f"""
    SELECT trade_date, COUNT(CASE WHEN limit_times >= 1 THEN 1 END) as zt_count, COUNT(CASE WHEN {limit_sql('high')} AND NOT {limit_sql()} THEN 1 END) as broken_count, COUNT(CASE WHEN {limit_sql()} THEN 1 END) as sealed_count
    FROM daily_price WHERE trade_date IN {dates_str} GROUP BY trade_date ORDER BY trade_date
    """
    df = pd.read_sql(text(sql), conn)
    df['total'] = df['broken_count'] + df['sealed_count']
    df['broken_rate'] = df.apply(lambda x: x['broken_count'] / x['total'] if x['total']>0 else 0, axis=1)
    return df[['trade_date', 'zt_count', 'broken_rate']]

# def get_ladder_detail(conn, date):
#     # [修正] amount/100000 -> 亿元
#     sql = f"""
#     SELECT dp.limit_times, dp.ts_code, sb.name, sb.industry, 
#            dp.pct_chg/100 as pct, dp.amount/100000 as amount, 
#            STRING_AGG(DISTINCT tc.block_name, ', ') as concepts 
#     FROM daily_price dp 
#     JOIN stock_basic sb ON dp.ts_code = sb.ts_code 
#     LEFT JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code 
#     WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1 
#     GROUP BY dp.limit_times, dp.ts_code, sb.name, sb.industry, dp.pct_chg, dp.amount 
#     ORDER BY dp.limit_times DESC, dp.pct_chg DESC
#     """
#     df = pd.read_sql(text(sql), conn)
#     if not df.empty:
#         df['agg_theme'] = df.apply(lambda x: match_main_theme(x['concepts'], x['industry']), axis=1)
#     return df

def get_ladder_detail(conn, date):
    """
    [V15.1 升级] 获取连板梯队 (含封板时间、量比、情绪定性)
    """
    print("   🪜 正在构建连板梯队 (关联情绪数据)...")
    
    # 核心：Left Join limit_details 表
    # amount 单位转为亿元 (amount/100000)
    sql = f"""
    SELECT 
        dp.limit_times, dp.ts_code, sb.name, sb.industry, 
        dp.pct_chg/100 as pct, dp.amount/100000 as amount, 
        COALESCE(ld.first_limit_time, '未知') as first_limit_time,
        ld.limit_amount as vol_ratio,
        ld.open_times,
        STRING_AGG(DISTINCT tc.block_name, ', ') as concepts 
    FROM daily_price dp 
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code 
    LEFT JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code 
    LEFT JOIN limit_details ld ON dp.ts_code = ld.ts_code AND dp.trade_date = ld.trade_date
    WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1 
    GROUP BY dp.limit_times, dp.ts_code, sb.name, sb.industry, dp.pct_chg, dp.amount, ld.first_limit_time, ld.limit_amount, ld.open_times
    ORDER BY dp.limit_times DESC, ld.first_limit_time ASC
    """
    try:
        df = pd.read_sql(text(sql), conn)
    except:
        return pd.DataFrame()
    
    if df.empty: return pd.DataFrame()
    
    # 1. 聚合题材
    df['agg_theme'] = df.apply(lambda x: match_main_theme(x['concepts'], x['industry']), axis=1)
    
    # 2. 生成情绪 Tag (堂主心法)
    def get_status(row):
        t = row['first_limit_time']
        raw_ratio = row['vol_ratio']
        if pd.isna(raw_ratio):
            return '❔ 成交额倍数未知'
        v = float(raw_ratio)
        if t == '未知':
            return "❔ 封板时间未知"
        if t == '09:25:00':
            return "🔒 缩量一字" if v < 0.7 else "😐 放量一字"
        else:
            if v > 8.0: return "⚠️ 死亡爆量"
            if v > 1.5: return "🔥 成交额放大"
            if v < 0.8: return "🚀 缩量加速"
            return "🤝 换手板"

    df['status'] = df.apply(get_status, axis=1)
    return df
def get_mid_army(conn, date):
    """
    [新增] 获取趋势中军 (非涨停, >20亿, >3%)
    """
    print(f"   🛡️ 正在扫描趋势中军...")
    sql = f"""
    SELECT dp.ts_code, sb.name, sb.industry, dp.pct_chg/100 as pct, dp.amount/100000 as amount
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date = '{date}'
      AND dp.limit_times = 0
      AND dp.pct_chg > 3.0
      AND dp.amount > 2000000 -- 20亿 (单位千元)
    ORDER BY dp.amount DESC
    LIMIT 10
    """
    try:
        return pd.read_sql(text(sql), conn)
    except:
        return pd.DataFrame()

def get_broken_detail(conn, date):
    # [修正] amount/100000 -> 亿元
    sql = f"""
    SELECT dp.ts_code, sb.name, sb.industry, dp.close, 
           dp.pct_chg/100 as pct, 
           (dp.close - dp.up_limit) / dp.pre_close as drop_pct, 
           dp.amount/100000 as amount,
           STRING_AGG(DISTINCT tc.block_name, ', ') as concepts 
    FROM daily_price dp 
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code 
    LEFT JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code
    WHERE dp.trade_date = '{date}' 
      AND {limit_sql('dp.high', 'dp.up_limit')}
      AND NOT {limit_sql('dp.close', 'dp.up_limit')}
    GROUP BY dp.ts_code, sb.name, sb.industry, dp.close, dp.pct_chg, dp.up_limit, dp.pre_close, dp.amount
    ORDER BY drop_pct ASC
    """
    df = pd.read_sql(text(sql), conn)
    if not df.empty:
        df['agg_theme'] = df.apply(lambda x: match_main_theme(x['concepts'], x['industry']), axis=1)
    return df

def get_top_list(conn, date):
    print("   🐉 正在深度分析龙虎榜 (全标签展示版)...")
    
    # 1. 基础查询
    sql_list = f"""SELECT tl.trade_date, tl.ts_code, tl.name, tl.net_buy/100000000 as net_buy, tl.amount/100000000 as total, tl.reason FROM top_list tl WHERE tl.trade_date = '{date}' ORDER BY tl.net_buy DESC"""
    df = pd.read_sql(text(sql_list), conn)
    if df.empty: return pd.DataFrame()
    
    insp = inspect(conn); has_detail = insp.has_table('top_list_detail')
    
    # 结果容器
    tags_map = {}       # 席位画像
    structure_map = {}  # 筹码结构
    conc_map = {}       # 集中度
    buyers_map = {}     # Top买家
    
    if has_detail:
        sql_detail = f"""SELECT ts_code, exalter, buy, sell, net_buy FROM top_list_detail WHERE trade_date = '{date}'"""
        try:
            df_detail = pd.read_sql(text(sql_detail), conn)
            
            for ts_code, group in df_detail.groupby('ts_code'):
                # 统计计数器
                star_youzi_cnt = 0  # ★ 顶级游资
                warn_lhasa_cnt = 0  # ⚠️ 拉萨
                skull_bad_cnt = 0   # 💀 砸盘王
                robot_cnt = 0       # 🤖 量化
                org_net_buy = 0     # 机构净买入金额
                
                # 买家明细
                group_buy = group.sort_values(by='buy', ascending=False)
                top10_buyers = group_buy.head(10)['exalter'].tolist()
                clean_buyers = [b.replace("证券股份有限公司", "").replace("证券有限责任公司", "").replace("证券营业部", "").replace("分公司", "分").replace("营业部", "").strip() for b in top10_buyers]
                buyers_map[ts_code] = " | ".join(clean_buyers)
                
                # 遍历席位打标
                for i, row in group.iterrows():
                    tag = tag_broker(row['exalter']) 
                    
                    if "★" in tag: star_youzi_cnt += 1
                    if "⚠️" in tag: warn_lhasa_cnt += 1
                    if "💀" in tag: skull_bad_cnt += 1
                    if "🤖" in tag: robot_cnt += 1
                    
                    # 统计机构净买入
                    if "机构专用" in row['exalter']:
                        org_net_buy += row['net_buy']

                # --- 生成画像 (并行逻辑，互不覆盖) ---
                tag_list = []
                
                # 1. 机构动向 (最重要)
                if org_net_buy > 100000000:
                    tag_list.append("★机构锁仓")
                elif org_net_buy < -100000000:
                    tag_list.append("📉机构出货")
                
                # 2. 顶级游资 (格局)
                if star_youzi_cnt >= 1:
                    tag_list.append("★游资锁仓")
                
                # 3. 砸盘风险 (风险)
                if skull_bad_cnt >= 1:
                    tag_list.append("💀有砸盘王")

                # 4. 散户堆 (风险)
                if warn_lhasa_cnt >= 2:
                    tag_list.append("⚠️拉萨天团")
                    
                # 5. 量化 (只有在没有大机构/大游资时，才显眼显示，避免标签太多太乱)
                # 但如果用户想看，也可以强制显示
                if robot_cnt >= 2 and len(tag_list) == 0:
                    tag_list.append("🤖量化/机构")
                
                # 组合标签，用空格分隔
                tags_map[ts_code] = " ".join(tag_list) if tag_list else "普通"

                # --- 筹码结构 ---
                if not group_buy.empty:
                    top1_buy = group_buy.iloc[0]['buy']
                    total_buy_top5 = group_buy.head(5)['buy'].sum()
                    
                    # 集中度
                    stock_total = df[df['ts_code']==ts_code]['total'].values[0]
                    if stock_total > 0:
                        conc = (total_buy_top5 / 100000000) / stock_total
                        conc_map[ts_code] = f"{conc:.1%}"
                    else:
                        conc_map[ts_code] = "-"

                    # 独食度
                    dominance = top1_buy / total_buy_top5 if total_buy_top5 > 0 else 0
                    if dominance > 0.5: structure = f"⚠️一家独大({dominance:.0%})"
                    elif dominance < 0.25 and (star_youzi_cnt >= 1 or org_net_buy > 100000000): 
                        structure = "🔥主力合力" 
                    elif warn_lhasa_cnt >= 3: 
                        structure = "🌊散户合力"
                    else: 
                        structure = "⚖️均衡"
                    structure_map[ts_code] = structure
                else:
                    structure_map[ts_code] = "-"
                    conc_map[ts_code] = "-"

        except Exception as e:
            pass
            
    # 合并
    def enrich_row(row):
        code = row['ts_code']
        return pd.Series([
            tags_map.get(code, ""), 
            structure_map.get(code, "-"),
            conc_map.get(code, "-"),
            buyers_map.get(code, "-")
        ])

    df[['席位画像', '筹码结构', '买入集中度', 'Top买家']] = df.apply(enrich_row, axis=1)
    
    df_agg = df.groupby('ts_code').agg({
        'name': 'first', 'net_buy': 'first', 'total': 'first',
        'reason': 'first', '席位画像': 'first', '筹码结构': 'first',
        '买入集中度': 'first', 'Top买家': 'first'
    }).reset_index()
    
    return df_agg.sort_values(by='net_buy', ascending=False)
        
def get_sector_ranking(conn, date):
    # 这里 amount 使用原始值(千元)，因为计算 dragon_bonus 阈值用的是 800000 (8亿)
    sql_limit = f"""
    SELECT tc.block_name, COUNT(dp.ts_code) as limit_count,
           MAX(dp.limit_times) as max_height, MAX(dp.amount) as max_turnover,
           (ARRAY_AGG(sb.name ORDER BY dp.limit_times DESC, dp.amount DESC, dp.ts_code))[1] as dragon
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code
    WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1
    GROUP BY tc.block_name
    """
    df_limit = pd.read_sql(text(sql_limit), conn)
    if df_limit.empty: return pd.DataFrame()
    
    try:
        sql_flow = f"""SELECT tc.block_name, SUM(mf.net_mf_amount)/10000 as net_flow FROM stock_moneyflow mf JOIN tdx_concepts tc ON mf.ts_code = tc.ts_code WHERE mf.trade_date = '{date}' GROUP BY tc.block_name"""
        df_flow = pd.read_sql(text(sql_flow), conn)
        df = pd.merge(df_limit, df_flow, on='block_name', how='left').fillna(0)
    except: df = df_limit; df['net_flow'] = 0
    
    aggregated_rows = []; hidden_children = [] 
    print("\n   🔍 正在执行题材聚合:")
    for parent, keywords in THEME_AGGREGATION.items():
        pattern = '|'.join(keywords); mask = df['block_name'].str.contains(pattern, na=False, regex=True)
        if mask.any():
            sub_df = df[mask].copy(); total_limit = sub_df['limit_count'].sum(); max_h = sub_df['max_height'].max(); max_t = sub_df['max_turnover'].max(); total_flow = sub_df['net_flow'].sum()
            sub_df = sub_df.sort_values(by='limit_count', ascending=False); top_subs = sub_df['block_name'].head(2).tolist()
            clean_subs = [s for s in top_subs if s not in parent]; suffix = f" [{'/'.join(clean_subs)}]" if clean_subs else ""
            leader = sub_df.sort_values(
                by=['max_height', 'max_turnover', 'limit_count'],
                ascending=False,
            ).iloc[0]['dragon']
            final_name = f"{parent}{suffix}"; aggregated_rows.append(
                {'block_name': final_name, 'limit_count': total_limit, 'max_height': max_h, 'max_turnover': max_t, 'net_flow': total_flow, 'dragon': leader})
            hidden_children.extend(sub_df['block_name'].tolist()); print(f"      + [{final_name}] 聚合 {len(sub_df)} 个子题材")
            
    if aggregated_rows: df = pd.concat([df, pd.DataFrame(aggregated_rows)], ignore_index=True)
    df = df[~df['block_name'].apply(is_garbage_concept)]; df = df[~df['block_name'].isin(hidden_children)]

    def calc_score(row):
        base = row['limit_count'] * 5; height = row['max_height'] * 20; flow = row['net_flow'] * 0.1 
        dragon_bonus = 50 if row['max_turnover'] > 800000 else 0 # 800000千元 = 8亿元
        return base + height + flow + dragon_bonus

    df['score'] = df.apply(calc_score, axis=1); df = df.sort_values(by='score', ascending=False).head(12)
    print(f"   📊 题材风向标 Top 3 (v12.1): {df['block_name'].tolist()[:3]}")
    return df


def write_sector_rank(writer, df_sector, df_ladder, df_mid, limit_count):
    """
    [V15.1 重构] 题材作战室：左侧题材/中军，右侧梯队/首板
    接收参数：writer, 题材df, 梯队df, 中军df, 涨停家数
    """
    if df_sector.empty and df_ladder.empty: return

    ws = writer.book.create_sheet('🔥题材作战室')
    ws.sheet_view.showGridLines = False
    ws.auto_filter.ref = ws.dimensions
    
    # === 顶部：市场情绪 ===
    ws.merge_cells('A1:L1')
    ws['A1'] = f"📊 全景作战地图 | 今日涨停: {limit_count} 家 | 情绪核心：连板高度与板块中军的共振"
    ws['A1'].font = FONT_TITLE_BIG
    ws['A1'].alignment = Alignment(horizontal='center')
    ws['A1'].fill = FILL_LIGHT_GRAY

    # ==========================
    # 左侧区域：题材风向标 + 中军
    # ==========================
    
    # --- 1. 题材风向标 (A-G列) ---
    headers = ['排名', '题材名称', '综合评分', '涨停', '最高', '领涨龙头', '主力净流入(亿)']
    for i, h in enumerate(headers): 
        c = ws.cell(3, i+1, h); c.fill = FILL_HEADER_20; c.font = FONT_HEADER
    
    row = 4
    if not df_sector.empty:
        for i, (_, r) in enumerate(df_sector.iterrows()):
            ws.cell(row, 1, i+1).font = FONT_DATA_BOLD; ws.cell(row, 1).alignment = Alignment(horizontal='center')
            ws.cell(row, 2, r['block_name']).font = FONT_DATA_BOLD
            ws.cell(row, 3, r['score']).number_format = '0'
            ws.cell(row, 4, r['limit_count']).alignment = Alignment(horizontal='center')
            ws.cell(row, 5, f"{r['max_height']}板").font = FONT_RED; ws.cell(row, 5).alignment = Alignment(horizontal='center')
            
            # 龙头带色
            d_name = r.get('dragon', '-')
            c_d = ws.cell(row, 6, d_name)
            c_d.font = FONT_PURPLE
            if "死爆" in str(d_name): c_d.font = FONT_GREEN
            elif "一字" in str(d_name): c_d.font = FONT_BLUE
            
            # 兼容 net_flow 可能不存在的情况
            net_flow = r.get('net_flow', 0)
            c_flow = ws.cell(row, 7, net_flow); c_flow.number_format = FMT_AMT; c_flow.font = FONT_RED if net_flow>0 else FONT_GREEN
            row += 1
            
    # --- 2. 趋势中军 (A-G列，接在下方) ---
    row += 2
    ws.merge_cells(f'A{row}:G{row}')
    ws.cell(row, 1, "🛡️ 趋势中军 (成交>20亿 & 涨幅>3%)").font = FONT_SUBTITLE
    row += 1
    
    mid_headers = ['代码', '名称', '行业', '涨幅', '成交(亿)']
    for i, h in enumerate(mid_headers):
        c = ws.cell(row, i+1, h); c.fill = FILL_HEADER_10; c.font = FONT_HEADER
    
    row += 1
    if df_mid is not None and not df_mid.empty:
        for _, r in df_mid.iterrows():
            ws.cell(row, 1, r['ts_code']).font = FONT_DATA
            ws.cell(row, 2, r['name']).font = FONT_DATA_BOLD
            ws.cell(row, 3, r['industry']).font = FONT_DATA
            c_p = ws.cell(row, 4, r['pct']); c_p.number_format = FMT_PCT; c_p.font = FONT_RED
            ws.cell(row, 5, r['amount']).number_format = FMT_AMT
            row += 1
    else:
        ws.cell(row, 1, "今日无符合条件中军").font = FONT_GRAY

    # ==========================
    # 右侧区域：连板梯队 (I-N列)
    # ==========================
    start_col = 9 # I列
    
    # --- 3. 连板梯队 (含断层) ---
    ws.cell(3, start_col, "🏆 连板梯队 (空间板)").font = FONT_SUBTITLE
    lad_headers = ['连板', '触板时间(约)', '状态', '较前日成交额倍数', '名称', '聚合题材']
    for i, h in enumerate(lad_headers):
        c = ws.cell(4, start_col+i, h); c.fill = FILL_HEADER_30; c.font = FONT_HEADER
    
    r_lad = 5
    if not df_ladder.empty:
        high_group = df_ladder[df_ladder['limit_times'] > 1] # 只看2板及以上
        if not high_group.empty:
            limits = sorted(high_group['limit_times'].unique(), reverse=True)
            # 检查断层
            max_h = limits[0]; min_h = limits[-1]
            expected = list(range(max_h, min_h - 1, -1))
            
            for limit in expected:
                if limit in limits:
                    group = high_group[high_group['limit_times'] == limit]
                    # 合并板数
                    ws.merge_cells(start_row=r_lad, start_column=start_col, end_row=r_lad+len(group)-1, end_column=start_col)
                    c = ws.cell(r_lad, start_col, f"{limit}板"); c.font = FONT_RED; c.alignment = Alignment(horizontal='center', vertical='center')
                    
                    for _, stock in group.iterrows():
                        ws.cell(r_lad, start_col+1, stock['first_limit_time']).font = FONT_DATA
                        
                        # 状态上色
                        st = stock['status']
                        c_st = ws.cell(r_lad, start_col+2, st); c_st.font = FONT_DATA_BOLD
                        if "缩量" in st: c_st.font = FONT_BLUE
                        elif "爆量" in st: c_st.font = FONT_RED
                        elif "死亡" in st: c_st.font = FONT_GREEN
                        
                        ws.cell(r_lad, start_col+3, stock['vol_ratio']).number_format = '0.0'
                        ws.cell(r_lad, start_col+4, stock['name']).font = FONT_DATA_BOLD
                        ws.cell(r_lad, start_col+5, stock['agg_theme']).font = FONT_BLUE
                        r_lad += 1
                else:
                    # 断层警示
                    ws.merge_cells(start_row=r_lad, start_column=start_col, end_row=r_lad, end_column=start_col+5)
                    c_warn = ws.cell(r_lad, start_col, f"⚠️ 梯队断层 ({limit}板 缺失)")
                    c_warn.fill = FILL_WARN; c_warn.font = FONT_RED; c_warn.alignment = Alignment(horizontal='center')
                    r_lad += 1
    
    # --- 4. 首板急先锋 (I列下方) ---
    r_lad += 1
    ws.cell(r_lad, start_col, "⚡ 首板急先锋 (最早封板)").font = FONT_SUBTITLE
    r_lad += 1
    
    if not df_ladder.empty:
        # 筛选首板 & 时间早
        # 兼容 first_limit_time 可能是 None 的情况
        df_ladder['first_limit_time'] = df_ladder['first_limit_time'].fillna('09:30:00')
        first_boards = df_ladder[(df_ladder['limit_times'] == 1) & (df_ladder['first_limit_time'] <= '09:35:00')].sort_values('first_limit_time').head(8)
        
        for _, stock in first_boards.iterrows():
            ws.cell(r_lad, start_col, stock['first_limit_time']).font = FONT_DATA
            ws.cell(r_lad, start_col+1, stock['ts_code']).font = FONT_DATA
            ws.cell(r_lad, start_col+2, stock['name']).font = FONT_DATA_BOLD
            ws.cell(r_lad, start_col+3, f"额比{stock['vol_ratio']:.1f}").font = FONT_DATA
            ws.cell(r_lad, start_col+4, stock['agg_theme']).font = FONT_BLUE
            r_lad += 1

    # 调整列宽
    ws.column_dimensions['B'].width = 25 # 题材名
    ws.column_dimensions['F'].width = 22 # 龙头
    ws.column_dimensions['J'].width = 12 # 时间
    ws.column_dimensions['K'].width = 12 # 状态
    ws.column_dimensions['N'].width = 15 # 题材

def get_rotation_data(conn, end_date, type='limit', target_list=None):
    dates_df = pd.read_sql(f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{end_date}' ORDER BY trade_date DESC LIMIT 12", conn)
    dates = sorted(dates_df['trade_date'].tolist()); dates_str = str(tuple(dates))
    
    if type == 'limit': sql = f"""SELECT tc.block_name, dp.trade_date, COUNT(dp.ts_code) as val FROM daily_price dp JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code WHERE dp.trade_date IN {dates_str} AND dp.limit_times >= 1 GROUP BY tc.block_name, dp.trade_date"""
    elif type == 'fund': sql = f"""SELECT tc.block_name, mf.trade_date, SUM(mf.net_mf_amount)/10000 as val FROM stock_moneyflow mf JOIN tdx_concepts tc ON mf.ts_code = tc.ts_code WHERE mf.trade_date IN {dates_str} GROUP BY tc.block_name, mf.trade_date"""
    elif type == 'industry': sql = f"""SELECT sb.industry as block_name, mf.trade_date, SUM(mf.net_mf_amount)/10000 as val FROM stock_moneyflow mf JOIN stock_basic sb ON mf.ts_code = sb.ts_code WHERE mf.trade_date IN {dates_str} GROUP BY sb.industry, mf.trade_date"""
    
    try: df = pd.read_sql(sql, conn)
    except: return pd.DataFrame()
    if df.empty: return pd.DataFrame()
    
    if type in ['limit', 'fund']: 
        df = df[~df['block_name'].apply(is_garbage_concept)]
        concept_map = {}
        for parent, children in THEME_AGGREGATION.items():
            for child in children: concept_map[child] = parent
        df['block_name'] = df['block_name'].apply(lambda x: concept_map.get(x, x))
        df = df.groupby(['block_name', 'trade_date'])['val'].sum().reset_index()
        if target_list: df = df[df['block_name'].isin(target_list)]

    df_pivot = df.pivot(index='block_name', columns='trade_date', values='val').fillna(0)
    valid_cols = [c for c in dates[-3:] if c in df_pivot.columns]
    if not valid_cols: df_pivot['score'] = 0
    else: df_pivot['score'] = df_pivot[valid_cols].sum(axis=1)
    
    if type == 'limit':
        today_col = end_date if end_date in df_pivot.columns else None
        if today_col: df_pivot.sort_values(by=[today_col, 'score'], ascending=[False, False], inplace=True)
        else: df_pivot.sort_values(by='score', ascending=False, inplace=True)
    else: 
        df_pivot.sort_values(by='score', ascending=False, inplace=True)
        
    return df_pivot.drop(columns=['score'])

def get_accumulation_picks(conn, date, df_sector=None):
    print("   🔮 正在挖掘 [双优+蓄势] 标的...")
    if df_sector is None:
        df_sector = get_sector_ranking(conn, date)
    if df_sector.empty: top_keywords = []
    else:
        top_agg_names = df_sector['block_name'].head(3).tolist(); top_keywords = []
        for name in top_agg_names:
            pure_name = name.split(' [')[0]
            if pure_name in THEME_AGGREGATION: top_keywords.extend(THEME_AGGREGATION[pure_name])
            else: top_keywords.append(pure_name)
        top_keywords = list(set(top_keywords))

    sql_date = f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{date}' ORDER BY trade_date DESC OFFSET 65 LIMIT 1"
    start_date = conn.execute(text(sql_date)).scalar() or '20240101'

    # [修正] amount/100000 -> 亿元
    sql_hist = f"""
    SELECT dp.ts_code, dp.trade_date, dp.open, dp.close, dp.high, dp.low, dp.vol, 
           dp.pct_chg, 
           dp.amount/100000 as amount, sb.name, sb.industry
    FROM daily_price dp JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date >= '{start_date}' AND dp.trade_date <= '{date}'
    """
    df_hist = pd.read_sql(text(sql_hist), conn)
    if df_hist.empty: return pd.DataFrame()
    
    sql_idx = f"SELECT trade_date, close FROM index_daily WHERE ts_code = '000001.SH' AND trade_date >= '{start_date}'"
    df_idx = pd.read_sql(text(sql_idx), conn)
    df_idx['trade_date'] = pd.to_datetime(df_idx['trade_date']); df_idx = df_idx.sort_values('trade_date').set_index('trade_date')
    
    df_hist['trade_date'] = pd.to_datetime(df_hist['trade_date']); df_hist = df_hist.sort_values(by=['ts_code', 'trade_date'])
    grouped = df_hist.groupby('ts_code')
    df_hist['avg_c_20'] = grouped['close'].rolling(20).mean().reset_index(0, drop=True)
    df_hist['avg_v_20'] = grouped['vol'].rolling(20).mean().reset_index(0, drop=True)
    df_hist['max_h_20'] = grouped['high'].rolling(20).max().reset_index(0, drop=True)
    df_hist['min_l_20'] = grouped['low'].rolling(20).min().reset_index(0, drop=True)
    df_hist['max_h_60'] = grouped['high'].rolling(60).max().reset_index(0, drop=True)
    df_hist['prev_close_20'] = grouped['close'].shift(20)
    
    grouped_new = df_hist.groupby('ts_code')
    df_hist['prev_avg_c_20'] = grouped_new['avg_c_20'].shift(1); df_hist['prev_avg_v_20'] = grouped_new['avg_v_20'].shift(1)
    df_hist['prev_max_h_20'] = grouped_new['max_h_20'].shift(1); df_hist['prev_min_l_20'] = grouped_new['min_l_20'].shift(1)
    df_hist['prev_max_h_60'] = grouped_new['max_h_60'].shift(1)
    
    current_date = pd.to_datetime(date); df_today = df_hist[df_hist['trade_date'] == current_date].copy()
    try:
        idx_now = df_idx.loc[current_date]['close']; idx_prev = df_idx.iloc[-21]['close'] if len(df_idx) > 20 else idx_now
        idx_trend = idx_now / idx_prev
    except: idx_trend = 1.0

    picks = []
    for _, row in df_today.iterrows():
        if 'ST' in row['name']: continue
        if pd.isnull(row['prev_avg_c_20']) or row['prev_avg_c_20'] == 0: continue
        resonance = False; ind_str = str(row['industry'])
        for kw in top_keywords:
            if kw in ind_str: resonance = True; break
        if not resonance: continue
        amplitude = (row['prev_max_h_20'] - row['prev_min_l_20']) / row['prev_avg_c_20']
        if amplitude >= 0.15: continue 

        is_breakout = (row['close'] > row['prev_max_h_60'])
        if row['pct_chg'] < 5.0: continue
        if not is_breakout: continue
        vol_ratio = row['vol'] / row['prev_avg_v_20'] if row['prev_avg_v_20'] > 0 else 0
        if vol_ratio <= 2.0: continue 
        stock_trend = row['close'] / row['prev_close_20'] if row['prev_close_20'] > 0 else 1.0
        rs = stock_trend / idx_trend
        if rs < 1.0: continue 
        
        # 🌟 补丁1：焊死上影线保险
        open_p = row['open']; close_p = row['close']
        high_p = row['high']; low_p = row['low']
        if close_p <= open_p: continue # 绝对不买阴线
        
        upper_shadow = high_p - close_p
        if upper_shadow / close_p > 0.02: continue # 拒绝长上影线（墓碑线骗炮）
        
        body = close_p - open_p
        amp_day = high_p - low_p
        if amp_day > 0.001 and (body / amp_day) < 0.6: continue # 阳线实体必须占全天振幅60%以上
        
        picks.append({'代码': row['ts_code'], '名称': row['name'], '行业': row['industry'], '现价': row['close'], '波动率': f"{amplitude*100:.1f}%", '量比': f"{vol_ratio:.1f}", 'RS强度': f"{rs:.2f}", '状态': "★ 完美图形", '参数详情': "突破60日/倍量/实体坚挺"})        
    df_picks = pd.DataFrame(picks)
    # [New] 注入基本面
    if not df_picks.empty:
        df_fina = get_fundamental_data(conn, date, df_picks['代码'].tolist())
        if not df_fina.empty: df_picks = pd.merge(df_picks, df_fina, left_on='代码', right_on='ts_code', how='left')
    return df_picks

def get_strategy_picks(conn, date, df_sector=None):
    sql_hist = f"""SELECT ts_code, trade_date, close, high, low, vol, limit_times FROM daily_price WHERE trade_date <= '{date}' AND trade_date >= (SELECT MIN(trade_date) FROM (SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{date}' ORDER BY trade_date DESC LIMIT 30) t) ORDER BY ts_code, trade_date ASC"""
    df_hist = pd.read_sql(text(sql_hist), conn)
    if df_hist.empty: return pd.DataFrame()
    df_hist['trade_date'] = pd.to_datetime(df_hist['trade_date']); df_hist = df_hist.sort_values(by=['ts_code', 'trade_date'])
    grouped = df_hist.groupby('ts_code')
    df_hist['MA5'] = grouped['close'].rolling(5).mean().reset_index(0, drop=True)
    df_hist['MA10'] = grouped['close'].rolling(10).mean().reset_index(0, drop=True)
    df_hist['MA20'] = grouped['close'].rolling(20).mean().reset_index(0, drop=True)
    df_hist['vol_5_prev'] = grouped['vol'].rolling(5).mean().shift(1).reset_index(0, drop=True)
    
    current_date = pd.to_datetime(date); df_today = df_hist[df_hist['trade_date'] == current_date].copy()
    
    # [修正] amount/100000 -> 亿元
    sql_info = f"""SELECT ts_code, name, industry, amount/100000 as amount, up_limit, down_limit, open, pre_close, pct_chg, limit_times FROM daily_price JOIN stock_basic USING(ts_code) WHERE trade_date = '{date}'"""
    df_info = pd.read_sql(text(sql_info), conn)
    df_today = pd.merge(df_today, df_info[['ts_code', 'name', 'industry', 'amount', 'up_limit', 'down_limit', 'open', 'pre_close', 'pct_chg', 'limit_times']], on='ts_code', suffixes=('', '_real'))
    if 'limit_times_real' in df_today.columns: df_today['limit_times'] = df_today['limit_times_real']
    df_today['vol_ratio'] = df_today.apply(lambda x: x['vol']/x['vol_5_prev'] if (pd.notnull(x['vol_5_prev']) and x['vol_5_prev']>0) else 1.0, axis=1)
    
    try: sh_pct = conn.execute(text(f"SELECT pct_chg FROM index_daily WHERE ts_code='000001.SH' AND trade_date='{date}'")).scalar()
    except: sh_pct = 0
    if sh_pct is None: sh_pct = 0
    
    if df_sector is None:
        df_sector = get_sector_ranking(conn, date)
    top_3_sectors = df_sector['block_name'].head(3).tolist() if not df_sector.empty else []
    top_keywords = []
    for name in top_3_sectors:
        pure_name = name.split(' [')[0]
        if pure_name in THEME_AGGREGATION: top_keywords.extend(THEME_AGGREGATION[pure_name])
        else: top_keywords.append(pure_name)
    top_keywords = list(set(top_keywords))

    picks = []; contrarian_candidates = []
    
    for _, row in df_today.iterrows():
        # [阈值生效] amount 单位是亿，所以 1.0 = 1亿
        if row['amount'] < 1.0 and row['limit_times'] < 2: continue
        is_st = 'ST' in row['name']
        if is_st and row['limit_times'] < 3: continue 

        if sh_pct < 0.2:
            if row['limit_times'] >= 3: picks.append({'战法': '🛡️ 逆势抗跌', '代码': row['ts_code'], '名称': row['name'], '行业': row['industry'], '现价': row['close'], '参数详情': f"妖王{row['limit_times']}板"})
            else:
                if row['limit_times'] == 2 and row['vol_ratio'] > 1.2: contrarian_candidates.append({'data': row, 'desc': "逆势2板/放量", 'amount': row['amount']})
                elif row['limit_times'] == 1 and row['vol_ratio'] > 1.2 and row['amount'] > 5.0: contrarian_candidates.append({'data': row, 'desc': "逆势容量首板", 'amount': row['amount']})
        
        open_pct = (row['open'] - row['pre_close']) / row['pre_close'] * 100
        if row['limit_times'] >= 2:
            if row['limit_times'] >= 4:
                # 🌟 补丁2：高标 (4板及以上) 高开必须【缩量/温和放量】，坚决防爆量出货陷阱！
                if open_pct > 4.0 and row['vol_ratio'] <= 1.5:
                    picks.append({'战法': '👑 竞价/强更强', '代码': row['ts_code'], '名称': row['name'], '行业': row['industry'], '现价': row['close'], '参数详情': f"高标缩量/开+{open_pct:.1f}%/量比{row['vol_ratio']:.1f}"})
            else:
                # 中低位 (2-3板) 允许放量弱转强
                if open_pct > 2.0 and row['vol_ratio'] > 2.0:
                    picks.append({'战法': '👑 竞价/强更强', '代码': row['ts_code'], '名称': row['name'], '行业': row['industry'], '现价': row['close'], '参数详情': f"放量突破/开+{open_pct:.1f}%/量比{row['vol_ratio']:.1f}"})        
        if row['limit_times'] == 0 and row['pct_chg'] > -9.0:
            if row['vol_ratio'] < 0.8:
                near_ma10 = abs(row['close'] - row['MA10']) / row['MA10'] < 0.03
                near_ma20 = abs(row['close'] - row['MA20']) / row['MA20'] < 0.03
                if near_ma10 or near_ma20: picks.append({'战法': '📉 回调低吸', '代码': row['ts_code'], '名称': row['name'], '行业': row['industry'], '现价': row['close'], '参数详情': f"缩量/均线支撑"})

        if row['limit_times'] >= 1 and row['vol_ratio'] < 0.65:
            is_hot = False; ind_str = str(row['industry'])
            for kw in top_keywords:
                if kw in ind_str: is_hot = True; break
            if is_hot: picks.append({'战法': '🚀 缩量加速', '代码': row['ts_code'], '名称': row['name'], '行业': row['industry'], '现价': row['close'], '参数详情': f"主线/量比{row['vol_ratio']:.2f}"})
        
        if (min(row['open'], row['close']) - row['low']) / row['close'] > 0.06: 
            if row['limit_times'] >= 2 or row['amount'] > 10.0: picks.append({'战法': '🦵 地天/长腿', '代码': row['ts_code'], '名称': row['name'], '行业': row['industry'], '现价': row['close'], '参数详情': '妖股反核'})
        
        if row['pct_chg'] > 5.0 and row['vol_ratio'] > 2.0 and row['limit_times'] == 0 and not is_st: picks.append({'战法': '☀️ 一红定江山', '代码': row['ts_code'], '名称': row['name'], '行业': row['industry'], '现价': row['close'], '参数详情': f"放量{row['vol_ratio']:.1f}倍"})
    
    if contrarian_candidates:
        contrarian_candidates.sort(key=lambda x: x['amount'], reverse=True)
        for item in contrarian_candidates[:8]: row = item['data']; picks.append({'战法': '🛡️ 逆势抗跌', '代码': row['ts_code'], '名称': row['name'], '行业': row['industry'], '现价': row['close'], '参数详情': f"{item['desc']}/额{row['amount']:.1f}亿"})
    
    df_picks = pd.DataFrame(picks)
    # [New] 注入基本面
    if not df_picks.empty:
        codes = df_picks['代码'].tolist()
        sql_concepts = f"""SELECT ts_code as "代码", STRING_AGG(DISTINCT block_name, ', ') as concepts FROM tdx_concepts WHERE ts_code IN ('{"','".join(codes)}') GROUP BY ts_code"""
        try:
            df_concepts = pd.read_sql(text(sql_concepts), conn)
            df_picks = pd.merge(df_picks, df_concepts, on='代码', how='left')
            df_picks['agg_theme'] = df_picks.apply(lambda x: match_main_theme(x.get('concepts', ''), x['行业']), axis=1)
        except: df_picks['agg_theme'] = ""
        
        df_fina = get_fundamental_data(conn, date, codes)
        if not df_fina.empty: df_picks = pd.merge(df_picks, df_fina, left_on='代码', right_on='ts_code', how='left')
    
    return df_picks

# [保留] 您的核心心法 (完全复刻，增加了基本面注入以便展示)
def get_main_force_picks(conn, date, history_frame=None, basic_info_frame=None):
    """
    [v13.11 通达信1:1复刻版] 主力控盘/红带选股
    特性：
    1. 严格财务门槛: 净利润 > 1亿 (对齐 JE=1)
    2. 严格增长门槛: 同比增长 > 0 (对齐 COND5)
    3. 解决所有已知 Bug (列名冲突、事务锁死、字段缺失)
    """
    print(f"   👹 正在计算 [主力控盘] (通达信严格对齐版)...")
    
    # 1. 扩大数据范围 (计算 MA250 需要)。历史回补可传入已排序的共享缓存，
    # 避免为每个日期重复读取约 400 个交易日的行情；日报默认路径保持不变。
    if history_frame is None:
        sql_date = f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date <= '{date}' ORDER BY trade_date DESC OFFSET 400 LIMIT 1"
        try:
            start_date = conn.execute(text(sql_date)).scalar() or '20220101'
        except:
            start_date = '20220101'
            try: conn.rollback()
            except: pass

        sql_hist = f"""
        SELECT ts_code, trade_date, close, open, high, low, vol, pct_chg,
               amount/100000 as amount, up_limit
        FROM daily_price
        WHERE trade_date >= '{start_date}' AND trade_date <= '{date}'
        """
        df = pd.read_sql(text(sql_hist), conn)
        if not df.empty:
            df['trade_date'] = pd.to_datetime(df['trade_date'])
            df = df.sort_values(by=['ts_code', 'trade_date'])
    else:
        current_date = pd.to_datetime(date)
        df = history_frame.loc[history_frame['trade_date'] <= current_date]
    if df.empty: return pd.DataFrame()

    # 3. 拉取财务数据 (使用 profit_dedt 替代 n_income_attr_p)
    # 取最近 550 天数据以确保能匹配到最新财报
    fetch_year_start = (pd.to_datetime(date) - pd.Timedelta(days=550)).strftime('%Y%m%d')
    map_fina = {}
    
    try:
        # profit_dedt: 扣非净利润 (元)
        # netprofit_yoy: 净利增速 (%)
        sql_fina = f"""
        SELECT DISTINCT ON (ts_code)
               ts_code, profit_dedt as net_profit, netprofit_yoy
        FROM fina_indicator
        WHERE end_date >= '{fetch_year_start}'
          AND end_date <= '{date}'
          AND COALESCE(ann_date, end_date) <= '{date}'
        ORDER BY ts_code, end_date DESC, ann_date DESC
        """
        df_fina = pd.read_sql(text(sql_fina), conn)
        if not df_fina.empty:
            map_fina = df_fina.set_index('ts_code').to_dict(orient='index')
    except Exception as e:
        print(f"   ⚠️ 财务数据拉取失败: {e}")
        try: conn.rollback()
        except: pass

    # 4. 拉取基础信息 (板块/ST)
    try:
        df_basic_info = (
            basic_info_frame
            if basic_info_frame is not None
            else pd.read_sql(
                text("SELECT ts_code, name, industry, market FROM stock_basic"), conn
            )
        )
        map_basic = df_basic_info.set_index('ts_code').to_dict(orient='index')
    except: 
        map_basic = {}
        try: conn.rollback() 
        except: pass

    picks = []
    target_date_str = str(date).replace('-', '')
    cnt_f1 = 0; cnt_f2 = 0
    
    # === [关键参数对齐] ===
    JE = 1.0            # 成交额阈值: 1亿元
    JE_PROFIT = 100000000 # 净利润阈值: 1亿元 (对应 COND4)
    
    for ts_code, group in df.groupby('ts_code'):
        # 长度保护
        if len(group) < 250: continue 
        
        curr = group.iloc[-1]
        # 停牌检查
        if curr['trade_date'].strftime('%Y%m%d') != target_date_str: continue

        # --- 1. 基础剔除 ---
        basic_info = map_basic.get(ts_code, {})
        name = basic_info.get('name', '')
        
        # 剔除: 科创(688), 北交(8/4), ST
        if ts_code.startswith(('688', '8', '4', '9')): continue
        if 'ST' in name: continue

        # --- 2. 财务门槛 (COND4 & COND5) ---
        fina = map_fina.get(ts_code, {})
        net_profit = fina.get('net_profit', 0) # 扣非净利
        yoy = fina.get('netprofit_yoy', 0)     # 增速
        
        # [严格对齐] 净利润 > 1亿 且 增速 > 0
        is_financially_strong = (
            (net_profit is not None and net_profit > JE_PROFIT) and 
            (yoy is not None and yoy > 0)
        )

        # --- 3. 技术形态 ---
        close = group['close']; s_open = group['open']; high = group['high']; low = group['low']
        c_now = curr['close']; o_now = curr['open']; h_now = curr['high']; l_now = curr['low']
        c_prev = group['close'].iloc[-2]
        amount_亿 = curr['amount']
        
        # 均线多头
        ma31 = close.rolling(31).mean().iloc[-1]
        ma63 = close.rolling(63).mean().iloc[-1]
        ma250 = close.rolling(250).mean().iloc[-1]
        cond_trend = (c_now > ma31) and (c_now > ma63) and (c_now > ma250)
        
        # 基础形态
        entity_pct = (c_now - o_now) / c_prev * 100 # 实体涨幅
        real_pct = curr['pct_chg']                  # 实际涨幅
        amp = (h_now - l_now) / c_prev * 100        # 振幅
        
        # 累计振幅 (3日)
        hhv3 = high.tail(3).max(); llv3 = low.tail(3).min()
        acc_amp = (hhv3 - llv3) / llv3 * 100
        
        # 是否涨停/一字板 (通达信 NOT(IS_LIMIT))
        is_limit = at_price_limit(c_now, curr['up_limit'])

        # --- 公式 1: 趋势共振 ---
        # 逻辑: 资金强 + 业绩强 + 形态稳
        try:
            past_21_pct = close.pct_change().tail(21) * 100
            cond2 = (past_21_pct >= 5.0).any() # 21天内有过大阳线
            
            f1_cond = (
                cond_trend and 
                (amount_亿 > JE) and
                is_financially_strong and  # [严格财务]
                cond2 and 
                (acc_amp <= 22) and 
                (c_now > o_now) and        # 收阳
                (entity_pct < 6) and       # 实体不大
                (amp >= 3) and             # 振幅够
                (not is_limit) and         # 未涨停
                (c_now > c_prev)           # 今日上涨
            )
            if f1_cond: cnt_f1 += 1
        except: f1_cond = False

        # --- 公式 2: 强庄控盘 ---
        # 逻辑: 资金强 + 无大阴线 + 长上影洗盘
        try:
            # 过去15天无大阴线 (跌幅 < -11)
            past_15_c = close.tail(15); past_15_o = s_open.tail(15)
            past_15_drop = (past_15_c - past_15_o) / past_15_o * 100
            has_big_drop = ((past_15_drop < -11) & (past_15_c < past_15_o)).any()
            
            # 上影线控制
            upper_shadow = h_now - max(c_now, o_now)
            entity_abs = abs(c_now - o_now)
            cond_shadow = (upper_shadow <= 1.5 * entity_abs) if entity_abs != 0 else (upper_shadow == 0)
            
            f2_cond = (
                cond_trend and 
                (amount_亿 > JE) and 
                (amp >= 3) and 
                (acc_amp <= 22) and
                (c_now > o_now) and
                (not has_big_drop) and     # 严格无大阴
                cond_shadow and
                (real_pct < 9) and (real_pct > 0) and 
                (not is_limit) and
                (c_now > c_prev)
            )
            if f2_cond: cnt_f2 += 1
        except: f2_cond = False

        if f1_cond or f2_cond:
            signals = []
            if f1_cond: signals.append("公式1(趋势共振)")
            if f2_cond: signals.append("公式2(强庄)")
            
            picks.append({
                '代码': ts_code, '名称': name, '行业': basic_info.get('industry', ''),
                '现价': c_now,
                '信号': " | ".join(signals), '成交额(亿)': amount_亿
            })

    print(f"   📊 结果统计: 公式1[{cnt_f1}] | 公式2[{cnt_f2}] | 总计[{len(picks)}] (严格对齐版)")
    
    df_picks = pd.DataFrame(picks)
    
    # 注入基本面数据 (防止Merge报错，使用直接合并)
    if not df_picks.empty:
        codes = df_picks['代码'].tolist()
        df_fina_full = get_fundamental_data(conn, date, codes)
        
        if not df_fina_full.empty:
            # 简单粗暴 Merge，不再计算列差集
            df_picks = pd.merge(df_picks, df_fina_full, left_on='代码', right_on='ts_code', how='left')
            
        try:
            sql_concepts = f"""SELECT ts_code as "代码", STRING_AGG(DISTINCT block_name, ', ') as concepts FROM tdx_concepts WHERE ts_code IN ('{"','".join(codes)}') GROUP BY ts_code"""
            df_concepts = pd.read_sql(text(sql_concepts), conn)
            df_picks = pd.merge(df_picks, df_concepts, on='代码', how='left')
            df_picks['聚合题材'] = df_picks.apply(lambda x: match_main_theme(x.get('concepts', ''), x['行业']), axis=1)
        except: 
            try: conn.rollback()
            except: pass

    return df_picks

def prepare_strategy_rows(date, df_picks):
    """Normalize report strategy frames to the database contract."""
    target_cols = ['trade_date', 'strategy_name', 'ts_code', 'stock_name', 'buy_price']
    if df_picks.empty:
        return pd.DataFrame(columns=target_cols)
    df_save = df_picks.copy()
    
    # 1. 防止 merge 带来的冗余列冲突
    if '代码' in df_save.columns and 'ts_code' in df_save.columns:
        df_save = df_save.drop(columns=['ts_code'])
    
    # 2. 列名映射
    col_map = {
        '战法': 'strategy_name',
        '代码': 'ts_code',
        '名称': 'stock_name', 
        '现价': 'buy_price'
    }
    df_save = df_save.rename(columns=col_map)
    
    # 3. 筛选列
    value_cols = ['strategy_name', 'ts_code', 'stock_name', 'buy_price']
    for c in value_cols:
        if c not in df_save.columns: df_save[c] = None
    df_save = df_save[value_cols]
    df_save['trade_date'] = date
    
    # 🔥 [核心修复] 在入库前，强制在这个 DataFrame 内部去重！
    # 确保 (日期, 策略, 代码) 组合是唯一的
    df_save = df_save.drop_duplicates(subset=['strategy_name', 'ts_code'])
    return df_save[target_cols]

def save_daily_picks(conn, date, df_picks, replace_date=False):
    """
    保存选股结果到数据库 (v13.13 强力去重版)
    """
    df_save = prepare_strategy_rows(date, df_picks)
    if df_save.empty:
        if replace_date:
            with engine.begin() as write_conn:
                write_conn.execute(
                    text("DELETE FROM strategy_picks WHERE trade_date = :date"),
                    {"date": date},
                )
        return

    try:
        if replace_date:
            with engine.begin() as write_conn:
                write_conn.execute(
                    text("DELETE FROM strategy_picks WHERE trade_date = :date"),
                    {"date": date},
                )
                df_save.to_sql('strategy_picks', write_conn, index=False, if_exists='append', method='multi')
            print(f"   💾 [DB] 已替换 {len(df_save)} 条选股记录")
            return

        # 4. 幂等性写入 (先删 DB 旧数据)
        strategies = df_save['strategy_name'].unique().tolist()
        if strategies:
            strat_str = "', '".join(strategies)
            conn.execute(text(f"DELETE FROM strategy_picks WHERE trade_date = '{date}' AND strategy_name IN ('{strat_str}')"))
            conn.commit()
            
        # 5. 写入新数据
        df_save.to_sql('strategy_picks', conn, index=False, if_exists='append', method='multi')
        print(f"   💾 [DB] 已更新 {len(df_save)} 条选股记录 ({strategies})")
        
    except Exception as e:
        print(f"   ⚠️ 保存数据库失败: {e}")
        try: conn.rollback()
        except: pass
        raise

def get_validation_data(conn, today_date):
    prev_sql = f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{today_date}'"; prev_date = conn.execute(text(prev_sql)).scalar()
    if not prev_date: return pd.DataFrame()
    print(f"   🔍 正在验证上一交易日 ({prev_date}) 的选股表现...")
    insp = inspect(conn); 
    if not insp.has_table('strategy_picks'): return pd.DataFrame()
    sql_picks = f"SELECT * FROM strategy_picks WHERE trade_date = '{prev_date}'"; df_picks = pd.read_sql(text(sql_picks), conn)
    if df_picks.empty: print(f"   ⚠️ 昨日 ({prev_date}) 无选股记录"); return pd.DataFrame()
    codes = tuple(df_picks['ts_code'].unique()); 
    if not codes: return pd.DataFrame()
    sql_price = f"SELECT ts_code, close as today_close, pct_chg as today_pct FROM daily_price WHERE trade_date = '{today_date}' AND ts_code IN {codes}"
    df_price = pd.read_sql(text(sql_price), conn)
    df_res = pd.merge(df_picks, df_price, on='ts_code', how='left')
    df_res['profit_pct'] = (df_res['today_close'] - df_res['buy_price']) / df_res['buy_price']
    df_res['result'] = df_res['profit_pct'].apply(lambda x: 'Win' if x > 0 else ('Draw' if x==0 else 'Loss'))
    return df_res[['strategy_name', 'ts_code', 'stock_name', 'buy_price', 'today_close', 'today_pct', 'profit_pct', 'result']]

# =========================================================
# 3. Excel 绘制
# =========================================================
def write_overview(
    writer, date, df_trend, df_idx, df_sent, memo, df_trend_5d,
    anatomy=None, data_warning="",
):
    """
    生成总览 Sheet (完整修复版：包含指数解剖)
    """
    # 1. 创建 Sheet (这一步非常关键，不能漏！)
    ws = writer.book.create_sheet('总览')
    writer.sheets['总览'] = ws
    ws.sheet_view.showGridLines = False
    ws.auto_filter.ref = ws.dimensions

    # ================= 左侧：原有内容 (A-I列) =================
    
    # 标题
    ws['A1'] = f"A股每日复盘报告 ({date})"
    ws['A1'].font = FONT_TITLE_BIG
    
    # 摘要区
    ws.merge_cells('A2:M4')
    summary = f"🌡️ 情绪: {memo['advice']} | 🐲 龙头: {memo['dragon']} | 📊 涨停: {memo['zt']} 家\n(昨日晋级率:{memo['promo']:.0%} | 修复率:{memo['repair']:.0%})"
    if data_warning:
        summary += f"\n⚠️ 数据降级：{data_warning}"
    ws['A2'] = summary
    ws['A2'].font = FONT_RED if data_warning else FONT_SUBTITLE
    ws['A2'].alignment = Alignment(vertical='center', indent=1, wrap_text=True)
    ws['A2'].fill = FILL_WARN if data_warning else FILL_LIGHT_GRAY

    # --- 模块1: 今日核心指数 ---
    start_row = 6
    ws.merge_cells(f'A{start_row}:D{start_row}')
    ws[f'A{start_row}'] = "📊 今日核心指数"
    ws[f'A{start_row}'].font = FONT_SUBTITLE
    
    headers = ['指数', '点位', '涨幅', '成交(亿)']
    for i, h in enumerate(headers):
        c = ws.cell(start_row+1, i+1, h)
        c.fill = FILL_HEADER_10; c.font = FONT_HEADER; c.alignment = Alignment(horizontal='center')

    for i, row in df_idx.iterrows():
        r = start_row + 2 + i
        ws.cell(r, 1, row['指数']).font = FONT_DATA_BOLD
        ws.cell(r, 2, row['点位']).number_format = FMT_NUM
        c = ws.cell(r, 3, row['涨幅'])
        c.number_format = FMT_PCT
        c.font = FONT_RED if row['涨幅'] > 0 else FONT_GREEN
        ws.cell(r, 4, row['成交(亿)']).number_format = FMT_AMT
    
    style_range(ws, f"A{start_row+2}:D{start_row+1+len(df_idx)}")

    # --- 模块2: 大盘5日趋势 ---
    trend_start_row = start_row + 2 + len(df_idx) + 2
    ws.merge_cells(f'A{trend_start_row}:F{trend_start_row}')
    ws[f'A{trend_start_row}'] = "📉 大盘5日趋势矩阵"
    ws[f'A{trend_start_row}'].font = FONT_SUBTITLE

    if not df_trend_5d.empty:
        c = ws.cell(trend_start_row+1, 1, "指数名称")
        c.fill = FILL_HEADER_20; c.font = FONT_HEADER
        dates = df_trend_5d.columns.tolist()
        for i, d in enumerate(dates):
            # d可能是日期对象或字符串，截取月日
            d_str = str(d)
            if len(d_str) >= 8: d_str = d_str[4:] 
            c = ws.cell(trend_start_row+1, i+2, d_str)
            c.fill = FILL_HEADER_20; c.font = FONT_HEADER; c.alignment = Alignment(horizontal='center')
        
        for i, (idx_name, row) in enumerate(df_trend_5d.iterrows()):
            r = trend_start_row + 2 + i
            ws.cell(r, 1, idx_name).font = FONT_DATA_BOLD
            for j, val in enumerate(row):
                c = ws.cell(r, j+2, val/100) # 修正：这里假设原始数据是百分数，除以100
                c.number_format = FMT_PCT
                c.font = FONT_RED if val > 0 else FONT_GREEN
        style_range(ws, f"A{trend_start_row+2}:F{trend_start_row+1+len(df_trend_5d)}")

    # --- 模块3: 多空情绪 PK ---
    col_pk = 6
    ws.merge_cells(f'F{start_row}:I{start_row}')
    ws[f'F{start_row}'] = "🔥 多空情绪 PK"
    ws[f'F{start_row}'].font = FONT_SUBTITLE
    
    pk_headers = ['指标', '昨日', '今日', '变化']
    for i, h in enumerate(pk_headers):
        c = ws.cell(start_row+1, col_pk+i, h)
        c.fill = FILL_HEADER_10; c.font = FONT_HEADER; c.alignment = Alignment(horizontal='center')
    
    if not df_sent.empty:
        for i, (idx, row) in enumerate(df_sent.iterrows()):
            r = start_row + 2 + i
            ws.cell(r, col_pk, idx)
            ws.cell(r, col_pk+1, row['昨日'])
            ws.cell(r, col_pk+2, row['今日'])
            c = ws.cell(r, col_pk+3, row['变化'])
            c.number_format = '+0;-0;0'
            c.font = FONT_RED if row['变化'] > 0 else FONT_GREEN
        style_range(ws, f"F{start_row+2}:I{start_row+1+len(df_sent)}")

    # --- 模块4: 30天情绪周期图表 ---
    chart_row = trend_start_row + 2 + len(df_trend_5d) + 2
    ws.merge_cells(f'A{chart_row}:I{chart_row}')
    ws[f'A{chart_row}'] = "📈 30天情绪周期"
    ws[f'A{chart_row}'].font = FONT_SUBTITLE
    
    if not df_trend.empty:
        # 图表源数据紧邻主区域。不能隐藏这些列，否则 Excel 默认不绘制隐藏数据；
        # 将列宽和字体压缩即可避免干扰，同时不把 used range 推到 AX:AZ。
        base_col = 15  # O:Q
        helper_font = Font(name='Consolas', size=1, color='FFFFFF')
        ws.cell(1, base_col, "Date"); ws.cell(1, base_col+1, "涨停数"); ws.cell(1, base_col+2, "炸板率(%)")
        for helper_col in range(base_col, base_col + 3):
            ws.column_dimensions[get_column_letter(helper_col)].width = 2
            ws.cell(1, helper_col).font = helper_font
        for i, row in df_trend.iterrows():
            ws.cell(i+2, base_col, row['trade_date'])
            ws.cell(i+2, base_col+1, row['zt_count'])
            ws.cell(i+2, base_col+2, row['broken_rate'] * 100)
            for helper_col in range(base_col, base_col + 3):
                ws.cell(i+2, helper_col).font = helper_font
            
        c1 = LineChart()
        c1.title = None; c1.y_axis.title = "数量 / 百分比点"
        data1 = Reference(
            ws,
            min_col=base_col+1,
            max_col=base_col+2,
            min_row=1,
            max_row=len(df_trend)+1,
        )
        categories = Reference(ws, min_col=base_col, min_row=2, max_row=len(df_trend)+1)
        c1.add_data(data1, titles_from_data=True)
        c1.set_categories(categories)
        c1.style = 13
        c1.height = 10; c1.width = 18
        ws.add_chart(c1, f"A{chart_row+1}")

    # ================= 右侧：深度指数解剖 (K列开始) =================
    if anatomy:
        start_col = 11  # K列
        r = 6
        
        # 1. 大标题
        ws.merge_cells(start_row=r, start_column=start_col, end_row=r, end_column=start_col+3)
        ws.cell(r, start_col, "🧠 深度指数解剖 (谁在说谎?)").font = FONT_SUBTITLE
        r += 2

        # 2. 风格暗战
        ws.cell(r, start_col, "⚖️ 风格暗战").font = FONT_HEADER
        ws.merge_cells(start_row=r, start_column=start_col+1, end_row=r, end_column=start_col+3)
        c_msg = ws.cell(r, start_col+1, anatomy['style_msg'])
        c_msg.font = FONT_RED if anatomy['style_color'] == 'RED' else (FONT_GREEN if anatomy['style_color'] == 'GREEN' else FONT_DATA_BOLD)
        c_msg.alignment = Alignment(horizontal='left')
        
        r += 1
        ws.cell(r, start_col, "权重股均涨:").font = FONT_DATA
        c = ws.cell(r, start_col+1, anatomy['big_mean']) 
        c.number_format = FMT_PCT
        c.font = FONT_RED if anatomy['big_mean']>0 else FONT_GREEN
        
        ws.cell(r, start_col+2, "小票均涨:").font = FONT_DATA
        c = ws.cell(r, start_col+3, anatomy['small_mean'])
        c.number_format = FMT_PCT
        c.font = FONT_RED if anatomy['small_mean']>0 else FONT_GREEN
        
        r += 1
        ws.cell(r, start_col, "涨跌中位数:").font = FONT_DATA
        c = ws.cell(r, start_col+1, anatomy['median_chg'])
        c.number_format = FMT_PCT
        ws.cell(r, start_col+2, f"🔴{anatomy['up_count']} / 🟢{anatomy['down_count']}").font = FONT_DATA
        
        # 边框装饰
        style_range(ws, f"{get_column_letter(start_col)}{r-2}:{get_column_letter(start_col+3)}{r}")
        r += 2

        # 3. 指数杠杆
        ws.merge_cells(start_row=r, start_column=start_col, end_row=r, end_column=start_col+1)
        ws.cell(r, start_col, "🏋️ 护盘/拉升主力").font = FONT_HEADER
        ws.cell(r, start_col).fill = FILL_HEADER_10
        
        ws.merge_cells(start_row=r, start_column=start_col+2, end_row=r, end_column=start_col+3)
        ws.cell(r, start_col+2, "💣 砸盘/做空主力").font = FONT_HEADER
        ws.cell(r, start_col+2).fill = FILL_HEADER_20
        r += 1

        for i in range(5):
            curr_r = r + i
            # 左边：拉升
            if i < len(anatomy['pullers']):
                p = anatomy['pullers'][i]
                ws.cell(curr_r, start_col, f"{p['name']}").font = FONT_DATA_BOLD
                c = ws.cell(curr_r, start_col+1, p['pct_chg'] / 100) # 修正单位
                c.number_format = FMT_PCT; c.font = FONT_RED
            
            # 右边：砸盘
            if i < len(anatomy['draggers']):
                d = anatomy['draggers'][i]
                ws.cell(curr_r, start_col+2, f"{d['name']}").font = FONT_DATA_BOLD
                c = ws.cell(curr_r, start_col+3, d['pct_chg'] / 100) # 修正单位
                c.number_format = FMT_PCT; c.font = FONT_GREEN
        
        r += 6

        # 4. 板块合力
        ws.merge_cells(start_row=r, start_column=start_col, end_row=r, end_column=start_col+1)
        ws.cell(r, start_col, "🔥 做多板块 Top3").font = FONT_HEADER
        
        ws.merge_cells(start_row=r, start_column=start_col+2, end_row=r, end_column=start_col+3)
        ws.cell(r, start_col+2, "🧊 做空板块 Top3").font = FONT_HEADER
        r += 1

        for i in range(3):
            curr_r = r + i
            if i < len(anatomy['sector_up']):
                s = anatomy['sector_up'][i]
                ws.cell(curr_r, start_col, s['name']).font = FONT_DATA
                c = ws.cell(curr_r, start_col+1, f"贡献{int(s['val']/10000)}w"); c.font = FONT_RED

            if i < len(anatomy['sector_down']):
                s = anatomy['sector_down'][i]
                ws.cell(curr_r, start_col+2, s['name']).font = FONT_DATA
                c = ws.cell(curr_r, start_col+3, f"贡献{int(s['val']/10000)}w"); c.font = FONT_GREEN

        # 设置列宽
        ws.column_dimensions['A'].width = 12
        ws.column_dimensions['F'].width = 12
        ws.column_dimensions['K'].width = 15
        ws.column_dimensions['L'].width = 12
        ws.column_dimensions['M'].width = 15
        ws.column_dimensions['N'].width = 12

# def write_sub_ladder(ws, df, start_col, title, color_fill):
#     ws.cell(2, start_col, title).fill = color_fill; ws.cell(2, start_col, title).font = FONT_HEADER; ws.cell(2, start_col, title).alignment = Alignment(horizontal='center'); ws.merge_cells(start_row=2, start_column=start_col, end_row=2, end_column=start_col+5)
#     headers = ['连板', '名称', '代码', '行业', '题材', '聚合题材', '涨幅']; 
#     for i, h in enumerate(headers): c = ws.cell(3, start_col+i, h); c.fill = color_fill; c.font = FONT_HEADER; c.alignment = Alignment(horizontal='center')
#     row = 4
#     for limit in sorted(df['limit_times'].unique(), reverse=True):
#         group = df[df['limit_times'] == limit]; ws.merge_cells(start_row=row, start_column=start_col, end_row=row+len(group)-1, end_column=start_col)
#         c = ws.cell(row, start_col, f"{limit}板"); c.font=FONT_RED if limit>=3 else FONT_DATA_BOLD; c.alignment=Alignment(horizontal='center', vertical='center'); 
#         if limit>=3: c.fill=FILL_WARN
#         for _, stock in group.iterrows():
#             ws.cell(row, start_col+1, stock['name']).font = FONT_DATA; ws.cell(row, start_col+2, stock['ts_code']).font = FONT_DATA; ws.cell(row, start_col+3, stock['industry']).font = FONT_DATA; ws.cell(row, start_col+4, stock['concepts']).font = FONT_DATA
#             ws.cell(row, start_col+5, stock['agg_theme']).font = FONT_BLUE
#             c = ws.cell(row, start_col+6, stock['pct']); c.number_format=FMT_PCT; c.font=FONT_RED
#             for col in range(start_col, start_col+7): ws.cell(row, col).border = BORDER_THIN
#             row += 1
#     ws.column_dimensions[get_column_letter(start_col+1)].width = 10; ws.column_dimensions[get_column_letter(start_col+4)].width = 25; ws.column_dimensions[get_column_letter(start_col+5)].width = 15

def write_sub_ladder(ws, df, start_col, title, color_fill):
    # 标题栏
    ws.cell(2, start_col, title).fill = color_fill
    ws.cell(2, start_col, title).font = FONT_HEADER
    ws.cell(2, start_col, title).alignment = Alignment(horizontal='center')
    # 合并单元格 (扩宽到 10 列)
    ws.merge_cells(start_row=2, start_column=start_col, end_row=2, end_column=start_col+9)
    
    # 表头
    headers = ['连板', '触板时间(约)', '状态', '较前日成交额倍数', '名称', '代码', '行业', '题材', '聚合题材', '涨幅']
    for i, h in enumerate(headers): 
        c = ws.cell(3, start_col+i, h)
        c.fill = color_fill
        c.font = FONT_HEADER
        c.alignment = Alignment(horizontal='center')

    row = 4
    # 按高度遍历
    unique_limits = sorted(df['limit_times'].unique(), reverse=True)
    
    # [核心] 检查断层
    all_limits = list(range(max(unique_limits), 0, -1)) if unique_limits else []
    # 这里的 all_limits 逻辑可以简化，直接遍历 unique_limits 即可，
    # 如果想做断层空行，逻辑会复杂点，这里先保证数据显示完美。

    for limit in unique_limits:
        group = df[df['limit_times'] == limit]
        
        # 写入左侧合并的 "N板"
        ws.merge_cells(start_row=row, start_column=start_col, end_row=row+len(group)-1, end_column=start_col)
        c = ws.cell(row, start_col, f"{limit}板")
        c.font = FONT_RED if limit >= 3 else FONT_DATA_BOLD
        c.alignment = Alignment(horizontal='center', vertical='center')
        if limit >= 3: c.fill = FILL_WARN
        
        for _, stock in group.iterrows():
            # 时间
            ws.cell(row, start_col+1, stock['first_limit_time']).font = FONT_DATA
            
            # 状态 (上色)
            status = stock['status']
            c_status = ws.cell(row, start_col+2, status)
            c_status.font = FONT_DATA_BOLD
            if "缩量" in status: c_status.font = FONT_BLUE
            elif "爆量" in status: c_status.font = FONT_RED
            elif "死亡" in status: c_status.font = FONT_GREEN # 绿色警示
            
            # 量比
            c_vol = ws.cell(row, start_col+3, stock['vol_ratio'])
            c_vol.number_format = '0.0'
            
            # 基础信息
            ws.cell(row, start_col+4, stock['name']).font = FONT_DATA_BOLD
            ws.cell(row, start_col+5, stock['ts_code']).font = FONT_DATA
            ws.cell(row, start_col+6, stock['industry']).font = FONT_DATA
            ws.cell(row, start_col+7, stock['concepts']).font = FONT_DATA
            ws.cell(row, start_col+8, stock['agg_theme']).font = FONT_BLUE
            
            # 涨幅
            c_pct = ws.cell(row, start_col+9, stock['pct'])
            c_pct.number_format = FMT_PCT
            c_pct.font = FONT_RED
            
            # 画边框
            for col in range(start_col, start_col+10): 
                ws.cell(row, col).border = BORDER_THIN
            
            row += 1
            
    # 调整列宽
    ws.column_dimensions[get_column_letter(start_col+1)].width = 10 # 时间
    ws.column_dimensions[get_column_letter(start_col+2)].width = 12 # 状态
    ws.column_dimensions[get_column_letter(start_col+4)].width = 10 # 名称
    ws.column_dimensions[get_column_letter(start_col+7)].width = 20 # 题材
    ws.column_dimensions[get_column_letter(start_col+8)].width = 15 # 聚合

# def write_ladder(writer, df):
#     if df.empty: return
#     ws = writer.book.create_sheet('连板梯队'); ws.sheet_view.showGridLines = False; ws.auto_filter.ref = ws.dimensions
#     ws['A1'] = "🚀 全市场连板梯队分布"; ws['A1'].font = FONT_TITLE_BIG
#     df['board'] = df['ts_code'].apply(get_board_type)
#     if not df[df['board'] == 10].empty: write_sub_ladder(ws, df[df['board'] == 10], 1, "🟦 主板 (10cm)", FILL_HEADER_10)
#     if not df[df['board'] == 20].empty: write_sub_ladder(ws, df[df['board'] == 20], 9, "🟧 创/科 (20cm)", FILL_HEADER_20)
#     if not df[df['board'] == 30].empty: write_sub_ladder(ws, df[df['board'] == 30], 17, "🟥 北交所 (30cm)", FILL_HEADER_30)

def write_ladder(writer, df):
    if df.empty: return
    ws = writer.book.create_sheet('连板梯队')
    ws.sheet_view.showGridLines = False
    ws.auto_filter.ref = ws.dimensions
    
    ws['A1'] = "🚀 全市场连板梯队分布 (含情绪定性)"
    ws['A1'].font = FONT_TITLE_BIG
    
    df['board'] = df['ts_code'].apply(get_board_type)
    
    # 调整起始列 (因为每个板块现在占 10 列，所以间隔要大)
    # 主板：1列开始
    if not df[df['board'] == 10].empty: 
        write_sub_ladder(ws, df[df['board'] == 10], 1, "🟦 主板 (10cm)", FILL_HEADER_10)
        
    # 创业板：13列开始 (中间留空2列)
    if not df[df['board'] == 20].empty: 
        write_sub_ladder(ws, df[df['board'] == 20], 13, "🟧 创/科 (20cm)", FILL_HEADER_20)
        
    # 北交所：25列开始
    if not df[df['board'] == 30].empty: 
        write_sub_ladder(ws, df[df['board'] == 30], 25, "🟥 北交所 (30cm)", FILL_HEADER_30)

def write_rotation(writer, df, name, color_type='red'):
    if df.empty: return
    df.to_excel(writer, sheet_name=name); ws = writer.sheets[name]; ws.freeze_panes = 'B2'; ws.auto_filter.ref = ws.dimensions
    for row in ws.iter_rows():
        for cell in row: cell.border=BORDER_THIN; cell.alignment=Alignment(horizontal='center')
        if row[0].row == 1: 
            for cell in row: cell.fill=FILL_HEADER_10; cell.font=FONT_HEADER
    last_col = get_column_letter(len(df.columns)+1); last_row = len(df)+1
    if color_type == 'red': rule = ColorScaleRule(start_type='num',start_value=0,start_color='FFFFFF',end_type='percentile',end_value=90,end_color='FF6666')
    else: rule = ColorScaleRule(start_type='num',start_value=-5,start_color='63BE7B',mid_type='num',mid_value=0,mid_color='FFFFFF',end_type='num',end_value=5,end_color='F8696B')
    ws.conditional_formatting.add(f"B2:{last_col}{last_row}", rule); ws.column_dimensions['A'].width=18

def write_broken(writer, df):
    if df.empty: return
    ws = writer.book.create_sheet('炸板大面'); ws.sheet_view.showGridLines = False; ws.auto_filter.ref = ws.dimensions
    headers = ['代码', '名称', '行业', '聚合题材', '收盘价', '当日涨幅', '从涨停回落', '成交(亿)']; 
    for i, h in enumerate(headers): c=ws.cell(1, i+1, h); c.fill=FILL_HEADER_10; c.font=FONT_HEADER
    for i, row in df.iterrows():
        r = i+2; ws.cell(r,1,row['ts_code']); ws.cell(r,2,row['name']); ws.cell(r,3,row['industry']); ws.cell(r,4,row['agg_theme']).font=FONT_BLUE
        ws.cell(r,5,row['close']).number_format=FMT_NUM; c=ws.cell(r,6,row['pct']); c.number_format=FMT_PCT; c.font=FONT_RED if row['pct']>0 else FONT_GREEN; c=ws.cell(r,7,row['drop_pct']); c.number_format=FMT_PCT; ws.cell(r,8,row['amount']).number_format=FMT_AMT
    ws.conditional_formatting.add(f"G2:G{len(df)+1}", ColorScaleRule(start_type='num',start_value=-0.15,start_color='63BE7B',mid_type='num',mid_value=-0.05,mid_color='FFFFFF',end_type='num',end_value=0,end_color='FFFFFF'))

def write_toplist(writer, df):
    if df.empty: return
    ws = writer.book.create_sheet('龙虎榜')
    ws.sheet_view.showGridLines = False
    ws.auto_filter.ref = ws.dimensions
    
    # === 表头定义 (9列) ===
    # 恢复了 "总成交(亿)"，保留了新旧所有字段
    headers = ['代码', '名称', '净买入(亿)', '总成交(亿)', '筹码结构', '席位画像', '买入集中度', 'Top买家', '上榜原因']
    
    # 样式设置
    for i, h in enumerate(headers): 
        c = ws.cell(1, i+1, h)
        c.fill = FILL_HEADER_10
        c.font = FONT_HEADER
        c.alignment = Alignment(horizontal='center')
        
    for i, (index, row) in enumerate(df.iterrows()):
        r = i + 2
        # 1. 代码
        ws.cell(r, 1, row['ts_code']).font = FONT_DATA
        
        # 2. 名称
        ws.cell(r, 2, row['name']).font = FONT_DATA_BOLD
        
        # 3. 净买入 (红绿)
        c_net = ws.cell(r, 3, row['net_buy'])
        c_net.number_format = FMT_AMT
        c_net.font = FONT_RED if row['net_buy'] > 0 else FONT_GREEN
        
        # 4. 总成交 (恢复)
        c_total = ws.cell(r, 4, row['total'])
        c_total.number_format = FMT_AMT
        c_total.font = FONT_DATA
        
        # 5. 筹码结构 (新 - 核心博弈)
        struct = row['筹码结构']
        c_struct = ws.cell(r, 5, struct)
        c_struct.font = FONT_DATA_BOLD
        c_struct.alignment = Alignment(horizontal='center')
        if "一家独大" in struct: c_struct.font = FONT_GREEN # 风险
        if "游资合力" in struct: c_struct.font = FONT_RED   # 机会
        
        # 6. 席位画像 (旧名新用 - 标签化)
        tag = row['席位画像']
        c_tag = ws.cell(r, 6, tag)
        c_tag.font = FONT_BLUE
        if "机构大买" in tag: c_tag.font = FONT_RED
        if "砸盘" in tag: c_tag.font = FONT_GREEN
        
        # 7. 集中度 (旧)
        ws.cell(r, 7, row['买入集中度']).alignment = Alignment(horizontal='center')
        
        # 8. Top买家 (旧 - 详细名单)
        ws.cell(r, 8, row['Top买家']).font = FONT_DATA 
        
        # 9. 原因 (旧)
        ws.cell(r, 9, row['reason']).font = FONT_DATA
        
    # === 列宽微调 ===
    ws.column_dimensions['B'].width = 12 # 名称
    ws.column_dimensions['E'].width = 18 # 筹码结构 (稍微宽点)
    ws.column_dimensions['F'].width = 25 # 席位画像
    ws.column_dimensions['H'].width = 50 # Top买家 (最宽)
    ws.column_dimensions['I'].width = 30 # 原因

# def write_sector_rank(writer, df):
#     if df.empty: return
#     ws = writer.book.create_sheet('🔥题材风向标'); ws.sheet_view.showGridLines = False; ws.auto_filter.ref = ws.dimensions
#     headers = ['排名', '题材名称', '综合评分', '涨停家数', '最高连板', '主力净流入(亿)']; 
#     for i, h in enumerate(headers): c=ws.cell(1, i+1, h); c.fill=FILL_HEADER_20; c.font=FONT_HEADER
#     for i, (index, row) in enumerate(df.iterrows()):
#         r = i+2; ws.cell(r,1,i+1).font=FONT_DATA_BOLD; ws.cell(r,2,row['block_name']).font=FONT_DATA_BOLD; ws.cell(r,3,row['score']).number_format='0.0'; ws.cell(r,4,row['limit_count']); ws.cell(r,5,f"{row['max_height']}板").font=FONT_RED; c=ws.cell(r,6,row['net_flow']); c.number_format=FMT_AMT; c.font=FONT_RED if row['net_flow']>0 else FONT_GREEN
#     ws.column_dimensions['B'].width=15

def write_strategies(writer, df):
    if df.empty: return
    ws = writer.book.create_sheet('⚔️战法精选'); ws.sheet_view.showGridLines = False; ws.auto_filter.ref = ws.dimensions
    
    has_fina = 'pe_ttm' in df.columns
    headers = ['战法名称', '代码', '名称', '行业', '聚合题材', '现价', 'PE(动)', '流通市值(亿)', '预期', '参数详情']
    if not has_fina: headers = ['战法名称', '代码', '名称', '行业', '聚合题材', '现价', '预期', '参数详情']
        
    for i, h in enumerate(headers): c=ws.cell(1, i+1, h); c.fill=FILL_HEADER_10; c.font=FONT_HEADER
    
    for i, row in df.iterrows():
        r = i+2
        c_name = ws.cell(r,1,row['战法']); c_name.font=FONT_PURPLE; 
        if "竞价" in row['战法']: c_name.font=FONT_GOLD 
        if "逆势" in row['战法']: c_name.font=FONT_BLUE 
        
        ws.cell(r,2,row['代码']); ws.cell(r,3,row['名称']).font=FONT_DATA_BOLD; ws.cell(r,4,row['行业']); 
        ws.cell(r,5,row.get('agg_theme', '')).font=FONT_BLUE
        ws.cell(r,6,row['现价']).number_format=FMT_NUM
        
        if has_fina:
            pe = row.get('pe_ttm', 0); c_pe = ws.cell(r,7, pe); c_pe.number_format='0.0'
            if 0 < pe < 30: c_pe.font = FONT_GREEN 
            
            cmv = row.get('circ_mv_val', 0); c_cmv = ws.cell(r,8, cmv); c_cmv.number_format=FMT_AMT
            if cmv > 500: c_cmv.font = FONT_PURPLE 
            
            ws.cell(r,9,"待验证").font=Font(name='Consolas', size=10, italic=True, color='808080')
            ws.cell(r,10,row['参数详情'])
        else:
            ws.cell(r,7,"待验证").font=Font(name='Consolas', size=10, italic=True, color='808080')
            ws.cell(r,8,row['参数详情'])
            
    ws.column_dimensions['A'].width=18; ws.column_dimensions['H'].width=12; ws.column_dimensions['E'].width=15

def write_accumulation_strategy(writer, df):
    ws = writer.book.create_sheet('🔮 蓄势爆发'); ws.sheet_view.showGridLines = False; ws.auto_filter.ref = ws.dimensions
    has_fina = 'roe' in df.columns
    headers = ['代码', '名称', '行业', '现价', 'PE(动)', 'ROE%', '净利增速%', '波动率', '量比', 'RS强度', '状态', '参数详情']
    if not has_fina: headers = ['代码', '名称', '行业', '现价', '波动率', '量比', 'RS强度', '状态', '参数详情']
    for i, h in enumerate(headers): c=ws.cell(1, i+1, h); c.fill=FILL_HEADER_ACC; c.font=FONT_HEADER; c.alignment=Alignment(horizontal='center')
    if df.empty:
        ws.cell(2, 1, "暂无符合 [双优+蓄势] 模式的标的").font = FONT_DATA
        return
    for i, row in df.iterrows():
        r = i+2
        ws.cell(r,1,row['代码']); ws.cell(r,2,row['名称']).font=FONT_DATA_BOLD; ws.cell(r,3,row['行业']); ws.cell(r,4,row['现价']).number_format=FMT_NUM
        if has_fina:
            ws.cell(r,5,row.get('pe_ttm', 0)).number_format='0.0'
            roe = row.get('roe', 0); c_roe = ws.cell(r,6, roe); c_roe.number_format='0.0'
            if roe > 15: c_roe.font = FONT_RED 
            g = row.get('netprofit_yoy', 0); c_g = ws.cell(r,7, g); c_g.number_format='0.0'
            if g > 30: c_g.font = FONT_RED 
            ws.cell(r,8,row['波动率']).font=FONT_DATA; ws.cell(r,9,row['量比']).font=FONT_RED; ws.cell(r,10,row['RS强度'])
            c_status = ws.cell(r,11,row['状态'])
            if "双优" in row['状态']: c_status.font = FONT_RED; c_status.fill = FILL_WARN
            ws.cell(r,12,row['参数详情'])
        else:
            ws.cell(r,5,row['波动率']).font=FONT_DATA; ws.cell(r,6,row['量比']).font=FONT_RED; ws.cell(r,7,row['RS强度'])
            c_status = ws.cell(r,8,row['状态'])
            if "双优" in row['状态']: c_status.font = FONT_RED; c_status.fill = FILL_WARN
            ws.cell(r,9,row['参数详情'])
    ws.column_dimensions['L'].width=20

def write_main_force_sheet(writer, df):
    """
    [Updated] 写入主力控盘/多策略选股 Sheet
    """
    sheet_name = '👹 主力控盘'
    has_fina = 'circ_mv_val' in df.columns
    
    # 调整列顺序
    cols_order = ['代码', '名称', '行业', '聚合题材', '现价', 'circ_mv_val', '信号', '成交额(亿)']
    headers = ['代码', '名称', '行业', '聚合题材', '现价', '流通市值(亿)', '信号', '成交额(亿)']
    
    if not has_fina:
        cols_order.remove('circ_mv_val')
        headers.remove('流通市值(亿)')

    if df.empty:
        pd.DataFrame(columns=headers).to_excel(writer, sheet_name=sheet_name, index=False)
        return

    # 写入数据
    df[cols_order].to_excel(writer, sheet_name=sheet_name, index=False, header=headers)
    
    ws = writer.sheets[sheet_name]; ws.sheet_view.showGridLines = False; ws.auto_filter.ref = ws.dimensions
    
    # 样式定义
    thin_border = Border(left=Side(style='thin', color='D9D9D9'), right=Side(style='thin', color='D9D9D9'), top=Side(style='thin', color='D9D9D9'), bottom=Side(style='thin', color='D9D9D9'))
    fill_header = FILL_HEADER_FORCE
    font_header = FONT_HEADER
    
    # 获取列索引
    try: signal_idx = headers.index('信号') + 1
    except: signal_idx = -1
    
    try: theme_idx = headers.index('聚合题材') + 1
    except: theme_idx = -1
    
    try: mv_idx = headers.index('流通市值(亿)') + 1
    except: mv_idx = -1

    for row in range(1, len(df) + 2):
        for col in range(1, len(headers) + 1):
            cell = ws.cell(row=row, column=col)
            cell.border = thin_border
            
            if row == 1:
                cell.fill = fill_header; cell.font = font_header; cell.alignment = Alignment(horizontal='center', vertical='center')
            else:
                cell.alignment = Alignment(horizontal='center', vertical='center')
                # 信号列着色
                if col == signal_idx:
                    val = str(cell.value)
                    if '|' in val: cell.fill = PatternFill(start_color="E6E6FA", end_color="E6E6FA", fill_type="solid")
                    if "起爆" in val: cell.font = FONT_RED
                # 题材列换行
                if col == theme_idx:
                     cell.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True); cell.font = FONT_BLUE
                # 市值列格式化
                if col == mv_idx:
                    cell.number_format = FMT_AMT

    print(f"   ✅ [Excel] {sheet_name} 写入完成。")
    ws.column_dimensions['D'].width=15
    if signal_idx > 0:
        ws.column_dimensions[get_column_letter(signal_idx)].width=25

def write_validation(writer, df):
    if df.empty: return
    ws = writer.book.create_sheet('昨日战法验证'); ws.sheet_view.showGridLines = False; ws.auto_filter.ref = ws.dimensions
    headers = ['战法名称', '代码', '名称', '昨日入场价', '今日收盘', '今日涨幅', '单日盈亏', '结果']; 
    for i, h in enumerate(headers): c=ws.cell(1, i+1, h); c.fill=FILL_HEADER_20; c.font=FONT_HEADER
    for i, row in df.iterrows():
        r = i+2; ws.cell(r,1,row['strategy_name']); ws.cell(r,2,row['ts_code']); ws.cell(r,3,row['stock_name']); ws.cell(r,4,row['buy_price']).number_format=FMT_NUM; ws.cell(r,5,row['today_close']).number_format=FMT_NUM; c=ws.cell(r,6,row['today_pct']/100); c.number_format=FMT_PCT; 
        if row['today_pct'] > 0: c.font = FONT_RED
        elif row['today_pct'] < 0: c.font = FONT_GREEN
        c=ws.cell(r,7,row['profit_pct']); c.number_format=FMT_PCT; res = row['result']; c_res = ws.cell(r,8,res); 
        if res == 'Win': c_res.font = FONT_RED; c_res.fill = FILL_WARN
        elif res == 'Loss': c_res.font = FONT_GREEN
    ws.column_dimensions['A'].width=15

def get_weekly_top_30(conn, current_date):
    """
    获取最近 4 个自然周的周涨幅 Top30
    逻辑：
    1. 无论周几运行，都锚定到“最近的一个周五” (含今日)
    2. 向前推 4 周
    3. 这样周五运行时包含本周，非周五运行时只显示历史完整周
    """
    curr_dt = pd.to_datetime(current_date)
    
    # 计算最近的周五作为锚点
    # 如果今天是周五(4)，offset=0，锚点是今天
    # 如果今天是周四(3)，offset=6，锚点是上周五
    # 如果今天是周一(0)，offset=3，锚点是上周五
    days_to_subtract = (curr_dt.weekday() - 4) % 7
    anchor_friday = curr_dt - pd.Timedelta(days=days_to_subtract)
    
    print(f"   📅 [周涨幅] 锚定周五: {anchor_friday.strftime('%Y%m%d')} (当前: {current_date})")

    # 生成最近 4 个周五的日期列表
    target_fridays = [(anchor_friday - pd.Timedelta(weeks=i)) for i in range(4)]
    
    # 确定拉取数据的起止时间 (多取2周防备跨年或长假)
    start_date = (target_fridays[-1] - pd.Timedelta(weeks=2)).strftime('%Y%m%d')
    end_date = anchor_friday.strftime('%Y%m%d')

    # 拉取日线数据
    sql = f"""
    SELECT dp.ts_code, dp.trade_date, dp.close, sb.name, sb.industry
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date >= '{start_date}' AND dp.trade_date <= '{end_date}'
    """
    df = pd.read_sql(text(sql), conn)
    
    if df.empty: return None
        
    df['trade_date'] = pd.to_datetime(df['trade_date'])

    # 数据透视 & 重采样 (按周五)
    base_info = df[['ts_code', 'name', 'industry']].drop_duplicates('ts_code').set_index('ts_code')
    pivot_close = df.pivot(index='trade_date', columns='ts_code', values='close')
    weekly_close = pivot_close.resample('W-FRI').last()
    weekly_pct = weekly_close.pct_change(fill_method=None)

    final_df = pd.DataFrame()

    # 遍历我们计算出的 4 个目标周五
    for target_dt in target_fridays:
        # 在 resampled 数据中找这个日期 (容错：防止长假导致日期偏移)
        # 我们尝试找最近的日期，或者精确匹配
        if target_dt not in weekly_pct.index:
            # 尝试找该周的实际交易日 (比如周五休市，数据会落在周四)
            # 简单策略：找该周内存在的数据
            # 这里为了精准，如果精确匹配不到，可能说明那周休市，暂且跳过
            continue

        week_label = target_dt.strftime('%Y%m%d')
        series = weekly_pct.loc[target_dt].dropna()
        
        if series.empty: continue
            
        # 取 Top 30
        top30 = series.sort_values(ascending=False).head(30)
        
        # 组装
        tmp = pd.DataFrame({
            '周五日期': week_label,
            '排名': range(1, len(top30) + 1),
            '代码': top30.index,
            '周涨幅%': (top30 * 100).round(2)
        })
        
        tmp = tmp.merge(base_info, left_on='代码', right_index=True, how='left')
        final_df = pd.concat([final_df, tmp], ignore_index=True)

    if final_df.empty: return None

    # 整理列顺序
    final_df = final_df[['周五日期', '排名', '代码', 'name', 'industry', '周涨幅%']]
    final_df.columns = ['统计截止日', '排名', '代码', '名称', '行业', '周涨幅%']
    return final_df

def export_super_report(target_date=None):
    print("🚀 生成 [V15.1 题材作战室版] 报表...")
    conn = engine.connect()
    if target_date:
        latest_date = validate_trade_date(target_date)
        exists = conn.execute(
            text("SELECT 1 FROM daily_price WHERE trade_date = :date LIMIT 1"),
            {"date": latest_date},
        ).scalar()
        if not exists:
            conn.close()
            raise RuntimeError(f"daily_price 中不存在目标日期 {latest_date}")
    else:
        latest_date, _ = get_latest_date(conn)
    missing_sources = missing_daily_sources(engine, latest_date)
    data_warning = source_gap_warning(missing_sources)
    if data_warning:
        print(f"   ⚠️ {data_warning}")
    print(f"   📅 报表日期: {latest_date}")
    
    # ================= 1. 数据准备阶段 =================
    # 1.1 风向标 & 基础数据
    df_sector = get_sector_ranking(conn, latest_date)
    top_targets = [n.split(' [')[0] for n in df_sector['block_name'].tolist()] if not df_sector.empty else []
    
    df_trend = get_sentiment_trend(conn, latest_date)
    df_idx = get_market_indices(conn, latest_date)
    df_sent = get_sentiment_pk(conn, latest_date)
    memo = get_overview_memo(conn, latest_date)
    
    df_ladder = get_ladder_detail(conn, latest_date)
    df_mid = get_mid_army(conn, latest_date)               # 中军 (新)
# 获取涨停家数 (用于标题)
    mood = get_overview_memo(conn, latest_date) 
    limit_count = mood['zt']

    df_broken = get_broken_detail(conn, latest_date)
    df_top = get_top_list(conn, latest_date)
    
    df_lim_rot = get_rotation_data(conn, latest_date, 'limit', target_list=top_targets)
    df_fnd_rot = get_rotation_data(conn, latest_date, 'fund', target_list=top_targets)
    df_ind_rot = get_rotation_data(conn, latest_date, 'industry')
    
    # 1.2 策略选股
    # 题材排名是报表里的重查询；本次运行只计算一次，
    # 供战法与蓄势筛选共享，避免同一 SQL/聚合重复三遍。
    df_strategy = get_strategy_picks(conn, latest_date, df_sector=df_sector)
    df_accumulation = get_accumulation_picks(
        conn, latest_date, df_sector=df_sector,
    )
    df_main_force = get_main_force_picks(conn, latest_date) 
    
    df_trend_5d = get_market_trend_5d(conn, latest_date)
    df_val = get_validation_data(conn, latest_date)

    # 1.3 [新增] 指数深度解剖数据 (提前准备好)
    anatomy_data = get_index_anatomy(conn, latest_date)

    # 1.4 [新增] 4周涨幅榜数据
    df_weekly = get_weekly_top_30(conn, latest_date)
    
    # ================= 2. 保存与验证 =================
    frames_to_save = [df_strategy]
    if not df_main_force.empty:
        df_main_force['战法'] = '👹 主力控盘'
        frames_to_save.append(df_main_force)
    combined_picks = pd.concat(frames_to_save, ignore_index=True, sort=False)
    save_daily_picks(conn, latest_date, combined_picks, replace_date=True)

    # ================= 3. 统一写入 Excel (只开一次!) =================
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    report_dir = os.path.join(base_dir, 'reports')
    if not os.path.exists(report_dir): os.makedirs(report_dir)
    filename = f"复盘_{latest_date}_专业版.xlsx"
    full_path = os.path.join(report_dir, filename)
    
    # 🔥 关键：在一个 with 块里写完所有东西
    with pd.ExcelWriter(full_path, engine='openpyxl') as writer:
        # 1. 总览 (传入指数解剖数据)
        write_overview(
            writer, latest_date, df_trend, df_idx, df_sent, memo, df_trend_5d,
            anatomy=anatomy_data, data_warning=data_warning,
        )
        
        # 2. 核心详情
        write_ladder(writer, df_ladder)
        write_sector_rank(writer, df_sector, df_ladder, df_mid, limit_count)
        write_broken(writer, df_broken)
        write_toplist(writer, df_top)
        
        # 3. 轮动矩阵
        write_rotation(writer, df_lim_rot, '情绪轮动(题材)', 'red')
        write_rotation(writer, df_fnd_rot, '资金轮动(题材)', 'mix')
        write_rotation(writer, df_ind_rot, '行业资金(行业)', 'mix')
        
        # 4. 战法选股
        write_strategies(writer, df_strategy)
        write_accumulation_strategy(writer, df_accumulation)
        write_main_force_sheet(writer, df_main_force)

        # 5. [新增] 4周涨幅榜
        if df_weekly is not None and not df_weekly.empty:
            df_weekly.to_excel(writer, sheet_name='4周涨幅榜', index=False)
            print(f"   ✅ [Sheet] 4周涨幅榜已写入 ({len(df_weekly)}行)")

        # 6. 验证
        write_validation(writer, df_val) 
    
    conn.close()
    print(f"✅ 报表已生成: {filename}")

if __name__ == '__main__':
    export_super_report(sys.argv[1] if len(sys.argv) > 1 else None)
