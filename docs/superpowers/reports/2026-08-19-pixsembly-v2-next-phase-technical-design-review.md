# Pixsembly V2 下一阶段技术方案独立评审

日期：2026-08-19  
范围：[下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md)、[产品与系统方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/specs/2026-08-15-pixsembly-v2-product-and-architecture.zh-CN.md)、[业务词汇](/Users/swimmingliu/data/github-proj/Pixsembly/CONTEXT.md)、[ADR 0001](/Users/swimmingliu/data/github-proj/Pixsembly/docs/adr/0001-experience-spec-is-authoritative.md)、[执行与交付方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-execution-and-delivery-plan.zh-CN.md)，以及当前 `skills/pixsembly` 实现和测试。  
初始评审结论：方案对输入、状态、时间和运行证据的基本判断成立，但还不能直接作为真实 3D、Rive 或 Lottie 阶段的实现依据。外部渲染器没有可执行的调用协议，输入摘要会混入运行输出，状态范围和完成边界也没有形成一致的接口约束。下列严重问题已在本轮修改中处理；真实生产运行仍需外部渲染器和固定环境证据。

## 严重问题

### P0：外部渲染器只有登记格式，没有执行协议

位置：

- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:6)
- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:90)
- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:123)
- [scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:439)
- [scene-renderer.schema.json](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/schemas/scene-renderer.schema.json:1)

方案要求真实 WebGL/3D、Rive 和 Lottie 由外部环境提供，也规定了运行记录中的摘要，但没有规定 Pixsembly 怎样调用外部渲染器。当前 Schema 只描述渲染器名称、入口、能力和依赖；没有请求、响应、超时、取消、失败、输出文件和签名交接的格式。当前 `build_scene_payload()` 遇到外部渲染器会直接停止，因此现有代码也没有可复用的执行入口。

这不是单纯缺少一个实现。没有调用协议时，Pixsembly 无法把场景输入、浏览器会话、失败注入和渲染器运行记录绑定到同一次执行，也无法判断超时、进程退出、部分输出和重试分别属于什么状态。按照当前方案继续编写校验代码，只会继续增加“可以登记、不能运行”的字段。

必须修改：新增版本化的渲染请求和响应 Schema。请求至少绑定 `project_id`、`revision`、`execution_id`、`run_id`、`case_id`、场景输入、实际依赖、渲染器入口与依赖摘要、动作序列、采样点、失败注入、允许输出、超时和网络策略。响应至少包含逐动作观察、输出清单、错误阶段、最终状态和待签名运行记录。还要明确调用方式、隔离边界、幂等规则、取消和重试规则。`build_scene_payload()` 应当能够生成外部渲染器可接收的输入，而不是在识别到 `external` 后立即停止。

### P1：完整输入摘要会把运行结果当成输入

位置：

- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:31)
- [input_digest.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/input_digest.py:62)
- [cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:156)
- [scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:493)
- [业务词汇](/Users/swimmingliu/data/github-proj/Pixsembly/CONTEXT.md:67)

方案明确说 `complex_input_sha256` 只描述输入，但当前函数直接规范化整个 `records` 和 `scene_payloads`。场景记录可以包含 `performance_observation`；`build_scene_payload()` 又把完整场景放入载荷。这样，新的性能观察可能改变下一轮的“输入”摘要，形成输入和结果互相影响的关系。当前函数还接收完整素材清单和全部结构化记录，而业务词汇要求场景运行只绑定实际依赖。一个未被当前页面引用的素材发生变化，也可能让所有复杂页面结果失效。

必须修改：先定义带版本号的输入投影，再计算摘要。投影要明确排除 `performance_observation`、运行记录、签名、证据路径和其他执行后字段，并按页面和场景裁剪素材及记录。规范还要固定缺失值与 `null`、数组顺序、路径形式、数字表示和规范化 JSON 版本。补充两类反向测试：任何运行输出变化都不能改变输入摘要；任何会改变当前页面行为的输入变化都必须改变摘要。

### P1：`not_run`、`runtime_unavailable` 和完成状态没有按对象分开

位置：

- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:16)
- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:152)
- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:156)
- [verification.schema.json](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/schemas/verification.schema.json:116)
- [delivery.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/delivery.py:1406)
- [ADR 0001](/Users/swimmingliu/data/github-proj/Pixsembly/docs/adr/0001-experience-spec-is-authoritative.md:75)

