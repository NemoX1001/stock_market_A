from sqlalchemy import text

from runtime import get_engine, get_tushare_pro

pro = get_tushare_pro()
engine = get_engine()

def update_stock_basic():
    print("🚀 [周更] 正在更新全市场股票列表 (包含新股)...")
    df = pro.stock_basic(
        exchange="",
        list_status="L",
        fields="ts_code,symbol,name,area,industry,market,list_date",
    )
    if df.empty or len(df) < 1000:
        raise RuntimeError(f"股票基础数据数量异常，拒绝覆盖现有表: {len(df)}")
    print(f"   ✅ 获取到 {len(df)} 只股票信息")

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM stock_basic"))
        df.to_sql("stock_basic", conn, index=False, if_exists="append", method="multi")
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_basic_ts_code ON stock_basic (ts_code)"))
    print("   💾 股票列表已原子更新入库！")

if __name__ == '__main__':
    update_stock_basic()
