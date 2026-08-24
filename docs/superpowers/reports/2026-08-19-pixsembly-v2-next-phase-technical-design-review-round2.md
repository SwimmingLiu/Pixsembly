日期：2026-08-19  
范围：[下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md)、[产品与系统方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/specs/2026-08-15-pixsembly-v2-product-and-architecture.zh-CN.md)、[业务词汇](/Users/swimmingliu/data/github-proj/Pixsembly/CONTEXT.md)、[ADR 0001](/Users/swimmingliu/data/github-proj/Pixsembly/docs/adr/0001-experience-spec-is-authoritative.md)、当前 `skills/pixsembly` 实现、Schema 和测试。  
评审方式：从输入、执行、观察、比较和完成判定五个环节核对文档与代码，只把当前工作区能够证明的行为记为已实现。

## 结论

用户补充的五类内容都应该进入方案，而且当前产品方案、ADR、业务词汇和 Skill 说明已经覆盖了主要概念：动态实体需要状态素材和补充视图，设计总说明需要覆盖页面与交互，视觉测量需要保留方法和证据，实体表需要记录坐标与交互范围，一比一验收需要固定环境并检查状态和时间轴。这些判断合理。

当前实现仍不足以交付真实 3D、Rive、Lottie 或其他复杂外部场景。主要问题不在记录数量，而在执行和证据：外部渲染器请求没有进入工作流；响应校验可以接受未签名且动作失败的 `passed`；资源释放数字来自页面脚本自报；时间轴没有生成方案要求的全部采样点；页面层级状态只写在文档里，没有参与完成计算。

因此，当前 Skills 可以支持复杂页面资料整理、关系校验、用例生成和受限 `canvas_2d` 检查，不能支持真实 3D 页面从生成到验收的完整业务目标。方案可以作为后续修改依据，但不能把新增 Schema 或测试样例表述为外部渲染能力已经可用。

## 严重问题

### P0：外部渲染器协议没有进入执行工作流

位置：

- [scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:576)
- [frontend.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/frontend.py:149)
- [test_scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/tests/test_scene_renderer.py:115)

`build_external_renderer_request()` 和 `validate_external_renderer_response()` 已经能够构造和检查协议对象，但它们只被单元测试直接调用。`run-cases`、浏览器会话、工作流和交付检查都没有调用这两个函数。前端生成在发现外部渲染器后仍直接返回 `runtime_unavailable`。

这意味着当前代码只能证明请求和响应的 JSON 形式可以通过 Schema，不能把 WebGL、Rive、Lottie 或其他外部渲染器交给隔离执行程序，也不能取得真实截图、状态、性能数据和运行记录。对于复杂 3D 页面，这是执行链缺失，不是文档缺少说明。

必须修改：实现一个真实的外部渲染执行适配器。适配器需要接收当前用例和场景输入，创建请求文件，交给受信的隔离执行程序或渲染服务，保存响应及输出文件，并把结果接入 `run-cases`、浏览器检查和 `check`。超时、取消、重试、网络限制和签名验证都要在这条路径中实际执行。

### P1：外部渲染响应可以把失败动作写成整体通过

位置：

- [scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:678)
- [scene-render-response.schema.json](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/schemas/scene-render-response.schema.json:10)
- [test_scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/tests/test_scene_renderer.py:149)
- [receipt_crypto.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/receipt_crypto.py:575)

响应校验在顶层状态为 `passed` 时只比较动作编号集合，没有逐项比较请求和响应中的动作名称，也没有要求每个动作的状态都是 `passed`。响应可以保留相同编号，把 `capture` 改成其他动作，或者把某个动作标记为 `failed`，顶层仍可能通过。

校验函数只要求 `receipt` 是对象并比较六个普通字段，没有调用已经存在的场景运行记录签名验证。当前测试使用不含 `source`、摘要、签名、签发时间和有效期的最小对象，也被当作成功响应。这样无法证明运行记录来自受信服务，也无法防止旧记录被重新使用。

请求还固定写入空的 `allowed_files`，但动作序列可以包含 `capture`。外部渲染器只要返回截图文件，就会被响应校验当作未授权输出；不返回截图又无法完成视觉验收。

必须修改：逐序号比较动作名称，整体 `passed` 时要求全部动作均为 `passed`；调用生产运行记录的签名和有效期校验；绑定请求摘要、服务实例、输出清单和每个输出文件的 SHA-256；为每个 `capture` 动作预先分配包含 `case_id` 和采样点的唯一输出路径。

### P1：生命周期观察来自页面自报，不能证明资源已经释放

位置：

- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:105)
- [scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:915)
- [browser-driver.mjs](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/browser-driver.mjs:700)
- [browser_runner.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/browser_runner.py:947)

