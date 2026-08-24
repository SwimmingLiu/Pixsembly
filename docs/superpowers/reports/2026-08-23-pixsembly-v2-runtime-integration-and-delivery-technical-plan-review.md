日期：2026-08-23  
评审对象：`docs/superpowers/plans/2026-08-23-pixsembly-v2-runtime-integration-and-delivery-technical-plan.zh-CN.md`

## 评审结论

方案方向正确，但当前版本还不能直接实施。它识别了前端产物、浏览器结果、外部场景响应和交付证据之间缺少绑定，也明确没有真实外部运行器时不能提升到 `3d_ready`。主要缺口在于：输入摘要的来源和范围没有固定，浏览器与场景证据的生成顺序无法满足文中提出的双向绑定，`receipt_payload_version: "1.1"` 与权威资料及现有实现冲突，阶段门禁仍可能把报告字段当成执行证据。

本轮共记录 3 项 P0、5 项 P1 和 3 项 P2。P0 修订完成前，不建议按方案第 8 节开始迁移 `workflow.py`。

优先级含义：P0 表示可能产生错误的通过结果，或会使实施在协议迁移中断裂；P1 表示主要接口、状态或测试仍不闭合；P2 表示不会立即造成错误通过，但会增加歧义、重复实现或后续维护成本。

## P0

### P0-1：运行输入绑定缺少唯一来源，`frontend_artifact_sha256` 的范围过大且不稳定

方案第 99 行把 `complex_input_sha256` 的来源写成 `cases.json`。`cases.json` 是从权威输入生成的派生记录，不能成为摘要的事实来源。方案第 171 行虽然要求交付时重算，但没有规定 `prepare_scene_run()` 也必须从权威输入重算。因此，实现者可能直接复制用例中的旧摘要，再让请求、响应和绑定记录互相匹配。

现有唯一计算入口是 `input_digest.py:complex_input_sha256()`。它读取页面、检查标准、设计、素材、结构化记录和场景输入，不读取前端清单。现有 `frontend/manifest.json` 由 `workflow.py:publish_frontend()` 生成，只列出写入的前端源码文件；它不是构建产物清单，也不能证明浏览器实际加载了这些字节。方案第 100、106 行提出对“最终前端入口、构建文件和运行时文件”递归摘要，但没有限定根目录和文件闭包。直接递归项目目录会把其他页面、缓存、source map、检查结果或历史证据带入摘要，也违反 `CONTEXT.md` 第 91 行规定的页面级摘要范围。

方案第 60—61 行的共同不变量还缺少 `criteria_sha256` 和 `scene_input_sha256`。当前权威资料要求场景运行关联记录绑定 `criteria_sha256`；现有请求和回执也使用 `scene_input_sha256`。缺少任一项，都可能把同一场景输入用于不同检查标准，或把不同场景输入归到同一场景 payload。

可验证的修订建议：

1. 在方案中新增一个不可变的 `RunInputBinding`，由 `prepare_scene_run()` 从当前权威文件重新计算，不接受调用者传入现成摘要。至少包含 `project_id`、`revision`、`page_id`、`scene_id`、`case_id`、`criteria_sha256`、`complex_input_sha256`、`scene_input_sha256`、`scene_payload_sha256`、`renderer_payload_sha256` 和 `frontend_artifact_sha256`。
2. 保留 `input_digest.py:complex_input_sha256()` 为 `complex_input_sha256` 的唯一入口。`cases.json` 只保存计算结果，不能作为请求构建或交付复核的摘要来源。
3. 把 `frontend_artifact_sha256` 缩小为“当前页面和路由实际可加载的不可变构建文件闭包”的摘要。规范化正文固定为版本、项目、修订、页面、路由、入口，以及按安全相对路径排序的 `{path, role, size, sha256}`。它不能递归扫描整个项目，也不能包含 `.pixsembly/verification`、报告、缓存和未加载的其他页面文件。
4. 现有 `frontend.schema.json` 记录的是源码清单。若生产浏览器运行构建结果，应新增独立的构建产物清单，或把源码清单与运行产物清单分开命名。浏览器证据还要保存实际响应或实际加载资源的摘要；两份摘要不一致时返回 `failed`。
5. 增加负向测试：修改当前页面的入口或已加载 chunk 必须使旧运行失败；修改另一页面的未引用文件不得改变当前页面摘要；把 `cases.json` 中的摘要与权威输入一起伪造时，`prepare_scene_run()` 和 `delivery.py` 仍必须从权威文件发现不一致；远程资源没有固定内容摘要时返回 `runtime_unavailable`。

