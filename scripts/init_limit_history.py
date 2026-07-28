import datetime
import time
import sys

# 【修改这里】指向新的脚本
from fetch_limit_via_tushare_kline import fetch_limit_via_tushare_kline as sync_limit_details
def backfill():
    print(f"{'='*60}")
    print("🚀 启动[特种兵模式]历史回溯...")
    print(f"{'='*60}\n")

    end = datetime.datetime.now()
    start = end - datetime.timedelta(days=30)
    
    current = start
    while current <= end:
        date_str = current.strftime('%Y%m%d')
        if current.weekday() < 5: 
            # 尝试抓取
            sync_limit_details(date_str)
            # 东方财富接口比较耐抗，间隔 1 秒即可
            time.sleep(1)
        current += datetime.timedelta(days=1)
        
    print("\n🎉 回溯完成！")

if __name__ == '__main__':
    backfill()