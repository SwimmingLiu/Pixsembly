# Pixsembly V2 复杂视觉页面执行与验收评审

日期：2026-08-19  
范围：[产品与系统方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/specs/2026-08-15-pixsembly-v2-product-and-architecture.zh-CN.md)、[业务词汇](/Users/swimmingliu/data/github-proj/Pixsembly/CONTEXT.md)、[ADR 0001](/Users/swimmingliu/data/github-proj/Pixsembly/docs/adr/0001-experience-spec-is-authoritative.md)、[复杂视觉页面方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/specs/2026-08-18-pixsembly-v2-complex-visual-technical-plan.zh-CN.md)、[执行与交付方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-execution-and-delivery-plan.zh-CN.md)，以及当前 `skills/pixsembly` 的实现、Schema 和测试。

## 结论

补充的五项内容都应该进入方案。它们分别解决了动态素材、设计信息、视觉数值、场景定位和验收证据的问题。现有文档已经覆盖了这些对象的大部分字段，也已经把状态矩阵、场景记录、实体表、测量记录、时间轴和失败路径连接起来。

但是，资料齐全不等于页面已经可以执行。复杂视觉页面的交付对象不是一张设计稿，也不是一个模型文件，而是在固定输入、固定环境和固定时间下能够重复观察的页面状态。可以把它写成：

```text
页面结果 = f(设计、素材、实体状态、事件、数据、时间、视口、设备能力、运行环境)
```

要判断方案是否成立，必须分别回答三件事：输入是否完整，动作是否真的执行，证据是否能够证明结果来自这次输入。当前实现的主要缺口集中在后两项，因此还不能把真实 3D、Rive、Lottie 或复杂外部场景写成已经完成。

本报告的严重问题章节保留修改前的审计依据。当前实现已经把外部场景放回浏览器用例的同一编号链，并在响应和输出复制后生成场景证据绑定；交付检查会重新读取请求和响应，验证动作、输出和收据。真实渲染器、固定浏览器和生产签名服务仍未在当前环境提供，因此这部分只能验证协议和拒绝路径，不能写成 3D 已运行。

## 需要先处理的问题

### P0：外部渲染路径没有执行完整用例

位置：[workflow.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/workflow.py:681)、[workflow.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/workflow.py:871)、[scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:647)。

带有 `scene_id` 的外部场景用例会绕过 `BrowserRunner`，只把 `scene_seek` 采样点转换为固定的 `prepare`、`load`、`ready`、`state`、`seek`、`capture`、`teardown` 请求。用例中的状态转移、键盘、路由、页面隐藏、资源失败、上下文丢失、`reduced_motion` 和视口条件没有完整投影到请求，也没有由浏览器执行。

外部渲染器返回 `passed` 后，工作流会把原用例步骤写进结果，但这些步骤并没有实际发生。这样会出现“场景画面通过，但页面行为没有运行”的结果，失败用例也可能被普通场景画面掩盖。

修改时应当让每个外部场景用例生成完整的动作序列，并逐项绑定状态、失败注入、生命周期、视口、DPR、固定数据和动效偏好。页面路由、DOM、键盘、焦点和无障碍仍必须由浏览器执行；场景渲染结果只能作为其中一部分证据。动作无法执行时必须写 `not_run`，不能把未执行的步骤写入通过结果。

### P0：外部渲染证据不能进入交付检查

位置：[workflow.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/workflow.py:617)、[delivery.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/delivery.py:724)。

`_copy_renderer_evidence()` 会把外部响应和输出文件标记为 `scene_renderer`。交付检查对非截图 JSON 要求它至少包含当前用例的 `case_id`、`status`、`criteria_sha256`、`execution`、`steps` 和 `evidence`。原始渲染响应没有这套浏览器证据结构，因此外部渲染即使响应签名正确，也不能稳定进入 `check` 和 `complete`。

