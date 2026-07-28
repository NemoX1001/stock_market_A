import pandas as pd
from sqlalchemy import create_engine, text, inspect
import datetime
import os
import sys
from runtime import get_engine

# ==========================================
# 0. 配置与常量
# ==========================================
engine = get_engine()

THEME_AGGREGATION = {
    '🛡️ 国防军工': ['军工', '国防', '卫星', '大飞机', '无人机', '航天', '航空', '船舶', '军民', '航母', '通航', '低空', '北斗', '商业航天'],
    '⚡ 新能源/光伏': ['新能源', '光伏', 'HJT', 'TOPCON', '钙钛矿', '储能', '绿电', '风能', '虚拟电厂', '电池', '电气设备', '电源设备', '光伏设备'],
    '🚗 汽车产业链': ['汽车', '特斯拉', '锂电', '固态', '无人驾驶', '华为汽车', '一体化', '飞行汽车', '智能驾驶', '汽配', '整车', '胎'],
    '🤖 人工智能': ['人工', 'AI', 'GPT', '算力', 'CPO', '英伟达', '数据', '信创', '国资云', '智慧', '大模型', '软件服务', '通信设备', '半导体', '元器件', 'IT设备'],
    '💊 医药医疗': ['医药', '医疗', '减肥', '创新药', 'CRO', '中药', '新冠', '器械', '辅助生殖', '生物', '化学制药', '生物制品']
}

STRATEGY_DESC = {
    '☀️ 一红定江山': '低位放量大阳线，底部反转信号',
    '👑 竞价/强更强': '开盘就抢筹，这种票不是成妖就是成仁',
    '🛡️ 逆势抗跌': '大盘跌成狗它不跌，庄家在护盘还是在出货？',
    '📉 回调低吸': '缩量跌到支撑位，博一个死猫跳',
    '🦵 地天/长腿': '极致情绪博弈，日内大长腿反核',
    '🚀 缩量加速': '车门焊死，持筹者的盛宴，接盘侠的噩梦',
    '👹 主力控盘': '机构和大游资扎堆，趋势一旦形成很难刹车'
}

def get_latest_date():
    try:
        sql = "SELECT MAX(trade_date) FROM daily_price WHERE up_limit IS NOT NULL"
        with engine.connect() as conn:
            return conn.execute(text(sql)).scalar()
    except:
        return datetime.datetime.now().strftime("%Y%m%d")

def get_market_sentiment(conn, date):
    try:
        sql_idx = f"SELECT close, pct_chg, amount/100000 as amount FROM index_daily WHERE ts_code='000001.SH' AND trade_date='{date}'"
        res_idx = conn.execute(text(sql_idx)).fetchone()
        if res_idx:
            idx_txt = f"上证指数 {res_idx[0]:.2f} ({res_idx[1]:.2f}%)，成交 {int(res_idx[2])} 亿"
        else:
            idx_txt = "指数数据缺失"
    except: idx_txt = "指数数据暂缺"

    print(f"   📊 正在计算 {date} 的市场情绪数据...")
    sql_today = f"""
    SELECT 
        COUNT(CASE WHEN limit_times >= 1 THEN 1 END) as zt, 
        COUNT(CASE WHEN high >= up_limit-0.01 AND close < up_limit-0.01 THEN 1 END) as broken 
    FROM daily_price WHERE trade_date = '{date}'
    """
    zt_today, broken_today = conn.execute(text(sql_today)).fetchone()
    
    total = zt_today + broken_today
    if total == 0: broken_rate = 0.0
    else: broken_rate = broken_today / total * 100

    sql_avg = f"""
    SELECT AVG(cnt) FROM (
        SELECT COUNT(*) as cnt FROM daily_price 
        WHERE limit_times >= 1 AND trade_date <= '{date}' 
        GROUP BY trade_date ORDER BY trade_date DESC LIMIT 5
    ) t
    """
    zt_avg_decimal = conn.execute(text(sql_avg)).scalar() or 0
    zt_avg = float(zt_avg_decimal) 
    
    if broken_rate > 40: cycle_txt = "炸板率爆表，典型的'面馆行情'"
    elif zt_today > zt_avg * 1.2: cycle_txt = "情绪过热，随时可能高位兑现"
    elif zt_today < zt_avg * 0.8: cycle_txt = "情绪冰点，不是抄底就是接飞刀"
    else: cycle_txt = "震荡市，多看少动"
    
    return idx_txt, int(zt_today), int(zt_avg), broken_rate, cycle_txt

