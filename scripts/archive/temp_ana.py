import pandas as pd
from sqlalchemy import create_engine
import datetime
import os
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

# ==========================================
# 1. 核心配置
# ==========================================
DB_URL = 'postgresql+psycopg2://USER:PASSWORD@localhost:5432/stock_db'
FILE_PATH = '工作簿1.xlsx' 
DATA_YEAR = 2025 

# 🚨【强力修复开关】🚨
# 如果设为 True，脚本将无视列名，强制把 Excel 的第 3 列（C列）当作成员数据！
# 如果你的成员在第 4 列（D列），请把下面的 2 改成 3，以此类推。
FORCE_USE_3RD_COL = True
MEMBER_COL_INDEX = 2  # 0代表A列, 1代表B列, 2代表C列

# 输出文件名
OUTPUT_XLSX = '商业分析报告.xlsx'
OUTPUT_CSV = '商业分析报告_纯数据.csv'

engine = create_engine(DB_URL)

def load_stock_info():
    print("正在加载基础信息...")
    df = pd.read_sql("SELECT ts_code, name, industry FROM stock_basic", engine)
    name_map = df.set_index('name')['ts_code'].to_dict()
    sorted_names = sorted(name_map.keys(), key=len, reverse=True)
    return df, name_map, sorted_names

def parse_date(date_val):
    try:
        if isinstance(date_val, (pd.Timestamp, datetime.date, datetime.datetime)):
            return date_val.replace(year=DATA_YEAR).strftime('%Y%m%d')
        s = str(date_val).strip()
        if not s or s == 'nan': return None
        parts = s.split('.')
        if len(parts) >= 2:
            return datetime.date(DATA_YEAR, int(parts[0]), int(parts[1])).strftime('%Y%m%d')
        return None
    except:
        return None

def extract_stocks_from_file(file_path, name_map, sorted_names):
    print(f"\n>>> 开始读取文件: {file_path}")
    try:
        # 读取 Excel，不设 header，先看看原始数据结构
        # 这样做是为了防止表头不在第一行导致的读取错误
        df_raw = pd.read_excel(file_path, header=None, engine='openpyxl')
        
        print(">>> Excel 原始数据前 3 行预览 (用于调试):")
        print(df_raw.head(3))
        print("-" * 30)

        # 尝试寻找表头行：包含 "日期" 和 "标的" 的那一行
        header_row_idx = -1
        for idx, row in df_raw.iterrows():
            row_str = str(row.values)
            if '日期' in row_str and '标的' in row_str:
                header_row_idx = idx
                break
        
        if header_row_idx == -1:
            # 如果没找到标准表头，默认第一行是表头
            print("⚠️ 未找到明确的表头行，假设第一行是数据或表头...")
            df = pd.read_excel(file_path, engine='openpyxl')
        else:
            # 重新读取，指定 header 行
            print(f"✅ 定位到表头在第 {header_row_idx + 1} 行，正在重新读取...")
            df = pd.read_excel(file_path, header=header_row_idx, engine='openpyxl')

        # 清理列名
        df.columns = [str(c).strip().replace('\n', '').replace(' ', '') for c in df.columns]
        
        # 定位关键列
        date_col = next((c for c in df.columns if '日期' in c), None)
        target_col = next((c for c in df.columns if '标的' in c), None)
        
        # === 成员列定位逻辑 (核心修复) ===
        member_col_name = None
        
        if FORCE_USE_3RD_COL:
            if len(df.columns) > MEMBER_COL_INDEX:
                member_col_name = df.columns[MEMBER_COL_INDEX]
                print(f"🔧【强力模式】强制使用第 {MEMBER_COL_INDEX+1} 列 [{member_col_name}] 作为成员列")
            else:
                print(f"❌ 错误：配置强制读取第 {MEMBER_COL_INDEX+1} 列，但表格只有 {len(df.columns)} 列。")
        else:
            # 正常尝试按名字找
            member_col_name = next((c for c in df.columns if '成员' in c), None)
            if not member_col_name and len(df.columns) >= 3:
                 member_col_name = df.columns[2] # 兜底尝试 C 列
        
        # 校验
        if not date_col or not target_col:
            print("❌ 无法识别日期或标的列，请检查 Excel 格式。")
            return pd.DataFrame()

        extracted_data = []
        for idx, row in df.iterrows():
            date_raw = row[date_col]
            content = str(row[target_col])
            
            # 提取成员值
            member_val = ""
            if member_col_name:
                raw_val = row[member_col_name]
                if pd.notna(raw_val):
                    val_str = str(raw_val).strip()
                    if val_str.lower() != 'nan' and val_str != '' and val_str != member_col_name:
                         # 排除掉把表头当成数据的情况
                        member_val = val_str

            trade_date = parse_date(date_raw)
            if not trade_date: continue 
            
            for name in sorted_names:
                if name in content:
                    extracted_data.append({
                        'ts_code': name_map[name],
                        'name': name,
                        'file_start_date': trade_date,
                        'member': member_val
                    })

        result_df = pd.DataFrame(extracted_data)
        if result_df.empty: 
            print("❌ 未提取到任何股票数据。")
            return result_df

        # === 聚合去重 ===
        print("正在聚合成员信息...")
        result_df = result_df.sort_values(by='file_start_date', ascending=True)
        
        def merge_members(series):
            members = [s for s in series if s]
            unique = sorted(list(set(members)))
            return ', '.join(unique)

        # 1. 首推成员
        df_first = result_df.groupby('ts_code').first().reset_index()
        df_first = df_first[['ts_code', 'first_member_val']] if 'first_member_val' in df_first.columns else df_first
        # first() 会取第一行的值，我们手动重命名一下列
        df_first = df_first.rename(columns={'member': 'first_member'})
        
        # 2. 所有成员
        df_all = result_df.groupby('ts_code')['member'].apply(merge_members).reset_index()
        df_all = df_all.rename(columns={'member': 'all_members'})
        
        final_df = df_first[['ts_code', 'name', 'file_start_date', 'first_member']].merge(df_all, on='ts_code', how='left')
        
        print(">>> 数据预览 (前3条):")
        print(final_df[['name', 'first_member', 'all_members']].head(3))
        
        return final_df

    except Exception as e:
        print(f"读取异常: {e}")
        import traceback
        traceback.print_exc()
        return pd.DataFrame()