应当生成专门的场景运行证据封装，明确绑定当前用例、执行编号、运行编号、标准摘要、动作结果、响应摘要、签名收据和输出文件。截图输出要标记为 `screenshot`，重新检查 PNG、尺寸和视觉比较记录；运行响应本身要作为结构化场景证据，不能伪装成浏览器结果。应增加真实外部渲染器从 `run-cases` 到 `check`、`complete` 的端到端测试。

### P1：运行结果仍然会改变场景输入摘要

位置：[scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:538)。

当前 `scene_input_sha256` 只从 `scene` 中移除 `performance_observation`，但 `payload["scene"]` 和外部请求的 `input.scene` 仍包含完整场景记录。于是性能运行结果会改变 `scene_payload_sha256` 和外部请求内容，导致“输入”和“运行结果”没有真正分开；同一场景只改变上一次运行结果，也可能被当作新的渲染输入。

应定义一个版本化的场景输入投影，递归排除性能观测、运行记录、签名和证据路径，并使用这份投影同时构建场景载荷、外部请求和摘要。需要增加反向测试：只改变运行输出时，输入摘要必须保持不变；改变实体、素材、字体、时间轴或场景参数时，摘要必须改变。

### P1：签名收据没有绑定动作和输出内容

位置：[scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:687)、[scene-render-request.schema.json](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/schemas/scene-render-request.schema.json:46)、[receipt_crypto.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/receipt_crypto.py:570)。

请求中的输出 `sha256` 不是必填，生成请求时也没有为每个输出预先绑定摘要。签名收据目前绑定项目、执行、场景、输入和性能字段，但没有绑定动作列表、动作观察结果、输出清单和输出摘要。只要输入和基本身份不变，同一收据就可能被配合另一组动作观察或另一份输出文件使用。

应让每个输出在请求中带有预期校验值，响应逐项匹配路径、角色、类型和实际内容摘要。签名正文还要包含动作列表摘要和输出清单摘要，验证顺序固定为：请求、动作、输出、收据和时间有效期。缺少任一绑定时，结果只能是 `failed` 或 `not_run`。

### P1：生命周期记录没有覆盖正常动作，页面隐藏状态名称也不一致

位置：[scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:1116)、[scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scene_renderer.py:1147)、[browser-driver.mjs](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/browser-driver.mjs:825)。

当前 `recordLifecycle()` 只在页面隐藏、路由离开和释放时调用，正常的 `prepare`、`load`、`ready`、`state`、`seek`、`capture`、`teardown` 没有前后快照。`stable` 直接复用动作后的快照，也没有等待微任务、动画帧、计时器和资源释放稳定。监听器和计时器的数字仍可能是页面全局数字，不能证明当前场景已经释放自己的资源。

另外，渲染器写入的页面隐藏事件是 `page_hidden`，失败断言却把生命周期状态判断为 `hidden`。页面隐藏用例因此可能在事件已经触发时仍判断为未暂停。

应为每个生命周期动作保存动作前、动作后和稳定等待后的快照，并写明快照作用范围、来源和完整性。统一页面隐藏事件名称；浏览器插桩负责页面监听器、计时器和动画帧，渲染器负责图片、缓冲区、纹理和画布，二者分别记录后再比较释放条件。

### P1：2D 场景也会生成不适用的上下文丢失用例

位置：[cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:950)、[browser-driver.mjs](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/browser-driver.mjs:914)、[delivery.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/delivery.py:1647)。

用例生成会为所有复杂场景生成 `context_loss`。内置 `canvas_2d` 渲染器没有 WebGL 上下文，也不支持这个失败注入；浏览器驱动会返回 `not_run`。但交付检查不允许复杂业务用例直接使用 `not_applicable`，上下文丢失也不在可豁免类型中。

应按页面的 `render_mode` 和渲染器能力生成适用的失败路径。`canvas_2d` 不生成 WebGL 上下文丢失用例；`webgl_3d`、`mixed` 以及声明支持 WebGL 的外部渲染器必须执行丢失、恢复和重新绘制协议。没有能力声明时应在资料检查阶段停止，而不是等到交付时生成必然失败的用例。

### P1：外部性能用例没有形成交付要求的性能观察