def get_rich_themes(conn, date):
    # 这里我们简化一下，直接用 export_report 里的 sector ranking 逻辑
    # 假设你已经把 get_sector_ranking 函数逻辑搬过来了，或者在这里重写个简版
    # 重点是获取 net_flow (主力净流入)
    
    sql = f"""
    SELECT tc.block_name, COUNT(dp.ts_code) as limit_count, 
           SUM(mf.net_mf_amount)/100000000 as net_flow  -- 亿
    FROM daily_price dp 
    JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code
    LEFT JOIN stock_moneyflow mf ON dp.ts_code = mf.ts_code AND mf.trade_date = '{date}'
    WHERE dp.trade_date = '{date}' AND dp.limit_times >= 1
    GROUP BY tc.block_name
    ORDER BY limit_count DESC
    """
    # ... (此处省略聚合逻辑，参考 export_report) ...
    # 输出格式示例：
    # return "🛡️ 国防军工 (27板 | 🔴+58亿) | 🤖 人工智能 (18板 | 🔴+379亿)"
    pass

def get_sector_momentum(conn, date):
    try:
        sql = f"""
        SELECT sb.industry, AVG(dp.pct_chg) as avg_chg
        FROM daily_price dp 
        JOIN stock_basic sb ON dp.ts_code = sb.ts_code
        WHERE dp.trade_date = '{date}' AND sb.industry IS NOT NULL
        GROUP BY sb.industry
        ORDER BY avg_chg DESC
        """
        df = pd.read_sql(text(sql), conn)
        if df.empty: return "板块数据缺失"
        
        top3 = df.head(3)
        tail3 = df.tail(3)
        
        top_str = ", ".join([f"{r['industry']}(+{r['avg_chg']:.1f}%)" for _, r in top3.iterrows()])
        tail_str = ", ".join([f"{r['industry']}({r['avg_chg']:.1f}%)" for _, r in tail3.iterrows()])
        
        return f"🔥 领涨: {top_str}\n   🧊 领跌: {tail_str}"
    except: return "板块计算失败"

def get_institutional_action(conn, date):
    try:
        sql = f"""
        SELECT SUM(net_buy) as net_buy_total
        FROM top_list_detail
        WHERE trade_date = '{date}' AND exalter = '机构专用'
        """
        net_buy = conn.execute(text(sql)).scalar()
        if net_buy is None: return "今日机构无上榜"
        
        # [核心修复] 
        # net_buy 单位通常是元。除以 1亿 (100000000) 得到亿元。
        # 如果出来数据太小(比如0.0x)，说明单位可能是万。
        # 这里按标准“元”计算。
        net_buy_yi = net_buy / 100000000
        
        if net_buy_yi > 0: return f"机构净买入 {net_buy_yi:.1f} 亿 (呵护盘面)"
        else: return f"机构净卖出 {abs(net_buy_yi):.1f} 亿 (砸盘跑路)"
    except: return "机构数据暂缺"

def get_big_noodle(conn, date):
    try:
        sql = f"""
        SELECT dp.ts_code, sb.name, (dp.close - dp.high) / dp.high * 100 as drop_pct
        FROM daily_price dp
        JOIN stock_basic sb ON dp.ts_code = sb.ts_code
        WHERE dp.trade_date = '{date}' AND dp.high > dp.low
        ORDER BY drop_pct ASC LIMIT 3
        """
        df = pd.read_sql(text(sql), conn)
        if df.empty: return "无大面股"
        
        noodle_str = ", ".join([f"{r['name']}({r['drop_pct']:.1f}%)" for _, r in df.iterrows()])
        return noodle_str
    except: return "大面数据计算失败"

def get_strategy_picks_with_industry(conn, date):
    if not inspect(conn).has_table('strategy_picks'): return pd.DataFrame()
    sql = f"""
    SELECT sp.strategy_name, sp.stock_name, sp.ts_code, sb.industry, sp.buy_price
    FROM strategy_picks sp
    LEFT JOIN stock_basic sb ON sp.ts_code = sb.ts_code
    WHERE sp.trade_date = '{date}'
    """
    try: return pd.read_sql(text(sql), conn)
    except: return pd.DataFrame()