def calculate_returns(target_df):
    if target_df.empty: return pd.DataFrame()
    print(f"正在计算收益 (基准年份: {DATA_YEAR})...")
    
    codes = tuple(target_df['ts_code'].tolist())
    overall_min_date = target_df['file_start_date'].min()
    codes_str = str(codes) if len(codes) > 1 else f"('{codes[0]}')"
    
    sql = f"""
    SELECT ts_code, trade_date, close
    FROM daily_price
    WHERE ts_code IN {codes_str} AND trade_date >= '{overall_min_date}'
    ORDER BY ts_code, trade_date
    """
    price_df = pd.read_sql(sql, engine)
    
    stats_list = []
    for _, row in target_df.iterrows():
        code = row['ts_code']
        start_date = row['file_start_date']
        
        df_sub = price_df[(price_df['ts_code'] == code) & (price_df['trade_date'] >= start_date)]
        if df_sub.empty: continue
            
        start_price = df_sub.iloc[0]['close']
        actual_start_date = df_sub.iloc[0]['trade_date']
        curr_price = df_sub.iloc[-1]['close']
        curr_date = df_sub.iloc[-1]['trade_date']
        
        max_idx = df_sub['close'].idxmax()
        max_price = df_sub.loc[max_idx, 'close']
        max_date = df_sub.loc[max_idx, 'trade_date']
        
        stats_list.append({
            'ts_code': code,
            'name': row['name'],
            'first_member': row['first_member'],
            'all_members': row['all_members'],
            'start_date': actual_start_date,
            'start_price': start_price,
            'latest_date': curr_date,
            'latest_price': curr_price,
            'cum_pct': (curr_price - start_price) / start_price,
            'max_date': max_date,
            'max_price': max_price,
            'max_pct': (max_price - start_price) / start_price
        })
    return pd.DataFrame(stats_list)

