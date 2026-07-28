import pandas as pd
from sqlalchemy import create_engine, text
import numpy as np
from runtime import get_engine

# ==========================================
# 0. 基础配置
# ==========================================
engine = get_engine()

# 【核心配置】题材分支树 (作战地图的地图册)
# 格式：大题材: { 分支名: [关键词] }
THEME_TREE = {
    '🤖 人工智能': {
        '🔩 上游(CPO/算力)': ['CPO', '光模块', 'PCB', '算力', '英伟达', '液冷', '服务器', '光通信'],
        '🧠 中游(大模型)': ['大模型', 'GPT', '算法', 'OpenAI', 'Gemini', '多模态'],
        '📱 下游(应用/IP)': ['传媒', '游戏', '短剧', '教育', 'IP', '虚拟人', 'AI应用']
    },
    '⚡ 新能源': {
        '☀️ 光伏': ['光伏', 'HJT', 'BC电池', '逆变器', 'TOPCON'],
        '🔋 锂电/固态': ['锂电池', '固态电池', '电解液', '正极', '负极'],
        '🌬️ 风电': ['风电', '海风', '叶片']
    },
    '🚗 汽车产业链': {
        '🚘 整车': ['整车', '赛力斯', '江淮', '长安', '比亚迪'],
        '🔧 零部件': ['汽配', '无人驾驶', '座舱', '雷达', '车联网', '一体化压铸']
    },
    '✈️ 低空经济': {
        '🚁 主机厂': ['飞行汽车', '无人机', 'eVTOL', '万丰'],
        '📡 管控/基建': ['空管', '雷达', '通航', '设计', '规划'],
        '🛠️ 材料/配件': ['复材', '发动机', '碳纤维']
    },
    '📱 消费电子': {
        '🍎 果链': ['苹果', '消费电子'],
        '🕶️ MR/VR': ['MR', 'VR', '虚拟现实', '头显'],
        '📱 华为': ['华为', '海思', '鸿蒙']
    }
}

# 补充热门题材 (扁平结构)
SIMPLE_THEMES = {
    '🛡️ 国防军工': ['军工', '国防', '卫星', '大飞机'],
    '💊 医药医疗': ['医药', '医疗', '减肥', '创新药'],
    '🏗️ 地产基建': ['房地产', '基建', '水泥'],
    '💰 大金融': ['证券', '银行', '保险', '互联金融'],
    '🥇 资源周期': ['黄金', '有色', '铜', '铝', '石油', '煤炭']
}

# ==========================================
# 1. 基础工具函数
# ==========================================
def get_trading_dates(conn):
    """获取最近两个交易日 (用于对比周期)"""
    dates = pd.read_sql("SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT 2", conn)
    return dates['trade_date'].tolist()