位置：[workflow.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/workflow.py:681)、[workflow.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/workflow.py:909)、[delivery.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/delivery.py:910)。

外部场景路径没有调用浏览器性能采样，也没有把渲染器收据中的六项指标转换为结果中的 `performance_observation`。因此外部渲染器即使返回 `passed`，交付检查仍可能因为没有性能观察而拒绝；如果把响应原样当作性能证据，又缺少采样窗口、帧样本和指标来源。

方案需要明确性能测量主体。若由外部渲染器测量，就把采样窗口、帧数、帧样本、指标、场景输入和签名收据封装成与浏览器结果等价的结构化观察；若要求浏览器测量，就不能让外部场景完全绕过浏览器页面。

### P2：安装后的 Skill 文档仍引用仓库外文件

位置：[SKILL.md](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/SKILL.md:42)、[build_skill_bundle.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/build_skill_bundle.py:60)。

打包脚本只复制 `skills/pixsembly/`，安装后的 `SKILL.md` 却仍链接到 `../../docs/superpowers/...`。在临时安装目录中这些文件不存在，和安装包不依赖仓库相对路径的要求不一致。

应把 Skill 需要阅读的方案复制到包内 `references/`，或删除仓库外链接并改为包内说明。安装测试需要逐个解析 Markdown 相对链接，并在临时目录运行入口和 CLI。

## 五项补充内容的落地方式

### 1. 把静态素材用于动态场景

这个判断合理，但“补几张图”还不够。动态实体的最小输入不是图片集合，而是状态、状态转移和每个状态的运行素材。每个状态至少要说明：初始画面、进入事件、离开事件、可被什么动作打断、打断后回到哪里、循环方式、结束状态、透明边缘、统一画布、锚点、帧率或时间轴，以及失败时使用的替代素材。

对于序列帧，所有帧要使用同一画布尺寸、DPR、基准点和透明处理方式。否则角色会在播放时抖动、缩放变化或出现边缘色块。应同时保存序列帧的源文件、处理工具、处理参数、帧顺序、每帧时长和最终文件校验值。

对于 Rive、Lottie 和其他状态机动画，需要保存运行时版本、入口、状态机名称、输入名称、状态映射、降级画面和依赖文件校验值。对于 3D 模型，正面、侧面和背面参考只是最低要求，还需要中性姿态、统一比例、原点、上方向、前方向、单位、坐标方向、包围范围、材质和纹理颜色空间、骨骼绑定姿势、动画片段和导出工具版本。模型文件本身还要重新解析缓冲区、访问器、材质、纹理和动画，不能只检查文件头或文件名。

因此，单张模型生图只能作为某个状态的视觉参考。没有透明状态素材、补充视图、可编辑源文件或明确的程序化规则时，只能交付静态层，不能把角色循环或 3D 状态写成已完成。

### 2. 设计总说明和页面设计稿

设计总说明应该保留。它回答“系统有哪些页面、每页需要确认什么”，页面说明回答“如何进入、操作后怎样变化”，设计稿回答“在指定条件下画面长什么样”。三者不能互相替代。

设计总说明至少要为每个页面固定 `page_id` 和 `requirement_id`，列出入口、目标视口、参考图、所有状态、交互触发与结果、焦点、键盘、路由、数据条件、动效、失败画面和验收入口。交互示例要能落到一个可重复的操作前、触发中和操作后状态，不能只写“支持 hover”或“点击后弹窗”。

设计稿中的文字、渐变、阴影和毛玻璃只说明目标外观，不能直接成为实现参数。结构化记录必须保存实际数值、来源和容差；图片与结构化记录不一致时要暂停实现并处理差异，不能由前端自行选择其中一份。

### 3. 程序化视觉测量

吸管、标尺和图像分析工具适合提取颜色、渐变端点、阴影范围、圆角和模糊的初始数值，但模型生图中的文字、边缘和半透明效果可能已经发生采样或压缩，不能把单次读数当作真实 CSS 参数。

