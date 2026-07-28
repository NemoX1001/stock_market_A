from docx import Document
from docx.shared import Pt, RGBColor
from docx.enum.text import WD_PARAGRAPH_ALIGNMENT

def create_ultimate_patent_doc():
    doc = Document()

    # --- 样式设置 ---
    style = doc.styles['Normal']
    font = style.font
    font.name = 'SimSun'  # 基础字体宋体
    font.size = Pt(12)
    
    # 辅助函数：添加带强调色的标题
    def add_section_title(text):
        h = doc.add_heading(text, level=1)
        run = h.runs[0]
        run.font.name = 'SimHei'
        run.font.color.rgb = RGBColor(0, 0, 0) # 黑色

    # --- 封面信息 ---
    title = doc.add_heading('专利交底书（终极防御版）', 0)
    title.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
    
    doc.add_paragraph('\n')
    p = doc.add_paragraph()
    runner = p.add_run('发明名称：一种基于单目视频驱动的宠物三维重建与个性化交互行为生成系统及方法')
    runner.bold = True
    runner.font.size = Pt(14)
    doc.add_paragraph('\n')

    # --- 一、技术领域 ---
    add_section_title('一、 技术领域')
    doc.add_paragraph(
        '本发明涉及人工智能、计算机视觉、数字孪生及虚拟现实（VR/AR）技术领域，具体涉及一种利用单目视频自动解耦宠物形态、'
        '纹理及声音特征，并通过模仿学习（Imitation Learning）构建个性化行为策略，最终在虚拟环境中实现高保真视听交互的系统及方法。'
    )

    # --- 二、背景技术 ---
    add_section_title('二、 背景技术')
    doc.add_paragraph('现有虚拟宠物生成技术主要存在以下缺陷，限制了其产业化应用：')
    
    problems = [
        "建模失真与“恐怖谷”效应：主流方案仅能生成低精度网格，无法还原毛发质感（Fur Rendering），导致视觉效果呈现“塑料感”。",
        "交互缺乏物理反馈：基于隐式场（如NeRF）的方法缺乏物理碰撞体积，用户交互时出现“手部穿模”、“无触感”等现象。",
        "行为模式僵化：系统无法理解原始视频中宠物的独特个性（如“高冷”、“粘人”），仅使用通用状态机，缺乏千宠千面的差异化体验。",
        "端侧性能与隐私困境：高保真渲染计算量大，难以适配中低端VR设备；且直接上传用户视频存在生物特征隐私泄露风险。"
    ]
    for p in problems:
        doc.add_paragraph(p, style='List Bullet')

    # --- 三、发明内容 ---
    add_section_title('三、 发明内容')
    doc.add_paragraph(
        '本发明提供一种端到端的自动化生成系统。该系统通过构建“视觉-物理双层代理架构”与“风格约束模仿学习网络”，'
        '实现从普通视频到高保真、有个性、可交互数字生命体的自动化转换。本发明特别引入了基于离散基元的混合渲染技术与'
        '用户反馈微调机制，解决了高保真渲染不可交互及个性化不准确的难题。'
    )

    # --- 四、系统结构 ---
    add_section_title('四、 系统结构')

    # 模块1
    doc.add_heading('1. 多模态数据预处理与鲁棒性增强模块', level=2)
    doc.add_paragraph('用于对输入视频进行特征解耦与质量增强：')
    doc.add_paragraph('视觉流：采用基于深度学习的3D姿态估计网络提取骨骼关键点。特别包含“数据增强单元”，对输入视频进行随机遮挡、运动模糊及噪声注入处理，以提升极端场景下的算法鲁棒性。', style='List Bullet')
    doc.add_paragraph('隐私计算单元：配置为在用户终端本地完成骨骼点与声学特征提取，仅上传脱敏后的特征数据至云端，保障原始视频隐私安全。', style='List Bullet')

    # 模块2
    doc.add_heading('2. 高保真三维重建与纹理生成模块', level=2)
    doc.add_paragraph('采用“显隐式混合渲染”技术路线，兼顾视觉真实感与物理兼容性：')
    doc.add_paragraph('物理代理层（隐层）：回归四足动物参数化模型（如SMAL、SMPL-Animal等）参数，构建具备拓扑结构的基础网格（Base Mesh），作为物理碰撞检测的载体。', style='List Bullet')
    doc.add_paragraph('视觉表现层（显层）：在基础网格表面初始化“离散体积基元（Discrete Volumetric Primitives）”。', style='List Bullet')
    doc.add_paragraph('注：所述体积基元优选为3D高斯球（3D Gaussians）。系统通过线性混合蒙皮（LBS）将基元绑定至骨骼，并利用视频多帧数据优化其球谐系数（SH）与不透明度，实现动态毛发渲染。', style='List Continue 2')

    # 模块3
    doc.add_heading('3. 宠物个性特征分析与模仿学习模块', level=2)
    doc.add_paragraph('风格潜码提取：通过变分自编码器（VAE）分析动作统计特征（如频率、幅度），映射为低维风格向量 z_style。', style='List Bullet')
    doc.add_paragraph('对抗式模仿学习（GAIL）：训练受 z_style 约束的策略网络。判别器迫使生成器习得原始宠物的运动神态。', style='List Bullet')
    doc.add_paragraph('用户反馈微调回路（RLHF）：包含交互式反馈接口，允许用户对生成行为进行评价（点赞/纠正）。系统利用反馈数据对策略网络进行在线微调，修正性格偏差。', style='List Bullet')

    # 模块4
    doc.add_heading('4. 视听多模态同步模块', level=2)
    doc.add_paragraph('建立音频情感特征与动作幅度的映射关系，确保叫声与身体震动、嘴部开合的精确同步。')

    # 模块5
    doc.add_heading('5. VR/AR交互推理引擎', level=2)
    doc.add_paragraph('物理反馈解算器：当检测到外部交互触发物理层碰撞时，计算接触力并映射为视觉层基元的位移偏移，实现“触碰凹陷”效果。', style='List Bullet')
    doc.add_paragraph('端侧性能适配器：集成基于视锥体的动态剪枝算法。根据设备性能等级（LOD）和用户视线，实时剔除盲区或远距离的渲染基元。', style='List Bullet')

    # --- 五、具体实施方式 ---
    add_section_title('五、 具体实施方式')
    
    doc.add_heading('关键实施细节 1：物理反馈计算公式', level=3)
    doc.add_paragraph(
        '为了实现逼真的抚摸交互，本发明定义了从接触力到视觉形变的非线性映射。具体地，视觉层中高斯点的位移偏移量 Δd 计算如下：'
    )
    doc.add_paragraph('Δd = α * (F · n) * exp(-β * r)')
    doc.add_paragraph(
        '其中，F 为物理引擎计算的接触力矢量，n 为碰撞点处的表面法线向量，r 为该高斯点距离碰撞中心的欧氏距离，'
        'α 为材质刚度系数（模拟毛发软硬），β 为衰减系数（模拟形变范围）。'
    )

    doc.add_heading('关键实施细节 2：离散基元的上位概括', level=3)
    doc.add_paragraph(
        '虽然本实施例主要描述了3D高斯泼溅技术，但本发明不限于此。所述“离散体积基元”还可以是神经点云（Neural Points）、'
        '体素（Voxels）或表面圆盘（Surface Surfels），只要其具备可微渲染属性并能通过骨骼蒙皮驱动，均落入本发明保护范围。'
    )

    doc.add_heading('关键实施细节 3：用户反馈微调流程', level=3)
    doc.add_paragraph(
        '1. 系统生成动作 A_gen；\n'
        '2. 用户在VR中标记该动作为“不像”；\n'
        '3. 系统记录该负样本，并根据差异梯度反向更新风格潜码 z_style，使其向用户期望的分布偏移。'
    )

    # --- 六、权利要求书 ---
    add_section_title('六、 权利要求书')
    
    claims = [
        "1. 一种基于单目视频的宠物三维重建与个性化交互行为生成系统，其特征在于，包括：多模态特征解耦模块、个性化模仿学习模块、三维数字资产生成模块及交互行为推理引擎。",
        "2. 根据权利要求1所述的系统，其特征在于，所述三维数字资产生成模块采用了基于离散体积基元（Discrete Volumetric Primitives）的显隐式混合渲染技术：系统在参数化骨骼几何体表面初始化离散基元分布；通过骨骼蒙皮算法将所述基元与骨骼绑定，实现随骨骼运动的动态渲染。",
        "3. 根据权利要求2所述的系统，其特征在于，所述离散体积基元优选为3D高斯球（3D Gaussians），且系统利用输入视频的多帧信息联合优化基元的球谐系数与不透明度。",
        "4. 根据权利要求1所述的系统，其特征在于，所述交互行为推理引擎构建了双层交互架构：包含用于视觉呈现的显式基元层和用于物理计算的隐式网格层；当隐式网格层检测到碰撞时，计算接触力矢量并将其非线性映射为显式基元层中对应区域的位移偏移量。",
        "5. 根据权利要求1所述的系统，其特征在于，所述个性化模仿学习模块包含用户反馈微调（RLHF）单元：配置为接收用户对生成行为的评价信号，并据此在线更新风格潜码或策略网络的权重参数。",
        "6. 根据权利要求1所述的系统，其特征在于，所述多模态特征解耦模块包含隐私计算单元：配置为在用户终端本地提取骨骼与声学特征，仅向云端传输脱敏后的特征数据。",
        "7. 一种利用权利要求1所述系统实现数字宠物生成的方法，包括步骤：视频本地特征提取、基于混合渲染架构的高保真建模、基于风格约束的行为策略训练、以及包含物理反馈与用户微调的交互渲染。"
    ]
    
    for i, claim in enumerate(claims):
        p = doc.add_paragraph(claim)
        p.paragraph_format.space_after = Pt(6)

    # --- 七、实施效果 ---
    add_section_title('七、 实施效果')
    effects = [
        "高鲁棒性与隐私安全：通过本地化处理与数据增强，有效应对极端视频场景并保障用户隐私。",
        "技术前瞻性与兼容性：采用通用的离散基元架构，既覆盖了当前的3D高斯技术，也兼容未来的神经渲染迭代。",
        "极致的交互体验：通过双层架构与RLHF微调，实现了“看得见、摸得着、性格准”的沉浸式体验。"
    ]
    for e in effects:
        doc.add_paragraph(e, style='List Bullet')

    # 保存
    file_name = '基于视频的宠物数字孪生系统_终极防御版.docx'
    doc.save(file_name)
    print(f"文档已生成：{file_name}")

if __name__ == '__main__':
    create_ultimate_patent_doc()
