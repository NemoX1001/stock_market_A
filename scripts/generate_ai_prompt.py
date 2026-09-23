from business_rules import at_price_limit, limit_sql
import pandas as pd
from sqlalchemy import text, inspect
import datetime
import os
import sys

# ==========================================
# 0. 配置与常量
# ==========================================
from runtime import get_engine, validate_trade_date
from report_quality import missing_daily_sources, source_gap_warning

engine = get_engine()

THEME_AGGREGATION = {
    '🛡️ 国防军工': ['军工', '国防', '卫星', '大飞机', '无人机', '航天', '航空', '船舶', '军民', '航母', '通航', '低空', '北斗', '商业航天'],
    '⚡ 新能源/光伏': ['新能源', '光伏', 'HJT', 'TOPCON', '钙钛矿', '储能', '绿电', '风能', '虚拟电厂', '电池', '电气设备', '电源设备', '光伏设备'],
    '🚗 汽车产业链': ['汽车', '特斯拉', '锂电', '固态', '无人驾驶', '华为汽车', '一体化', '飞行汽车', '智能驾驶', '汽配', '整车', '胎'],
    '🤖 人工智能': ['人工', 'AI', 'GPT', '算力', 'CPO', '英伟达', '数据', '信创', '国资云', '智慧', '大模型', '软件服务', '通信设备', '半导体', '元器件', 'IT设备'],
    '💊 医药医疗': ['医药', '医疗', '减肥', '创新药', 'CRO', '中药', '新冠', '器械', '辅助生殖', '生物', '化学制药', '生物制品'],
    '📱 消费电子': ['消费电子', '华为', '苹果', '小米', 'OLED', '面板', '光学', 'MR', 'VR', 'AR', '穿戴']
}

STRATEGY_DESC = {
    '☀️ 一红定江山': '低位放量大阳线，底部反转信号',
    '👑 竞价/强更强': '开盘就抢筹，这种票不是成妖就是成仁',
    '🛡️ 逆势抗跌': '大盘跌成狗它不跌，庄家在护盘还是在出货？',
    '📉 回调低吸': '缩量跌到支撑位，博一个死猫跳',
    '🦵 地天/长腿': '极致情绪博弈，日内大长腿反核',
    '🚀 缩量加速': '车门焊死，持筹者的盛宴，接盘侠的噩梦',
    '🔮 蓄势爆发': '横有多长竖有多高，突破60日无上影线神图',
    '👹 主力控盘': '机构和大游资扎堆，趋势一旦形成很难刹车'
}

def get_latest_date():
    try:
        sql = "SELECT MAX(trade_date) FROM daily_price WHERE up_limit IS NOT NULL"
        with engine.connect() as conn:
            return conn.execute(text(sql)).scalar()
    except:
        return datetime.datetime.now().strftime("%Y%m%d")

# ==========================================
# 1. 核心数据获取模块
# ==========================================

def get_market_volume_warning(conn, date):
    """[V15.1新增] 获取全市场量能，判断是否触发缩量吸血红线"""
    try:
        sql_vol = f"SELECT SUM(amount) FROM index_daily WHERE trade_date='{date}' AND ts_code IN ('000001.SH', '399001.SZ')"
        total_amt_yi = (conn.execute(text(sql_vol)).scalar() or 0) / 100000
        if total_amt_yi < 8500 and total_amt_yi > 0:
            return f"⚠️ 极度缩量地狱！全市场仅 {total_amt_yi:.0f} 亿，严重缺水，次日极易核按钮分歧砸盘！"
        elif total_amt_yi >= 10000:
            return f"🌊 万亿巨量水位！全市场 {total_amt_yi:.0f} 亿，水大鱼大，主线核心标的可以格局。"
        else:
            return f"⚖️ 震荡存量局，全市场 {total_amt_yi:.0f} 亿，聚焦 Top 1 绝对主线，提防杂毛吸血。"
    except: return "量能数据暂缺"