方案要求监听器和计时器由应用脚本运行前安装的浏览器插桩统计。当前 `browser-driver.mjs` 没有在页面脚本之前包装 `addEventListener`、`removeEventListener`、`setTimeout`、`setInterval` 和 `requestAnimationFrame`。参考渲染器自行生成 `lifecycleSnapshot()`，监听器固定报告为 0 或 3，计时器固定报告为 0 或 1。

`recordLifecycle()` 把 `stable` 直接设为 `after`，没有等待微任务、动画帧、计时器或资源释放稳定。浏览器检查只验证字段齐全、数值非负和 `complete: true`，没有验证数据是否真的来自浏览器插桩。页面只要按 Schema 自报数字，就可能通过资源释放检查。

必须修改：在应用脚本执行前安装受控插桩，给监听器、计时器和动画帧分配编号并记录创建与释放；生命周期动作后等待规定的空闲窗口，再取得稳定快照；渲染器负责纹理、缓冲区和 GPU 资源，浏览器负责交叉检查。来源不完整时保持 `not_run`，不能由页面把 `complete` 自行写成 `true`。

### P1：时间轴只检查五个固定名称，没有落实全部变化点

位置：

- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:71)
- [timeline.schema.json](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/schemas/timeline.schema.json:46)
- [cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:482)
- [delivery.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/delivery.py:883)

方案要求合并全部关键帧、循环边界、离散变化前后、打断点和取消点。实现只为 `start`、`trigger`、`mid`、`end` 生成普通时间轴步骤，并为 `reduced_motion` 生成单独用例。`sample_points_ms` 中的额外时间没有生成步骤；关键帧时间只进入 `keyframe_ids`，没有进入采样动作。

`sample_visuals` 只允许五个固定键，因此也无法给其他关键帧或循环边界绑定参考图。交付检查固定要求普通动效只有四个点，`reduced_motion` 只有一个点，与方案中的“完整路径”不一致。

必须修改：把采样点改成带稳定 `sample_id` 的数组，每项至少包含 `at_ms`、类型、执行环境和可选参考图；生成用例时合并关键帧、循环边界、离散变化前后、打断和取消点；`reduced_motion` 使用独立环境执行同一条完整路径。没有参考图的点检查轨道值和不变量，有参考图的点再执行视觉比较。

### P1：状态截图在不同浏览器和视口之间使用同一个文件

位置：

- [cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:340)
- [cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:449)
- [cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:691)

`add_case()` 会展开浏览器、视口和固定数据的组合。状态截图路径只包含 `entity_id` 和 `state_id`，不同环境生成的用例会写入同一个截图和差异图。后执行的用例可能覆盖前一个用例的文件，使早期结果的校验值失效，也无法保留完整矩阵的独立证据。

时间轴视觉用例已经使用包含 `case_id` 的路径模板，状态用例应采用相同规则。

必须修改：状态截图和差异图都通过路径模板加入 `case_id`，并增加浏览器、视口、DPR 和固定数据组合下路径唯一的测试。

### P1：性能字段的含义在方案、渲染器和签名校验之间不一致

位置：

- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:130)
- [scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:1214)
- [receipt_crypto.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/receipt_crypto.py:601)

方案规定 `frame_ms` 是固定窗口内的 P95。参考渲染器把平均帧间隔写入 `frame_ms`，另行返回 `frame_ms_p95`。生产运行记录校验又要求性能对象的键必须恰好等于六项指标，因此带有 `frame_ms_p95` 的记录会被拒绝。

渲染器还没有实现方案规定的预热 500 ms、连续采样 1,000 ms 和至少 30 帧条件，`draw_calls` 使用累计值，也不是同一窗口内的最大值。当前性能数字不能与方案阈值直接比较。

必须修改：只保留一个明确含义的 `frame_ms`，按方案计算 P95；在同一个采样窗口内计算六项指标；记录预热、窗口、帧数和环境；不满足采样条件时返回 `not_run`。Schema、浏览器结果、签名正文和测试必须使用相同字段集合。

### P1：页面交付层级没有 Schema、计算函数和完成检查

位置：

- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:139)
- [业务词汇](/Users/swimmingliu/data/github-proj/Pixsembly/CONTEXT.md:233)
- [delivery.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/delivery.py:1406)

`static_ready`、`2d_ready`、`dynamic_2d_ready` 和 `3d_ready` 已写入方案和业务词汇，但没有出现在页面报告 Schema、计算函数或交付检查中。当前完成检查仍以所有必需用例通过、最终报告布尔字段为真作为主要条件，不能证明每个页面已经达到页面清单要求的最高层级。

这会让“部分 2D 结果可以交付，但不能代替 3D 完成”的规则停留在文字中。代码没有一个可重算的页面级结果来执行这条规则。

