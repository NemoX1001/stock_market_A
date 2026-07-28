import pandas as pd
from sqlalchemy import create_engine, text
import tushare as ts
import random
import numpy as np

# --- 配置 ---
TOKEN = 'REDACTED'  # <--- ⚠️ 替换 Token
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'

ts.set_token(TOKEN)
pro = ts.pro_api()
engine = create_engine(DB_URI)

def check_calendar_gaps():
    """1. 完整性校验：检查是否缺失交易日"""
    print("\n🔍 [1/3] 正在检查交易日历完整性...")
    
    with engine.connect() as conn:
        # 获取数据库里这一年第一天和最后一天
        try:
            res = conn.execute(text("SELECT MIN(trade_date), MAX(trade_date) FROM daily_price")).fetchone()
            min_date, max_date = res[0], res[1]
        except:
            print("   数据库为空，无法校验。")
            return

    if not min_date or not max_date:
        return

    # 获取 Tushare 官方日历
    df_cal = pro.trade_cal(exchange='', start_date=min_date, end_date=max_date, is_open='1')
    expected_dates = set(df_cal['cal_date'].tolist())
    
    # 获取数据库实际存在的日期
    with engine.connect() as conn:
        df_db = pd.read_sql(text(f"SELECT DISTINCT trade_date FROM daily_price WHERE trade_date BETWEEN '{min_date}' AND '{max_date}'"), conn)
    actual_dates = set(df_db['trade_date'].tolist())
    
    # 找差集
    missing = expected_dates - actual_dates
    
    if missing:
        print(f"❌ 警告！发现 {len(missing)} 个交易日缺失数据！")
        print(f"   缺失日期: {sorted(list(missing))[:5]} ... (仅显示前5个)")
        print("   -> 建议运行 run_data.py 补全。")
    else:
        print(f"✅ 交易日历完整 (从 {min_date} 到 {max_date})。")

def check_data_logic():
    """2. 逻辑性校验：检查脏数据"""
    print("\n🔍 [2/3] 正在检查数据逻辑错误...")
    
    issues = []
    with engine.connect() as conn:
        # 检查 A: 最高价 < 最低价 (不可能发生)
        sql_high_low = text("SELECT COUNT(*) FROM daily_price WHERE high < low")
        cnt_hl = conn.execute(sql_high_low).scalar()
        if cnt_hl > 0: issues.append(f"发现 {cnt_hl} 条 '最高价 < 最低价' 的错误数据")
        
        # 检查 B: 收盘价 <= 0 (除非退市整理期极个别情况，A股几乎没有)
        sql_zero = text("SELECT COUNT(*) FROM daily_price WHERE close <= 0")
        cnt_zero = conn.execute(sql_zero).scalar()
        if cnt_zero > 0: issues.append(f"发现 {cnt_zero} 条 '收盘价 <= 0' 的错误数据")

        # 检查 C: 行情表 vs 资金表 的数量匹配度 (检查最近一天)
        last_date = conn.execute(text("SELECT MAX(trade_date) FROM daily_price")).scalar()
        cnt_price = conn.execute(text(f"SELECT COUNT(*) FROM daily_price WHERE trade_date='{last_date}'")).scalar()
        cnt_flow = conn.execute(text(f"SELECT COUNT(*) FROM stock_moneyflow WHERE trade_date='{last_date}'")).scalar()
        
        diff = abs(cnt_price - cnt_flow)
        if diff > 500: # 允许一定误差（有些票没资金流数据），但不能差太多
            issues.append(f"最近交易日({last_date}) 行情表与资金表数量差异过大 (Price:{cnt_price}, Flow:{cnt_flow})")

    if issues:
        print("❌ 发现逻辑异常:")
        for i in issues: print(f"   - {i}")
    else:
        print("✅ 数据逻辑检查通过 (无 High<Low, 无负价格)。")

def spot_check_accuracy():
    """3. 抽样校验：随机抽一条对比 Tushare 原始接口"""
    print("\n🔍 [3/3] 正在进行随机抽样核对...")
    
    with engine.connect() as conn:
        # 随机取一行数据
        # TABLESample 是 PG 特性，这里用通用的 Random
        sql = text("SELECT ts_code, trade_date, close, vol FROM daily_price ORDER BY RANDOM() LIMIT 1")
        row = conn.execute(sql).fetchone()
    
    if not row: return

    code, date, db_close, db_vol = row[0], row[1], row[2], row[3]
    print(f"   抽样对象: {code} 于 {date}")
    print(f"   数据库值: Close={db_close}, Vol={db_vol}")
    
    # 重新请求接口
    df_api = pro.daily(ts_code=code, start_date=date, end_date=date)
    
    if df_api.empty:
        print("⚠️ Tushare 接口未返回该日数据 (可能已修正或停牌)，跳过比对。")
        return

    api_close = df_api.iloc[0]['close']
    api_vol = df_api.iloc[0]['vol']
    
    # 比对 (浮点数允许微小误差)
    is_close_match = np.isclose(db_close, api_close, atol=0.01)
    is_vol_match = np.isclose(db_vol, api_vol, atol=1.0)
    
    if is_close_match and is_vol_match:
        print(f"   接口真值: Close={api_close}, Vol={api_vol}")
        print("✅ 抽样核对成功！数据一致。")
    else:
        print(f"❌ 严重警告！数据不一致！")
        print(f"   接口真值: Close={api_close}, Vol={api_vol}")
        print("   -> 请检查数据库写入逻辑。")

if __name__ == "__main__":
    print("=== 🛡️ 开始数据库质检 ===")
    check_calendar_gaps()
    check_data_logic()
    spot_check_accuracy()
    print("\n=== 质检结束 ===")