涉及文件和函数：`input_digest.py:complex_input_sha256()`、`workflow.py:publish_frontend()`、`cases.py` 的用例摘要生成、`scene_renderer.py:build_external_renderer_request()`、`delivery.py:_verify_scene_renderer_binding()`、`frontend.schema.json`、`scene-render-request.schema.json`。

### P0-2：浏览器证据封存早于场景响应，无法按现有顺序写入响应摘要

方案第 156 行规定浏览器先观察页面，再由外部场景运行器观察；第 158—163 行又要求浏览器证据包含场景请求、场景响应和绑定记录摘要。现有 `workflow.py:_run_external_renderer_case()` 在第 770 行先调用 `BrowserRunner.run_case()`，浏览器结果和证据在 `browser_runner.py` 第 2104—2171 行写入并绑定，然后才在 `workflow.py` 第 836 行构建请求、第 872 行等待响应。此时不能在不改写已封存证据的前提下，把未来的响应摘要写回浏览器记录。

只复用 `case_id`、`execution_id` 和 `run_id` 也不够。浏览器可能加载一份构建产物，外部渲染器随后读取另一份产物；编号相同不能证明输入字节相同。

可验证的修订建议：

1. 调整顺序为“准备不可变运行输入和场景请求 → 浏览器观察 → 提交并等待场景响应 → 发布组合绑定”。浏览器仍先执行页面行为，但请求正文及其摘要要在浏览器启动前固定。
2. 浏览器签名证据只绑定执行前已经存在的 `RunInputBinding` 和 `request_sha256`，不要求它事后签署场景响应。
3. `scene-run-binding.schema.json` 作为组合记录，引用不可变的浏览器绑定、请求、响应、回执和输出副本。交付检查重新验证两份独立签名和共享输入字段，不把这份项目内组合记录本身当作新的受信签名。
4. 如果坚持让浏览器证据直接包含 `response_sha256`，方案必须增加浏览器服务的二次封存接口，并说明会话何时结束、怎样防止第一次证据被替换。当前方案没有这一步，建议采用上一项的组合记录方式。
5. 增加负向测试：浏览器与场景使用不同 `frontend_artifact_sha256`、不同 `criteria_sha256`、不同 `run_id`、相同编号但不同请求正文，以及浏览器结束后前端文件发生变化，均必须失败。

涉及文件和函数：`workflow.py:_run_external_renderer_case()`、`browser_runner.py:BrowserRunner.run_case()`、`receipt_crypto.py:verify_browser_evidence_binding()`、拟新增的 `scene_execution.py` 和 `scene-run-binding.schema.json`。

### P0-3：`receipt_payload_version: "1.1"` 没有权威变更和可执行迁移路径

方案第 136 行直接采用 `receipt_payload_version: "1.1"`。`CONTEXT.md` 第 69 行仍规定 `1.0`；具体实施方案第 94 行要求请求 Schema 保持 `1.0`；现有 `receipt_crypto.py:SCENE_RECEIPT_PAYLOAD_VERSION`、`scene_renderer.py:validate_external_renderer_response()` 和 `renderer_bridge.py:consume_renderer_response()` 都明确检查 `1.0`。ADR 0001 规定经验规格和业务词汇是权威来源，因此不能只在下一阶段技术方案中改变生产协议。

