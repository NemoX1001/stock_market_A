import pandas as pd
from sqlalchemy import create_engine, text

# --- 配置 ---
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URI)
ROLLING_WINDOW = 5 

def verify_data_pipeline():
    print("--- 启动画图数据逻辑校验 ---")
    
    with engine.connect() as conn:
        # 1. 【完全复制】V2 脚本的 SQL
        # 既然怀疑 V2 脚本有问题，我们就必须用一模一样的 SQL
        limit_days = 25 # 取最近25天足够验证了
        
        sql = text(f"""
            SELECT 
                mf.trade_date,
                b.industry,
                SUM(mf.buy_elg_amount + mf.buy_lg_amount - mf.sell_elg_amount - mf.sell_lg_amount) as daily_net_flow
            FROM stock_moneyflow mf
            JOIN stock_basic b ON mf.ts_code = b.ts_code
            JOIN daily_price dp ON mf.ts_code = dp.ts_code AND mf.trade_date = dp.trade_date
            WHERE mf.trade_date >= (
                SELECT MIN(trade_date) 
                FROM (SELECT DISTINCT trade_date FROM daily_price ORDER BY trade_date DESC LIMIT {limit_days}) as t
            )
            AND b.industry IS NOT NULL
            GROUP BY mf.trade_date, b.industry
            ORDER BY mf.trade_date ASC
        """)
        
        df = pd.read_sql(sql, conn)

    # 2. 筛选：只看“通信”相关的板块
    # 这一步是为了让你看清楚 Tushare 到底把通信拆成了几个板块
    target_industries = [ind for ind in df['industry'].unique() if '通信' in ind]
    print(f"检测到包含'通信'的板块有: {target_industries}")

    if not target_industries:
        print("未找到通信相关板块数据")
        return

    # 3. 模拟 V2 脚本的计算过程
    # Pivot (转透视表)
    df_flow = df.pivot(index='trade_date', columns='industry', values='daily_net_flow').fillna(0)
    
    # Rolling (5日累加) -> 这就是图2显示的值
    df_flow_roll = df_flow.rolling(window=ROLLING_WINDOW).sum()

    # 4. 打印最终结果 (模拟图表数值)
    # 图表单位是【亿元】，所以要除以 10000
    print("\n" + "="*50)
    print("【画图脚本内部数据揭秘 (单位: 亿元)】")
    print("注意：正数=红(流入)，负数=绿(流出)")
    print("="*50)

    # 只打印最后 5 天的数据
    recent_dates = df_flow_roll.index[-5:].tolist()
    
    for date in recent_dates:
        print(f"\n📅 日期: {date}")
        for ind in target_industries:
            # 获取当日净流入 (原始值 / 10000)
            daily_val = df_flow.at[date, ind] / 10000
            # 获取5日累计净流入 (原始值 / 10000)
            roll_val = df_flow_roll.at[date, ind] / 10000
            
            # 判断颜色
            color_day = "🔴红" if daily_val > 0 else "🟢绿"
            color_roll = "🔴红" if roll_val > 0 else "🟢绿"
            
            print(f"   板块: [{ind}]")
            print(f"      - 当日净流: {daily_val:.2f} 亿  {color_day}")
            print(f"      - 5日累计 : {roll_val:.2f} 亿  {color_roll} <--- 图2显示的是这个")

if __name__ == "__main__":
    verify_data_pipeline()
