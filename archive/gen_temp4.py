from docx import Document
from docx.shared import Pt, RGBColor
from docx.enum.text import WD_PARAGRAPH_ALIGNMENT

def create_refined_patent_doc():
    doc = Document()

    # --- 样式设置 ---
    style = doc.styles['Normal']
    font = style.font
    font.name = 'SimSun'
    font.size = Pt(12)
    
    def add_section_title(text):
        h = doc.add_heading(text, level=1)
        run = h.runs[0]
        run.font.name = 'SimHei'
        run.font.color.rgb = RGBColor(0, 0, 0)

    # --- 封面 ---
    title = doc.add_heading('专利申请文件（精装修版）', 0)
    title.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
    doc.add_paragraph('\n')
    
    p = doc.add_paragraph()
    runner = p.add_run('发明名称：一种基于单目视频驱动的宠物三维重建与个性化交互行为生成系统及方法')
    runner.bold = True
    runner.font.size = Pt(14)
    doc.add_paragraph('\n')

    # 1. 技术领域
    add_section_title('一、 技术领域')
    doc.add_paragraph(
        '本发明涉及人工智能、计算机视觉、数字孪生及虚拟现实（VR/AR）技术领域，具体涉及一种利用单目视频自动解耦宠物形态、'
        '纹理及声音特征，并通过模仿学习（Imitation Learning）构建个性化行为策略，最终在虚拟环境中实现高保真视听交互的系统及方法。'
    )

    # 2. 背景技术 (强化了技术空白总结)
    add_section_title('二、 背景技术')
    doc.add_paragraph('现有虚拟宠物生成技术主要存在以下缺陷：')
    problems = [
        "建模失真与“恐怖谷”效应：主流方案仅能生成低精度网格，无法还原毛发质感，视觉效果呈现“塑料感”。",
        "交互缺乏物理反馈：基于隐式场（如NeRF）的方法缺乏物理碰撞体积，用户交互时出现“手部穿模”现象。",
        "行为模式僵化：系统无法理解原始视频中宠物的独特个性，仅使用通用状态机。",
        "端侧性能与隐私困境：高保真渲染计算量大，难以适配中低端VR设备；直接上传视频存在隐私风险。"
    ]
    for p in problems:
        doc.add_paragraph(p, style='List Bullet')
    
    doc.add_paragraph('现有技术总结：', style='List Bullet')
    doc.add_paragraph(
        '综上所述，现有技术呈现“单点突破但整体割裂”的局面。目前尚无一种技术方案能够同时满足“高保真毛发渲染”、'
        '“实时物理碰撞反馈”、“个性化行为复刻”与“端侧隐私安全”这四个维度的协同需求。本发明正是为了解决上述多维协同难题而提出的。'
    )

    # 3. 发明内容
    add_section_title('三、 发明内容')
    doc.add_paragraph(
        '本发明提供一种端到端的自动化生成系统。该系统通过构建“视觉-物理双层代理架构”与“风格约束模仿学习网络”，'
        '实现从普通视频到高保真、有个性、可交互数字生命体的自动化转换。'
    )

    # 4. 系统结构 (强化了参数细节)
    add_section_title('四、 系统结构')
    
    doc.add_heading('1. 多模态数据预处理模块', level=2)
    doc.add_paragraph('视觉流：包含“数据增强单元”，对输入视频进行随机遮挡及噪声注入。', style='List Bullet')
    doc.add_paragraph('隐私计算单元：在用户终端本地完成特征提取，仅上传脱敏数据。', style='List Bullet')

    doc.add_heading('2. 高保真三维重建与纹理生成模块', level=2)
    doc.add_paragraph('物理代理层（隐层）：构建基础网格（Base Mesh）作为物理载体。', style='List Bullet')
    doc.add_paragraph('视觉表现层（显层）：在基础网格表面初始化“离散体积基元”。优选为3D高斯球。', style='List Bullet')
    # 补充适配参数
    doc.add_paragraph('端侧适配策略：针对高端设备（如PC VR）设定基元密度>1200点/cm²；中端设备800点/cm²；入门设备<500点/cm²并剔除视锥边缘20%区域。', style='List Bullet')

    doc.add_heading('3. 宠物个性特征分析与模仿学习模块', level=2)
    doc.add_paragraph('风格潜码提取：通过VAE分析动作统计特征，映射为低维风格向量 z_style。', style='List Bullet')
    doc.add_paragraph('对抗式模仿学习（GAIL）：训练受 z_style 约束的策略网络。', style='List Bullet')
    # 补充RLHF参数
    doc.add_paragraph('用户反馈微调回路（RLHF）：采用PPO算法。每累积10-20条反馈触发一次微调，优化器采用Adam，学习率设定为1e-5至1e-4。', style='List Bullet')

    doc.add_heading('4. 视听多模态同步模块', level=2)
    doc.add_paragraph('建立音频情感特征与动作幅度的映射关系。')

    doc.add_heading('5. VR/AR交互推理引擎', level=2)
    doc.add_paragraph('物理反馈解算器：检测物理层碰撞，计算接触力并映射为视觉层基元的位移偏移。', style='List Bullet')

    # 5. 具体实施方式
    add_section_title('五、 具体实施方式')
    
    doc.add_heading('关键实施细节 1：物理反馈计算公式与参数', level=3)
    doc.add_paragraph('视觉层中离散基元的位移偏移量 Δd 计算如下：')
    doc.add_paragraph('Δd = α * (F · n) * exp(-β * r)')
    doc.add_paragraph('其中，F为接触力矢量，n为法线向量，r为欧氏距离。')
    # 补充参数范围
    doc.add_paragraph(
        '参数取值说明：材质刚度系数 α 的优选范围为 0.02-0.08 mm/N（值越小越硬）；衰减系数 β 的优选范围为 0.15-0.4 mm⁻¹（值越大形变范围越局限）。'
        '例如，对于长毛犬种，α取值偏向0.08，β取值偏向0.15以模拟松散毛发；对于短毛猫，α取值偏向0.02。'
    )

    doc.add_heading('关键实施细节 2：离散基元的上位概括', level=3)
    doc.add_paragraph('所述“离散体积基元”不限于3D高斯，还涵盖神经点云、体素或表面圆盘。')

    # 6. 权利要求书 (修正了Claim 7 和 8)
    add_section_title('六、 权利要求书')
    claims = [
        "1. 一种基于单目视频的宠物三维重建与个性化交互行为生成系统，其特征在于，包括：多模态特征解耦模块、个性化模仿学习模块、三维数字资产生成模块及交互行为推理引擎。",
        "2. 根据权利要求1所述的系统，其特征在于，所述三维数字资产生成模块采用了基于离散体积基元（Discrete Volumetric Primitives）的显隐式混合渲染技术：系统在参数化骨骼几何体表面初始化离散基元分布；通过骨骼蒙皮算法将所述基元与骨骼绑定，实现随骨骼运动的动态渲染。",
        "3. 根据权利要求2所述的系统，其特征在于，所述离散体积基元优选为3D高斯球（3D Gaussians），且系统利用输入视频的多帧信息联合优化基元的球谐系数与不透明度。",
        "4. 根据权利要求1所述的系统，其特征在于，所述交互行为推理引擎构建了双层交互架构：包含用于视觉呈现的显式基元层和用于物理计算的隐式网格层；当隐式网格层检测到碰撞时，计算接触力矢量并将其非线性映射为显式基元层中对应区域的位移偏移量。",
        "5. 根据权利要求1所述的系统，其特征在于，所述个性化模仿学习模块包含用户反馈微调（RLHF）单元：配置为接收用户对生成行为的评价信号，并据此在线更新风格潜码或策略网络的权重参数。",
        "6. 根据权利要求1所述的系统，其特征在于，所述多模态特征解耦模块包含隐私计算单元：配置为在用户终端本地提取骨骼与声学特征，仅向云端传输脱敏后的特征数据。",
        # 修正 Claim 7
        "7. 一种利用权利要求1所述系统实现数字宠物生成的方法，其特征在于，包括以下步骤：\nS1：在用户终端本地提取输入视频的骨骼关键点与声学特征，并进行脱敏处理；\nS2：构建参数化骨骼网格作为物理代理，并在其表面初始化离散体积基元，利用视频多帧信息优化基元的球谐系数与不透明度以实现高保真渲染；\nS3：将提取的动作序列输入受风格潜码约束的模仿学习网络，生成个性化行为策略；\nS4：在交互渲染阶段，利用物理代理检测碰撞接触力，依据公式 Δd = α * (F · n) * exp(-β * r) 驱动离散体积基元发生位移形变。",
        # 修正 Claim 8 (规范表述)
        "8. 一种计算机可读存储介质，其上存储有计算机程序，所述计算机程序被处理器执行时，实现权利要求7所述的基于单目视频驱动的宠物三维重建与个性化交互行为生成方法。"
    ]
    for c in claims:
        doc.add_paragraph(c)

    # 7. 实施效果
    add_section_title('七、 实施效果')
    effects = [
        "高鲁棒性与隐私安全：通过数据增强与本地化隐私计算，解决了极端场景适配与隐私泄露难题。",
        "技术前瞻性与兼容性：离散基元架构兼容多种渲染技术，且具备完善的端侧性能适配策略。",
        "极致交互体验：通过双层架构物理反馈与RLHF性格微调，实现了视、听、触、感全维度的沉浸式体验。"
    ]
    for e in effects:
        doc.add_paragraph(e, style='List Bullet')

    # 保存
    file_name = '基于视频的宠物数字孪生系统_精装修版.docx'
    doc.save(file_name)
    print(f"文档已生成：{file_name}")

if __name__ == '__main__':
    create_refined_patent_doc()
