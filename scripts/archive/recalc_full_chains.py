import pandas as pd
from sqlalchemy import create_engine, text
import tushare as ts
import time

# ===========================
# 👇 你的 Tushare Token
TS_TOKEN = '你的TushareToken'
# ===========================

ts.set_token(TS_TOKEN)
pro = ts.pro_api()

DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def recalc_limit_chains():
    print("🚀 启动 [连板链条] 重算程序 (内存加速版)...")
    print("   ⚠️  警告: 此操作会重写 daily_price 表，请勿关闭终端！")
    
    conn = engine.connect()
    
    # 1. 读取全量数据到内存 (5年数据约几百万行，Python能扛住)
    print("   📥 [1/4] 正在读取 5 年历史数据 (耗时约 30秒)...")
    try:
        # 我们只取需要的列，节省内存
        # 注意：必须包含 up_limit 才能判断是否涨停
        df = pd.read_sql("SELECT * FROM daily_price ORDER BY ts_code, trade_date", conn)
        print(f"      ✅ 读取成功: {len(df)} 条记录")
    except Exception as e:
        print(f"      ❌ 读取失败: {e}")
        return

    # 2. 核心算法：重算连板高度
    print("   🧮 [2/4] 正在重算连板高度 (Vectorized)...")
    
    # 2.1 标记是否涨停 (Close >= Up_Limit)
    # 有些旧数据可能缺 up_limit，做个防呆
    if 'up_limit' not in df.columns:
        print("      ❌ 致命错误: 数据库缺少 up_limit 字段，无法计算连板！")
        print("      👉 请先重新运行 update_today_all.py 确保字段存在。")
        return
        
    # 判定涨停 (允许 0.01 的误差)
    df['is_limit'] = df['close'] >= (df['up_limit'] - 0.01)
    
    # 2.2 矢量化计算连板 (极速)
    # 逻辑：构造一个分组，每当不是涨停时，分组ID+1
    # 这样连续的涨停会在同一个分组里，然后cumcount计数
    # 这是一个非常高阶的 Pandas 技巧，比 for 循环快 100 倍
    df['limit_grp'] = (df['is_limit'] != df['is_limit'].shift(1)).cumsum()
    # 如果不是涨停，把组号设为 NaN，方便后面排除
    df.loc[~df['is_limit'], 'limit_grp'] = None
    
    # 分组计数
    df['limit_times'] = df.groupby(['ts_code', 'limit_grp']).cumcount() + 1
    # 把非涨停的 limit_times 归零
    df.loc[~df['is_limit'], 'limit_times'] = 0
    
    # 清理中间变量
    df.drop(columns=['limit_grp', 'is_limit'], inplace=True)
    
    print("      ✅ 计算完成！检查数据样例:")
    print(df[df['limit_times'] > 3][['ts_code', 'trade_date', 'limit_times']].tail(3))

    # 3. 覆写数据库
    print("   💾 [3/4] 正在覆写数据库 (耗时约 1-2 分钟)...")
    try:
        # 使用 Pandas 的 replace 模式，这是最快的全量更新方式
        # chunksize 设置大一点提高速度
        df.to_sql('daily_price', engine, index=False, if_exists='replace', method='multi', chunksize=5000)
        
        # ⚠️ replace 会把表结构重建，我们需要把主键/索引加回来，否则以后查询慢
        print("      🔧 重建索引...")
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_trade_date ON daily_price (trade_date)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_ts_code ON daily_price (ts_code)"))
        conn.commit()
        print("      ✅ 数据库更新成功！")
    except Exception as e:
        print(f"      ❌ 写入失败: {e}")
        return

    # 4. 顺手补一下今天的龙虎榜
    print("   🐲 [4/4] 强制刷新今日龙虎榜...")
    today = datetime.datetime.now().strftime('%Y%m%d')
    try:
        df_top = pro.top_list(trade_date=today)
        if not df_top.empty:
            conn.execute(text(f"DELETE FROM top_list WHERE trade_date='{today}'"))
            conn.commit()
            
            # 列名映射
            rename_map = {'pct_change': 'p_change', 'net': 'net_buy', 'net_amount': 'net_buy'}
            df_top.rename(columns=rename_map, inplace=True)
            
            # 补缺
            for col in ['p_change', 'net_buy']:
                if col not in df_top.columns: df_top[col] = 0
                
            df_save = df_top[['trade_date', 'ts_code', 'name', 'p_change', 'amount', 'net_buy', 'reason']]
            df_save.to_sql('top_list', engine, index=False, if_exists='append', method='multi')
            print(f"      ✅ 龙虎榜已更新: {len(df_save)} 条")
        else:
            print("      ⚠️ 今日龙虎榜尚未发布或无数据。")
    except Exception as e:
        print(f"      ⚠️ 龙虎榜更新跳过: {e}")

    print("\n🎉 全部修复完成！连板数据已链接，龙虎榜已刷新。")
    conn.close()

if __name__ == '__main__':
    import datetime
    recalc_limit_chains()