每条测量应保存输入图校验值、采样区域、像素比例、颜色空间、工具和版本、读数、单位换算、置信度、人工复核结果、允许差异和证据文件。字体还要保存实际字体文件、字重、样式、文件校验值和替代依据。浏览器在字体加载完成后，要读取目标元素实际的 `font-family`、`font-size`、`font-weight`、`line-height` 和 `letter-spacing`，再与测量记录比较。

测量服务与本地工具的事实边界要分开。`fixed_tool` 只能说明某个本地工具被登记，不能证明独立环境已经执行；生产验收需要带运行记录的测量服务，`reference_only` 只能作为人工参考，不能直接让页面通过一比一验收。

### 4. 实体锚点表

实体锚点表适合作为设计资料和运行场景之间的执行输入，但不应成为另一套无法追溯的页面真相。每个实体应有稳定的 `entity_id`，并引用所属页面、父实体、参考画布坐标、局部变换、世界变换、变换顺序、锚点、Z 层、素材 key、数据绑定、初始状态、状态列表、时间轴目标、视觉范围、交互热区、碰撞范围、交互方向、可访问名称和调试定位器。

视觉范围、交互热区和碰撞范围必须分开。热区不能由图片边界自动生成；碰撞还要说明坐标空间、形状、边界、图层遮罩和响应方式。父子变换需要能由父节点和子节点重新计算，根实体的局部和世界变换要一致，不能只保存最后一个屏幕坐标。

实体锚点表的版本和校验值要进入场景输入、用例和运行证据。页面、实体、状态、时间轴、素材和测量记录必须属于同一个设计版本；只改变未使用的素材，不应让当前页面的输入摘要变化。

### 5. 一比一验收口径

一比一不是只比较一张截图，而是比较同一输入下的可观察状态。验收至少要固定：浏览器和版本、页面副本、视口、DPR、操作系统、字体文件、语言、时区、主题、颜色空间、数据、时间、随机数、设备能力和 `prefers-reduced-motion`。

验收内容可以分为四组：

| 组别 | 必须观察的内容 |
| --- | --- |
| 画面 | 字形、字号、字重、行高、字距、排版、颜色、渐变、模糊、阴影、圆角、图片位置、透明边缘和层级 |
| 交互 | hover、按下、选中、禁用、加载、空数据、失败、弹窗、角标、toast、焦点、键盘、触摸、拖拽、热区、路由和取消 |
| 动态 | 触发前、开始、关键帧、过渡中、循环边界、结束、打断、恢复、页面隐藏、路由离开、`reduced_motion` 和降级画面 |
| 运行 | 首帧就绪、帧时间、帧率、绘制调用、纹理尺寸、纹理内存、资源释放、无障碍树、控制台错误和网络限制 |

每个比较点都要绑定参考图或结构化目标、实际截图或状态、比较区域、硬性区域、阈值、允许差异比例、差异图和输入校验值。抗锯齿、字体渲染和浏览器差异需要用数值规则处理，不能用“看起来差不多”代替；没有参考图的中间时间点可以做轨道值和状态检查，但不能写成完整的像素通过。

## 还需要补充的内容

### 固定运行环境

复杂场景对浏览器、GPU、DPR、窗口尺寸、系统字号、字体回退、语言、时区、主题、网络、随机数和时间都敏感。`criteria.json` 需要记录这些条件及已执行、排除、未执行的组合。数据和时间要有固定夹具；无法固定的第三方内容必须明确隔离，不能进入一比一比较。

### 状态、事件和数据顺序

页面状态、数据状态、实体状态、相机状态和绘制状态需要分别记录更新顺序、优先级、互斥关系和恢复方式。事件要记录来源、目标、坐标空间、默认行为、指针捕获、焦点前后状态、取消条件和最终状态。动画文件或组件内部的隐藏状态不能成为唯一规则，否则无法重放和定位问题。

### 响应式和相机策略

