import sys
import pandas as pd

from runtime import (
    get_engine,
    get_tushare_pro,
    latest_stored_trade_date,
    replace_trade_date_rows,
    validate_trade_date,
)

pro = get_tushare_pro()
engine = get_engine()

def update_daily_valuation(date=None):
    if date is None:
        date = latest_stored_trade_date(engine)
    else:
        date = validate_trade_date(date)
        
    print(f"💰 [估值更新] 正在下载 {date} 的核心指标 (PE/PB/市值)...")
    
    # 1. 尝试获取数据
        # daily_basic 包含: ts_code, trade_date, close, turnover_rate, volume_ratio, pe, pe_ttm, pb, total_mv, circ_mv
    df = pro.daily_basic(ts_code='', trade_date=date,
                         fields='ts_code,trade_date,close,turnover_rate,volume_ratio,pe,pe_ttm,pb,total_mv,circ_mv')
        
    if df.empty:
        raise RuntimeError(f"{date} 无估值数据，拒绝清空 daily_basic")

    df = df.where(pd.notnull(df), None)
        
        # 2. 入库前清理 (幂等性设计：先删后插，防止重复运行报错)
    replace_trade_date_rows(engine, "daily_basic", date, df, chunksize=1000)
        
    print(f"✅ 成功入库 {len(df)} 条估值数据！")
        
        # 简单验证
    sample = df.iloc[0]
    print(f"   [样例] {sample['ts_code']}: PE(动)={sample['pe_ttm']}, 流通市值={sample['circ_mv']}万")

if __name__ == '__main__':
    # 支持命令行传参: python update_valuation.py 20260119
    if len(sys.argv) > 1:
        target_date = sys.argv[1]
    else:
        target_date = None
        
    update_daily_valuation(target_date)
