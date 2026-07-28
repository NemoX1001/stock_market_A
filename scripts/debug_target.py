import pandas as pd
from sqlalchemy import create_engine, text
from runtime import get_engine

engine = get_engine()

def debug_stock():
    # 用模糊匹配找出喜临门，拉取 5.13 到 5.19 的原始数据
    sql = """
    SELECT dp.trade_date, dp.ts_code, sb.name, dp.close, dp.up_limit, dp.pct_chg, dp.limit_times
    FROM daily_price dp
    LEFT JOIN stock_basic sb ON dp.ts_code = sb.ts_code
    WHERE sb.name LIKE '%%喜临门%%' AND dp.trade_date >= '20260513' AND dp.trade_date <= '20260519'
    ORDER BY dp.trade_date ASC
    """
    
    try:
        with engine.connect() as conn:
            df = pd.read_sql(text(sql), conn)
            
        if df.empty:
            print("❌ 没查到这只股票的数据，可能是名字匹配不上！")
        else:
            print("\n🔍 【喜临门】 5月中旬底层数据透视：")
            print(df.to_markdown(index=False))
            print("\n💡 堂主验尸指南：")
            print("1. 看 name 列：是不是带了 'ST'？如果只有 '喜临门'，说明 ST 判定失效。")
            print("2. 看 up_limit 列：是不是 NaN 或 None？如果缺失，官方涨停价判定失效。")
            print("3. 看 pct_chg 列：断板那天的涨幅是不是低于 4.8%？")
            
    except Exception as e:
        print(f"查询失败: {e}")

if __name__ == '__main__':
    debug_stock()
