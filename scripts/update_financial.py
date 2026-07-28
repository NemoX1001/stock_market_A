import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import time
import datetime
from runtime import get_engine, get_tushare_pro

# ===========================
# 配置 Tushare Token
TS_TOKEN = None
# ===========================

pro = get_tushare_pro()
engine = get_engine()

def get_latest_financials():
    print("🚀 正在下载 A股最新财务指标 (寻找业绩双增股)...")
    conn = engine.connect()
    
    # 1. 确定最近的财报季
    # 逻辑：当前是 2025年12月，那么最近的年报是 20241231 (太久)，最近的季报是 20250930 (三季报)
    # 我们简单粗暴，直接尝试拉取最近 2 个季度的，取最新的
    
    # 模拟当前日期为 20251226，则取 20250930
    periods = ['20250930', '20250630'] 
    
    df_all = pd.DataFrame()
    
    for p in periods:
        print(f"   ⬇️ 尝试下载报告期: {p} ...")
        try:
            # 字段: ts_code, end_date, tr_yoy(营收增长%), q_netprofit_yoy(单季净利增长%), or netprofit_yoy(累计)
            # 我们取 netprofit_yoy (归母净利润同比增长) 和 tr_yoy (营业总收入同比增长)
            df = pro.fina_indicator(period=p, fields='ts_code,end_date,tr_yoy,netprofit_yoy,grossprofit_margin')
            if not df.empty:
                print(f"      ✅ 获取到 {len(df)} 条数据")
                df_all = df
                break # 只要最新的
        except Exception as e:
            print(f"      ⚠️ 下载失败: {e}")
            time.sleep(1)
            
    if df_all.empty:
        print("   ❌ 未获取到任何财务数据，请检查日期或权限。")
        return

    # 2. 清洗与入库
    # 我们只需要：代码、营收增长、净利增长、毛利率
    df_save = df_all[['ts_code', 'tr_yoy', 'netprofit_yoy', 'grossprofit_margin']].copy()
    df_save.columns = ['ts_code', 'rev_growth', 'profit_growth', 'gross_margin']
    df_save = df_save.fillna(0)
    
    print("   💾 正在写入数据库 [stock_financial]...")
    
    # 使用全量覆盖模式，只存最新一期，保证查询速度
    try:
        conn.execute(text("DROP TABLE IF EXISTS stock_financial"))
        conn.commit()
    except: pass
    
    df_save.to_sql('stock_financial', engine, index=False, if_exists='replace')
    
    # 建索引
    try:
        conn.execute(text("CREATE INDEX idx_fina_code ON stock_financial (ts_code)"))
        conn.commit()
    except: pass
    
    print(f"   ✅ 财务数据更新完成！共覆盖 {len(df_save)} 只股票。")
    conn.close()

if __name__ == '__main__':
    get_latest_financials()