def get_concepts():
    print("加载概念库...")
    sql = "SELECT ts_code, string_agg(block_name, ', ') as concepts FROM tdx_concepts GROUP BY ts_code"
    return pd.read_sql(sql, engine)

def style_excel(filename):
    wb = load_workbook(filename)
    ws = wb.active
    
    header_fill = PatternFill(start_color="366092", end_color="366092", fill_type="solid")
    header_font = Font(name='微软雅黑', size=11, bold=True, color="FFFFFF")
    body_font = Font(name='Arial', size=10)
    border = Border(left=Side(style='thin', color='D3D3D3'), right=Side(style='thin', color='D3D3D3'), 
                    top=Side(style='thin', color='D3D3D3'), bottom=Side(style='thin', color='D3D3D3'))
    
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
    
    # 定义列宽
    column_widths = {
        'A': 12, 'B': 12, 'C': 12, 'D': 15, 'E': 15, 
        'F': 15, 'G': 10, 'H': 15, 'I': 10, 'J': 12, 
        'K': 15, 'L': 10, 'M': 12, 'N': 50
    }
    for col_letter, width in column_widths.items():
        ws.column_dimensions[col_letter].width = width

    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.font = body_font
            cell.border = border
            cell.alignment = Alignment(vertical='center')
            if cell.col_idx in [10, 13]: # 百分比列 J, M
                cell.number_format = '0.00%'
                if cell.value and cell.value > 0:
                    cell.font = Font(color="FF0000", bold=True)
                elif cell.value and cell.value < 0:
                    cell.font = Font(color="008000", bold=True)
            if cell.col_idx in [7, 9, 12]: # 价格列
                cell.number_format = '0.00'

    wb.save(filename)
    print(f"✨ 样式应用完成：{filename}")

def export_reports(df_stats, df_concepts, df_basic):
    if df_stats.empty: 
        print("无数据结果。")
        return

    merged = df_stats.merge(df_basic[['ts_code', 'industry']], on='ts_code', how='left')
    merged = merged.merge(df_concepts, on='ts_code', how='left')
    
    col_map = {
        'ts_code': '股票代码',
        'name': '股票名称',
        'first_member': '首推成员',
        'all_members': '所有成员',
        'industry': '所属行业',
        'start_date': '首次关注日',
        'start_price': '关注日价格',
        'latest_date': '最新交易日',
        'latest_price': '最新收盘价',
        'cum_pct': '累计涨跌幅',
        'max_date': '最高价日期',
        'max_price': '区间最高价',
        'max_pct': '区间最大涨幅',
        'concepts': '核心题材'
    }
    
    cols = list(col_map.keys())
    final_df = merged[cols].rename(columns=col_map)
    final_df = final_df.sort_values('累计涨跌幅', ascending=False)
    
    csv_df = final_df.copy()
    csv_df['累计涨跌幅'] = csv_df['累计涨跌幅'].apply(lambda x: f"{x*100:.2f}%")
    csv_df['区间最大涨幅'] = csv_df['区间最大涨幅'].apply(lambda x: f"{x*100:.2f}%")
    csv_df.to_csv(OUTPUT_CSV, index=False, encoding='utf-8-sig')
    print(f"\n✅ 数据已导出至 CSV: {OUTPUT_CSV}")

    final_df.to_excel(OUTPUT_XLSX, index=False, engine='openpyxl')
    style_excel(OUTPUT_XLSX)

    print("\n" + "="*60)
    print("📊 榜单预览 (Top 5)")
    print("="*60)
    preview = final_df[['股票名称', '首推成员', '所有成员', '累计涨跌幅']].head(5).copy()
    preview['累计涨跌幅'] = preview['累计涨跌幅'].apply(lambda x: f"{x*100:.2f}%")
    print(preview.to_string(index=False))

# ==========================================
if __name__ == "__main__":
    df_basic, name_map, sorted_names = load_stock_info()
    df_concepts = get_concepts()
    
    target_df = extract_stocks_from_file(FILE_PATH, name_map, sorted_names)
    
    if not target_df.empty:
        stats_df = calculate_returns(target_df)
        export_reports(stats_df, df_concepts, df_basic)
    else:
        print("未提取到数据。")