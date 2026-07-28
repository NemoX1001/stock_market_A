import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
from datetime import datetime

# 已归档脚本不再保存真实凭据；如需恢复使用，请改接 scripts/runtime.py。
ts.set_token('REDACTED')
pro = ts.pro_api()

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def supplement_indices(start_date='20251201', end_date='20251223'):
    print(f"🚀 开始补录指数数据: {start_date} ~ {end_date}")
    
    # 我们关注的 5 大指数
    indices = {
        '000001.SH': '上证指数',
        '399001.SZ': '深证成指',
        '399006.SZ': '创业板指',
        '000688.SH': '科创50',
        '899050.BJ': '北证50'
    }
    
    conn = engine.connect()
    
    for code, name in indices.items():
        print(f"   ⬇️  正在下载 [{name} - {code}]...")
        try:
            # Tushare 获取指数日线
            df = pro.index_daily(ts_code=code, start_date=start_date, end_date=end_date)
            
            if df.empty:
                print(f"      ⚠️ 无数据，跳过。")
                continue
                
            # 清理数据库里这段时间的旧数据，防止重复
            print(f"      🔄 清理旧数据并入库 ({len(df)} 条)...")
            sql_del = text(f"DELETE FROM index_daily WHERE ts_code = '{code}' AND trade_date >= '{start_date}' AND trade_date <= '{end_date}'")
            conn.execute(sql_del)
            conn.commit()
            
            # 入库
            df.to_sql('index_daily', engine, index=False, if_exists='append', method='multi')
            
        except Exception as e:
            print(f"      ❌ 出错: {e}")
            
    conn.close()
    print("✅ 指数历史数据补录完成！")

if __name__ == '__main__':
    # 补录从 12月1日 到今天的数据，确保趋势图有数据
    supplement_indices(start_date='20251201')