需要明确参考画布到 CSS 像素、设备像素和世界坐标的换算，以及横竖屏、安全区域、最小和最大尺寸、断点、文字变长、字体回退和溢出处理。3D 页面还要说明窗口变化时相机是保持构图、改变视角、裁剪内容还是降级；相机规则应和实体锚点表使用同一个坐标约定。

### 故障、恢复和资源释放

资源加载失败、字体失败、WebGL 不可用、上下文丢失、页面隐藏、路由离开、重新进入和重复初始化都要记录用户看到的状态、重试方式、恢复条件、缓存失效和清理结果。没有恢复证据时，不能用正常画面通过结果覆盖失败路径。

### 性能和容量边界

性能预算不能只写一个目标帧率。还要固定首帧就绪上限、帧时间统计方法、采样窗口、最少帧数、绘制调用、最大纹理尺寸、纹理内存、模型面数、动画骨骼数、并发动画数量和低端设备降级规则。指标必须来自浏览器或场景渲染器的真实观察，页面自行写入的数字只能用于调试。

### 素材、字体和模型的来源

动态素材、模型、字体、纹理和运行时依赖需要记录来源、许可证或使用权限、处理工具、处理参数、版本和校验值。构建过程要保留中间产物和转换日志；只保留最终 GLB 或压缩后的纹理，后续无法解释比例、材质和动画为何发生变化。

### 证据和版本失效

每条结果都要绑定 `project_id`、`revision`、`execution_id`、`run_id`、页面或场景、状态、视口、DPR、浏览器、字体、输入摘要和证据文件。页面、设计稿、实体锚点表、素材、字体、模型、时间轴、渲染器或验收标准发生变化时，受影响结果必须过期；旧结果只能保留作历史记录，不能继续参加完成判断。

## 建议的修改顺序

1. 先修复外部场景进入工作流、完整动作投影和场景证据封装；在这一步完成前，3D 页面保持 `not_run` 或 `runtime_unavailable`。
2. 再统一场景输入投影、输出校验、动作摘要和签名收据绑定，增加输入不变性、动作顺序和输出替换测试。
3. 按渲染能力生成失败路径，补齐生命周期前后快照、稳定等待、页面隐藏名称和性能观察。
4. 把实体锚点表、状态矩阵、时间轴采样点和设计总说明的引用关系接入 `complex_input_sha256`，并补充长文案、窄视口、DPR、字体回退和 `reduced_motion` 的验收组合。
5. 最后补齐真实浏览器、真实 3D/Rive/Lottie 渲染器、测量服务和安装包独立运行证据，再判断页面是否达到 `dynamic_2d_ready` 或 `3d_ready`。

## 评审结论

方案的资料模型和验收方向合理，用户补充的五项内容不需要另起一套系统。应当把它们作为设计版本的必需输入，并通过实体锚点表、状态矩阵、时间轴、测量记录和场景运行记录进入同一条执行链。

当前不能接受的地方是：外部渲染器的动作语义、性能数据、生命周期和输出证据还没有与浏览器用例和交付检查完全对齐。修复这些执行问题之前，文档可以作为实施依据，但不能把“字段已经存在”“测试替身通过”或“模型文件已登记”写成真实 3D 页面已经完成。

本轮本地测试和语法检查只用于确认现有规则代码没有被本报告修改破坏；它们不能代替固定浏览器、真实渲染器、生产测量服务或签名运行记录。

## 本轮复查

安装包中的 `SKILL.md` 已改为只引用包内的 `references/` 文件，不再依赖仓库外的方案路径。安装测试会解析包内 Markdown 的本地链接；当前打包结果通过自包含检查。

本轮验证通过 352 个测试、Python 编译、Node.js 语法检查、安装测试和差异检查。相关中文文档经过 `oil-tone` 检查，没有确定性失败。

这些结果只说明规则实现和包结构可以复核，不表示当前环境已经取得真实 WebGL、Rive、Lottie、固定浏览器、GPU、生产测量服务或签名渲染服务的运行证据。没有这些证据时，页面仍只能标记为已取得的静态或 2D 层级，3D 层级保持 `not_run` 或 `runtime_unavailable`。
