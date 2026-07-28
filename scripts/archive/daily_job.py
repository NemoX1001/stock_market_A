import time
import datetime
import sys

# 引入各个模块
try:
    import update_today_all   # 1. 下载基础行情
    import fix_limit_status   # 2. 本地计算：识别涨停
    import deep_fix_streak    # 3. 本地计算：计算连板
    import export_super_report # 4. 生成报表
    import init_tdx_concepts  # 5. [新] 概念库更新
except ImportError as e:
    print(f"❌ 缺少必要脚本: {e}")
    sys.exit(1)

def run_daily_job():
    start_time = time.time()
    
    # 获取当前时间对象
    now = datetime.datetime.now()
    today_sys = now.strftime('%Y%m%d')
    weekday = now.weekday() # 0是周一, 4是周五, 5周六, 6周日
    
    print("="*60)
    print(f"🚀 启动每日复盘数据流 [日期: {today_sys}]")
    print("="*60)

    # ---------------------------------------------------------
    # STEP 0: 每周五自动维护概念库 (或者你自己想跑的时候)
    # ---------------------------------------------------------
    # 逻辑：如果是周五(4)，或者周末，则执行概念更新
    if weekday >= 4: 
        print("\n>>> STEP 0: 周末例行维护 - 更新概念题材库")
        print("   (此过程耗时较长，约 3-5 分钟，请耐心等待...)")
        try:
            init_tdx_concepts.init_tdx_concepts()
        except Exception as e:
            print(f"   ⚠️ 概念库更新跳过: {e}")
    else:
        print("\n>>> STEP 0: 概念库维护 (今日跳过)")
        print("   (仅在每周五或周末自动运行，以节省时间)")

    # ---------------------------------------------------------
    # STEP 1: 下载基础数据
    # ---------------------------------------------------------
    print("\n>>> STEP 1: 下载 Tushare 基础行情")
    try:
        update_today_all.update_daily_data()
    except Exception as e:
        print(f"❌ 下载中断: {e}")
    
    # ---------------------------------------------------------
    # STEP 2: 本地计算
    # ---------------------------------------------------------
    print("\n>>> STEP 2: 启动本地计算引擎")
    try:
        fix_limit_status.fix_limit_status()
    except Exception as e:
        print(f"   ❌ 涨停识别失败: {e}")

    print("   🔗 [2/2] 正在递归计算连板高度...")
    try:
        deep_fix_streak.deep_fix_limit_streak()
    except Exception as e:
        print(f"   ❌ 连板计算失败: {e}")

    # ---------------------------------------------------------
    # STEP 3: 生成报表
    # ---------------------------------------------------------
    print("\n>>> STEP 3: 生成复盘报表")
    final_date = today_sys
    try:
        export_rotation_v2.export_rotation_v2()
        
        # 获取准确日期用于显示
        with export_rotation_v2.engine.connect() as conn:
            db_date, _ = export_rotation_v2.get_latest_date(conn)
            if db_date:
                final_date = db_date
                
    except Exception as e:
        print(f"❌ 报表生成失败: {e}")

    duration = time.time() - start_time
    print("\n" + "="*60)
    print(f"🎉 任务完成！总耗时: {duration:.2f} 秒")
    print(f"📄 最终文件: 复盘_{final_date}_最终修复版.xlsx")
    print("="*60)

if __name__ == '__main__':
    run_daily_job()