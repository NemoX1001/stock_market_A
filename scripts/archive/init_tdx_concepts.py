import tushare as ts
import pandas as pd
from sqlalchemy import create_engine, text
import time
import datetime
import gc

# ==========================================
# 👇 你的 Token
# ==========================================
TS_TOKEN = 'REDACTED' 
ts.set_token(TS_TOKEN)
pro = ts.pro_api()

# --- 数据库配置 ---
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
engine = create_engine(DB_URL)

def init_tdx_concepts():
    print("🚀 启动 [通达信概念全复刻] 初始化程序...")
    print("   👉 目标: 题材 + 行业 + 地域 + 风格 (次新/ST等)")
    
    conn = engine.connect()
    print("   🗑️  清空旧数据 [tdx_concepts]...")
    conn.execute(text("TRUNCATE TABLE tdx_concepts"))
    conn.commit()

    # 获取基础信息 (用于生成行业、地域、风格)
    print("   ⬇️  下载全市场基础信息 (stock_basic)...")
    
    # ⬇️ 修复点：去掉了末尾重复的 'name'
    df_basic = pro.stock_basic(exchange='', list_status='L', 
                               fields='ts_code,name,industry,area,market,list_date')

    all_data_frames = []

    # =========================================================
    # 1. 行业板块 (Industry) -> 对应通达信 "行业"
    # =========================================================
    print("   🏭 [1/4] 构建 [行业] 板块 (如: 医药, 天然气)...")
    df_ind = df_basic[df_basic['industry'].notna()][['ts_code', 'industry']].copy()
    df_ind.columns = ['ts_code', 'block_name']
    all_data_frames.append(df_ind)

    # =========================================================
    # 2. 地域板块 (Region) -> 对应通达信 "地域"
    # =========================================================
    print("   🗺️  [2/4] 构建 [地域] 板块 (如: 福建板块, 深圳板块)...")
    df_area = df_basic[df_basic['area'].notna()][['ts_code', 'area']].copy()
    df_area['block_name'] = df_area['area'] + '板块' # 加上后缀
    all_data_frames.append(df_area[['ts_code', 'block_name']])
    
    # 特殊处理：海峡西岸 (福建)
    df_haixi = df_basic[df_basic['area'] == '福建'][['ts_code']].copy()
    df_haixi['block_name'] = '海峡西岸'
    all_data_frames.append(df_haixi)

    # =========================================================
    # 3. 风格板块 (Style) -> 对应通达信 "风格"
    # =========================================================
    print("   🎨 [3/4] 构建 [风格] 板块 (如: 次新股, ST板块)...")
    
    # 3.1 次新股 (定义：上市不满 1 年)
    one_year_ago = (datetime.datetime.now() - datetime.timedelta(days=365)).strftime('%Y%m%d')
    df_subnew = df_basic[df_basic['list_date'] > one_year_ago][['ts_code']].copy()
    df_subnew['block_name'] = '次新股'
    all_data_frames.append(df_subnew)
    
    # 3.2 ST板块 (这里现在不会报错了)
    df_st = df_basic[df_basic['name'].str.contains('ST')][['ts_code']].copy()
    df_st['block_name'] = 'ST板块'
    all_data_frames.append(df_st)
    
    # 3.3 创业板/科创板
    df_chi = df_basic[df_basic['market'] == '创业板'][['ts_code']].copy()
    df_chi['block_name'] = '创业板'
    all_data_frames.append(df_chi)
    
    df_kc = df_basic[df_basic['market'] == '科创板'][['ts_code']].copy()
    df_kc['block_name'] = '科创板'
    all_data_frames.append(df_kc)

    # =========================================================
    # 4. 热门概念 (Concept) -> 对应通达信 "概念"
    # =========================================================
    print("   🔥 [4/4] 下载 [热门概念] (AI医疗, 冷链物流等)...")
    try:
        df_concepts = pro.concept()
        total = len(df_concepts)
        batch_concept_data = []
        
        print(f"      需要抓取 {total} 个概念详情...")
        for index, row in df_concepts.iterrows():
            code = row['code']
            name = row['name']
            
            if index % 50 == 0:
                print(f"      ▶ 进度: {index}/{total}")

            try:
                df_detail = pro.concept_detail(id=code)
                if not df_detail.empty:
                    sub_df = df_detail[['ts_code']].copy()
                    sub_df['block_name'] = name
                    batch_concept_data.append(sub_df)
                time.sleep(0.4)
            except:
                time.sleep(1)
                
            # 分批合并释放内存
            if len(batch_concept_data) >= 50:
                all_data_frames.extend(batch_concept_data)
                batch_concept_data = []
                gc.collect()

        if batch_concept_data:
            all_data_frames.extend(batch_concept_data)

    except Exception as e:
        print(f"   ❌ 获取概念列表失败: {e}")

    # =========================================================
    # 5. 最终合并入库
    # =========================================================
    print("   💾 正在合并全量数据并入库...")
    if all_data_frames:
        final_df = pd.concat(all_data_frames)
        final_df.drop_duplicates(inplace=True)
        
        try:
            final_df.to_sql('tdx_concepts', engine, index=False, if_exists='append', method='multi', chunksize=2000)
            print(f"   ✅ 初始化完成！共 {len(final_df)} 条记录。")
            
            # 验证环节
            print("\n   🔍 [效果验证]:")
            # 验证 胜通能源 (应该有 天然气 + 次新股)
            check1 = '001331.SZ' 
            res1 = conn.execute(text(f"SELECT block_name FROM tdx_concepts WHERE ts_code='{check1}'")).fetchall()
            print(f"   胜通能源(001331): {[r[0] for r in res1]}")
            
            # 验证 鹭燕医药 (应该有 医药 + 福建板块 + 海峡西岸)
            check2 = '002788.SZ'
            res2 = conn.execute(text(f"SELECT block_name FROM tdx_concepts WHERE ts_code='{check2}'")).fetchall()
            print(f"   鹭燕医药(002788): {[r[0] for r in res2]}")
        except Exception as e:
            print(f"   ❌ 写入数据库失败: {e}")

    conn.close()

if __name__ == '__main__':
    init_tdx_concepts()