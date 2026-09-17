import pandas as pd
from business_rules import at_price_limit
import baostock as bs
from sqlalchemy import text
import datetime
import sys
import time
import socket

from runtime import get_engine, latest_stored_trade_date, replace_trade_date_rows, validate_trade_date

engine = get_engine()

BAOSTOCK_SOCKET_TIMEOUT_SECONDS = 8
BAOSTOCK_TOTAL_BUDGET_SECONDS = 120
BAOSTOCK_MAX_BARS_PER_STOCK = 100

def ts_code_to_baostock(ts_code):
    """转换代码格式: 600000.SH -> sh.600000 (跳过北交所)"""
    if ts_code.endswith('.BJ'): return None
    code, market = ts_code.split('.')
    return f"{market.lower()}.{code}"

def fetch_limit_details_main(date_str=None, local_only=False):
    if date_str is None:
        date_str = latest_stored_trade_date(engine)
    else:
        date_str = validate_trade_date(date_str)
    
    # 转换为 BaoStock 需要的 YYYY-MM-DD
    bs_date = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}"

    print(f"\n{'='*60}")
    print(f"🕷️ [核心] 涨停数据抓取 & 情绪定性")
    print(f"📅 目标日期: {date_str}")
    print(f"🛠️ 策略: {'仅本地推演' if local_only else '优先 BaoStock (5min真实) -> 失败则降级为本地推演'}")
    print(f"{'='*60}")

    # 1. 登录 BaoStock。该脚本在独立子进程中运行，设置全局 socket
    # 超时不会影响主调度器或其他步骤。
    use_baostock = False
    if not local_only:
        socket.setdefaulttimeout(BAOSTOCK_SOCKET_TIMEOUT_SECONDS)
        lg = bs.login()
        if lg.error_code != '0':
            print("⚠️ BaoStock 登录失败，将直接使用本地推演模式。")
        else:
            use_baostock = True

    with engine.connect() as conn:
        # 2. 获取当日涨停股 (连表 stock_basic 获取中文名)
        sql_today = f"""
        SELECT dp.ts_code, sb.name, dp.high, dp.low, dp.amount, dp.limit_times 
        FROM daily_price dp
        LEFT JOIN stock_basic sb ON dp.ts_code = sb.ts_code
        WHERE dp.trade_date = '{date_str}' AND dp.limit_times >= 1
        """
        try:
            df_today = pd.read_sql(text(sql_today), conn)
        except Exception as e:
            print(f"❌ 数据库查询失败: {e}")
            if use_baostock: bs.logout()
            return

        if df_today.empty:
            print(f"✅ 今日 ({date_str}) 无涨停股，无需处理。")
            if use_baostock: bs.logout()
            replace_trade_date_rows(engine, "limit_details", date_str, pd.DataFrame())
            return

        # 3. 获取昨日成交额 (用于计算量比)
        codes = tuple(df_today['ts_code'].tolist())
        codes_sql = str(codes) if len(codes) > 1 else f"('{codes[0]}')"
        sql_prev = f"""
        SELECT DISTINCT ON (ts_code) ts_code, amount as prev_amount
        FROM daily_price
        WHERE ts_code IN {codes_sql} AND trade_date < '{date_str}'
        ORDER BY ts_code, trade_date DESC
        """
        df_hist = pd.read_sql(text(sql_prev), conn)
        df_prev = df_hist

    # 合并数据
    df_merge = pd.merge(df_today, df_prev, on='ts_code', how='left')
    
    results = []
    print(f"📋 待处理: {len(df_merge)} 只涨停股...")
    baostock_deadline = time.monotonic() + BAOSTOCK_TOTAL_BUDGET_SECONDS
    budget_warning_printed = False

    # 4. 循环处理
    for idx, row in df_merge.iterrows():
        ts_code = row['ts_code']
        bs_code = ts_code_to_baostock(ts_code)
        
        # 默认值 (本地推演逻辑)
        first_time = None
        method = "推演失败"
        
        # --- A. 一字板判断 (最优先) ---
        if row['high'] == row['low']:
            first_time = "09:25:00"
            method = "一字"
        
        # --- B. 换手板 (尝试 BaoStock) ---
        elif use_baostock and bs_code and time.monotonic() < baostock_deadline:
            try:
                # 查询 5分钟 K线
                rs = bs.query_history_k_data_plus(
                    bs_code, "time,high",
                    start_date=bs_date, end_date=bs_date,
                    frequency="5", adjustflag="3"
                )
                
                data_list = []
                bars_read = 0
                while (rs.error_code == '0') & rs.next():
                    data_list.append(rs.get_row_data())
                    bars_read += 1
                    if bars_read >= BAOSTOCK_MAX_BARS_PER_STOCK:
                        print(f"   ⚠️ {ts_code} 分钟线超过安全上限，已截断")
                        break
                
                if data_list:
                    # 找到了当天数据 (说明BaoStock已更新)
                    df_min = pd.DataFrame(data_list, columns=rs.fields)
                    df_min['high'] = df_min['high'].astype(float)
                    
                    # 找触板时间 (允许0.01误差)
                    limit_mins = df_min[df_min['high'].map(lambda price: at_price_limit(price, row['high']))]
                    
                    if not limit_mins.empty:
                        raw_t = limit_mins.iloc[0]['time'] # 格式: 20250101093500000
                        if len(raw_t) >= 12:
                            h = raw_t[8:10]
                            m = raw_t[10:12]
                            first_time = f"{h}:{m}:00"
                            method = "BS五分钟触板区间终点"
            except Exception as exc:
                print(f"   ⚠️ {ts_code} 分钟线获取失败: {exc}")
        elif use_baostock and bs_code:
            method = "超时降级"
            if not budget_warning_printed:
                print(
                    f"   ⚠️ BaoStock 总耗时超过 {BAOSTOCK_TOTAL_BUDGET_SECONDS} 秒，"
                    "剩余股票降级为时间未知"
                )
                budget_warning_printed = True

        # --- C. 计算量比 (核心情绪指标) ---
        amt = float(row['amount']) if row['amount'] else 0
        pre_amt = float(row['prev_amount']) if pd.notnull(row['prev_amount']) else 0
        vol_ratio = round(amt / pre_amt, 2) if pre_amt > 0 else None
        
        # 打印日志 (可选)
        # print(f"   [{idx+1}/{len(df_merge)}] {ts_code} {row['name']} -> {first_time} ({method}) | 量比: {vol_ratio}")

        results.append({
            'ts_code': ts_code,
            'trade_date': date_str,
            'first_limit_time': first_time,
            'last_limit_time': None, # 未观测最终封板时间
            'open_times': None,            # 未观测开板次数
            'limit_amount': vol_ratio,
            'limit_times': row['limit_times'],
            'data_source': method,
        })

    if use_baostock:
        bs.logout()

    # 5. 入库
    if results:
        df_save = pd.DataFrame(results)
        with engine.begin() as conn:
            # 建表
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS limit_details (
                    ts_code TEXT, trade_date TEXT, 
                    first_limit_time TEXT, last_limit_time TEXT, 
                    open_times INT, limit_amount FLOAT, limit_times INT,
                    data_source TEXT
                )
            """))
            conn.execute(text("ALTER TABLE limit_details ADD COLUMN IF NOT EXISTS data_source TEXT"))
        replace_trade_date_rows(engine, "limit_details", date_str, df_save)
        print(f"✅ 数据处理完成! 已更新 {len(results)} 条记录。")
        
        # 统计统计
        real_cnt = len([r for r in results if r['data_source'] == 'BS五分钟触板区间终点'])
        one_cnt = len([r for r in results if r['first_limit_time'] == '09:25:00'])
        local_cnt = len([r for r in results if r['data_source'] == '推演失败'])
        
        print(f"   - 真实时间(BaoStock): {real_cnt} 条")
        print(f"   - 一字板(自动推演):   {one_cnt} 条")
        print(f"   - 时间未知:            {local_cnt} 条")

if __name__ == "__main__":
    # 支持外部传参，方便补跑历史
    if len(sys.argv) > 1:
        fetch_limit_details_main(sys.argv[1], local_only='--local-only' in sys.argv[2:])
    else:
        fetch_limit_details_main()
