import pandas as pd
from sqlalchemy import create_engine
import datetime

# --- 1. 数据库配置 ---
# ⚠️ 密码已预设为你刚才设置的 123456
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def export_rich_limit_analysis():
    # 设定查询范围：最近 10 天
    days_lookback = 10
    # 获取当前日期并格式化为 YYYYMMDD
    start_date = (datetime.datetime.now() - datetime.timedelta(days=days_lookback + 5)).strftime('%Y%m%d')
    
    print(f"🚀 正在生成全维度连板报表 (起始日期: {start_date})...")

    # --- 2. 编写 SQL (三表联合查询) ---
    # dp = daily_price (行情)
    # sb = stock_basic (名称/行业)
    # db = daily_basic (估值/市值/换手)
    
    # ⚠️ 修正点：这里使用 {start_date}
    sql = f"""
    SELECT 
        dp.trade_date,
        dp.ts_code,
        sb.name,
        sb.industry,
        dp.limit_times,      -- 连板高度
        dp.pct_chg,          -- 涨跌幅
        dp.close,            -- 收盘价
        db.turnover_rate,    -- 换手率 (核心博弈指标)
        dp.amount,           -- 成交额 (千元)
        db.total_mv,         -- 总市值 (万元)
        db.circ_mv,          -- 流通市值 (万元)
        db.pe_ttm            -- 市盈率
    FROM daily_price dp
    LEFT JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    LEFT JOIN daily_basic db ON dp.ts_code = db.ts_code AND dp.trade_date = db.trade_date
    WHERE dp.trade_date >= '{start_date}' 
      AND dp.limit_times >= 1  -- 只看涨停股
    ORDER BY dp.trade_date DESC, dp.limit_times DESC, db.turnover_rate ASC
    """

    print("⚡ 正在执行 SQL 查询 (关联三张大表)...")
    df = pd.read_sql(sql, engine)
    
    if df.empty:
        print("⚠️ 未查询到数据 (可能是因为最近几天没有交易，或数据未更新)。")
        return

    # --- 3. 数据清洗与美化 ---
    print("🎨 正在格式化数据指标...")

    # 单位换算，方便阅读
    # amount: 数据库单位是千元 -> 转为 亿元
    df['成交额(亿)'] = (df['amount'] / 100000).round(2)
    
    # total_mv / circ_mv: 数据库单位是万元 -> 转为 亿元
    df['总市值(亿)'] = (df['total_mv'] / 10000).round(2)
    df['流通市值(亿)'] = (df['circ_mv'] / 10000).round(2)
    
    # 保留两位小数
    df['换手率(%)'] = df['turnover_rate'].round(2)
    df['市盈率'] = df['pe_ttm'].round(2)
    df['涨幅(%)'] = df['pct_chg'].round(2)

    # 选取最终输出列，并重命名为中文
    output_cols = [
        'trade_date', 'limit_times', 'ts_code', 'name', 'industry', 
        'close', '涨幅(%)', '换手率(%)', 
        '成交额(亿)', '流通市值(亿)', '总市值(亿)', '市盈率'
    ]
    
    # 重命名列名以便 CSV 头部好看
    rename_dict = {
        'trade_date': '交易日期',
        'limit_times': '连板数',
        'ts_code': '代码',
        'name': '名称',
        'industry': '行业',
        'close': '收盘价'
    }
    
    df_final = df[output_cols].rename(columns=rename_dict)

    # --- 4. 导出 ---
    filename = 'rich_limit_data.csv'
    df_final.to_csv(filename, index=False, encoding='utf-8-sig')
    
    print(f"\n✅ 报表生成成功！")
    print(f"   文件名: {filename}")
    print(f"   包含字段: {list(df_final.columns)}")
    print("-" * 50)
    print("🔍 数据预览 (Top 5 龙头):")
    # 预览时强制显示中文列名
    print(df_final[['交易日期', '名称', '连板数', '行业', '换手率(%)', '流通市值(亿)']].head())

if __name__ == '__main__':
    export_rich_limit_analysis()