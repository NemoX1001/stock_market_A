import pandas as pd
from sqlalchemy import create_engine, text
import numpy as np
from runtime import get_engine

# 数据库配置
engine = get_engine()

# ==========================================
# 🌳 题材分支树 (作战地图核心)
# ==========================================
# 结构：大题材 -> { 分支名: [关键词列表] }
THEME_TREE = {
    '🤖 人工智能': {
        '🔩 上游(硬件)': ['CPO', '光模块', 'PCB', '算力', '英伟达', '液冷', '服务器'],
        '🧠 中游(大模型)': ['大模型', 'GPT', '算法', 'OpenAI', 'Gemini'],
        '📱 下游(应用)': ['传媒', '游戏', '短剧', '教育', 'IP', '多模态', '虚拟人']
    },
    '⚡ 新能源': {
        '☀️ 光伏': ['光伏', 'HJT', 'BC电池', '逆变器'],
        '🔋 锂电': ['锂电池', '固态电池', '电解液', '正极', '负极'],
        '🌬️ 风电': ['风电', '海风', '叶片']
    },
    '🚗 华为汽车': {
        '🚘 整车': ['整车', '赛力斯', '江淮', '长安'],
        '🔧 零部件': ['汽配', '无人驾驶', '座舱', '雷达', '车联网']
    },
    '📱 消费电子': {
        '🍎 苹果链': ['苹果', '果链'],
        '🕶️ MR/VR': ['MR', 'VR', '虚拟现实', '头显'],
        '📱 华为链': ['华为', '海思', '欧拉', '鸿蒙']
    }
}

# 简单的扁平映射，防止漏掉其他题材
SIMPLE_THEMES = {
    '🛡️ 国防军工': ['军工', '国防', '卫星', '大飞机'],
    '💊 医药医疗': ['医药', '医疗', '减肥', '创新药'],
    '🏗️ 地产基建': ['房地产', '基建', '水泥'],
    '💰 大金融': ['证券', '银行', '保险']
}

def get_trading_dates(conn):
    """获取最近两个交易日"""
    dates = pd.read_sql("SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT 2", conn)
    return dates['trade_date'].tolist()

def analyze_sentiment(conn, today, yesterday):
    """【心法二】大盘体温计"""
    print(f"\n🌡️ 市场体温诊断 ({today})")
    print("-" * 60)
    
    # 1. 赚钱效应 (昨日涨停今日表现)
    sql_prev_zt = f"SELECT ts_code FROM daily_price WHERE trade_date = '{yesterday}' AND limit_times >= 1"
    prev_zt_codes = pd.read_sql(text(sql_prev_zt), conn)['ts_code'].tolist()
    
    if not prev_zt_codes:
        print("   ⚠️ 昨日无涨停，无法计算接力情绪。")
        return

    codes_str = "','".join(prev_zt_codes)
    sql_perf = f"""
    SELECT pct_chg, open, pre_close, limit_times 
    FROM daily_price WHERE trade_date = '{today}' AND ts_code IN ('{codes_str}')
    """
    df_perf = pd.read_sql(text(sql_perf), conn)
    
    # 溢价率
    avg_profit = df_perf['pct_chg'].mean()
    
    # 2. 晋级率 (接力意愿)
    success_count = len(df_perf[df_perf['pct_chg'] >= 9.0]) # 粗略算涨停
    promo_rate = success_count / len(prev_zt_codes)
    
    # 3. 核按钮 (亏钱效应)
    # 开盘跌幅 > 5%
    df_perf['open_pct'] = (df_perf['open'] - df_perf['pre_close']) / df_perf['pre_close']
    nuclear_count = len(df_perf[df_perf['open_pct'] < -0.05])
    
    # 定性
    mood = "⚖️ 震荡"
    if avg_profit > 3: mood = "🔥 火爆 (可重仓)"
    elif avg_profit < -2: mood = "❄️ 冰点 (管住手)"
    
    print(f"   📊 昨日涨停溢价: {avg_profit:+.2f}%  [{mood}]")
    print(f"   🚀 连板晋级率:   {promo_rate:.0%} ({success_count}/{len(prev_zt_codes)})")
    print(f"   💣 核按钮数量:   {nuclear_count} 家 (昨日涨停今开<-5%)")
    
    if nuclear_count > 5: print("   ⚠️ 警报: 核按钮激增，退潮期请勿接力！")
    if promo_rate > 0.4: print("   ✅ 提示: 晋级率高，主线容错率较好。")

