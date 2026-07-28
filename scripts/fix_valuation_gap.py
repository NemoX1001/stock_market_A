import pandas as pd
import tushare as ts
from sqlalchemy import create_engine, text
import time
from datetime import datetime, timedelta
from runtime import get_engine, get_tushare_pro

# ==========================================
# ⚠️ 配置区
# ==========================================
# 请填入你的 Token
TOKEN = None

# 补数区间：从断更的 20251220 开始，一直补到今天
START_DATE = '20251220'
END_DATE = datetime.now().strftime('%Y%m%d')
# ==========================================

pro = get_tushare_pro()
engine = get_engine()

def update_daily_valuation(date):
    print(f"   >> 正在下载 {date} 的估值数据...")
    try:
        # Tushare 接口: daily_basic
        df = pro.daily_basic(ts_code='', trade_date=date, 
                             fields='ts_code,trade_date,close,turnover_rate,volume_ratio,pe_ttm,pb,total_mv,circ_mv')
        
        if df.empty:
            print(f"      [跳过] {date} 无数据 (可能是周末/节假日)")
            return

        df = df.fillna(0)
        
        # 删除旧数据(防止冲突)并插入新数据
        with engine.connect() as conn:
            conn.execute(text(f"DELETE FROM daily_basic WHERE trade_date = '{date}'"))
            conn.commit()
            
        df.to_sql('daily_basic', engine, index=False, if_exists='append', method='multi', chunksize=1000)
        print(f"      ✅ 成功入库 {len(df)} 条")
        
    except Exception as e:
        print(f"      ❌ 下载失败: {e}")

def get_trade_cal(start, end):
    try:
        df = pro.trade_cal(exchange='', start_date=start, end_date=end, is_open='1')
        return df['cal_date'].tolist()
    except:
        return []

if __name__ == '__main__':
    print(f"🚑 启动 [估值数据] 抢救行动 ({START_DATE} -> {END_DATE})...")
    
    trade_days = get_trade_cal(START_DATE, END_DATE)
    if not trade_days:
        print("⚠️ 未获取到交易日历，请检查网络或Token。")
    else:
        print(f"📅 期间共有 {len(trade_days)} 个交易日需要补录。")
        
        for date in trade_days:
            update_daily_valuation(date)
            # 稍微停顿，防止触发 Tushare 频控
            time.sleep(0.3)
            
    print("🎉 抢救完成！数据已追平至最新。")
