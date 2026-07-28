from mootdx.quotes import Quotes
import pandas as pd

def test_tdx_blocks():
    print("🚀 正在连接通达信免费服务器...")
    client = Quotes.factory(market='std') # 标准市场
    
    # 获取“概念板块”列表
    # block_type='gn' (概念), 'hy' (行业)
    df = client.block(symbol='', block_type='gn')
    
    if df.empty:
        print("❌ 连接失败，请重试")
        return

    # 看看结果
    print(f"✅ 获取成功！共发现 {len(df)} 条概念记录")
    print("\n🔍 数据预览 (前10行):")
    print(df[['code', 'blockname']].head(10))
    
    # 检查一个热门股，比如 中科曙光 (603019) 属于什么概念
    # 注意：通达信返回的代码通常没有后缀，或者是反过来的
    check_code = '603019'
    concepts = df[df['code'] == check_code]['blockname'].tolist()
    print(f"\n🔍 中科曙光 (603019) 在通达信里的概念:")
    print(concepts)

if __name__ == '__main__':
    test_tdx_blocks()