def analyze_themes_pro(conn, today, yesterday):
    """【心法一、三、四、五、六】题材全景作战地图"""
    print(f"\n🗺️ 主线题材作战地图")
    print("=" * 80)
    
    # 1. 获取今日全量涨停数据 (含资金)
    sql = f"""
    SELECT tc.block_name, dp.ts_code, sb.name, 
           dp.limit_times, dp.amount, dp.pct_chg, 
           db.circ_mv, mf.net_mf_amount
    FROM daily_price dp
    JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    LEFT JOIN daily_basic db ON dp.ts_code = db.ts_code AND db.trade_date = '{today}'
    LEFT JOIN stock_moneyflow mf ON dp.ts_code = mf.ts_code AND mf.trade_date = '{today}'
    WHERE dp.trade_date = '{today}' AND dp.limit_times >= 1
    """
    df_today = pd.read_sql(text(sql), conn).fillna(0)
    
    # 2. 获取昨日涨停概况 (用于判断生命周期)
    sql_yesterday = f"""
    SELECT tc.block_name, COUNT(dp.ts_code) as cnt 
    FROM daily_price dp JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code 
    WHERE dp.trade_date = '{yesterday}' AND dp.limit_times >= 1
    GROUP BY tc.block_name
    """
    df_yesterday = pd.read_sql(text(sql_yesterday), conn).set_index('block_name')

    processed_codes = set()
    
    # === 辅助函数：解剖单个题材 ===
    def dissect_theme(parent_name, stock_df, branch_map=None):
        if len(stock_df) < 2: return None
        
        # A. 【心法一】生老病死 (对比昨日)
        # 估算昨日该大题材的涨停数 (累加子板块)
        # 注意：这里是模糊匹配，只能近似
        today_count = len(stock_df)
        # 简单逻辑：如果是发酵期，今日家数应明显多于昨日
        # 这里因为没有精确的昨日聚合数据，我们用今日梯队结构来辅助判断
        max_h = stock_df['limit_times'].max()
        
        cycle = "⚖️ 轮动"
        if max_h >= 4 and today_count >= 8: cycle = "🔥 主升/高潮"
        elif max_h <= 2 and today_count <= 3: cycle = "❄️ 衰退/冰点"
        elif today_count >= 5: cycle = "🚀 启动/发酵"
        
        # B. 【心法五】分支梳理 (资金流向)
        branch_info = []
        if branch_map:
            for branch_name, keywords in branch_map.items():
                pat = '|'.join(keywords)
                # 在当前涨停股里找属于该分支的
                # 这一步比较难，因为 stock_df 里只关联了原始概念名
                # 我们需要重新去匹配这些股票是否属于该分支
                # 简化逻辑：如果在 THEME_TREE 定义的关键词在 stock_df 的 block_name 里出现过
                # 实际上 stock_df 是聚合后的，我们需要回溯。
                # 💡 简单方案：统计 stock_df 中有多少资金/涨停属于该分支
                # 这里做个模拟：根据 block_name 匹配
                mask = stock_df['block_name'].str.contains(pat, na=False, regex=True)
                b_df = stock_df[mask]
                if not b_df.empty:
                    b_money = b_df['net_mf_amount'].sum() / 10000 # 亿
                    branch_info.append(f"{branch_name}({len(b_df)}家|{b_money:.1f}亿)")
            
            # 排序分支，看谁最强
            # branch_info.sort(...) # 略
            if not branch_info: branch_info = ["🔒 普涨/无明显分化"]
        else:
            branch_info = ["-"]

        # C. 【心法四】排座次
        # 👑 空间龙 (板最高)
        space_dragon = stock_df.sort_values('limit_times', ascending=False).iloc[0]
        # 🛡️ 中军 (成交最大)
        mid_army = stock_df.sort_values('amount', ascending=False).iloc[0]
        # 🐇 日内龙 (模拟：市值最小且非ST，往往最快上板)
        # 更好的逻辑：如果有时间数据用时间，没有就用"小票+高换手"
        daily_dragon = stock_df.sort_values('circ_mv', ascending=True).iloc[0]

        # D. 【心法六】梯队断层
        heights = sorted(stock_df['limit_times'].unique(), reverse=True)
        ladder = []
        for h in heights:
            cnt = len(stock_df[stock_df['limit_times']==h])
            ladder.append(f"{h}板:{cnt}")
        
        ladder_str = " -> ".join(ladder)
        
        # 断层检测 (简化版)
        fault_alert = ""
        if len(heights) > 1:
            if heights[0] - heights[1] >= 2: # 比如 5板直接到 3板(差2)或者2板(差3)
                fault_alert = "⚠️断层!"

        # 输出打印
        print(f"\n📦 {parent_name}  [{cycle}]  (共 {today_count} 家涨停)")
        print(f"   ├─ 🌲 分支流向: {', '.join(branch_info[:3])}") # 只看前3分支
        print(f"   ├─ 🪜 梯队结构: {ladder_str}  {fault_alert}")
        print(f"   ├─ 👑 空间龙:   {space_dragon['name']} ({space_dragon['limit_times']}板) - 空间先锋")
        print(f"   ├─ 🐇 疑似先锋: {daily_dragon['name']} (市值{daily_dragon['circ_mv']/10000:.1f}亿) - 盘子最轻")
        print(f"   └─ 🛡️ 核心中军: {mid_army['name']} (成交{mid_army['amount']/10000:.1f}亿) - 容量核心")

        return stock_df['ts_code'].tolist()

    # 1. 优先遍历树形大题材
    for parent, branches in THEME_TREE.items():
        # 收集该大题材下所有股票
        all_keywords = []
        for k_list in branches.values(): all_keywords.extend(k_list)
        
        pattern = '|'.join(all_keywords)
        mask = df_today['block_name'].str.contains(pattern, na=False, regex=True)
        sub_df = df_today[mask].drop_duplicates(subset='ts_code')
        
        if not sub_df.empty:
            codes = dissect_theme(parent, sub_df, branch_map=branches)
            if codes: processed_codes.update(codes)

    # 2. 遍历简单题材
    for parent, keywords in SIMPLE_THEMES.items():
        pattern = '|'.join(keywords)
        mask = df_today['block_name'].str.contains(pattern, na=False, regex=True)
        # 排除已处理的
        sub_df = df_today[mask & ~df_today['ts_code'].isin(processed_codes)].drop_duplicates(subset='ts_code')
        
        if len(sub_df) >= 3:
            codes = dissect_theme(parent, sub_df)
            if codes: processed_codes.update(codes)
            
    print("\n" + "="*80)

if __name__ == '__main__':
    with engine.connect() as conn:
        dates = get_trading_dates(conn)
        if len(dates) < 2:
            print("❌ 数据不足两天，无法对比复盘。请先补充历史数据。")
        else:
            today, yesterday = dates[0], dates[1]
            analyze_sentiment(conn, today, yesterday)
            analyze_themes_pro(conn, today, yesterday)
