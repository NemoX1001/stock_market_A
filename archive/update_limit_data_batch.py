import pandas as pd
from sqlalchemy import create_engine, text
import time
import gc  # 垃圾回收模块，用于强制释放内存

# --- ⚠️ 记得确认密码 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def process_in_batches(batch_size=500):
    print("🚀 开始分批处理连板数据 (防止内存爆炸)...")
    
    # 1. 获取所有股票代码列表
    print("📋 正在获取股票列表...")
    stock_list = pd.read_sql("SELECT ts_code, name FROM stock_basic", engine)
    all_codes = stock_list['ts_code'].tolist()
    total_stocks = len(all_codes)
    
    # 创建一个字典映射，方便后续判断 ST
    # 格式: {'000001.SZ': '平安银行', ...}
    name_map = dict(zip(stock_list['ts_code'], stock_list['name']))
    
    print(f"   共 {total_stocks} 只股票，将分为 {total_stocks // batch_size + 1} 批进行处理。")

    # 2. 循环分批处理
    start_time = time.time()
    
    # 第一次写入时用 'replace' (新建表)，后面都用 'append' (追加)
    is_first_batch = True
    
    for i in range(0, total_stocks, batch_size):
        # 切片获取当前批次的代码
        batch_codes = all_codes[i : i + batch_size]
        current_batch_num = i // batch_size + 1
        
        print(f"\n🔄 [批次 {current_batch_num}] 处理 {len(batch_codes)} 只股票 ({i}/{total_stocks})...")
        
        # 转换成 SQL 这里的 IN ('code1', 'code2') 格式
        codes_str = "'" + "','".join(batch_codes) + "'"
        
        # 3. 只读取这一批股票的数据
        sql = f"""
        SELECT ts_code, trade_date, pct_chg 
        FROM daily_price 
        WHERE ts_code IN ({codes_str})
        """
        
        df = pd.read_sql(sql, engine)
        
        if df.empty:
            continue
            
        # 4. 内存计算 (和之前逻辑一样)
        df.sort_values(by=['ts_code', 'trade_date'], inplace=True)
        
        # 将 name 映射过来判断 ST
        df['name'] = df['ts_code'].map(name_map)
        
        # 向量化判定涨停 (速度极快)
        # 逻辑：(是ST 且 >4.8) 或 (不是ST 且 >9.8)
        cond_st = df['name'].str.contains('ST', na=False)
        df['is_limit'] = (
            (cond_st & (df['pct_chg'] >= 4.8)) | 
            (~cond_st & (df['pct_chg'] >= 9.8))
        )
        
        # 计算连板
        df['block_change'] = (df['is_limit'] != df['is_limit'].shift(1)) | (df['ts_code'] != df['ts_code'].shift(1))
        df['group_id'] = df['block_change'].cumsum()
        df['cnt'] = df.groupby('group_id').cumcount() + 1
        df['limit_times'] = df['cnt'] * df['is_limit'].astype(int)
        
        # 筛选结果
        df_update = df[df['limit_times'] > 0][['ts_code', 'trade_date', 'limit_times', 'is_limit']]
        
        # 5. 写入临时表 (分批写入)
        if not df_update.empty:
            write_mode = 'replace' if is_first_batch else 'append'
            df_update.to_sql('temp_limit_update', engine, if_exists=write_mode, index=False)
            print(f"   ✅ 本批次写入 {len(df_update)} 条涨停记录")
            is_first_batch = False # 第一次之后都变成追加模式
        
        # 6. 关键：释放内存！
        del df
        del df_update
        gc.collect() 

    # --- 循环结束 ---

    print("\n💾 步骤 3/4: 所有批次处理完毕，开始执行数据库合并 (Merge)...")
    print("   这可能需要几十秒，请耐心等待...")
    
    with engine.begin() as conn:
        # 先把所有历史清零 (防止重复跑脚本导致数据混乱)
        conn.execute(text("UPDATE daily_price SET limit_times = 0, is_limit = FALSE"))
        
        # 批量更新
        update_sql = text("""
            UPDATE daily_price AS main
            SET limit_times = temp.limit_times,
                is_limit = temp.is_limit
            FROM temp_limit_update AS temp
            WHERE main.ts_code = temp.ts_code 
              AND main.trade_date = temp.trade_date;
        """)
        conn.execute(update_sql)
        
        # 删除临时表
        conn.execute(text("DROP TABLE temp_limit_update"))

    print(f"\n🎉 大功告成！耗时: {time.time() - start_time:.2f} 秒")

if __name__ == '__main__':
    process_in_batches()