方案还写了“重放保护”，但没有定义字段和判定。当前代码已有短有效期、`execution_id`、`run_id` 和响应摘要绑定；新版本若需要更强的重放限制，应明确它是跨运行拒绝、同一请求幂等返回，还是同一回执只能消费一次。否则“同一请求重复读取同一响应”和“禁止重放”会互相冲突。

可验证的修订建议：

1. 先决定是否确实需要 `1.1`。如果只是把现有 `response_payload_sha256`、`action_observation_sha256s` 和 `output_manifest_sha256` 设为生产必需字段，可以保持请求/响应协议 `1.0`，但回执版本仍需按兼容性规则处理，不能让两个不同字段集合都自称同一生产版本。
2. 若采用 `1.1`，先修改 `CONTEXT.md` 和对应产品规格，再修改 `SCENE_RECEIPT_PAYLOAD_VERSION`、所有字面版本检查、回执构建器、响应验证、交付重算、Schema 和生产夹具。生产路径只接受 `1.1`；旧 `1.0` 仅能在明确的迁移读取或 `test_only` 夹具中出现，不能进入生产报告。
3. `1.1` 的签名正文至少明确包含 `request_id`、`request_sha256`、全部 `RunInputBinding` 字段、规范化响应摘要、带动作名与目标参数的动作摘要、错误对象、输出的路径/用途/来源动作/大小/SHA-256、服务实例和有效期。字段排除表和规范化排序也要写入方案。
4. 把重放规则写成可测试不变量：同一 `request_id + request_sha256` 的同一响应摘要允许幂等返回；同一 `request_id` 的不同请求或响应拒绝；旧执行、过期回执和不同服务实例拒绝。
5. 增加版本矩阵测试：`1.1` 完整生产回执通过；缺少任一新增绑定失败；生产 `1.0` 失败；`test_only` 的 `1.0` 不能提升 `3d_ready`；修改请求、目标参数、错误或输出后签名失败。

涉及文件和函数：`CONTEXT.md`、产品与系统方案、`receipt_crypto.py:_scene_renderer_payload()`、`receipt_crypto.py:scene_renderer_response_binding()`、`receipt_crypto.py:verify_scene_renderer_receipt()`、`scene_renderer.py:validate_external_renderer_response()`、`renderer_bridge.py:consume_renderer_response()`、`delivery.py:_verify_scene_renderer_binding()`。

## P1

### P1-1：新模块暴露了内部阶段，状态机同时缺少成功终态和取消阶段

方案把 `scene_execution.py` 定义为深模块，却暴露 `prepare`、`wait`、`publish`、`verify` 四个动作。调用者仍需知道调用顺序、何时保存、何时验证、何时发布，以及失败后能否继续，工作流复杂度没有完全收进模块。状态图列出 `prepared` 到 `published`，但外部响应成功状态 `passed` 没有对应终态；`not_run`、`runtime_unavailable` 和 `failed` 又与执行阶段混在同一枚举中。文字要求超时先取消，图中却没有 `cancel_requested` 或取消宽限期状态。

建议把外部接口缩小为两个操作：运行侧使用 `execute_or_resume_scene_run(spec, handoff) -> SceneEvidence`，交付侧使用 `verify_scene_evidence(root, expected_binding, evidence) -> VerifiedSceneEvidence`。如果必须跨进程暂停，`prepare` 只返回可持久化的 `SceneRunHandle`，后续统一由 `resume_scene_run(handle, handoff)` 完成等待、验证和发布。执行阶段和结果分开：`phase` 表示 `prepared/queued/waiting/cancel_requested/received/verified/published`，`outcome` 表示 `passed/failed/not_run/runtime_unavailable`。测试通过公开接口观察结果，不直接断言内部阶段文件。

### P1-2：`RendererResponseSource` 无法兑现它声明的取消行为

方案第 70—74 行把 `wait()` 和 `cancel()` 放在一个响应来源接口中，但当前 `ProtectedDirectoryResponseSource` 只读取目录。只读目录不能实现 `signal`、`close_transport` 或 `request_cancel`。如果 `cancel()` 只是空操作，方案第 89 行的超时语义就是错误陈述。