方案把资料状态、服务状态、用例状态和交付结论放在同一段中。实际 Schema 中，检查结果允许 `not_run`，不允许 `runtime_unavailable`；后者通常属于执行程序或外部服务。`validated` 和 `registered_only` 又属于素材内容状态。方案同时规定生产条件不齐时保持未执行，又允许交付已经验证的静态层和 2D 层，但没有说明这种“交付”是否可以通过 `complete`。

这会产生两种相反风险：一是把静态层可交付误写成整个页面完成，二是因为 3D 服务不可用而阻止 Skill 包自身发布。当前 `complete` 只接受必需用例为 `passed` 或有效 `waived`，与方案中的部分交付没有明确对应关系。

必须修改：分别定义素材内容状态、外部服务状态、检查用例状态、页面层级状态、Skill 包状态和项目完成状态。部分静态或 2D 成果可以进入交付清单，但只要页面清单仍要求 3D、Rive 或 Lottie，该页面和项目就不能通过 `complete`。同时写明每种状态出现在哪个 Schema、由哪个模块产生、允许怎样转换。

### P1：生命周期观测字段没有可实现的测量方法

位置：

- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:69)
- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:79)
- [scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:984)
- [scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:1009)
- [browser-driver.mjs](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/browser-driver.mjs:694)

方案要求每个生命周期动作返回 `resource_counts`、`listeners`、`timers` 和 `textures`，但没有说明这些字段的结构、单位、所有者、采样时机和数据来源。浏览器不能在不插桩的情况下完整枚举页面注册的监听器和计时器；纹理数量与内存也需要渲染器或 WebGL 调试能力提供。当前参考渲染器的运行记录只返回生命周期名称和性能指标，页面隐藏、路由离开等浏览器动作也没有返回上述资源快照。

必须修改：新增生命周期观察 Schema，并为每个动作保存动作前、动作后和稳定等待后的快照。每项计数都要包含测量来源、作用域、单位、是否完整和不完整原因。监听器和计时器需要在应用脚本之前安装受控插桩；纹理和 GPU 资源由渲染器返回，并由浏览器侧观察交叉检查。无法取得完整观测时保持 `not_run`，不能用页面自报的单个数字通过。

### P1：运行记录摘要和签名正文的计算规则不完整

位置：

- [下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:90)
- [receipt_crypto.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/receipt_crypto.py:538)
- [receipt_crypto.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/receipt_crypto.py:547)

方案把 `receipt_payload_sha256` 定义为“去除签名字段后的运行记录正文摘要”。这个定义仍然包含 `receipt_payload_sha256` 自身，会形成循环；它也没有说明 `key_id`、旧的 `payload_sha256` 和传输层字段是否属于正文。当前代码实际排除了 `signature`、`key_id`、`receipt_payload_sha256` 和旧 `payload_sha256`，已经比方案更具体。方案也没有完整列出 `project_id`、`revision`、`execution_id`、`run_id`、服务实例、签发时间和有效期等防止错绑与重放的字段。

必须修改：把三种摘要各自的规范化输入写成字段表，并为摘要算法增加版本。运行记录摘要必须排除自身、签名和明确的传输字段；签名正文则要明确是否包含运行记录摘要和 `key_id`。生产记录必须绑定项目、版本、执行、运行、用例、服务实例、签发时间和有效期。增加字段删除、字段替换、记录重放、过期记录和错误执行编号的拒绝测试。

## 修改后的复核结果

本轮修改已经处理上述接口层问题：

- 新增 `scene-render-request.schema.json`、`scene-render-response.schema.json` 和版本为 `1.0` 的请求/响应构造与校验；外部渲染器可以生成受绑定的执行输入，但没有真实运行时仍返回 `runtime_unavailable`。
- `complex_input_sha256` 使用版本化输入投影，排除运行输出、签名和证据路径，并按场景实际引用的素材裁剪；运行输出变化不会改变输入摘要。
- 素材内容、外部服务、检查用例、页面层级、Skill 包和项目完成分别使用各自状态；登记级外部渲染器仍兼容旧记录，真正生成执行输入时才要求完整协议。
- 生命周期观察、无障碍树、运行记录正文摘要和性能采样口径已经写入 Schema、代码、测试和技术方案。
- 产品方案补充了设计总说明的页面级格式、动态素材交付包、视觉测量字段、实体表职责和一比一验收口径；这些规则也同步到业务词汇和 ADR。

因此，原报告中的问题已经转化为当前实现和后续生产接入的检查项。真实 WebGL、Rive、Lottie、固定浏览器、独立执行程序、网络限制服务和签名运行记录仍未在当前环境取得，不能把协议样例或受限 `canvas_2d` 测试写成通用 3D 已完成。

## 一般问题

### P2：五个固定采样点不能覆盖所有时间轴变化

