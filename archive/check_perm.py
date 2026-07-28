import tushare as ts

# --- 把你的 Token 填在这里 ---
TOKEN = 'REDACTED' 
# ---------------------------

ts.set_token(TOKEN)
pro = ts.pro_api()

def check_moneyflow_permission():
    print("正在测试 MoneyFlow (资金流向) 接口权限...")
    
    try:
        # 尝试获取平安银行(000001.SZ) 在 2023-12-01 的资金流向
        df = pro.moneyflow(ts_code='000001.SZ', trade_date='20231201')
        
        if df is not None and not df.empty:
            print("\n✅ 【测试成功】")
            print("恭喜！你有 moneyflow 接口权限。")
            print(f"成功获取数据示例：\n{df[['ts_code', 'trade_date', 'buy_lg_amount', 'sell_lg_amount']]}")
            return True
        elif df is not None and df.empty:
            # 这种情况通常也说明有权限，只是当天没数据，但也算通过
            print("\n✅ 【接口连通】")
            print("你有权限访问，只是该日无数据，可以放心使用。")
            return True
            
    except Exception as e:
        error_msg = str(e)
        print("\n❌ 【测试失败】")
        if "权限" in error_msg or "2000积分" in error_msg or "permission" in error_msg:
            print("原因：你的 Tushare 积分不足 2000，无法使用官方资金流向数据。")
            print("建议方案：使用下文提供的【免费估算版】脚本。")
        else:
            print(f"原因：发生未知错误: {error_msg}")
        return False

if __name__ == "__main__":
    check_moneyflow_permission()