def get_yesterday_performance(conn, today):
    try:
        sql_prev = f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{today}'"
        prev_date = conn.execute(text(sql_prev)).scalar()
        if not prev_date: return "无昨日数据"
        sql = f"""
        SELECT sp.strategy_name, COUNT(*) as total, SUM(CASE WHEN dp.pct_chg > 0 THEN 1 ELSE 0 END) as win, AVG(dp.pct_chg) as avg_profit
        FROM strategy_picks sp JOIN daily_price dp ON sp.ts_code = dp.ts_code
        WHERE sp.trade_date = '{prev_date}' AND dp.trade_date = '{today}' GROUP BY sp.strategy_name
        """
        df = pd.read_sql(text(sql), conn)
        if df.empty: return f"昨日({prev_date})咱们没出手。"
        res_txt = f"昨日({prev_date})战法反馈:\n"
        for _, r in df.iterrows():
            win_rate = (r['win'] / r['total']) * 100
            res_txt += f"   - {r['strategy_name']}: 胜率{win_rate:.0f}% (均涨幅{r['avg_profit']:.1f}%)\n"
        return res_txt
    except: return "回测计算失败"

def generate_prompt():
    print("🤖 正在生成 AI 复盘提示词 (v7.2 单位修复版)...")
    date = get_latest_date()
    
    with engine.connect() as conn:
        idx_txt, zt, zt_avg, broken_rate, cycle_txt = get_market_sentiment(conn, date)
        
        sql_sent = f"""SELECT COUNT(CASE WHEN pct_chg <= -9.0 THEN 1 END) FROM daily_price WHERE trade_date = '{date}'"""
        dt = conn.execute(text(sql_sent)).scalar()
        
        sql_high = f"""
        SELECT dp.limit_times, sb.name, sb.industry, db.circ_mv/10000 
        FROM daily_price dp JOIN stock_basic sb ON dp.ts_code = sb.ts_code 
        LEFT JOIN daily_basic db ON dp.ts_code = db.ts_code AND db.trade_date = '{date}' 
        WHERE dp.trade_date = '{date}' AND dp.limit_times >= 2
        ORDER BY dp.limit_times DESC LIMIT 8
        """
        df_high = pd.read_sql(text(sql_high), conn)
        high_board_txt = ""
        if not df_high.empty:
            for _, r in df_high.iterrows():
                high_board_txt += f"   [{r.iloc[0]}板]: {r.iloc[1]}({r.iloc[2]})\n"
        else: high_board_txt = "   连板梯队断层，市场无高度"

        hot_themes = get_aggregated_themes(conn, date)
        sector_trend = get_sector_momentum(conn, date)
        jg_action = get_institutional_action(conn, date)
        noodle_stocks = get_big_noodle(conn, date)

        df_picks = get_strategy_picks_with_industry(conn, date)
        strats_txt = ""
        if not df_picks.empty:
            df_norm = df_picks[df_picks['strategy_name'] != '👹 主力控盘']
            for name, group in df_norm.groupby('strategy_name'):
                count = len(group)
                desc = STRATEGY_DESC.get(name, '技术面选股')
                sample_df = group.head(15) 
                stock_list = [f"{r['stock_name']}({r['industry']})" for _, r in sample_df.iterrows()]
                strats_txt += f"- 【{name}】({desc}): {', '.join(stock_list)}\n"
        else: strats_txt = "(空仓)"

        big_money_txt = ""
        if not df_picks.empty:
            df_main = df_picks[df_picks['strategy_name'] == '👹 主力控盘'].copy()
            if not df_main.empty:
                try:
                    sql_amt = f"SELECT ts_code, amount FROM daily_price WHERE trade_date = '{date}'"
                    df_amt = pd.read_sql(text(sql_amt), conn)
                    df_main = pd.merge(df_main, df_amt, on='ts_code', how='inner')
                    df_big = df_main[df_main['amount'] >= 1500000].sort_values(by='amount', ascending=False)
                    if not df_big.empty:
                        for _, r in df_big.iterrows():
                            amt_yi = r['amount'] / 100000
                            big_money_txt += f"- {r['stock_name']} ({r['industry']}): 成交{amt_yi:.1f}亿\n"
                    else: big_money_txt = "无>15亿大票"
                except: big_money_txt = "数据错"
            else: big_money_txt = "未触发"
        else: big_money_txt = "无记录"

        yesterday_perf = get_yesterday_performance(conn, date)

    # ==========================================
    # 🔥 Prompt (深度解析版)
    # ==========================================
    prompt = f"""
【角色设定】
你叫“龙虎堂主”，是一位**看透资金博弈本质**的 A 股顶级游资大佬。
你的复盘风格是：**“收盘复盘，掐灭烟头”**。
你不止看K线，更看**“资金暗流”**。你对**机构的虚伪**和**散户的贪婪**了如指掌。

【今日全维数据 - {date}】
1. 指数与情绪：
   - {idx_txt}
   - 涨停{zt}家 (均值{zt_avg}) / 跌停{dt}家 / 炸板率{broken_rate:.1f}%
   - 定性：{cycle_txt}

2. 资金暗流 (关键！)：
   - 🌊 板块轮动：\n     {sector_trend}
   - 🏦 机构底牌 (龙虎榜)：{jg_action}
   - 🍜 大面警示 (今日亏钱效应源头)：{noodle_stocks}

3. 市场结构：
   - 空间梯队：\n{high_board_txt}
   - 题材风口：{hot_themes}
   - 策略反馈：\n{yesterday_perf}

【子弹库】
A. 👹 主力中军 (>15亿, 机构战场):
{big_money_txt}

B. ⚔️ 战法精选 (游资博弈):
{strats_txt}

---

【任务：写一份深度复盘笔记】
请按以下结构输出，**必须严格遵守**：

### 1. 🌪️ 大势与资金研判 (深度定性)
* **定性**：用一个词形容今天（如“退潮冰点”、“机构大逃亡”）。
* **逻辑**：结合 **[指数涨跌]**、**[机构底牌]** (净买/卖额) 和 **[炸板率]** 进行深度推演。
* **风险**：结合 **[大面警示]**，警告明天哪类票不能碰。

### 2. 🧬 主线点评 (去伪存真)
* **真主线**：结合 **[题材风口]** 和 **[板块轮动]**，指出哪个板块是真正的避险地/进攻点？
* **伪主线**：指出哪个板块是“一日游”的诱多陷阱？

### 3. 🎯 核心标的推演 (必须 3+3 共 6 只！)
**请严格从 A 池和 B 池中各选 3 只，共 6 只进行推演：**

#### 👹 中军点将 (从 A 池选 3 只)
**① [股票名]**：(点评：机构是在锁仓还是出货？)
**② [股票名]**：(点评：成交额这么大，能不能扛住大盘？)
**③ [股票名]**：(点评：趋势是否完好？)

#### ⚔️ 刺客精选 (从 B 池选 3 只)
**④ [股票名] (战法名)**：(点评：博弈反包还是做补涨？)
**⑤ [股票名] (战法名)**：(点评：图形美学如何？)
**⑥ [股票名] (战法名)**：(点评：明天竞价怎么看？)

### 4. 🧠 灵魂拷问 (直觉验证)
**假设散户觉得“今天跌这么多，是抄底的好机会”，请你告诉他真相。**
* 结合 **[策略反馈]** (昨天胜率)，告诉他现在是“机会”还是“陷阱”。
* 分析 A 池大票（如紫金矿业）的逻辑：是大资金在避险，还是真的看好？

### 5. 📈 趋势信仰 (长线视角)
**抛开所有短线情绪，如果只从“趋势”角度看，请推荐 1 只适合“无脑拿”的票。**
* **推荐标的**：(选一只趋势最硬的，最好是 A 池里的)
* **理由**：(结合成交额和行业地位，分析其穿越牛熊的逻辑)

---
"""
    
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    report_dir = os.path.join(base_dir, 'reports')
    file_path = os.path.join(report_dir, f"AI_Prompt_{date}.txt")
    with open(file_path, 'w', encoding='utf-8') as f: f.write(prompt)
    print(f"✅ AI 提示词已生成: {file_path}")

if __name__ == '__main__':
    generate_prompt()
