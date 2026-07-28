import pandas as pd
from sqlalchemy import create_engine, text

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)

def debug_communication_sector():
    target_date = '20251217'
    target_industry = '通信设备' # Tushare 里通信通常叫 '通信设备' 或 '通信服务'，我们先模糊查

    print(f"--- 正在核查 {target_date} 通信板块资金详情 ---")
    
    with engine.connect() as conn:
        # 1. 先看看你的数据库里，通信板块到底包含了哪些股票？
        #    以及它们当天的资金流向分别是多少？
        sql = text(f"""
            SELECT 
                b.ts_code, 
                b.name, 
                b.industry,
                dp.amount as 总成交额_千元,
                -- 计算主力净流入 (超大+大 买 - 超大+大 卖)
                (mf.buy_elg_amount + mf.buy_lg_amount - mf.sell_elg_amount - mf.sell_lg_amount) as 主力净流入_万元
            FROM stock_moneyflow mf
            JOIN stock_basic b ON mf.ts_code = b.ts_code
            JOIN daily_price dp ON mf.ts_code = dp.ts_code AND mf.trade_date = dp.trade_date
            WHERE mf.trade_date = '{target_date}'
              AND (b.industry LIKE '%%通信%%')  -- 模糊匹配所有带“通信”的行业
            ORDER BY 主力净流入_万元 DESC
        """)
        
        df = pd.read_sql(sql, conn)
    
    if df.empty:
        print("❌ 未找到数据！请检查：1. stock_moneyflow 是否有 1217 的数据？ 2. 行业名称是否匹配？")
        return

    # 2. 打印详情
    print(f"\n✅ 找到 {len(df)} 只成分股。")
    print("\n--- 净流入前 5 名 (主力在买) ---")
    print(df.head(5)[['ts_code', 'name', '主力净流入_万元']])

    print("\n--- 净流出前 5 名 (主力在卖) ---")
    print(df.tail(5)[['ts_code', 'name', '主力净流入_万元']])

    # 3. 计算板块汇总
    total_net_flow_wan = df['主力净流入_万元'].sum()
    total_amount_qian = df['总成交额_千元'].sum()

    total_net_flow_yi = total_net_flow_wan / 10000
    total_amount_yi = total_amount_qian / 100000

    print("\n" + "="*40)
    print(f"【板块汇总核算 - {target_date}】")
    print(f"成分股数量: {len(df)} 只")
    print(f"板块总成交额: {total_amount_yi:.2f} 亿元")
    print(f"主力净流入:   {total_net_flow_yi:.2f} 亿元")
    print("="*40)

    # 4. 结论判断
    if total_net_flow_yi > 0:
        print("👉 结论：数据库显示为【红色流入 🔴】")
    else:
        print("👉 结论：数据库显示为【绿色流出 🟢】")
        
    print("\n如有差异，可能是：")
    print("1. 行业分类不同 (Tushare vs 同花顺)。")
    print("2. '主力'定义不同 (Tushare=大单+超大单)。")

if __name__ == "__main__":
    debug_communication_sector()