位置：[下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:55)、[experience_records.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/experience_records.py:1138)

`start`、`trigger`、`mid` 和 `end` 可以作为最低采样点，但多关键帧、延迟、循环边界、打断和取消可能在这四个时刻之间出错。`reduced_motion` 也不是普通时间点，而是另一种运行环境和时间轴规则。应把最低命名点与记录中的全部关键帧、离散变化前后、循环边界和打断点合并生成用例；`reduced_motion` 单独执行完整路径。每个采样点需要自己的参考图或明确说明只做结构化数值检查。

### P2：六项性能指标缺少统一采样口径

位置：[下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:90)、[scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:973)

方案没有固定预热时间、采样时长、重复次数、前后台状态、平均值或分位数、首帧起止事件，以及 `draw_calls` 和纹理内存的统计窗口。当前参考渲染器把最近一秒的帧数作为 `fps`，把累计绘制次数作为 `draw_calls`，两者不在同一时间窗口。应为每项指标定义起止事件、窗口、聚合方式、单位和测量来源，并把浏览器、操作系统、GPU、驱动、颜色空间和电源状态纳入环境记录。

### P2：完整可访问性树和字体实际使用仍缺少跨浏览器契约

位置：[下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:108)、[下一阶段技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-next-phase-technical-design.zh-CN.md:112)

“完整可访问性树”在不同浏览器中的接口和裁剪规则不同，需要规定取得树的协议、根节点、忽略节点规则和完整性标记。读取 CSS 的 `font-family` 也不能单独证明每个字形实际使用了目标字体。应保存字体文件请求、`FontFace` 状态、字重与样式匹配、字体合成设置和目标文字区域的视觉结果；浏览器无法提供完整树或字形来源时，报告要保留能力限制。

## 未决假设

| 假设 | 需要确认的内容 |
| --- | --- |
| 外部渲染器的运行位置 | 它是在浏览器页面内加载项目模块，还是独立服务生成帧和运行记录？两种方式的信任边界和输出不同。 |
| 3D 的必需浏览器范围 | 产品方案要求固定浏览器检查，但没有说明 3D 是否必须同时通过 Chromium、Firefox 和 WebKit，或允许按渲染器能力声明范围。 |
| 部分交付的用途 | 需要确认部分静态或 2D 交付只是阶段产物，还是允许成为最终交付。按照现有 ADR，它不能代表仍要求 3D 的项目完成。 |
| 性能基准设备 | 当前只有预算字段，没有确定设备或 GPU 档位。没有基准环境时，同一个阈值不能形成稳定结论。 |
| 参考图覆盖范围 | 需要确认每个关键帧都要求一比一参考图，还是部分采样点只检查结构化轨道值和不变量。 |

## 可执行修改顺序

| 顺序 | 修改 | 通过条件 |
| --- | --- | --- |
| 1 | 定义外部渲染请求、响应和受保护交接协议 | 一个外部测试渲染器能够收到固定输入，执行生命周期和采样动作，并返回可验证的失败或签名成功记录。 |
| 2 | 定义各对象的状态机和完成关系 | Schema、CLI、报告和 `complete` 对 `validated`、`runtime_unavailable`、`not_run`、`passed` 及部分交付给出一致结果。 |
| 3 | 定义输入投影与摘要版本 | 输出变化不影响输入摘要；相关输入变化一定使对应用例失效；无关页面素材变化不使当前场景失效。 |
| 4 | 定义生命周期快照与性能采样协议 | 资源、监听器、计时器和纹理都有前后快照、来源和完整性；六项指标有固定窗口和聚合方式。 |
| 5 | 固定运行记录正文、摘要和签名字段 | 任一绑定字段、摘要、签名、有效期或执行编号被替换时都拒绝记录。 |
| 6 | 扩充时间轴、字体和可访问性用例 | 多关键帧、循环、打断、恢复、`reduced_motion`、字体回退和树不完整都有明确结果。 |
| 7 | 建立一次真实的受限端到端样例 | 至少取得一个固定浏览器中的 `canvas_2d` 生产记录，以及一个外部渲染器协议样例；两者都能由 `check` 重新计算并验证。 |

## 当前证据边界

当前单元测试可以证明本地 Schema、关系检查、测试驱动和受限 `canvas_2d` 参考实现按现有规则工作。它们不能证明外部 3D、Rive、Lottie、完整浏览器矩阵、真实 GPU 资源回收、生产测量服务或签名服务已经运行。技术方案完成上述接口修改并取得真实运行记录前，这些能力应继续标记为 `not_run` 或 `runtime_unavailable`。
