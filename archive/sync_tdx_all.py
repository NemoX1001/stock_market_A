import pandas as pd
from mootdx.quotes import Quotes
from sqlalchemy import create_engine, text
import re

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def format_code(code):
    """将通达信代码转为 Tushare 格式"""
    code = str(code)
    if code.startswith('6'): return code + '.SH'
    if code.startswith('4') or code.startswith('8'): return code + '.BJ'
    if code.startswith('0') or code.startswith('3'): return code + '.SZ'
    return None

def sync_block(client, block_type, table_name, label):
    print(f"📥 正在获取通达信【{label}】数据...")
    try:
        # block_type: 'hy'=行业, 'gn'=概念
        df = client.block(symbol='', block_type=block_type)
        if df.empty:
            print(f"⚠️ {label}数据为空")
            return
    except Exception as e:
        print(f"❌ 获取{label}失败: {e}")
        return

    # 清洗数据
    clean_rows = []
    for _, row in df.iterrows():
        raw_code = str(row['code'])
        # 过滤非股票代码 (过滤掉指数等)
        if not re.match(r'^[03468]\d{5}$', raw_code): continue
        
        ts_code = format_code(raw_code)
        block_name = row['blockname']
        
        # 简单过滤乱码
        if len(block_name) < 2 or '\x00' in block_name: continue

        if ts_code:
            clean_rows.append({'ts_code': ts_code, 'block_name': block_name})

    df_clean = pd.DataFrame(clean_rows)
    # 去重
    df_clean.drop_duplicates(inplace=True)
    
    print(f"💾 正在写入 {table_name} (共 {len(df_clean)} 条)...")
    df_clean.to_sql(table_name, engine, if_exists='replace', index=False)
    
    # 建索引 (加速查询)
    with engine.begin() as conn:
        conn.execute(text(f"CREATE INDEX IF NOT EXISTS idx_{table_name}_code ON {table_name} (ts_code)"))
        conn.execute(text(f"CREATE INDEX IF NOT EXISTS idx_{table_name}_name ON {table_name} (block_name)"))

def sync_tdx_all():
    print("🚀 连接通达信服务器...")
    client = Quotes.factory(market='std')
    
    # 1. 同步行业 (对应通达信左侧列表的行业)
    sync_block(client, 'hy', 'tdx_industries', '行业')
    
    # 2. 同步概念 (对应通达信的热点题材)
    sync_block(client, 'gn', 'tdx_concepts', '概念')
    
    print("✅ 所有板块数据同步完成！")

if __name__ == '__main__':
    sync_tdx_all()