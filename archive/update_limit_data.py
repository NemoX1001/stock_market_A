import pandas as pd
from sqlalchemy import create_engine, text
import time

# --- ⚠️ 请修改这里的密码 ---
# 格式: postgres:密码@localhost
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'

engine = create_engine(DB_URL)

def calculate_and_update_limits():
    print("🚀 步骤 1/4: 从数据库读取基础数据 (ts_code, trade_date, pct_chg)...")
    
    # 我们只读取必要的列，这样内存占用很小
    sql = """
    SELECT dp.ts_code, dp.trade_date, dp.pct_chg, sb.name 
    FROM daily_price dp
    JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    """
    
    # 如果数据量太大报错，可以加 limit 或者分批，但 1500万行一般 16G 内存能顶住
    # 为了保险，我们先用 pandas 读取
    df = pd.read_sql(sql, engine)
    print(f"   已加载 {len(df)} 行数据。")

    print("⚡ 步骤 2/4: 本地计算连板高度...")
    
    # 1. 必须排序，否则 shift 计算会错
    df.sort_values(by=['ts_code', 'trade_date'], inplace=True)
    
    # 2. 判定涨停 (通用阈值 9.8%)
    #    这里做一个简单的 ST 判定：名字里带 ST 且涨幅 > 4.8% 算涨停，否则 > 9.8%
    #    注意：这只是近似模拟，如果要精确需要用 limit_list 接口
    def check_limit(row):
        is_st = 'ST' in row['name']
        threshold = 4.8 if is_st else 9.8
        return row['pct_chg'] >= threshold

    # 向量化判定比 apply 快很多，这里为了简单逻辑先用 apply (耗时会稍长，约几十秒)
    # 优化版：直接忽略 ST 区分，统一用 9.5% 过滤（大部分连板其实不看 ST）
    # df['is_limit'] = df['pct_chg'] >= 9.8 
    # 下面这行稍微慢点但更准：
    df['is_limit'] = df.apply(check_limit, axis=1)

    # 3. 计算连板数 (核心算法)
    #    状态突变 = (当前是不是涨停 != 昨天是不是涨停) OR (换了一只股票)
    df['block_change'] = (df['is_limit'] != df['is_limit'].shift(1)) | (df['ts_code'] != df['ts_code'].shift(1))
    #    累加生成组ID
    df['group_id'] = df['block_change'].cumsum()
    #    组内计数
    df['cnt'] = df.groupby('group_id').cumcount() + 1
    #    只保留涨停时刻的计数，不涨停的时候归 0
    df['limit_times'] = df['cnt'] * df['is_limit'].astype(int)

    # 4. 只筛选出“涨停”的行进行更新
    #    我们不需要更新几千万行 0，只需要更新几十万行“涨停”记录
    df_update = df[df['limit_times'] > 0][['ts_code', 'trade_date', 'limit_times', 'is_limit']]
    
    print(f"   计算完成。历史上共有 {len(df_update)} 次涨停记录待更新。")

    print("💾 步骤 3/4: 将结果写入临时表 (temp_limit_update)...")
    df_update.to_sql('temp_limit_update', engine, if_exists='replace', index=False, chunksize=5000)

    print("🔗 步骤 4/4: 执行 SQL 批量 Update...")
    with engine.begin() as conn:
        # 使用 Postgres 高效的 Update From 语法
        update_sql = text("""
            UPDATE daily_price AS main
            SET limit_times = temp.limit_times,
                is_limit = temp.is_limit
            FROM temp_limit_update AS temp
            WHERE main.ts_code = temp.ts_code 
              AND main.trade_date = temp.trade_date;
        """)
        conn.execute(update_sql)
        
        # 清理临时表
        conn.execute(text("DROP TABLE temp_limit_update"))

    print("🎉 全部完成！你的历史连板数据已入库。")

if __name__ == '__main__':
    start_time = time.time()
    calculate_and_update_limits()
    print(f"耗时: {time.time() - start_time:.2f} 秒")
