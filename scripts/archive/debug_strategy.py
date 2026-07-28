import pandas as pd
from sqlalchemy import create_engine, text

# --- 配置 ---
TARGET_CODE = '600118.SH' # 中国卫星
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def debug_stock():
    conn = engine.connect()
    
    # 1. 获取最新日期
    date = conn.execute(text("SELECT MAX(trade_date) FROM daily_price WHERE up_limit IS NOT NULL")).scalar()
    print(f"📅 调试日期: {date}")
    print(f"🎯 目标个股: {TARGET_CODE}")
    print("-" * 40)

    # 2. 获取大盘环境 (条件A)
    try:
        sh_pct = conn.execute(text(f"SELECT pct_chg FROM index_daily WHERE ts_code='000001.SH' AND trade_date='{date}'")).scalar()
    except: sh_pct = 0
    
    print(f"📊 1. [环境] 上证涨跌幅: {sh_pct:.2f}%")
    if sh_pct < -0.2:
        print("   ✅ 通过 (跌幅 > 0.2%)")
    else:
        print("   ❌ 失败 (指数跌得不够多，或者收红了，策略不启动)")

    # 3. 获取个股数据
    sql = f"""
    SELECT ts_code, close, open, high, low, vol, pct_chg, limit_times
    FROM daily_price WHERE ts_code='{TARGET_CODE}' AND trade_date='{date}'
    """
    row = conn.execute(text(sql)).fetchone()
    
    if not row:
        print("❌ 数据库里没找到这只股票今天的行情！(可能是停牌或数据没下载)")
        return

    # 4. 获取昨日数据 (计算量比)
    prev_date_sql = f"SELECT MAX(trade_date) FROM daily_price WHERE trade_date < '{date}'"
    prev_date = conn.execute(text(prev_date_sql)).scalar()
    prev_vol = conn.execute(text(f"SELECT vol FROM daily_price WHERE ts_code='{TARGET_CODE}' AND trade_date='{prev_date}'")).scalar()
    
    # --- 逐项核对 ---
    close, high, pct, vol = row[1], row[3], row[6], row[5]
    vol_ratio = vol / prev_vol if prev_vol else 1.0
    upper_shadow = (high - close) / close

    print(f"📈 2. [个股] 涨跌幅: {pct:.2f}%")
    if pct > 2.0: print("   ✅ 通过 (> 2.0%)")
    else: print(f"   ❌ 失败 (涨幅不够)")

    print(f"🔋 3. [资金] 量比: {vol_ratio:.2f}")
    if vol_ratio > 1.0: print("   ✅ 通过 (> 1.0)")
    else: print(f"   ❌ 失败 (缩量了)")

    print(f"📍 4. [形态] 上影线: {upper_shadow:.4f} ({upper_shadow*100:.2f}%)")
    if upper_shadow < 0.015: print("   ✅ 通过 (收盘接近最高价)")
    else: print(f"   ❌ 失败 (上影线太长，被砸下来了，不算抗分歧)")

    print(f"🚫 5. [状态] 连板数: {row[7]}")
    if row[7] == 0: print("   ✅ 通过 (非涨停)")
    else: print(f"   ❌ 失败 (已经涨停了，不归这个策略管)")

    print("-" * 40)
    
    # 综合判定
    is_strong_close = upper_shadow < 0.015
    if sh_pct < -0.2 and pct > 2.0 and vol_ratio > 1.0 and is_strong_close and row[7] == 0:
        print("🎉 结论: 应该被选入！")
    else:
        print("😭 结论: 落选。请看上面哪个❌卡住了。")

    conn.close()

if __name__ == '__main__':
    debug_stock()

