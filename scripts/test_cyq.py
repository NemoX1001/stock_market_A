import tushare as ts
import pandas as pd
from runtime import get_tushare_pro

# 这是你之前 update_today_all.py 里用的 Token
pro = get_tushare_pro()

print("\n🔍 正在测试 Tushare 每日筹码及胜率接口 (cyq_perf) ...")

try:
    # 我们随便拿一只票（比如 东方财富 300059.SZ），查它最近一天的筹码数据
    # 注意：如果当天周末没数据，Tushare会报错或返回空，咱们这里用 20260331（周二）
    df = pro.cyq_perf(ts_code='300059.SZ', trade_date='20260331')
    
    if not df.empty:
        print("\n✅ 测试成功！你的账号拥有获取筹码数据的权限！")
        print("📊 返回的数据长这样：")
        # 打印部分核心字段，看有没有我们要的 profit_pct (获利盘比例)
        print(df[['ts_code', 'trade_date', 'close', 'profit_pct', 'winner_rate']].to_markdown())
        print("\n👉 结论：完美！我们可以直接采用【方案A】进行升级！")
    else:
        print("\n⚠️ 接口通了，但返回了空数据。可能那天没行情，或者你换个股票代码试试。")

except Exception as e:
    print(f"\n❌ 测试失败！被 Tushare 挡在门外了。")
    print(f"🛑 错误详情：{e}")
    print("\n👉 结论：很遗憾，大概率是积分不够（该接口通常需要 2000 积分）。我们准备启用【方案B：超跌平替版】！")