必须修改：新增页面交付结果 Schema。结果至少记录页面要求的层级、实际取得的层级、使用的渲染方式、素材状态、必需用例、外部运行记录和未完成原因。`check` 必须根据当前文件重新计算，项目 `complete` 只能在每个必需页面达到要求层级时产生。

## 一般问题

### P2：参考图编号允许多种字段匹配，可能选中错误图片

位置：[cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:273)、[delivery.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/delivery.py:564)

`sample_visuals` 可以使用参考图的 `id`、`prototype_id`、`page_id` 或路径，解析时选择第一个匹配项。同一页面存在多个状态图或时间点参考图时，使用 `page_id` 会产生歧义。应只允许稳定且唯一的参考图编号，并在设计版本校验时拒绝重复编号。

### P2：采样点只有参考图编号，没有自己的比较规则

位置：[timeline.schema.json](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/schemas/timeline.schema.json:59)、[cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:673)

时间轴视觉用例直接使用全局 `criteria.visual_thresholds`。采样点不能单独声明截图范围、定位器、比较区域、硬性区域、动态排除区域和容差。产品方案已经要求每次同尺寸比较保存这些信息，Schema 和用例生成尚未落实。

应让每个视觉采样项包含参考图编号、截图模式、定位器、比较区域、硬性区域、排除区域和数值阈值。全局标准可以提供默认值，但最终用例应保存展开后的具体参数。

### P2：输入摘要按项目计算，会让无关页面变化使全部用例失效

位置：[input_digest.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/input_digest.py:134)、[cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:300)

当前 `complex_input_sha256` 把页面、设计和结构化记录整体计算为一个摘要，再写入所有复杂页面用例。素材已经按场景引用裁剪，但无关页面的说明或记录变化仍可能使所有复杂页面结果失效。这不会产生虚假通过，但会增加重复验收，并削弱摘要对具体页面输入的说明能力。

应按页面或场景计算摘要，再为项目报告保存页面摘要集合。共享标准、共享字体或共享素材变化只使实际引用它们的页面失效。

### P2：输入投影按通用字段名删除内容，可能误删声明输入

位置：[input_digest.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/input_digest.py:27)

输入投影会在任意层级删除名为 `observed` 和 `observation` 的字段。如果以后某个设计输入用这些名称描述预期观察内容，它会被静默排除，输入变化也不会改变摘要。应按记录类型和字段路径定义投影，不使用全局字段名递归删除。

## 已经成立的部分

以下内容已经在文档、Schema 或关系检查中形成明确约束，不需要推翻重写：

| 内容 | 当前结果 | 边界 |
| --- | --- | --- |
| 设计总说明 | 产品方案和 ADR 已要求按页面记录参考图、状态、交互前后、焦点、路由、数据和动效 | 仍需真实执行结果证明交互发生 |
| 动态实体资料 | 已要求透明状态素材、序列帧、Rive/Lottie、模型补充视图、统一画布与锚点、源文件和降级素材 | 单帧参考图仍只能支持静态或平面结果 |
| 3D 素材 | 已记录模型单位、坐标约定、材质、纹理、骨骼、动画片段和内容校验 | 外部渲染器没有接入，不能形成 3D 通过结果 |
| 视觉测量 | 已记录输入图、采样区域、颜色空间、工具版本、证据、字体文件和容差 | 生产测量仍需要受信服务的运行记录 |
| 实体表 | 已覆盖父子关系、局部与世界变换、锚点、视觉范围、热区、碰撞范围、状态和素材 | 页面运行时仍需按实际变换和状态复核 |
| 状态矩阵 | 已检查动态实体状态覆盖和稳定的验收要求编号 | 真实状态是否可达仍依赖浏览器或渲染器用例 |
| 场景素材依赖 | 已递归处理模型纹理、动画、处理输入和降级素材，字体另有能力要求 | 外部请求和运行记录尚未进入交付工作流 |
| 时间轴参考图 | 五个固定采样点可以生成独立视觉用例，绑定参考图校验值、DPR 和差异参数 | 任意关键帧、循环边界、打断和取消仍未覆盖 |
| 一比一验收 | 文档已要求固定浏览器、视口、DPR、字体、语言、主题、数据和颜色空间 | 每个采样点的局部规则和页面层级完成计算仍缺失 |

## 还需要补充的内容

用户列出的五项覆盖了设计资料和视觉验收的大部分输入。要让复杂页面能够稳定实现和复核，还需要补充以下内容：

