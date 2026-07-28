import matplotlib.pyplot as plt

epochs = list(range(1, 21))
acc_orig_resnet = [69.2, 92.86, 96.54, 96.76, 97.54, 97.43, 97.99, 98.21, 97.99, 98.33, 98.21, 98.44, 97.99, 98.21, 98.1, 98.33, 98.1, 97.99, 97.99, 97.88]
acc_orig_self = [30.02, 54.02, 66.18, 65.18, 77.34, 75.67, 75.78, 78.91, 78.46, 78.24, 80.92, 79.69, 82.92, 82.03, 83.04, 79.13, 82.92, 82.81, 81.81, 84.49]
acc_trans_resnet = [48.1, 61.05, 64.51, 68.3, 70.42, 70.42, 71.54, 72.99, 73.66, 71.32, 72.88, 74.33, 73.44, 73.88, 74, 74.44, 75.22, 73.77, 74.33, 75.56]
acc_trans_self = [34.6, 38.06, 36.72, 38.73, 47.21, 47.66, 49.22, 43.64, 47.1, 46.88, 48.88, 45.42, 52.46, 52.23, 50.11, 50.67, 49.55, 53.35, 51.56, 52.57]

# 自动适配 Mac 和 Windows 的常用中文字体
plt.rcParams['font.sans-serif'] = ['SimHei', 'Arial Unicode MS', 'PingFang SC', 'Microsoft YaHei', 'sans-serif']
plt.rcParams['axes.unicode_minus'] = False

fig, axs = plt.subplots(2, 2, figsize=(12, 8))
line_kwargs = {'color': 'green', 'marker': 'o', 'markersize': 4, 'linewidth': 1.5, 'label': '准确率'}

axs[0, 0].plot(epochs, acc_orig_resnet, **line_kwargs)
axs[0, 0].set_title('(a) 原始图文数据集 + ResNet迁移学习', fontsize=12)

axs[0, 1].plot(epochs, acc_orig_self, **line_kwargs)
axs[0, 1].set_title('(b) 原始图文数据集 + 自训练模型', fontsize=12)

axs[1, 0].plot(epochs, acc_trans_resnet, **line_kwargs)
axs[1, 0].set_title('(c) 透明图数据集 + ResNet迁移学习 (本文方案)', fontsize=12, fontweight='bold')

axs[1, 1].plot(epochs, acc_trans_self, **line_kwargs)
axs[1, 1].set_title('(d) 透明图数据集 + 自训练模型', fontsize=12)

for ax in axs.flat:
    ax.set_xlabel('训练轮次 (Epochs)', fontsize=10)
    ax.set_ylabel('准确率 (%)', fontsize=10)
    ax.set_xticks(range(2, 21, 2))
    ax.grid(True, linestyle='--', alpha=0.5)
    ax.legend(loc='lower right')

plt.tight_layout()
plt.savefig('accuracy_plot_cn_local.png', dpi=300, bbox_inches='tight')
print("\n✅ 成功生成高清图片：accuracy_plot_cn_local.png (请在当前目录下查看)")