def get_advanced_sentiment(conn, date):
    sql_today = f"SELECT COUNT(CASE WHEN limit_times >= 1 THEN 1 END) as zt, COUNT(CASE WHEN {limit_sql('high')} AND NOT {limit_sql()} THEN 1 END) as broken, COUNT(CASE WHEN {limit_sql('close', 'down_limit', down=True)} THEN 1 END) as dt FROM daily_price WHERE trade_date = '{date}'"
    zt, broken, dt = conn.execute(text(sql_today)).fetchone()
    total_touch = zt + broken
    broken_rate = (broken / total_touch * 100) if total_touch > 0 else 0.0

    prev_sql = f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{date}'"
    prev_date = conn.execute(text(prev_sql)).scalar()
    promo_rate, repair_rate = 0, 0
    if prev_date:
        try: promo_rate = (conn.execute(text(f"WITH prev_zt AS (SELECT ts_code FROM daily_price WHERE trade_date='{prev_date}' AND limit_times>=1) SELECT COUNT(CASE WHEN dp.limit_times >= 2 THEN 1 END) * 1.0 / NULLIF(COUNT(*), 0) FROM daily_price dp JOIN prev_zt p ON dp.ts_code = p.ts_code WHERE dp.trade_date='{date}'")).scalar() or 0) * 100
        except: pass
        try: repair_rate = (conn.execute(text(f"WITH prev_broken AS (SELECT ts_code FROM daily_price WHERE trade_date='{prev_date}' AND {limit_sql('high')} AND NOT {limit_sql()}) SELECT COUNT(CASE WHEN dp.pct_chg > 0 THEN 1 END) * 1.0 / NULLIF(COUNT(*), 0) FROM daily_price dp JOIN prev_broken p ON dp.ts_code = p.ts_code WHERE dp.trade_date='{date}'")).scalar() or 0) * 100
        except: pass

    if broken_rate > 35 or dt > 30: cycle_txt = "退潮冰点 (慎接力)"
    elif promo_rate > 40 and zt > 80: cycle_txt = "情绪高潮 (持股/兑现)"
    elif repair_rate > 60: cycle_txt = "修复回暖 (做反包)"
    else: cycle_txt = "震荡轮动 (试错)"
    return {'zt': zt, 'dt': dt, 'broken_rate': broken_rate, 'promo_rate': promo_rate, 'repair_rate': repair_rate, 'cycle_txt': cycle_txt}

def get_rich_ladder_text(conn, date):
    sql = f"SELECT dp.limit_times, sb.name, sb.industry, COALESCE(ld.first_limit_time, '未知') as first_limit_time, COALESCE(ld.limit_amount, 0) as vol_ratio FROM daily_price dp JOIN stock_basic sb ON dp.ts_code = sb.ts_code LEFT JOIN limit_details ld ON dp.ts_code = ld.ts_code AND dp.trade_date = ld.trade_date WHERE dp.trade_date = '{date}' AND dp.limit_times >= 2 ORDER BY dp.limit_times DESC, ld.first_limit_time ASC"
    try: df = pd.read_sql(text(sql), conn)
    except: return "梯队数据获取失败"
    if df.empty: return "🔴 连板梯队全灭 (情绪冰点)"

    def get_tag(row):
        t = str(row['first_limit_time']); v = float(row['vol_ratio']); tags = []
        if t == '未知': tags.append("❔时间未知")
        elif t <= '09:31:00': tags.append("⏱️秒板")
        elif t >= '14:30:00': tags.append("⏱️尾盘")
        if v > 8.0: tags.append("⚠️爆天量") 
        elif v < 0.7: tags.append("🔒缩量加速")
        return "/".join(tags) if tags else ""

    txt_lines = []
    max_h = df['limit_times'].max()
    existing_limits = df['limit_times'].unique().tolist()
    for limit in range(max_h, 1, -1):
        if limit in existing_limits:
            group = df[df['limit_times'] == limit]
            stocks = [f"{r['name']}({get_tag(r)})" if get_tag(r) else r['name'] for _, r in group.iterrows()]
            txt_lines.append(f"   [{limit}板]: {', '.join(stocks)}")
        else: txt_lines.append(f"   ⚠️ [{limit}板] 缺失! (梯队断层)")
    return "\n".join(txt_lines)

def get_rich_themes(conn, date):
    sql = f"SELECT tc.block_name, COUNT(dp.ts_code) as limit_count, SUM(mf.net_mf_amount)/10000 as net_flow FROM daily_price dp JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code LEFT JOIN stock_moneyflow mf ON dp.ts_code = mf.ts_code AND mf.trade_date = '{date}' WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1 GROUP BY tc.block_name"
    try: df = pd.read_sql(text(sql), conn)
    except: return "题材数据获取失败"
    if df.empty: return "无明显主线"
    agg_stats = {}
    for _, row in df.iterrows():
        block = row['block_name']; count = row['limit_count']; flow = row['net_flow'] if pd.notnull(row['net_flow']) else 0
        for parent, children in THEME_AGGREGATION.items():
            if block in children or parent in block:
                if parent not in agg_stats: agg_stats[parent] = {'count': 0, 'flow': 0}
                agg_stats[parent]['count'] += count; agg_stats[parent]['flow'] += flow
                break
    sorted_themes = sorted(agg_stats.items(), key=lambda x: x[1]['count'], reverse=True)[:3]
    theme_txts = [f"{name} ({stats['count']}板 | {'🔴+' if stats['flow'] > 0 else '🟢'}{stats['flow']:.1f}亿)" for name, stats in sorted_themes]
    return " | ".join(theme_txts) if theme_txts else "板块极度分散"

