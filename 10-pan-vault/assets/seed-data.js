/* ==========================================================================
   10-pan-vault · Out-of-the-Box Sample Study Workspace Seed Data
   ========================================================================== */
window.PAN_VAULT_SEED = function createPanVaultSeed() {
  const now = Date.now();
  return {
    version: 1,
    isSeedWorkspace: true,
    seedBannerDismissed: false,
    ui: {
      leftCollapsed: false,
      rightCollapsed: false,
      selectedFolderId: 'all',
      selectedMaterialId: 'mat_calc_pdf',
      recentMaterialIds: ['mat_calc_pdf', 'mat_os_video', 'mat_la_img', 'mat_math_paper']
    },
    folders: [
      { id: 'fld_math', name: '考研数学强化', parentId: '' },
      { id: 'fld_calc', name: '高等数学讲义', parentId: 'fld_math' },
      { id: 'fld_linalg', name: '线性代数图谱', parentId: 'fld_math' },
      { id: 'fld_408', name: '408计算机统考', parentId: '' },
      { id: 'fld_os', name: '操作系统网课', parentId: 'fld_408' },
      { id: 'fld_papers', name: '历年真题与模考卷', parentId: '' }
    ],
    materials: [
      {
        id: 'mat_calc_pdf',
        title: '2027高等数学强化辅导讲义（微分中值定理与泰勒专题）.pdf',
        shareUrl: 'https://pan.baidu.com/s/1GaOShuQiangHua2027Pdf',
        pwd: '88a9',
        resourceType: 'pdf',
        folderId: 'fld_calc',
        innerPath: '/01-强化阶段/高数主讲义/2027高数强化辅导讲义.pdf',
        progress: 'P.042 / 216',
        status: 'doing',
        starred: true,
        tags: ['高数强化', '中值定理', '泰勒公式', '高频证明'],
        notes:
          '[P.042] ★ 微分中值定理证明题破题三步走：\n' +
          '1. 看导数阶数：仅含一阶导 f\'(ξ) 优先考虑罗尔 / 拉格朗日 / 柯西；一旦出现二阶及以上导数 f\'\'(ξ)，果断用泰勒公式（在极值点或区间中点展开）！\n' +
          '2. 辅助函数构造口诀：欲证 f\'(ξ) + k·f(ξ) = 0，直接令 F(x) = e^(kx)·f(x)。\n' +
          '3. ❓待回看：P.047 例4.12 双介值 ξ, η 不等式证明，注意不能在同一区间套两次拉格朗日默认同一个介值！',
        gallery: [
          {
            id: 'img_seed_calc',
            caption: 'P.042 附图 · 微分中值定理与辅助函数构造全景导图',
            assetSrc: 'assets/mindmap-calculus.png',
            mediaId: '',
            createdAt: now - 86400000 * 3
          }
        ],
        updatedAt: now - 1800000
      },
      {
        id: 'mat_os_video',
        title: '2027王道408操作系统强化班视频全集（第08讲-虚拟内存置换）',
        shareUrl: 'https://pan.baidu.com/s/1Os408VideoCourse2027',
        pwd: '408x',
        resourceType: 'video',
        folderId: 'fld_os',
        innerPath: '/02-408专业课/操作系统强化视频/EP08-页面置换算法与TLB访存.mp4',
        progress: 'EP08 · 24:15',
        status: 'doing',
        starred: true,
        tags: ['408统考', '操作系统', 'LRU置换', 'EAT计算'],
        notes:
          '[EP08 · 16:40] 页面置换四大算法对比：OPT（理想基准，无法实现）、FIFO（唯一有 Belady 异常）、LRU（堆栈类算法，性能最接近 OPT 但硬件开销大）、CLOCK（近似 LRU，工程主流）。\n' +
          '[EP08 · 24:15] ★ 快表 TLB 有效访存时间 EAT 审题坑点：\n' +
          '务必看清题干是「先查快表、未命中再查慢表（串行）」还是「快表与慢表同时查找（并行）」，两者在未命中分支相差一次查快表时间 c！',
        gallery: [
          {
            id: 'img_seed_os',
            caption: 'EP08 · 24:15 板书截屏 · LRU 置换序列推演与 TLB 访存公式',
            assetSrc: 'assets/slide-os-lru.png',
            mediaId: '',
            createdAt: now - 86400000 * 2
          }
        ],
        updatedAt: now - 3600000
      },
      {
        id: 'mat_la_img',
        title: '李永乐线性代数核心公式卡与秩/二次型高清思维导图合集',
        shareUrl: 'https://pan.baidu.com/s/1LinAlgMindMapCards27',
        pwd: '9k2m',
        resourceType: 'image',
        folderId: 'fld_linalg',
        innerPath: '/01-强化阶段/线代导图包/03-矩阵的秩与正定二次型记忆卡.png',
        progress: '第03张 / 共12张',
        status: 'done',
        starred: false,
        tags: ['线性代数', '矩阵的秩', '正定二次型', '考前速背'],
        notes:
          '[P.088] ★ 线性方程组通解结构：自由变量个数 = n - r(A)，切记先验证 r(A) = r(A|b) 才有解！\n' +
          '实对称矩阵正定判据：全部特征值大于0 ⇔ 各阶顺序主子式 Δ_k > 0；注意 |A|>0 绝不能单独推出正定！',
        gallery: [
          {
            id: 'img_seed_la',
            caption: '第03张 · 线性代数秩、方程组通解与正定二次型核心记忆卡',
            assetSrc: 'assets/formula-linalg.png',
            mediaId: '',
            createdAt: now - 86400000 * 4
          }
        ],
        updatedAt: now - 7200000
      },
      {
        id: 'mat_math_paper',
        title: '2010-2026考研数学(一)历年真题全真扫描卷与命题组解析.pdf',
        shareUrl: 'https://pan.baidu.com/s/1MathOnePastPapers2026',
        pwd: 'zt26',
        resourceType: 'pdf',
        folderId: 'fld_papers',
        innerPath: '/03-真题模考/数学一历年真题/2025年考研数一真题原卷.pdf',
        progress: 'P.006 · 第18题',
        status: 'todo',
        starred: true,
        tags: ['历年真题', '数学一', '压轴证明题', '二刷错题'],
        notes:
          '[P.006] 2025数一第18题（12分压轴）：典型的「积分条件 + 二阶导零点」两问递进结构。\n' +
          '第一问构造差函数 g(x)=f(x)-x 后用积分中值定理找内部点；第二问凑出三个零点 g(0)=g(ξ)=g(1)=0 连续使用两次罗尔定理！',
        gallery: [
          {
            id: 'img_seed_paper',
            caption: '2025数一真题原卷切片 · 第18题中值定理综合证明（12分）',
            assetSrc: 'assets/exam-stem-math.png',
            mediaId: '',
            createdAt: now - 86400000
          }
        ],
        updatedAt: now - 900000
      }
    ],
    clozeCards: [
      {
        id: 'clz_1',
        materialId: 'mat_calc_pdf',
        folderId: 'fld_calc',
        title: '罗尔定理辅助函数三大构造公式',
        anchor: 'P.042',
        tags: ['高数强化', '中值定理'],
        content:
          '1. 欲证 f\'(ξ) + k·f(ξ) = 0，应构造辅助函数 {{F(x) = e^(kx)·f(x)}}；\n' +
          '2. 欲证 x·f\'(ξ) + n·f(ξ) = 0，应构造辅助函数 {{F(x) = x^n·f(x)}}；\n' +
          '3. 使用罗尔定理前必须检验闭区间连续、{{开区间可导}} 以及 {{两端点函数值相等}}。',
        mastery: 1,
        updatedAt: now - 3000000
      },
      {
        id: 'clz_2',
        materialId: 'mat_calc_pdf',
        folderId: 'fld_calc',
        title: '泰勒中值定理展开点与余项选用原则',
        anchor: 'P.045',
        tags: ['泰勒公式', '高阶导数'],
        content:
          '当题干出现二阶及以上导数 f\'\'(ξ) 时，优先选用 {{泰勒公式}}：\n' +
          '• 求极限或判别极值时使用 {{皮亚诺余项 o((x-x0)^n)}}；\n' +
          '• 证明区间高阶导数不等式时使用 {{拉格朗日余项}}；若已知条件集中在两端点 a, b 而无极值点，常取展开点为 {{区间中点 x0 = (a+b)/2}}。',
        mastery: 0,
        updatedAt: now - 2800000
      },
      {
        id: 'clz_3',
        materialId: 'mat_os_video',
        folderId: 'fld_os',
        title: 'Belady 异常与页面置换堆栈类算法',
        anchor: 'EP08 · 24:15',
        tags: ['408统考', '操作系统'],
        content:
          '在虚拟存储页面置换算法中，唯一可能出现分配物理块数增多而缺页率反而上升（即 {{Belady 异常}}）的是 {{FIFO 先进先出}} 算法；而 {{OPT 与 LRU}} 属于堆栈类算法，绝不会发生该异常。工程实践中常采用 {{CLOCK 时钟}} 算法近似实现 LRU。',
        mastery: 2,
        updatedAt: now - 2400000
      },
      {
        id: 'clz_4',
        materialId: 'mat_os_video',
        folderId: 'fld_os',
        title: '快表 TLB 串行与并行有效访存时间 EAT',
        anchor: 'EP08 · 26:10',
        tags: ['408统考', 'EAT计算'],
        content:
          '设快表命中率为 α，查快表耗时 c，访主存耗时 m（不缺页）：\n' +
          '• 先查快表、未命中再查慢表（串行）：EAT = {{α(c + m) + (1 - α)(c + 2m)}}；\n' +
          '• 快表与主存页表同时查找（并行）：EAT = {{α(c + m) + (1 - α)·2m}}。',
        mastery: 0,
        updatedAt: now - 2000000
      },
      {
        id: 'clz_5',
        materialId: 'mat_la_img',
        folderId: 'fld_linalg',
        title: '实对称矩阵正定二次型充要判据（智能自动遮挡演示卡）',
        anchor: '第03张导图',
        tags: ['线性代数', '正定二次型'],
        content:
          '非齐次方程组有无穷多解充要条件：r(A) = r(A|b) = r < n，自由变量个数等于 n - r。\n' +
          '实对称二次型正定核心充要判据：全部特征值 λ_i > 0，或各阶顺序主子式 Δ_k > 0。\n' +
          '高频命题陷阱：行列式 |A| > 0 只是正定的必要非充分条件！',
        mastery: 1,
        updatedAt: now - 1500000
      }
    ],
    questions: [
      {
        id: 'q_1',
        materialId: 'mat_os_video',
        folderId: 'fld_os',
        type: 'single',
        anchor: 'EP08 · 24:15 随堂测',
        stem: '某虚拟存储系统为进程分配 3 个物理块（初始均为空），页面访问序列为 7, 0, 1, 2, 0, 3, 0, 4, 2, 3。若采用 LRU（最近最久未使用）页面置换算法，则产生的缺页中断总次数与页面置换次数分别为（ ）',
        stemImgAsset: '',
        stemImgMediaId: '',
        options: [
          'A. 7 次缺页，4 次置换',
          'B. 8 次缺页，5 次置换',
          'C. 8 次缺页，8 次置换',
          'D. 9 次缺页，6 次置换'
        ],
        answer: 'B',
        explanation:
          '逐步推演（详见本资料 EP08 板书截屏）：\n' +
          '前 3 次访问 7, 0, 1 发生 3 次缺页（直接装入空闲块，无置换）；\n' +
          '后续访问：2(换7)、0(命中!)、3(换1)、0(命中!)、4(换2)、2(换3)、3(换0)，共 5 次缺页置换。\n' +
          '合计：缺页中断 3 + 5 = 8 次，页面置换 5 次。故选 B。',
        isWrong: true,
        attempts: 1,
        lastChoice: 'A',
        updatedAt: now - 2200000
      },
      {
        id: 'q_2',
        materialId: 'mat_calc_pdf',
        folderId: 'fld_calc',
        type: 'single',
        anchor: 'P.043 例4.3',
        stem: '设函数 f(x) 在闭区间 [0, 1] 上连续，在开区间 (0, 1) 内可导，且 f(0) = 0。若要利用罗尔定理证明存在 ξ ∈ (0, 1) 使得 ξ·f\'(ξ) + 2f(ξ) = 0，还需补充条件 f(1) = 0 并构造辅助函数（ ）',
        stemImgAsset: '',
        stemImgMediaId: '',
        options: [
          'A. F(x) = x · f(x)',
          'B. F(x) = x^2 · f(x)',
          'C. F(x) = e^(2x) · f(x)',
          'D. F(x) = f(x) / x^2'
        ],
        answer: 'B',
        explanation:
          '套用中值定理辅助函数公式：待证式形如 x·f\'(x) + n·f(x) = 0（此处 n = 2），两边同乘 x^(2-1) = x 得 x^2·f\'(x) + 2x·f(x) = [x^2·f(x)]\' = 0。\n' +
          '令 F(x) = x^2·f(x)，由 F(0) = 0, F(1) = 1^2·f(1) = 0，在 [0,1] 上满足罗尔定理，即存在 ξ ∈ (0,1) 使 F\'(ξ) = ξ[ξ·f\'(ξ)+2f(ξ)] = 0，因 ξ≠0 故得证。',
        isWrong: false,
        attempts: 0,
        lastChoice: '',
        updatedAt: now - 1900000
      },
      {
        id: 'q_3',
        materialId: 'mat_la_img',
        folderId: 'fld_linalg',
        type: 'multiple',
        anchor: '第03张记忆卡',
        stem: '设 A 为 n 阶实对称矩阵，二次型 f(x) = x^T A x 正定的充分必要条件有（ ）',
        stemImgAsset: '',
        stemImgMediaId: '',
        options: [
          'A. A 的全部特征值 λ_i > 0 (i = 1, 2, ..., n)',
          'B. A 的各阶顺序主子式 Δ_k > 0 (k = 1, 2, ..., n)',
          'C. 行列式 |A| > 0 且迹 tr(A) > 0',
          'D. 存在 n 阶可逆矩阵 C，使得 A = C^T C'
        ],
        answer: 'ABD',
        explanation:
          'A、B、D 均为实对称矩阵正定的经典充要条件！\n' +
          'C 项错误（典型反例）：取 3 阶对角阵 A = diag(-1, -1, 5)，此时 |A| = 5 > 0 且 tr(A) = 3 > 0，但含有负特征值 -1，并非正定矩阵！',
        isWrong: false,
        attempts: 0,
        lastChoice: '',
        updatedAt: now - 1600000
      },
      {
        id: 'q_4',
        materialId: 'mat_math_paper',
        folderId: 'fld_papers',
        type: 'subjective',
        anchor: '2025数一真题 P.006 第18题',
        stem: '【真题看图证明大题 · 12分】请仔细阅读下方真题扫描切片（点击图片可放大漫游），先在草稿框独立写出两问的辅助函数与中值定理调用链条，再展开核对满分步骤：',
        stemImgAsset: 'assets/exam-stem-math.png',
        stemImgMediaId: '',
        options: [],
        answer: '见下方分步严格证明（第Ⅰ问：积分中值定理；第Ⅱ问：两次罗尔定理）',
        explanation:
          '【满分规范证明步骤】\n' +
          '（Ⅰ）令辅助函数 g(x) = f(x) - x，则 g(x) 在 [0, 1] 上具有二阶连续导数，且 g(0) = f(0) - 0 = 0，g(1) = f(1) - 1 = 0。\n' +
          '计算定积分：∫[0→1] g(x)dx = ∫[0→1] f(x)dx - ∫[0→1] x dx = 1/2 - 1/2 = 0。\n' +
          '由开区间形式（或闭区间推广）定积分中值定理：若 g(x) 在 (0,1) 内恒正或恒负，由于 g(x) 连续且不恒为零，积分必不为 0，矛盾！（或对 G(x)=∫[0→x]g(t)dt，G(0)=G(1)=0，但注意题目要证 ξ∈(0,1)，严格写法：由积分中值定理存在 ξ∈(0,1) 使 g(ξ) = ∫[0→1] g(x)dx / (1-0) = 0），即 f(ξ) = ξ。\n\n' +
          '（Ⅱ）由（Ⅰ）知存在 ξ ∈ (0, 1)，使得 g(0) = g(ξ) = g(1) = 0。\n' +
          '分别在闭区间 [0, ξ] 与 [ξ, 1] 上对 g(x) 应用罗尔定理：\n' +
          '存在 ξ_1 ∈ (0, ξ) 及 ξ_2 ∈ (ξ, 1)（显然 0 < ξ_1 < ξ_2 < 1），使得 g\'(ξ_1) = 0，g\'(ξ_2) = 0。\n' +
          '再在闭区间 [ξ_1, ξ_2] 上对一阶导函数 g\'(x) 应用罗尔定理：\n' +
          '存在 η ∈ (ξ_1, ξ_2) ⊂ (0, 1)，使得 g\'\'(η) = 0。因 g\'\'(x) = f\'\'(x)，故 f\'\'(η) = 0，证毕！',
        isWrong: true,
        attempts: 1,
        lastChoice: '',
        updatedAt: now - 1200000
      }
    ]
  };
};