# ==========================================
# 2. 情绪阶段 (大盘体温)
# ==========================================
def analyze_emotion(conn, today, yesterday):
    print(f"\n🌡️  大盘情绪体温计 ({today})")
    print("=" * 60)
    
    # 获取昨日涨停股
    sql_prev = f"SELECT ts_code FROM daily_price WHERE trade_date = '{yesterday}' AND limit_times >= 1"
    try:
        prev_zt_codes = pd.read_sql(text(sql_prev), conn)['ts_code'].tolist()
    except:
        print("   ⚠️ 缺少昨日数据，无法计算情绪指标")
        return

    if not prev_zt_codes:
        print("   ⚠️ 昨日无涨停。")
        return

    # 看它们今天的表现
    codes_str = "','".join(prev_zt_codes)
    sql_today = f"""
    SELECT ts_code, pct_chg, open, pre_close, limit_times 
    FROM daily_price WHERE trade_date = '{today}' AND ts_code IN ('{codes_str}')
    """
    df_perf = pd.read_sql(text(sql_today), conn)
    
    # 1. 昨日涨停表现 (赚钱效应)
    avg_profit = df_perf['pct_chg'].mean()
    
    # 2. 连板晋级率 (接力意愿)
    # 假设 >9% 就算晋级成功 (粗略)
    success_cnt = len(df_perf[df_perf['pct_chg'] >= 9.0])
    promo_rate = success_cnt / len(prev_zt_codes)
    
    # 3. 核按钮 (亏钱效应)
    # 昨涨停，今开盘 < -5%
    df_perf['open_pct'] = (df_perf['open'] - df_perf['pre_close']) / df_perf['pre_close']
    nuclear_cnt = len(df_perf[df_perf['open_pct'] < -0.05])
    
    # 4. 情绪定性
    mood = "⚖️ 震荡/轮动"
    if avg_profit > 2.5 and promo_rate > 0.3: mood = "🔥 主升/火爆 (猛干)"
    elif avg_profit < -2 or nuclear_cnt > 5: mood = "❄️ 退潮/冰点 (防守)"
    elif promo_rate < 0.1: mood = "💀 绞肉机 (空仓)"
    
    print(f"   📊 昨日涨停溢价: {avg_profit:+.2f}%")
    print(f"   🚀 连板晋级率:   {promo_rate:.1%} ({success_cnt}/{len(prev_zt_codes)})")
    print(f"   💣 核按钮数量:   {nuclear_cnt} 家")
    print(f"   🎯 情绪定性:     {mood}")
    print("-" * 60)