def get_mid_army_status(conn, date):
    sql = f"SELECT sb.name, dp.pct_chg FROM daily_price dp JOIN stock_basic sb ON dp.ts_code = sb.ts_code WHERE dp.trade_date = '{date}' AND dp.amount > 2000000 AND dp.pct_chg > 3.0 ORDER BY dp.amount DESC LIMIT 3"
    try: df = pd.read_sql(text(sql), conn)
    except: return "中军沉寂"
    if df.empty: return "中军沉寂 (大资金休息)"
    return ", ".join([f"{r['name']}(+{r['pct_chg']:.1f}%)" for _, r in df.iterrows()])

def get_noodle_source(conn, date):
    sql = f"SELECT sb.name, (dp.close - dp.high)/dp.high*100 as drop_pct FROM daily_price dp JOIN stock_basic sb ON dp.ts_code=sb.ts_code WHERE dp.trade_date='{date}' AND dp.high > dp.low ORDER BY drop_pct ASC LIMIT 3"
    try:
        df = pd.read_sql(text(sql), conn)
        if df.empty: return "无明显大面"
        return ", ".join([f"{r['name']}({r['drop_pct']:.1f}%)" for _, r in df.iterrows()])
    except: return "数据暂缺"

def get_institutional_action(conn, date):
    try:
        sql = f"SELECT SUM(net_buy)/100000000 FROM top_list_detail WHERE trade_date='{date}' AND exalter LIKE '%%机构专用%%'"
        net = conn.execute(text(sql)).scalar()
        if net is None: return "机构无上榜"
        return f"机构净买入 {net:.1f} 亿" if net > 0 else f"机构净卖出 {abs(net):.1f} 亿"
    except: return "数据暂缺"

# 🌟 核心修复：找回丢失的选股弹夹！
def get_strategy_picks_rich(conn, date):
    """获取战法选股并补充参数详情"""
    if not inspect(conn).has_table('strategy_picks'): return pd.DataFrame()
    sql = f"""
    SELECT sp.strategy_name, sp.stock_name, sp.ts_code, sb.industry, sp.buy_price,
           dp.vol, dp.amount/100000 as amt_yi
    FROM strategy_picks sp
    LEFT JOIN stock_basic sb ON sp.ts_code = sb.ts_code
    LEFT JOIN daily_price dp ON sp.ts_code = dp.ts_code AND dp.trade_date = '{date}'
    WHERE sp.trade_date = '{date}'
    """
    try: df = pd.read_sql(text(sql), conn)
    except: return pd.DataFrame()
    if df.empty: return pd.DataFrame()

    def make_desc(row):
        strat = row['strategy_name']
        amt = row['amt_yi'] if pd.notnull(row['amt_yi']) else 0
        if '一红' in strat: return f"放量启动/额{amt:.1f}亿"
        if '竞价' in strat: return "抢筹/高开"
        if '逆势' in strat: return "抗跌/红盘"
        if '低吸' in strat: return "缩量/支撑"
        if '主力' in strat: return f"强庄/额{amt:.1f}亿"
        if '蓄势' in strat: return f"突破60日/无上影/额{amt:.1f}亿"
        return "技术面达标"

    df['params'] = df.apply(make_desc, axis=1)
    return df

# ==========================================
def build_integrity_controls(data_warning):
    if data_warning:
        notice = (
            f"【数据完整性警告】\n⚠️ {data_warning}\n"
            "本提示词仅供数据排错，禁止生成或执行交易计划。\n\n"
        )
        instruction = (
            "【任务指令：停止生成交易计划】\n"
            "列出缺失数据源及其影响，不得输出股票标的、竞价条件或买卖指令。"
        )
        return notice, instruction
    return "", """【任务指令：输出明日 9:25 盲注计划】
不要像个书呆子一样给我罗列大盘分析和长篇大论！只准输出 1 到 3 只终极狙击目标。
针对每一只目标，必须严格按照以下格式输出明日早盘的“杀伐指令”：

### 🎯 终极刺客目标：[股票名称]
*   **入选刺客逻辑**：[一句话简述资金博弈意图，例如：梯队断层下的唯一最高标 / 底部爆出20亿天量的一红定江山]
*   **9:25 竞价达标红线（核心）**：[必须明确指出明日 9:25 集合竞价需要达到的最低爆量金额（例如“竞价必须大于 5000 万”），以及开盘涨幅要求（例如“必须高开 3% 以上弱转强”）。若不达标，坚决弃牌！]
*   **🔪 止损红线**：一旦买入次日不及预期，最大容忍回撤锁定在 -5% 到 -8% 之间，一旦破位，开盘市价一键斩仓，严禁扛单！"""


