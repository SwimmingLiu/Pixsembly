# Pixsembly V2 技术方案第二轮评审

日期：2026-08-18  
范围：复杂视觉页面技术方案、完整 Skill 技术实施方案，以及其对应的本地校验代码  
结论：资料边界已经比上一轮完整。以下问题曾经阻止相关结果被描述为完成，当前工作区已按处理要求补上代码、测试和文档；真实 3D 渲染器、固定浏览器和生产服务仍未提供，因此相关结果仍不能写成生产完成。

## 评审发现

### P1：字体验收没有确认字体已经实际加载（已修复）

位置：

- [frontend.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/frontend.py:674)
- [browser-driver.mjs](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/browser-driver.mjs:239)
- [2026-08-18-pixsembly-v2-complete-skills-technical-plan.zh-CN.md](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-18-pixsembly-v2-complete-skills-technical-plan.zh-CN.md:146)

评审时，适配器会生成 `@font-face`，但浏览器驱动没有在截图和字形比较前确认声明字体完成加载。当前工作区已增加字体加载等待、`status !== "loaded"` 的失败处理，以及字体文件校验值和加载结果到证据的绑定；CSS 中出现字体名称仍不单独构成字形证据。

处理要求：为每个声明字体保存项目内路径、SHA-256、可访问 URL、家族、字重和样式；页面进入验收后等待对应 `FontFace` 全部为 `loaded`，再采样截图和字形；任何字体加载失败、缺少声明字体或采样时仍为后备字体，都只能记录为失败或未执行。字形比较结果要绑定字体文件校验值和采样时机。

### P1：动态用例不能自动覆盖实体状态和时间轴（已修复）

位置：

- [cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:107)
- [2026-08-18-pixsembly-v2-complete-skills-technical-plan.zh-CN.md](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-18-pixsembly-v2-complete-skills-technical-plan.zh-CN.md:159)

评审时，`expand_cases()` 主要读取页面清单和独立验收记录。当前工作区已从结构化场景、实体和时间轴记录自动建立实体状态、时间轴目标、五个采样点、资源失败、WebGL 不可用、上下文丢失、页面隐藏、路由离开和释放检查，并把生成结果绑定到记录校验值。

这会产生输入和验收之间的覆盖缺口：实体表说存在的状态不一定有检查，时间轴说存在的目标也不一定有采样。处理要求二选一：

1. `build-cases` 读取场景、实体和时间轴记录，按实际状态、目标和时间点生成用例，并将生成结果绑定到这些记录的校验值；
2. 保留人工验收记录作为唯一来源，但在构建用例时强制检查它已经逐项列出实体状态、时间轴采样点和资源失败路径，不再声称系统会自动覆盖。

在完成其中一种实现前，复杂页面的动态验收不能作为完整覆盖。

### P2：场景渲染器回执绑定了场景的实际依赖（已修复）

位置：

- [experience_records.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/experience_records.py:609)
- [2026-08-18-pixsembly-v2-complete-skills-technical-plan.zh-CN.md](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-18-pixsembly-v2-complete-skills-technical-plan.zh-CN.md:193)

当前校验从场景实体、实体状态、时间轴目标、模型材质和动画、字体及降级路径计算实际依赖集合；未被当前场景使用的素材不会进入回执，回执同时保存每项依赖的来源、路径和校验值。

处理要求：从场景实体、实体当前状态、时间轴目标、模型材质和动画片段、字体以及已登记的降级路径计算实际依赖集合；回执只允许包含这组依赖，并保存依赖来源和校验值。场景输入、载荷和依赖集合必须共同绑定到同一 `execution_id`。

### P2：非根实体的世界变换已经做数值关系校验（已修复）

位置：

- [experience_records.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/experience_records.py:297)
- [references/complex-scene-records.md](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/references/complex-scene-records.md:33)

当前校验会按固定的旋转单位、矩阵乘法方向和 `transform_order`，根据父节点世界变换与子节点局部变换重新计算非根实体的世界变换，并按数值容差比较位置、旋转和缩放；根实体仍要求局部变换等于世界变换。

处理要求：先固定旋转单位、矩阵乘法方向和 `translate`、`rotate`、`scale` 的组合规则，再对每个非根实体重新计算世界变换，并按记录的数值容差比较位置、旋转和缩放。另一种可接受的做法是只保存局部变换，由运行时生成世界变换并保存生成证明；不能把未经计算的世界坐标当作事实。

### P2：模型字段齐全不等于模型内容与记录一致（已修复资料校验边界）

位置：

- [assets.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/assets.py:300)
- [2026-08-18-pixsembly-v2-complex-visual-technical-plan.zh-CN.md](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/specs/2026-08-18-pixsembly-v2-complex-visual-technical-plan.zh-CN.md:130)

当前本地校验会解析有 JSON 内容的 GLB/GLTF，重新读取顶点数、三角形数、包围范围、材质、纹理、骨骼和动画摘要，并与 `model_spec` 比较。只有模型头或无法取得完整摘要的文件只返回 `registered_only`；模型资料校验通过仍不等于浏览器中的 3D 运行已经完成。

处理要求：由固定版本的模型检查工具解析实际模型，输出几何、材质、纹理、骨骼和动画摘要，并把摘要校验值写入处理步骤或受信任渲染器回执。没有解析结果时，保持“素材已登记”或 `runtime_unavailable`，不要把它写成 3D 运行通过。

## 已经成立的边界

以下规则已在方案或现有校验中表达，后续修改应保持一致：

- 单张设计稿只代表一个观察时刻，不能推出动作中间帧、背面、碰撞范围、字体文件、交互热区或时间轴。
- 透明状态图片和序列帧必须使用统一画布尺寸和锚点，并逐帧检查透明边缘。
- 三视图必须拥有共同的画布、投影、比例、锚点和姿态条件；缺少这些条件时不能作为完整 3D 输入。
- 视觉范围、交互热区和碰撞范围分开记录，热区不能从位图边界推断。
- 时间轴必须固定时钟、随机种子、状态转移、循环、打断和 `reduced-motion` 结果，并采样 `start`、`trigger`、`mid`、`end` 和 `reduced_motion`。
- 资料、运行结果和交付清单使用项目内文件、版本和 SHA-256 互相绑定；缺少真实渲染器或真实浏览器证据时，保持未完成或 `runtime_unavailable`。

## 结论

复杂页面的验收要在固定输入、固定环境和固定时间点下重复观察状态变化。设计稿、素材字段和单张截图分别只能证明其中一部分。在五项校验完成前，3D、动态状态和字形相关结果只能写为资料已登记、候选生成或未执行，不能写为完整交付。
