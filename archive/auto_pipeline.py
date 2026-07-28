import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import subprocess
import time
import datetime
import sys

# --- 配置 ---
TOKEN = 'REDACTED' 
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
UPDATE_TIME_THRESHOLD = 18  # 每天 18点 后才允许下载【当日】数据

ts.set_token(TOKEN)
pro = ts.pro_api()
engine = create_engine(DB_URI)

# 脚本执行顺序：行情 -> 资金 -> 估值
SCRIPTS = [
    "run_data.py",                 
    "download_full_moneyflow.py",   
    "download_daily_basic.py",
"download_expansion_data.py"     
	
]

def run_script(script_name):
    """调用子进程运行脚本"""
    print(f"🚀 正在启动: {script_name} ...")
    try:
        # 捕捉输出以便调试，但在控制台实时显示
        process = subprocess.Popen([sys.executable, script_name], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        
        # 实时打印子脚本的输出
        while True:
            output = process.stdout.readline()
            if output == '' and process.poll() is not None:
                break
            if output:
                print(f"  [{script_name}] {output.strip()}")
        
        returncode = process.poll()
        if returncode == 0:
            print(f"✅ {script_name} 执行完毕")
            return True
        else:
            print(f"❌ {script_name} 执行失败")
            return False
    except Exception as e:
        print(f"❌ 无法启动脚本: {e}")
        return False

def check_update_necessity():
    """核心逻辑：判断是否需要更新"""
    print("🔍 正在检查数据完整性...")
    
    with engine.connect() as conn:
        # 1. 查数据库里最新的日期是哪天
        try:
            res = conn.execute(text("SELECT MAX(trade_date) FROM daily_price")).fetchone()
            last_db_date = res[0]
        except:
            last_db_date = '20200101' # 默认初始值

    if not last_db_date:
        last_db_date = '20200101'

    now = datetime.datetime.now()
    today_str = now.strftime('%Y%m%d')
    current_hour = now.hour

    print(f"📅 数据库最新日期: {last_db_date}")
    print(f"⏰ 当前系统时间: {today_str} {now.strftime('%H:%M')}")

    # 2. 问 Tushare：从数据库最新日期第二天，到今天，有哪些交易日？
    # 注意：start_date 要往后推一天，否则会把已有的最后一天也算进来
    start_date_check = (datetime.datetime.strptime(last_db_date, '%Y%m%d') + datetime.timedelta(days=1)).strftime('%Y%m%d')
    
    try:
        df_cal = pro.trade_cal(exchange='', start_date=start_date_check, end_date=today_str, is_open='1')
    except Exception as e:
        print(f"⚠️ 无法获取日历，保守策略：尝试运行。Error: {e}")
        return True

    if df_cal.empty:
        print("✅ 期间无新交易日，无需更新。")
        return False

    missing_dates = df_cal['cal_date'].tolist()
    print(f"📋 发现潜在缺失交易日: {missing_dates}")

    # 3. 智能过滤
    # 如果缺失列表中包含【今天】，但现在还没到 18:00，那今天就不能算“缺失”（因为还没收盘数据）
    valid_missing_dates = []
    for d in missing_dates:
        if d == today_str:
            if current_hour >= UPDATE_TIME_THRESHOLD:
                print(f"  - {d} 是今天，且已过 {UPDATE_TIME_THRESHOLD}点，加入更新队列。")
                valid_missing_dates.append(d)
            else:
                print(f"  - {d} 是今天，但未到 {UPDATE_TIME_THRESHOLD}点 (盘中/未结算)，跳过今日更新。")
        else:
            print(f"  - {d} 是过去的历史缺口，加入更新队列。")
            valid_missing_dates.append(d)

    if not valid_missing_dates:
        print("⏸️ 经过过滤，暂无需要补全的数据 (可能是早上开机，昨日数据已齐)。")
        return False
    
    print(f"🚀 确认需要更新，触发下载任务！")
    return True

def main():
    print(f"\n{'='*40}")
    print(f"[{datetime.datetime.now()}] 智能调度系统启动")
    print(f"{'='*40}")

    # 1. 判断是否需要跑
    if not check_update_necessity():
        return

    # 2. 按顺序跑脚本
    # 你的脚本 (run_data.py 等) 内部已经是增量更新逻辑，直接运行即可
    for script in SCRIPTS:
        run_script(script)
        time.sleep(2) # 缓冲一下

    print("\n🎉 所有更新任务执行结束。")

if __name__ == "__main__":
    main()