建议把接口命名和能力对齐。可以使用同时拥有请求发布、响应等待和取消通道的 `RendererHandoff`；目录适配器需要定义原子取消文件及外部运行器确认格式。没有取消通道时，适配器必须明确返回 `cancel_unsupported`，结果保持 `runtime_unavailable`，不能写成已取消。使用假时钟和内存适配器测试超时及宽限期，避免单元测试真实等待。

### P1-3：场景绑定 Schema 的字段要求仍不完整

方案第 124—130 行只说“至少包括”若干内容，没有给出必需字段、条件字段和 `additionalProperties` 规则。现有绑定由 `workflow.py:_copy_renderer_evidence()` 直接写入，没有 Schema；现有 `scene-render-response.schema.json` 对 `receipt` 仍允许任意附加字段。若只新增一个宽松的绑定 Schema，交付检查仍需在多处手写相同规则。

建议在方案中列出完整字段表和条件：四种 outcome 都要有身份、输入绑定、请求副本和最终错误；`passed` 必须有受信回执及全部必需输出；`failed` 必须有失败动作和后续 `not_run` 原因；`not_run`、`runtime_unavailable` 不得带成功输出。绑定读取、规范化和验证只保留一个函数，`workflow.py` 与 `delivery.py` 共用。输出匹配使用 `path + source_action_sequence + role + sha256`，不能像当前 `delivery.py` 第 825—832 行只按摘要和用途寻找。

### P1-4：阶段门禁记录已接入命令，但门禁判定仍是报告字段的再包装

`stage_gates.py:_stage_status()` 的阶段 A 只检查文件存在，就记录“已完成 Schema 检查”；阶段 B 只读取 `report.verification_complete`；阶段 C 只读取报告状态；阶段 D 只读取安装状态。`tests/test_stage_gates.py:test_stage_gates_bind_inputs_and_report_status()` 使用八个内容为 `{}` 的文件和一个手写报告，也能得到四个 `passed`。`actions` 和 `commands` 虽然写入门禁记录，但 `_stage_status()` 不按阶段检查必需命令、退出码、动作结果或负向测试结果。

方案第 177、201—203 行只要求继续验证门禁，没有指出这项现状。建议把每个阶段的通过条件改成确定的证据集合：动作阶段及结果摘要、必需命令标识、命令退出码、适用的测试集合、负向用例结果和前一门禁摘要。`report` 只汇总这些证据；不能反向决定门禁。增加测试证明空 JSON、手写 `verification_complete: true`、失败的 test/build 命令、缺少阶段测试和篡改命令结果都不能生成 `passed` 门禁。

### P1-5：实施顺序会先迁移调用方，再补齐它依赖的记录格式

方案阶段 1 要先迁移 `workflow.py`，阶段 2 才新增 `scene-run-binding.schema.json`，阶段 3 才处理浏览器同运行绑定。这样阶段 1 的新模块没有稳定的输出 Schema，浏览器执行顺序也仍是旧顺序。`receipt 1.1`、前端产物清单和权威资料变更也没有独立前置阶段。

建议按以下顺序实施：

1. 先修订权威资料，固定版本策略、`RunInputBinding` 和页面级前端产物摘要算法。
2. 新增前端运行产物清单、请求/响应/回执/场景绑定 Schema 和纯规范化函数，并完成摘要及篡改测试。
3. 实现新的场景运行模块及内存、受保护目录适配器，完成状态、取消和幂等测试。
4. 调整浏览器与场景顺序，发布组合绑定，再迁移 `workflow.py`。
5. 让 `delivery.py` 只通过共用验证接口重算，随后接入真实阶段门禁。
6. 最后完成包外安装和全流程矩阵。

## P2

### P2-1：目标输入表缺少运行环境中的几项显式条件

