import pandas as pd
from sqlalchemy import create_engine
import datetime

# --- 1. 数据库配置 ---
# 密码预设为 123456
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def export_standard_template():
    # 设定查询范围：最近 10 天
    days_lookback = 10
    start_date = (datetime.datetime.now() - datetime.timedelta(days=days_lookback + 5)).strftime('%Y%m%d')
    
    print(f"🚀 正在生成标准模板连板数据 (起始日期: {start_date})...")

    # --- 2. 编写 SQL ---
    # 严格按照映射逻辑提取数据
    sql = f"""
    SELECT 
        dp.trade_date,
        dp.ts_code,
        sb.name,
        sb.industry,
        dp.close,
        dp.pct_chg,
        dp.limit_times,
        dp.amount,           -- 映射为 limit_amount
        dp.vol,              -- 映射为 fd_amount
        db.turnover_rate     -- 映射为 strth
    FROM daily_price dp
    LEFT JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    LEFT JOIN daily_basic db ON dp.ts_code = db.ts_code AND dp.trade_date = db.trade_date
    WHERE dp.trade_date >= '{start_date}' 
      AND dp.limit_times >= 1  -- 必须是涨停/连板
    ORDER BY dp.trade_date DESC, dp.limit_times DESC
    """

    df = pd.read_sql(sql, engine)
    
    if df.empty:
        print("⚠️ 无数据。")
        return

    # --- 3. 格式化与重命名 ---
    print("🎨 正在对齐模板格式...")

    # (1) 重命名列：强制改成模板要求的英文名
    rename_dict = {
        'amount': 'limit_amount',  # 用成交额填充
        'vol': 'fd_amount',        # 用成交量填充
        'turnover_rate': 'strth'   # 用换手率填充
    }
    df.rename(columns=rename_dict, inplace=True)

    # (2) 数据清洗：保留两位小数，处理空值
    cols_to_round = ['close', 'pct_chg', 'limit_amount', 'fd_amount', 'strth']
    # 确保列存在再操作，防止 daily_basic 数据缺失报错
    for col in cols_to_round:
        if col in df.columns:
            df[col] = df[col].round(2).fillna(0)

    # (3) 调整列顺序：严格按照模板顺序
    template_cols = [
        'trade_date', 'ts_code', 'name', 'industry', 
        'close', 'pct_chg', 'limit_times', 
        'limit_amount', 'fd_amount', 'strth'
    ]
    
    # 确保只输出这些列
    df_final = df[template_cols]

    # --- 4. 导出 CSV ---
    filename = 'lianban_standard_template.csv'
    df_final.to_csv(filename, index=False, encoding='utf-8-sig')
    
    print(f"\n✅ 标准模板 CSV 已生成！")
    print(f"   文件名: {filename}")
    print("-" * 40)
    print("📋 数据预览 (前 5 行):")
    print(df_final.head())

if __name__ == '__main__':
    export_standard_template()
