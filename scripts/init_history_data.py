import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import time
import datetime
from runtime import get_engine, get_tushare_pro

# ==========================================
# 配置区域
# ==========================================
# 1. 设置您的 Tushare Token (如果环境变量里没设，请在这里填入)
# ts.set_token('您的Tushare_Token_在这里') 

# 2. 补全起始日期 (建议补全最近4-6个月，计算周线才准)
START_DATE = '20251001' 
END_DATE = datetime.datetime.now().strftime('%Y%m%d')

# 3. 数据库连接
engine = get_engine()

def init_history():
    print(f"🚀 开始补全历史行情数据 ({START_DATE} -> {END_DATE})...")
    
    # 初始化接口
    pro = get_tushare_pro()
    
    # 1. 获取交易日历
    print("📅 正在获取交易日历...")
    df_cal = pro.trade_cal(exchange='', start_date=START_DATE, end_date=END_DATE, is_open='1')
    trade_dates = df_cal['cal_date'].tolist()
    
    print(f"   共发现 {len(trade_dates)} 个交易日，准备逐日下载...")
    
    conn = engine.connect()
    
    for i, date in enumerate(trade_dates):
        print(f"   [{i+1}/{len(trade_dates)}] 正在下载 {date} 行情...", end="")
        
        try:
            # 2. 检查数据库是否已存在 (避免重复下载)
            check_sql = f"SELECT COUNT(*) FROM daily_price WHERE trade_date='{date}'"
            count = conn.execute(text(check_sql)).scalar()
            
            if count > 4000: # 假设一天至少4000只票
                print(" ✅ 已存在，跳过。")
                continue
            
            # 3. 下载该日行情
            # 常用字段: ts_code, trade_date, open, high, low, close, pre_close, change, pct_chg, vol, amount
            df = pro.daily(trade_date=date)
            
            if df.empty:
                print(" ⚠️ 无数据 (休市或接口空)。")
                continue
                
            # 4. 写入数据库
            # 先删后写，防止部分重复
            conn.execute(text(f"DELETE FROM daily_price WHERE trade_date='{date}'"))
            conn.commit()
            
            df.to_sql('daily_price', engine, if_exists='append', index=False)
            print(f" ✅ 入库 {len(df)} 条。")
            
            # 遵守接口限流 (每秒不能太快)
            time.sleep(0.3)
            
        except Exception as e:
            print(f" ❌ 失败: {e}")
            time.sleep(1)

    print("\n🎉 历史数据补全完成！")
    print("👉 现在您可以重新运行 run_daily.py 或 export_report.py 来生成周涨幅榜了。")

if __name__ == '__main__':
    init_history()