方案第 101 行的 `determinism` 包含时钟、随机种子、语言、时区、主题、DPR 和资源响应顺序，但没有明确列出视口、浏览器及版本、GPU/渲染能力、颜色空间、`reduced-motion`、固定数据、资源内容/延迟/失败条件和页面可见性。这些条件已在产品规格与 `CONTEXT.md` 中出现。建议将它们写进 `RunInputBinding.environment`，并标注来源；无法固定或观察时保持 `not_run` 或 `runtime_unavailable`。

### P2-2：`input.target` 与 `actions[].parameters` 会形成两份目标事实

方案同时在 `input.target` 和动作中保存目标实体、状态、事件、时间轴和采样点。若两处可以独立填写，就需要额外解决冲突。建议让 `actions[].parameters` 成为唯一动作事实，`target_summary_sha256` 只作为从规范化动作投影计算的摘要，不接受调用者单独填写。

### P2-3：测试矩阵需要标注它实际证明的能力层级

现有 366 项单元测试全部通过，但仓库没有真实外部 3D 运行器和固定浏览器/GPU 环境。这只能证明协议、拒绝路径、证据重算和受限 `canvas_2d` 行为。方案第 217 行已经说明测试适配器不能提升 `3d_ready`，测试矩阵还应把测试分成三组：纯协议和 Schema 测试、受限 `canvas_2d` 运行测试、生产浏览器与外部运行器验收。第三组没有受信环境时必须显示 `not_run` 或 `runtime_unavailable`，不能因前两组通过而显示 3D 已验收。

## 建议的最小通过矩阵

| 验证对象 | 正向条件 | 必需负向条件 |
| --- | --- | --- |
| `RunInputBinding` | 同一权威输入得到稳定摘要 | 当前页面文件、检查标准、场景输入或运行条件变化后旧绑定失败；无关页面文件变化不影响当前页 |
| 前端运行产物 | 浏览器与渲染器使用同一页面级文件闭包 | 同编号但文件字节不同、远程内容未固定、构建后文件变化均失败 |
| 场景运行模块 | 同一请求幂等返回同一响应并发布一次 | 同 ID 不同请求/响应、超时、取消无确认、重复覆盖、非法路径均失败 |
| 浏览器与场景组合 | 两份独立证据共享完整 `RunInputBinding` | 任一共享字段不一致、浏览器失败、场景不可用或前端在两次观察间变化均不能通过 |
| 回执 `1.1` | 完整绑定当前请求、响应、动作、错误和输出 | 旧生产版本、缺字段、过期、跨运行重放、修改动作或输出均失败 |
| 阶段门禁 | 每阶段必需动作和命令均有当前成功结果 | 空文件、手写报告布尔值、失败命令、缺少测试或前置门禁变化均失败 |
| 能力层级 | 受限 2D 和真实 3D 分开报告 | 测试替身、默认截图、普通 DOM 或协议测试不能提升 `3d_ready` |

## 验证记录

本轮执行 `rtk python3 -m unittest discover -s tests -q`，366 项测试通过。该结果说明当前测试基线没有失败，不表示以上计划缺口已经由实现覆盖。特别是 `tests/test_stage_gates.py` 的现有正向用例反而证明阶段门禁可以由空文件和报告字段构造为通过。

## 评审后修订

评审意见已用于修订技术方案和实现：

- 运行输入改为由当前权威文件重算，增加 `RunInputBinding`，补齐验收标准、场景输入和页面级前端文件闭包；`cases.json` 只保存结果，不作为事实来源。
- 浏览器运行前先固定请求和输入绑定，浏览器证据只绑定请求摘要；场景响应到达后再生成组合绑定记录，交付阶段重新验证两份独立证据。
- 本阶段保持生产回执版本 `1.0`，把响应、动作和输出摘要设为当前版本的生产必需字段，不在没有迁移方案时引入 `1.1`。
- 新增场景运行绑定 Schema、运行输入校验、页面级前端文件摘要和受保护目录取消能力；阶段门禁在已初始化项目中不再只依据报告布尔字段。
- 当前测试基线扩展为 377 项，并继续保留真实外部渲染器、固定浏览器和 GPU 环境缺失时的 `runtime_unavailable` 边界。
