import pandas as pd
from sqlalchemy import create_engine, text
import sys
import os

# 引用现有逻辑
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from export_report import get_main_force_picks, engine

def fix_and_verify(date):
    print(f"\n🔧 正在启动 [主力控盘] 专项修复与验证: {date}")
    
    with engine.connect() as conn:
        # ==========================================
        # 1. 计算选股
        # ==========================================
        print("1️⃣  正在重新计算主力战法...")
        df = get_main_force_picks(conn, date)
        
        if df.empty:
            print("   ⚠️ 结果为空！可能是行情数据缺失或策略未触发。")
            return

        print(f"   ✅ 选出 {len(df)} 只股票")
        
        # 诊断
        if '成交额(亿)' in df.columns:
            big_money = df[df['成交额(亿)'] >= 15.0]
            print(f"   🧐 [核查] 其中成交额 > 15亿的有 {len(big_money)} 只")
            if not big_money.empty:
                print("      样本:", big_money.iloc[0]['名称'], big_money.iloc[0]['成交额(亿)'], "亿")
        
        # ==========================================
        # 2. 强制入库
        # ==========================================
        print("\n2️⃣  正在强制写入数据库 (strategy_picks)...")
        
        df_save = df.copy()
        
        # 🔥 [核心修复] 防止 merge 带来的重复列
        # 如果 df 里本来就有 ts_code (来自财务数据的 merge)，又要把 '代码' 重命名为 ts_code
        # 就会导致两个 ts_code 列。必须先删掉多余的。
        if '代码' in df_save.columns and 'ts_code' in df_save.columns:
            df_save = df_save.drop(columns=['ts_code'])
        
        df_save['strategy_name'] = '👹 主力控盘'
        df_save['trade_date'] = date
        
        rename_map = {
            '代码': 'ts_code',
            '名称': 'stock_name',
            '现价': 'buy_price'
        }
        df_save = df_save.rename(columns=rename_map)
        
        target_cols = ['trade_date', 'strategy_name', 'ts_code', 'stock_name', 'buy_price']
        for c in target_cols:
            if c not in df_save.columns: df_save[c] = None
            
        df_save = df_save[target_cols]
        
        # 再次去重，防止数据源本身的重复
        df_save = df_save.drop_duplicates(subset=['strategy_name', 'ts_code'])
        
        try:
            conn.execute(text(f"DELETE FROM strategy_picks WHERE trade_date = '{date}' AND strategy_name = '👹 主力控盘'"))
            conn.commit()
            
            df_save.to_sql('strategy_picks', conn, index=False, if_exists='append', method='multi')
            print(f"   💾 入库成功！已写入 {len(df_save)} 条数据。")
        except Exception as e:
            print(f"   ❌ 入库失败: {e}")
            return

        # ==========================================
        # 3. 模拟 AI 脚本查询
        # ==========================================
        print("\n3️⃣  正在验证 AI 脚本的 SQL 查询逻辑...")
        
        # 这里的单位：amount 是千元。15亿 = 15,000,000 千元
        # AI 脚本用的是 dp.amount/100000 >= 15.0，等价于 amount >= 1500000
        sql_check = f"""
        SELECT sp.stock_name, dp.amount/100000 as amt_yi
        FROM strategy_picks sp
        JOIN daily_price dp ON sp.ts_code = dp.ts_code AND sp.trade_date = dp.trade_date
        WHERE sp.trade_date = '{date}' 
          AND sp.strategy_name = '👹 主力控盘' 
          AND dp.amount >= 1500000
        ORDER BY dp.amount DESC
        """
        
        check_res = pd.read_sql(text(sql_check), conn)
        
        if check_res.empty:
            print("   ⚠️ AI 查询结果为空！")
        else:
            print(f"   ✅ AI 查询验证通过！共找到 {len(check_res)} 只大票：")
            for _, r in check_res.iterrows():
                print(f"      - {r['stock_name']}: {r['amt_yi']:.1f}亿")

if __name__ == '__main__':
    target_date = sys.argv[1] if len(sys.argv) > 1 else '20260120'
    fix_and_verify(target_date)