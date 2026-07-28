import pandas as pd
from sqlalchemy import create_engine, text
import os
from scripts.runtime import get_engine

# ================= 配置区 =================
# 1. 数据库连接字符串 (请根据实际情况修改)

# 2. Excel 文件路径 (支持 .xlsx 或 .csv)
FILE_PATH = 'qk.xlsx' 

# 3. 数据所属年份 (Excel中只有月.日，需补充年份)
CURRENT_YEAR = 2026
# ==========================================

def get_db_engine():
    return get_engine()

def clean_column_name(col_name):
    return col_name.strip()

def process_data():
    print(f"🚀 开始处理，年份基准: {CURRENT_YEAR}...")
    
    # 1. 读取文件
    try:
        if FILE_PATH.endswith('.csv'):
            df = pd.read_csv(FILE_PATH)
        else:
            df = pd.read_excel(FILE_PATH)
        print(f"✅ 成功读取文件: {FILE_PATH}")
    except Exception as e:
        print(f"❌ 读取文件失败: {e}")
        # 尝试读取 csv (因为你上传的是 csv)
        try:
            csv_path = 'qk.xlsx - Sheet1.csv'
            if os.path.exists(csv_path):
                df = pd.read_csv(csv_path)
                print(f"✅ 成功读取备份CSV: {csv_path}")
            else:
                return
        except:
            return

    # 清洗列名 (去除换行符和空格)
    df.columns = [clean_column_name(c) for c in df.columns]
    
    # 核心列名映射 (根据你上传的文件)
    col_member = '成员'
    col_date = '日期'
    col_stock = '标的'
    
    if col_stock not in df.columns:
        print(f"❌ 未找到列名 '{col_stock}'，现有列名: {df.columns.tolist()}")
        return

    # 2. 数据清洗与展开 (处理 "股票A、股票B" 这种一行多个的情况)
    cleaned_rows = []
    for _, row in df.iterrows():
        # 跳过空行
        if pd.isna(row[col_stock]) or pd.isna(row[col_date]):
            continue
            
        # 处理日期格式 1.29 -> 20260129
        date_raw = str(row[col_date]).strip()
        try:
            if '.' in date_raw:
                month, day = date_raw.split('.')
                trade_date = f"{CURRENT_YEAR}{int(month):02d}{int(day):02d}"
            else:
                trade_date = date_raw # 假设已经是标准格式
        except:
            continue

        # 处理股票名称 (支持逗号、顿号分隔)
        stock_raw = str(row[col_stock])
        stocks = stock_raw.replace('，', '、').replace(',', '、').split('、')
        
        for stock_name in stocks:
            stock_name = stock_name.strip()
            if stock_name:
                cleaned_rows.append({
                    'stock_name': stock_name,
                    'member': str(row[col_member]).strip(),
                    'date': trade_date
                })
    
    df_clean = pd.DataFrame(cleaned_rows)
    print(f"📊 解析出有效记录 {len(df_clean)} 条")

    # 3. 连接数据库获取代码和行情
    engine = get_db_engine()
    
    # 获取股票代码映射 Name -> TS_CODE
    print("🔍 正在查询股票代码映射...")
    with engine.connect() as conn:
        basic = pd.read_sql("SELECT ts_code, name FROM stock_basic", conn)
    name_to_code = dict(zip(basic['name'], basic['ts_code']))

    # 4. 分组计算
    results = []
    grouped = df_clean.groupby('stock_name')
    
    total_stocks = len(grouped)
    count = 0
    
    print("📈 正在计算涨幅数据...")
    for stock_name, group in grouped:
        count += 1
        # 按日期排序
        group = group.sort_values('date')
        
        # 最早提出日期
        earliest_date = group.iloc[0]['date']
        
        # 最早提出人 (可能有多个)
        earliest_proposers = group[group['date'] == earliest_date]['member'].unique().tolist()
        earliest_proposer_str = ','.join(earliest_proposers)
        
        # 所有提出人
        all_proposers = group['member'].unique().tolist()
        all_proposer_str = ','.join(all_proposers)
        
        ts_code = name_to_code.get(stock_name, None)
        
        max_increase = None
        curr_increase = None
        max_increase_str = "N/A"
        curr_increase_str = "N/A"
        
        if ts_code:
            # 查询行情 (从提出日期开始至今)
            query = text(f"""
                SELECT trade_date, close, high, open 
                FROM daily_price 
                WHERE ts_code = '{ts_code}' AND trade_date >= '{earliest_date}'
                ORDER BY trade_date ASC
            """)
            
            with engine.connect() as conn:
                prices = pd.read_sql(query, conn)
            
            if not prices.empty:
                # 基准价格逻辑：
                # 方案A: 使用提出当日的收盘价 (默认)
                # 方案B: 使用提出当日的开盘价 (如有需要可修改为 prices.iloc[0]['open'])
                base_price = prices.iloc[0]['close']
                
                # 至今最大涨幅 (期间最高价 - 基准) / 基准
                period_high = prices['high'].max()
                max_increase = (period_high - base_price) / base_price
                
                # 至今涨幅 (最新收盘价 - 基准) / 基准
                latest_close = prices.iloc[-1]['close']
                curr_increase = (latest_close - base_price) / base_price
                
                max_increase_str = f"{max_increase:.2%}"
                curr_increase_str = f"{curr_increase:.2%}"
        else:
            ts_code = "未找到代码"

        results.append({
            '股票名称': stock_name,
            '股票code': ts_code,
            '最早提出人': earliest_proposer_str,
            '所有提出人': all_proposer_str,
            '最早提出日期': earliest_date,
            '提出日期至今最大涨幅': max_increase_str,
            '提出日期至今涨幅': curr_increase_str,
            # 辅助排序列
            '_sort_max': max_increase if max_increase else -999
        })
        
        if count % 10 == 0:
            print(f"   已处理 {count}/{total_stocks} 只股票...")

    # 5. 输出结果 (按最大涨幅降序排列)
    final_df = pd.DataFrame(results)
    final_df = final_df.sort_values('_sort_max', ascending=False).drop(columns=['_sort_max'])
    
    print("\n" + "="*50)
    print(f"🎉 计算完成！前 10 名预览：")
    print("="*50)
    print(final_df.head(10).to_markdown(index=False))
    
    # 保存结果
    output_file = 'analysis_result.xlsx'
    final_df.to_excel(output_file, index=False)
    print(f"\n💾 完整结果已保存至: {output_file}")

if __name__ == "__main__":
    process_data()
