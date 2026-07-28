import pandas as pd
from sqlalchemy import create_engine, text
import datetime
import sys
from runtime import get_engine

# 数据库连接
engine = get_engine()

def get_market_mood(date_str, conn):
    """获取涨停家数"""
    sql_limit = f"SELECT count(*) FROM limit_details WHERE trade_date = '{date_str}'"
    return conn.execute(text(sql_limit)).scalar()

def get_mid_army(date_str, conn):
    """
    ⚔️ 寻找【趋势中军】(定海神针)
    逻辑：非涨停，成交额巨大(>20亿)，且涨势不错(>3%)
    注：daily_price amount 单位是【千元】
    20亿 = 2,000,000 千元
    """
    sql = f"""
    SELECT dp.ts_code, sb.name, dp.pct_chg, dp.amount, sb.industry
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE dp.trade_date = '{date_str}'
      AND dp.limit_times = 0      -- 非连板
      AND dp.pct_chg > 3.0        -- 趋势向上
      AND dp.amount > 2000000     -- 成交额 > 20亿
    ORDER BY dp.amount DESC
    LIMIT 5
    """
    try:
        return pd.read_sql(text(sql), conn)
    except Exception:
        return pd.DataFrame()

def generate_summary(date_str=None):
    if date_str is None:
        with engine.connect() as conn:
            res = conn.execute(text("SELECT MAX(trade_date) FROM limit_details")).scalar()
            date_str = res

    print(f"\n{'='*70}")
    print(f"🐉 龙虎堂主·作战指挥室 (V15.1 修正版) | 日期: {date_str}")
    print(f"{'='*70}")

    with engine.connect() as conn:
        limit_count = get_market_mood(date_str, conn)
        df_mid = get_mid_army(date_str, conn)
        
        # 核心涨停数据
        sql = f"""
        SELECT 
            ld.ts_code, sb.name, sb.industry,
            ld.limit_times, ld.first_limit_time, 
            ld.limit_amount as vol_ratio, ld.open_times
        FROM limit_details ld
        LEFT JOIN stock_basic sb ON ld.ts_code = sb.ts_code
        WHERE ld.trade_date = '{date_str}'
        ORDER BY ld.limit_times DESC, ld.first_limit_time ASC
        """
        try:
            df = pd.read_sql(text(sql), conn)
        except Exception as e:
            print(f"数据查询失败: {e}")
            return

    if df.empty:
        print("⚠️ 无数据。")
        return

    # === 1. 连板梯队 (核心战场) ===
    print(f"🔥 今日涨停: {limit_count} 家")
    max_height = df['limit_times'].max()
    
    print(f"\n🏆 【 连板梯队 (空间板) 】")
    
    for height in range(max_height, 1, -1):
        group = df[df['limit_times'] == height]
        if group.empty: 
            print(f"\n┌── {height} 连板 (断层!) ──┐") 
            print(f"| ⚠️ 警惕：梯队断裂，关注补位龙或做首板。")
            continue
        
        print(f"\n┌── {height} 连板 ({len(group)}只) ──┐")
        print(f"| {'代码':<8} | {'名称':<8} | {'封板':<8} | {'量比':<6} | {'形态核心逻辑'}")
        print(f"|{'-'*65}|")
        
        for _, row in group.iterrows():
            code = row['ts_code'].split('.')[0]
            name = row['name'] if row['name'] else "未知"
            time_str = row['first_limit_time']
            vol = float(row['vol_ratio'])
            
            # --- 堂主亲授·逻辑判定 ---
            status = ""
            if time_str == '09:25:00':
                if vol < 0.7: status = "🔒 缩量一字 (加速/顶死)"
                else: status = "😐 放量一字 (分歧)"
            else:
                if vol > 8.0: status = "⚠️ 死亡爆量 (主力出货?)"
                elif vol > 1.5: status = "🔥 爆量回封 (弱转强预备)"
                elif vol < 0.8: status = "🚀 缩量加速 (T字)"
                else: status = "🤝 换手板 (健康)"
            
            print(f"| {code:<8} | {name:<8} | {time_str:<8} | {vol:<6.1f} | {status}")
    
    # === 2. 趋势中军 (修复单位) ===
    if not df_mid.empty:
        print(f"\n\n🛡️ 【 趋势中军 (定海神针) 】")
        print(f"注：成交额 > 20亿 且 涨幅 > 3%")
        print(f"{'-'*65}")
        for _, row in df_mid.iterrows():
            code = row['ts_code'].split('.')[0]
            # 🔥 修正点：千 -> 亿 (除以 100,000)
            amt_亿 = row['amount'] / 100000 
            print(f"   ⚓ {code} {row['name']} ({row['industry']}) -> 涨幅 {row['pct_chg']}%, 成交 {amt_亿:.2f}亿")
    else:
        print(f"\n\n🛡️ 【 趋势中军 】 (今日无符合条件的大票)")
    
    # === 3. 首板挖掘 (急先锋) ===
    group_1 = df[df['limit_times'] == 1]
    print(f"\n\n🌱 【 首板挖掘 (共 {len(group_1)} 只) 】")
    print(f"{'-'*65}")
    
    top_early = group_1.sort_values('first_limit_time').head(8)
    
    print(f"⚡ [最强先锋] (看手速):")
    for _, row in top_early.iterrows():
        code = row['ts_code'].split('.')[0]
        name = row['name']
        t_str = row['first_limit_time']
        vol = float(row['vol_ratio'])
        print(f"   {t_str} | {code} {name} -> 量比 {vol:.1f}")

    print(f"\n🔥 [爆量分歧] (看博弈):")
    top_heavy = group_1[(group_1['vol_ratio'] > 2.0) & (group_1['vol_ratio'] < 8.0)].head(5)
    for _, row in top_heavy.iterrows():
        code = row['ts_code'].split('.')[0]
        name = row['name']
        vol = float(row['vol_ratio'])
        print(f"   {code} {name} -> 量比 {vol:.1f}倍")

    print(f"\n{'='*70}")
    print("💡 堂主复盘总结:")
    print("1. 检查断层：如果出现断层，明天接力只看最高板，中位股少碰。")
    print("2. 检查中军：如果中军(如{mid_name})大涨，说明板块行情还能持续。".format(mid_name=df_mid.iloc[0]['name'] if not df_mid.empty else '龙头'))
    print("3. 检查量能：量比>8倍的连板股，明天除非竞价超预期(高开)，否则默认卖出。")
    print(f"{'='*70}\n")

if __name__ == "__main__":
    if len(sys.argv) > 1:
        generate_summary(sys.argv[1])
    else:
        generate_summary()
