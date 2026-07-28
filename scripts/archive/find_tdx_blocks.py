import os
from pytdx.reader import BlockReader

# ==========================================
# 👇 这里填你的通达信安装目录 (WSL格式)
# ==========================================
BASE_DIR = "/mnt/c/new_tdx"

def find_and_test_blocks():
    print(f"🚀 开始在 [{BASE_DIR}] 进行地毯式搜索...")
    
    # 我们要找的目标文件名特征
    target_names = [
        "block_gn.dat",   # 概念 (最标准)
        "block.dat",      # 自定义或通用
        "block_new.dat",  # 新版通用
        "block_zs.dat",   # 指数
        "block_fg.dat"    # 风格
    ]
    
    reader = BlockReader()
    found_any = False

    # 1. 递归遍历所有子文件夹
    for root, dirs, files in os.walk(BASE_DIR):
        for file in files:
            # 如果文件名在我们的嫌疑名单里
            if file in target_names:
                full_path = os.path.join(root, file)
                print(f"   🔍 发现疑似文件: {full_path}")
                
                # 2. 尝试解析
                try:
                    data = reader.get_and_parse_block_info(full_path)
                    count = len(data)
                    
                    if count > 0:
                        # 获取前几个板块名字，看看是啥
                        sample_names = [item['blockname'] for item in data[:5]]
                        
                        print(f"      ✅ 解析成功! 包含 {count} 个板块")
                        print(f"      👀 样本: {sample_names}")
                        
                        # 判断是不是我们要找的概念文件
                        # 简单的判断逻辑：如果有“概念”或者常见题材
                        is_concept = any(x for x in sample_names if "概念" in x or "医药" in x or "华为" in x or "电池" in x)
                        
                        if is_concept:
                            print("      🎉🎉🎉 找到啦！这就是你要的概念文件！")
                            print(f"      👉 请复制这个路径: {full_path}")
                        
                        found_any = True
                    else:
                        print("      ⚠️ 文件是空的 (0个板块)")
                        
                except Exception as e:
                    # 解析失败说明不是标准的 block 格式，可能是加密文件
                    print(f"      ❌ 解析失败 (可能是加密/损坏): {e}")

    if not found_any:
        print("\n❌ 搜索结束，没有找到任何有效的 .dat 板块文件。")
        print("建议：打开通达信软件，输入 .933 回车，看到板块列表后再运行此脚本。")

if __name__ == '__main__':
    find_and_test_blocks()
