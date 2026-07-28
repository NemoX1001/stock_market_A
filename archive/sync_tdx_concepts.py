import pandas as pd
from mootdx.quotes import Quotes
from sqlalchemy import create_engine, text
import re

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def is_valid_concept(name):
    """清洗逻辑：过滤乱码和非概念名称"""
    if not isinstance(name, str): return False
    # 过滤包含不可见字符的
    if '\x00' in name: return False
    # 过滤看起来像内部编码的 (如纯数字或奇怪组合)
    if re.match(r'^[0-9]+$', name): return False
    # 过滤包含特殊符号的乱码
    if len(name) < 2: return False # 概念名通常至少2个字
    return True

def format_code(code):
    """将通达信代码转换为 Tushare/数据库 格式"""
    # 6开头是上海主板/科创
    if code.startswith('6'): return code + '.SH'
    # 4或8开头是北交所
    if code.startswith('4') or code.startswith('8'): return code + '.BJ'
    # 0或3开头是深圳
    if code.startswith('0') or code.startswith('3'): return code + '.SZ'
    return None

def sync_tdx_concepts():
    print("🚀 正在连接通达信服务器获取实时概念...")
    client = Quotes.factory(market='std')
    
    # 获取概念板块
    try:
        df = client.block(symbol='', block_type='gn') # gn=概念
        if df.empty:
            print("⚠️ 未获取到数据，请重试。")
            return
    except Exception as e:
        print(f"❌ 连接异常: {e}")
        return

    print(f"📥 原始数据: {len(df)} 条。正在清洗...")

    # 1. 清洗概念名称
    # 这是一个布尔索引，只保留返回 True 的行
    df = df[df['blockname'].apply(is_valid_concept)].copy()
    
    # 2. 转换股票代码 & 过滤指数
    # 通达信里混有很多指数代码(399/880/999)，我们只要股票
    clean_rows = []
    
    for _, row in df.iterrows():
        raw_code = str(row['code'])
        # 简单过滤：只保留常规股票代码段
        if not re.match(r'^[03468]\d{5}$', raw_code):
            continue
            
        ts_code = format_code(raw_code)
        if ts_code:
            clean_rows.append({
                'ts_code': ts_code,
                'concept_name': row['blockname']
            })

    df_clean = pd.DataFrame(clean_rows)
    
    # 去重 (防止同一股票同一概念出现两次)
    df_clean.drop_duplicates(inplace=True)

    print(f"✨ 清洗完成！有效关联数据: {len(df_clean)} 条")
    print("🔍 预览清洗后的数据:")
    print(df_clean.head())

    # 3. 存入数据库
    print("💾 正在写入数据库表 [tdx_concepts]...")
    df_clean.to_sql('tdx_concepts', engine, if_exists='replace', index=False)
    
    # 4. 建立索引 (这一步对查询速度至关重要)
    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tdx_ts_code ON tdx_concepts (ts_code)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tdx_concept ON tdx_concepts (concept_name)"))

    print("✅ 通达信概念库构建完成！")

if __name__ == '__main__':
    sync_tdx_concepts()
