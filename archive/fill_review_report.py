import tushare as ts
import pandas as pd
from datetime import datetime, timedelta

# 1. 初始化
ts.set_token('YOUR_TUSHARE_TOKEN')
pro = ts.pro_api()

def calculate_local_limit_data(output_file='local_calc_lianban.csv'):
    """
    使用基础日线数据，在本地计算连板高度并输出CSV
    """
    # --- A. 设定时间范围 ---
    # 我们需要输出过去10天的数据，但为了计算连板的"惯性"，
    # 我们需要多往前拉取一段时间(比如30天)作为计算Buffer
    end_date = datetime.now()
    start_date = end_date - timedelta(days=40) 
    report_start_date = end_date - timedelta(days=15) # 最终报告只取最近10-15天
    
    start_str = start_date.strftime('%Y%m%d')
    end_str = end_date.strftime('%Y%m%d')
    report_start_str = report_start_date.strftime('%Y%m%d')

    print(f"📥 正在获取基础数据 (Buffer范围: {start_str} - {end_str})...")

    # --- B. 获取数据 (模拟从本地数据库读取) ---
    # 1. 获取股票基础信息 (为了拿 name 和 industry)
    df_basic = pro.stock_basic(exchange='', list_status='L', fields='ts_code,name,industry')
    
    # 2. 获取日线行情 (实际场景中，这里应该是 pd.read_sql 从你的数据库读取)
    #    注意：一次拉取40天全市场数据可能会比较大，分批或本地库读取更快
    df_daily = pro.daily(start_date=start_str, end_date=end_str)
    
    # 合并 基础信息 到 日线数据
    df = pd.merge(df_daily, df_basic, on='ts_code', how='left')
    
    # --- C. 核心计算逻辑：判定涨停与连板 ---
    print("⚡ 正在计算连板高度...")
    
    # 1. 排序：按股票代码和日期升序，必须排序否则 shift 计算会错
    df.sort_values(by=['ts_code', 'trade_date'], inplace=True)
    
    # 2. 定义涨停 (Hard Rule)
    #    这里使用简化规则：涨幅 > 9.8% 视为涨停 (覆盖主板10%和科创/创业20%)
    #    如果是 ST 股 (5%)，需要额外逻辑，这里暂按标准连板策略处理
    df['is_limit'] = df['pct_chg'] >= 9.8
    
    # 3. 计算连板数 (Vectorized Pandas Approach - 极快)
    #    逻辑：如果当前是涨停，看前一天是不是涨停。
    #    利用 cumsum 生成分组ID，连续的 True 会被分在同一个 ID 块里
    
    # (a) 标记状态变化点 (跟上一行不一样就是 True)
    df['block'] = (df['is_limit'] != df['is_limit'].shift(1)) | (df['ts_code'] != df['ts_code'].shift(1))
    # (b) 生成分组 ID
    df['group_id'] = df['block'].cumsum()
    # (c) 在每个分组内计数 (cumcount 从0开始，所以+1)
    df['counter'] = df.groupby('group_id').cumcount() + 1
    
    # (d) 修正：如果 is_limit 是 False，那么连板数应该是 0
    df['limit_times'] = df.where(df['is_limit'], 0)['counter']
    
    # --- D. 筛选与格式化输出 ---
    print("🧹 正在清洗与导出...")
    
    # 1. 筛选时间：只保留用户需要的"最近10天"
    df_final = df[df['trade_date'] >= report_start_str].copy()
    
    # 2. 筛选状态：只保留涨停的记录 (连板数 >= 1)
    df_final = df_final[df_final['limit_times'] >= 1]
    
    # 3. 整理列名和顺序 (对齐之前的 CSV 格式)
    #    本地计算很难拿到"封单强度(strth)"，可以用 "成交额/流通市值" 或 "换手率" 辅助
    #    这里我们保留基础指标
    output_cols = [
        'trade_date', 'ts_code', 'name', 'industry', 
        'close', 'pct_chg', 'limit_times', 'amount', 'vol'
    ]
    
    df_export = df_final[output_cols]
    
    # 4. 排序：按日期降序，连板数降序 (方便看每天的高标股)
    df_export = df_export.sort_values(by=['trade_date', 'limit_times'], ascending=[False, False])
    
    # 5. 输出
    df_export.to_csv(output_file, index=False, encoding='utf-8-sig')
    
    print(f"✅ 完成！结果已保存至: {output_file}")
    print(f"   数据预览 (Top 5 高标):")
    print(df_export.head())

# 执行
calculate_local_limit_data()