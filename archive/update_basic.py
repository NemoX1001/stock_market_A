import tushare as ts
from sqlalchemy import create_engine

# --- 配置 ---
TOKEN = 'REDACTED'  # <--- 记得替换！
DB_URI = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'

ts.set_token(TOKEN)
pro = ts.pro_api()
engine = create_engine(DB_URI)

print("正在下载股票列表及行业信息...")
# 获取 ts_code, name, industry (行业)
df = pro.stock_basic(exchange='', list_status='L', fields='ts_code,symbol,name,industry')

if not df.empty:
    df.to_sql('stock_basic', engine, if_exists='replace', index=False)
    print(f"成功入库 {len(df)} 条股票基础信息！")
else:
    print("获取失败，请检查 Token 或网络。")