1. **坐标和相机标定。** 固定参考画布到运行视口、屏幕到画布、画布到世界坐标的变换，记录相机投影、裁剪面、安全区域、DPR 和响应式缩放。否则实体锚点无法在不同视口复现。
2. **透明、遮挡和合成顺序。** 除 Z 层外，还要记录深度测试、透明排序、遮罩、裁剪、混合模式、颜色空间和后处理顺序。一个 Z 值不能说明 3D 遮挡关系。
3. **资源生命周期。** 记录预加载、缓存编号、失效条件、页面隐藏、路由离开、重新进入、上下文丢失和恢复后的资源数量。加载成功不能代替释放成功。
4. **数据和故障状态。** 把空值、长文本、权限、超时、部分失败、资源失败和 WebGL 不可用当作正式输入，说明用户可见结果、重试与恢复方式。
5. **无障碍和输入方式。** 画布实体需要 DOM 对应控件或等效控制，记录可访问名称、焦点顺序、键盘、触摸、指针捕获和热区。点击坐标成功不能代替完整交互结果。
6. **性能基准环境。** 固定浏览器镜像、操作系统、GPU、驱动、电源状态、前后台状态、预热和采样窗口。没有基准环境时，帧率和帧时间阈值不能稳定比较。
7. **素材处理过程。** 模型转换、纹理压缩、骨骼绑定、动画导出、字体转换和图片切割要保留工具版本、参数、输入与输出校验值。只保留最终文件无法复现结果。
8. **证据的身份和时效。** 浏览器会话、外部渲染器、测量服务和图片服务的记录都要绑定项目、版本、执行、用例、服务实例、签发时间、有效期和输出文件，签名验证必须在交付检查中执行。

## Skills 能力判断

| 业务目标 | 当前是否足够 | 判断依据 |
| --- | --- | --- |
| 整理页面、状态、交互、实体、测量和时间轴资料 | 基本足够 | 已有对应 Schema、引用检查和业务说明 |
| 检查素材登记、透明度、模型结构和依赖关系 | 部分足够 | 能检查文件与结构，但不能证明模型在目标渲染器中的实际画面 |
| 生成受限 `canvas_2d` 页面和结构化用例 | 基本足够 | 有参考渲染器、状态与时间轴用例及失败路径 |
| 生成并运行真实 WebGL/3D、Rive、Lottie 页面 | 不足 | 外部渲染器协议未接入工作流 |
| 证明监听器、计时器、纹理和 GPU 资源释放 | 不足 | 浏览器前置插桩缺失，当前数字来自页面自报 |
| 覆盖全部时间轴变化点 | 不足 | 实现只生成五个固定名称的采样点 |
| 对每个页面计算实际交付层级 | 不足 | 页面层级没有 Schema 和完成计算 |
| 在固定生产环境完成一比一验收 | 不足 | 仍缺真实外部渲染器、固定浏览器和签名运行证据 |

## 修改顺序

| 顺序 | 修改内容 | 通过条件 |
| --- | --- | --- |
| 1 | 接入外部渲染执行适配器并收紧响应校验 | 一个外部测试渲染器可以从 `run-cases` 收到请求，输出截图和结构化观察；动作错位、动作失败、签名错误、过期和未授权输出都会被拒绝 |
| 2 | 实现浏览器前置资源插桩和稳定等待 | 监听器、计时器、动画帧有可追踪的创建与释放记录；页面伪造计数不能通过 |
| 3 | 重建时间轴采样结构并修复状态截图路径 | 关键帧、循环边界、离散变化、打断、取消和完整 `reduced_motion` 路径都有用例；每个环境的截图路径唯一 |
| 4 | 统一性能测量字段和窗口 | 参考渲染器、外部协议、运行记录、浏览器结果和阈值使用同一组含义明确的六项指标 |
| 5 | 增加页面交付层级报告和完成计算 | 仍要求 3D 的页面不能由静态或 2D 用例通过项目 `complete` |
| 6 | 完善每个视觉采样点的比较规则 | 每个参考图都有截图范围、定位器、比较区域、硬性区域、排除区域和具体容差 |
| 7 | 把输入摘要改为页面或场景范围 | 无关页面变化不使当前页面结果失效，任何相关输入变化都会使对应结果失效 |
| 8 | 建立一个固定环境的真实端到端样例 | 至少完成一个真实复杂场景的生成、加载、状态切换、时间轴、截图、资源释放、性能记录、签名和 `check` 复核 |

## 证据边界

当前测试可以证明 Schema、输入关系、状态矩阵、受限 `canvas_2d` 参考实现和部分拒绝路径按现有代码工作。它们不能证明真实 WebGL/3D、Rive、Lottie、固定生产浏览器、GPU 资源回收、外部测量服务和签名服务已经运行。

在上述 P0 和 P1 问题处理完成前，外部复杂场景应继续标记为 `runtime_unavailable` 或 `not_run`。静态和 2D 阶段结果可以作为中间交付物，但不能让仍要求更高层级的页面或项目标记为完成。