# ==========================================
# 3. 题材深度解剖 (核心逻辑)
# ==========================================
def analyze_combat_map(conn, today, yesterday):
    print(f"\n🗺️  主线题材作战地图")
    print("=" * 100)
    
    # 1. 获取全量数据 (含资金、流通市值)
    # 注意：这里关联了 moneyflow (mf) 和 daily_basic (db)
    sql = f"""
    SELECT tc.block_name, dp.ts_code, sb.name, 
           dp.limit_times, dp.amount, dp.pct_chg, dp.close,
           db.circ_mv, mf.net_mf_amount
    FROM daily_price dp
    JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    LEFT JOIN daily_basic db ON dp.ts_code = db.ts_code AND db.trade_date = '{today}'
    LEFT JOIN stock_moneyflow mf ON dp.ts_code = mf.ts_code AND mf.trade_date = '{today}'
    WHERE dp.trade_date = '{today}' AND dp.limit_times >= 1
    """
    try:
        df_today = pd.read_sql(text(sql), conn).fillna(0)
    except:
        print("❌ 数据获取失败，请检查数据库。")
        return

    # 2. 获取昨日题材概况 (用于生命周期对比)
    sql_prev = f"""
    SELECT tc.block_name, COUNT(dp.ts_code) as cnt 
    FROM daily_price dp JOIN tdx_concepts tc ON dp.ts_code = tc.ts_code 
    WHERE dp.trade_date = '{yesterday}' AND dp.limit_times >= 1
    GROUP BY tc.block_name
    """
    try:
        df_prev = pd.read_sql(text(sql_prev), conn).set_index('block_name')
        has_prev = True
    except:
        has_prev = False

    processed_stocks = set() # 避免同一个股在不同大题材重复展示
    
    # --- 核心解剖器 ---
    def dissect_unit(theme_name, stock_df, branch_config=None):
        if len(stock_df) < 2: return None # 至少2家
        
        # A. 生老病死 (周期)
        count = len(stock_df)
        max_h = stock_df['limit_times'].max()
        
        # 简单估算昨日家数 (因为是聚合题材，这里只是近似)
        prev_count_est = 0
        if has_prev:
            # 这里简单用比例估算，或者不显示具体数字只判断趋势
            pass

        cycle = "⚖️ 轮动"
        if max_h >= 4 and count >= 8: cycle = "🔥 主升"
        elif count >= 5: cycle = "🚀 发酵"
        elif max_h <= 2 and count <= 3: cycle = "❄️ 试错"
        
        # B. 分支梳理 (资金流向)
        branches_str = "-"
        if branch_config:
            b_stats = []
            for b_name, keywords in branch_config.items():
                pat = '|'.join(keywords)
                # 找出在这个聚合池子里，符合该分支关键词的票
                # 注意：stock_df['block_name'] 只有原始概念名，可能漏。
                # 但 stock_df 是通过大关键词筛选出来的，我们可以再筛一次
                # 这里为了演示，我们假设原始 block_name 包含了足够信息
                mask = stock_df['block_name'].str.contains(pat, na=False, regex=True)
                b_df = stock_df[mask]
                if not b_df.empty:
                    # 去重统计
                    b_unique = b_df.drop_duplicates('ts_code')
                    money = b_unique['net_mf_amount'].sum() / 10000 # 亿
                    b_stats.append({'name': b_name, 'money': money, 'count': len(b_unique)})
            
            # 按资金排序
            b_stats.sort(key=lambda x: x['money'], reverse=True)
            # 取前2名展示
            if b_stats:
                branches_str = " | ".join([f"{b['name']}({b['money']:.1f}亿)" for b in b_stats[:2]])

        # C. 排座次
        # 👑 空间龙 (板最高)
        space_dragon = stock_df.sort_values('limit_times', ascending=False).iloc[0]
        # 🛡️ 中军 (成交最大)
        mid_army = stock_df.sort_values('amount', ascending=False).iloc[0]
        # 🐇 先锋 (流通市值最小，近似日内最快)
        pioneer = stock_df.sort_values('circ_mv', ascending=True).iloc[0]
        
        # D. 梯队与断层
        heights = sorted(stock_df['limit_times'].unique(), reverse=True)
        ladder_str = "->".join([f"{h}B" for h in heights]) # 简写，省空间
        
        # 断层检测
        alert = ""
        if len(heights) > 1:
            if heights[0] - heights[1] >= 2: # 比如5板直接到3板
                alert = "⚠️断层"
        
        # 打印输出 (模拟表格)
        # 格式化输出
        print(f"📦 {theme_name:<8} [{cycle}] (涨停{count}家)")
        if branches_str != "-":
            print(f"   └─ 🌲 分支流向: {branches_str}")
        print(f"   └─ 🪜 梯队: {ladder_str} {alert}")
        print(f"   └─ 👑 {space_dragon['name']}({space_dragon['limit_times']}B) | 🛡️ {mid_army['name']}({int(mid_army['amount']/10000)}亿) | 🐇 {pioneer['name']}")
        print("-" * 50)
        
        return stock_df['ts_code'].tolist()

    # 1. 优先遍历树形配置
    for parent, branches in THEME_TREE.items():
        all_kws = []
        for k in branches.values(): all_kws.extend(k)
        
        pattern = '|'.join(all_kws)
        mask = df_today['block_name'].str.contains(pattern, na=False, regex=True)
        sub_df = df_today[mask].drop_duplicates('ts_code')
        
        if not sub_df.empty:
            codes = dissect_unit(parent, sub_df, branch_config=branches)
            if codes: processed_stocks.update(codes)

    # 2. 遍历简单配置
    for parent, keywords in SIMPLE_THEMES.items():
        pattern = '|'.join(keywords)
        mask = df_today['block_name'].str.contains(pattern, na=False, regex=True)
        # 排除已处理的
        sub_df = df_today[mask & ~df_today['ts_code'].isin(processed_stocks)].drop_duplicates('ts_code')
        
        if len(sub_df) >= 3:
            codes = dissect_unit(parent, sub_df)
            if codes: processed_stocks.update(codes)

def main():
    with engine.connect() as conn:
        dates = get_trading_dates(conn)
        if len(dates) < 2:
            print("❌ 数据不足，无法对比。")
            return
            
        today, yesterday = dates[0], dates[1]
        
        analyze_emotion(conn, today, yesterday)
        analyze_combat_map(conn, today, yesterday)

if __name__ == '__main__':
    main()
