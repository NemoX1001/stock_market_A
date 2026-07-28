

import boto3
import json
import sys

# ================= 配置区 =================
# ================= 配置区 =================
REGION = "us-east-1"  # 必须与你申请模型权限的区域一致
# =========================================

# 关键：必须使用带 "us." 前缀的推理配置文件 ID
MODEL_ID = "us.anthropic.claude-opus-4-6-v1"
# =========================================

def run_opus_test():
    # 1. 初始化 Bedrock Runtime 客户端
    try:
        client = boto3.client(
            service_name='bedrock-runtime',
            region_name=REGION,
        )
    except Exception as e:
        print(f"❌ 客户端初始化失败: {e}")
        return

    # 2. 构造针对你项目的专业 Prompt
    # 涵盖了你的量化交易、3D 建模和专利申请需求
    user_prompt = """
    你好！我是 Nemo。请针对以下三个技术点给出你的简要分析建议：
    1. 我的 stock_data 项目使用 PostgreSQL 存储 A 股数据，如何优化索引以提升高频查询性能？
    2. 在 3D 猫咪建模中，从 Gaussian Splatting 提取 Mesh 时如何保持纹理精度？
    3. 针对上述技术改进，如果我要申请发明专利，你建议的创新点挖掘方向是什么？
    """

    # 3. 构造符合 Anthropic 消息协议的请求体
    body = json.dumps({
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 4096,
        "messages": [
            {"role": "user", "content": user_prompt}
        ],
        # 开启 Opus 4.6 独有的深度思考模式
        "thinking": {
            "type": "enabled",
            "budget_tokens": 1024  # 拨给“思维链”的额度
        }
    })

    try:
        print(f"📡 正在连接 Bedrock ({REGION})...")
        print(f"🤖 正在调用模型: {MODEL_ID}\n")

        # 4. 发送请求
        response = client.invoke_model(
            modelId=MODEL_ID,
            body=body
        )

        # 5. 解析并打印结果
        response_body = json.loads(response.get('body').read())
        
        # Opus 4.6 的回复包含在 content 列表中
        print("✅ Claude Opus 4.6 回复如下：")
        print("-" * 50)
        for content in response_body.get('content', []):
            if content.get('type') == 'text':
                print(content.get('text'))
        print("-" * 50)

    except Exception as e:
        print(f"❌ 调用失败！具体原因：\n{e}")
        print("\n💡 调试建议：")
        print("1. 检查 VPN 是否为全局美国模式（推荐用 curl ip.gs 测试）。")
        print("2. 确保 IAM 用户已附加 'AmazonBedrockFullAccess' 策略 。")
        print("3. 确认已在 Bedrock 控制台提交过 Use Case 并获得 Access Granted 。")

if __name__ == "__main__":
    run_opus_test()