# 2. 生成 Prompt 主程序
# ==========================================

def generate_prompt(target_date=None):
    print("🤖 正在生成 AI 复盘提示词 (V15.2 终极子弹上膛版)...")
    date = validate_trade_date(target_date) if target_date else get_latest_date()
    if not date:
        raise RuntimeError("daily_price 为空，无法生成 AI Prompt")
    
    missing_sources = missing_daily_sources(engine, date)
    data_warning = source_gap_warning(missing_sources)
    integrity_notice, task_instruction = build_integrity_controls(data_warning)
    with engine.connect() as conn:
        sent_data = get_advanced_sentiment(conn, date)
        vol_warning = get_market_volume_warning(conn, date)
        rich_ladder_txt = get_rich_ladder_text(conn, date)
        hot_themes = get_rich_themes(conn, date)
        #mid_army_txt = get_mid_army_status(conn, date)
        #jg_action = get_institutional_action(conn, date)
        noodle_stocks = get_noodle_source(conn, date)
        
        # 🌟 核心修复：重新装配选股数据到 Prompt
        df_picks = get_strategy_picks_rich(conn, date)
        
        strats_txt = ""
        if not df_picks.empty:
            # 刺客不需要区分机构还是游资，只要图形对、量能爆就行
            for name, group in df_picks.groupby('strategy_name'):
                desc_dict = STRATEGY_DESC.get(name, '博弈')
                stocks = []
                for _, r in group.head(5).iterrows(): # 提取前5名防超载
                    stocks.append(f"{r['stock_name']}({r['params']})")
                strats_txt += f"- 【{name}】: {', '.join(stocks)}\n"
        else: 
            strats_txt = "(今日雷达静默，无符合战法标的)"

        big_money_txt = ""
        if not df_picks.empty:
            df_main = df_picks[df_picks['strategy_name'] == '👹 主力控盘']
            if not df_main.empty:
                for _, r in df_main.head(5).iterrows():
                    big_money_txt += f"- {r['stock_name']}: {r['params']}\n"
            else: big_money_txt = "未触发 (大资金休息)"
        else: big_money_txt = "未触发"

        try:
            sql_idx = f"SELECT close, pct_chg, amount/100000 FROM index_daily WHERE ts_code='000001.SH' AND trade_date='{date}'"
            res = conn.execute(text(sql_idx)).fetchone()
            idx_txt = f"上证 {res[0]:.2f} ({res[1]}%)"
        except: idx_txt = "上证数据缺失"

    prompt = f"""
【系统角色强制设定】
你叫“龙虎堂主”，是一位看透资金博弈本质的 A 股顶级游资大佬。
当前账户配置为【微小筹码】，打法为极端的超短线刺客模式（Push/Fold）。
坚决摒弃任何价值投资、基本面、防守底仓、中军压舱石的废话逻辑！不要均衡配置，只要极致爆发和高盈亏比！

【今日全维战场 - {date}】
{integrity_notice}
- 大盘水位：{vol_warning}
- 核心情绪：{sent_data['cycle_txt']} (涨停{sent_data['zt']}家 / 跌停{sent_data['dt']}家 / 炸板率{sent_data['broken_rate']:.1f}%)
- 大面源头：{noodle_stocks} (警惕同类长上影线图形)
- 连板梯队 (核心战场)：
{rich_ladder_txt}
- 游资异动雷达 (爆量/一红定江山)：
{strats_txt}

【刺客选股过滤红线 (硬性规则)】
1. 绝对剔除：昨日分时图出现“长上影线”、炸板未回封、尾盘竞价抢跑下杀的任何标的。
2. 绝对剔除：成交额低于 5 亿的缩量死水票（无法容纳资金接力）。
3. 狙击雷达只锁定两类目标：
   - A类 (情绪妖龙)：连板梯队里当前全市场高度最高的前 2 只标的。
   - B类 (冰火重炮)：游资异动雷达中，逆势爆出近期天量（如超 10 亿）且收出实体大阳线的右侧突破标的。

{task_instruction}

"""
    
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    report_dir = os.path.join(base_dir, 'reports')
    if not os.path.exists(report_dir): os.makedirs(report_dir)
    file_path = os.path.join(report_dir, f"AI_Prompt_{date}.txt")
    
    with open(file_path, 'w', encoding='utf-8') as f: f.write(prompt)
    print(f"✅ AI 提示词已生成: {file_path}")

if __name__ == '__main__':
    if len(sys.argv) > 1: generate_prompt(sys.argv[1])
    else: generate_prompt()
