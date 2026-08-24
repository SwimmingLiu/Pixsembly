# Pixsembly V2 场景运行接入与交付证据技术方案

日期：2026-08-23  
状态：已独立评审；按评审意见修订后实施

本文是[具体实施与交付方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-20-pixsembly-v2-concrete-implementation-plan.zh-CN.md)之后的下一阶段方案。目标是把已经存在的场景请求、响应和交付检查整理成一个可复用的场景运行交接接口，并补齐项目版本、前端产物、浏览器观察、外部渲染响应和项目内证据之间的绑定。

本文不把外部 WebGL、模型、Rive 或 Lottie 运行时写成当前已有能力。没有受信运行器时，流程必须保存请求并返回 `runtime_unavailable` 或 `not_run`；只有真实运行记录、真实输出和签名回执同时满足条件，页面才能提升到 `3d_ready`。

## 1. 第一性原理和交付目标

复杂页面的结果取决于同一组输入：

```text
页面结果 = f(
  设计版本、页面状态、实体状态、素材和字体、数据、输入事件、时间轴、
  视口和 DPR、时钟和随机种子、前端产物、渲染器版本、运行环境
)
```

因此交付必须能够回答四个事实：

1. 外部渲染器实际收到的输入，是否就是当前交付前端使用的输入？
2. 渲染器实际执行了哪些动作，目标实体、状态、时间轴和采样点是否被观察到？
3. 响应中的观察、错误和输出文件，是否由同一次执行产生并由回执绑定？
4. 浏览器页面、外部场景和项目内证据，是否属于同一个项目版本、执行编号、运行编号和用例？

任一问题无法回答时，不能把外部响应、默认截图或页面自报字段写成通过结果。

## 2. 当前代码和缺口

| 现有模块 | 已有行为 | 本阶段需要补齐的事实 |
| --- | --- | --- |
| `scene_renderer.py` | 校验场景关系，生成 `scene_payload` 和外部请求，校验动作及生命周期观察 | 请求还要显式绑定最终前端产物、页面输入摘要和确定性条件；响应绑定要由独立记录格式承载 |
| `renderer_bridge.py` | 幂等保存请求，读取项目外响应，验证输出、签名和摘要 | 需要统一超时、取消、重复响应和状态转换，并让所有输出摘要都由同一交接模块复核 |
| `workflow.py` | 浏览器用例先执行，再等待外部响应，复制响应和输出证据 | 浏览器结果、场景结果和项目内绑定记录需要由同一个接口合并，失败和 `runtime_unavailable` 不能被浏览器成功结果覆盖 |
| `delivery.py` | 重新读取请求、响应、输出和签名回执 | 需要按 Schema 校验场景绑定记录，并重新计算前端产物、输入摘要、动作摘要和输出摘要 |
| `receipt_crypto.py` | 签名回执绑定响应、动作观察和输出清单摘要 | 需要固定摘要字段表、版本和重放保护，并禁止缺少响应绑定摘要的生产回执 |
| `browser_runner.py` | 观察字体、事件、时间轴、生命周期和页面证据 | 需要把浏览器使用的前端产物摘要、场景请求摘要和场景响应摘要写入同一用例记录 |

当前环境没有真实外部场景运行器和固定浏览器。此阶段的本地实现只能证明接口、拒绝路径、证据重算和受限 `canvas_2d` 结果。

## 3. 统一的场景运行接口

### 3.1 模块和接口

新增 `scene_execution.py`，作为场景运行交接的深模块。调用方不再分别组合请求保存、等待、响应校验和证据复制。对外只暴露运行和复核两个动作；跨进程暂停时，运行动作返回可持久化的句柄，由同一个动作恢复：

```python
execute_or_resume_scene_run(spec, handoff) -> SceneEvidence
verify_scene_evidence(root, expected_binding, evidence) -> VerifiedSceneEvidence
```

`SceneRunHandle`（如果需要暂停）必须包含规范化请求、请求校验值、输入绑定、超时和取消规则。`SceneEvidence` 必须包含最终阶段和结果状态、请求副本、响应副本、动作观察、输出清单、签名回执和错误。`VerifiedSceneEvidence` 只包含项目内安全相对路径及其校验值，不保存项目外路径作为交付依据。调用方不能自行拼接内部阶段，也不能单独发布部分结果。

四个动作的共同不变量如下：

- 请求、响应、回执和证据都绑定同一 `request_id`、`project_id`、`revision`、`execution_id`、`run_id`、`case_id` 和 `scene_id`；
- `criteria_sha256`、`complex_input_sha256`、`scene_input_sha256`、`scene_payload_sha256`、`renderer_payload_sha256` 和 `frontend_artifact_sha256` 属于同一次运行；这些摘要由当前权威文件重新计算，不能直接相信 `cases.json` 中的值；
- 任何 `passed` 结果都必须有完整动作观察、签名回执和所有必需输出；
- `not_run`、`runtime_unavailable` 和 `failed` 保留已执行动作、失败阶段和结构化原因，不生成默认成功画面；
- 同一个 `request_id` 只能对应同一份请求和同一份响应，不能覆盖历史证据。

### 3.2 交接适配器

在 `scene_execution.py` 内部保留一个小接口：

```python
class RendererHandoff(Protocol):
    def wait(self, request_id: str, timeout_ms: int) -> Path | None: ...
    def cancel(self, request_id: str, mode: str, grace_ms: int) -> str: ...
```

当前实现提供 `ProtectedDirectoryHandoff`，只读取项目目录外、非符号链接且不可被所有用户写入的目录，并用原子取消文件向外部运行器发送取消请求。若传输方式没有取消通道，`cancel()` 必须返回 `cancel_unsupported`，运行结果保持 `runtime_unavailable`，不能写成已取消。未来接入独立服务时，只需增加一个适配器；请求构建、响应校验、证据复制和交付重算不随传输方式改变。适配器不能拥有项目完成状态，也不能自行签发生产回执。

### 3.3 状态机

场景运行状态固定为：

```text
prepared -> queued -> waiting -> cancel_requested -> received -> verified -> published
                                      \-> not_run
                                      \-> runtime_unavailable
                                      \-> failed
```

执行阶段和结果状态分开保存：执行阶段是 `prepared`、`queued`、`waiting`、`cancel_requested`、`received`、`verified`、`published`，结果状态是 `passed`、`failed`、`not_run` 或 `runtime_unavailable`。超时先调用 `cancel`。取消宽限期结束后，如果没有可信响应，结果状态为 `failed` 或 `runtime_unavailable`，已有部分输出只能作为诊断证据，不能进入 `published`。重复响应只能返回已发布的同一摘要，不能重新覆盖文件。

## 4. 请求记录和输入绑定

### 4.1 请求新增字段

`scene-render-request.schema.json` 增加以下必需结构：

| 字段 | 含义 | 来源 |
| --- | --- | --- |
| `input.criteria_sha256` | 当前验收标准的摘要 | 当前 `.pixsembly/verification/criteria.json` |
| `input.complex_input_sha256` | 当前页面的版本化输入摘要 | `input_digest.py:complex_input_sha256()` 从权威页面、设计、素材、结构化记录和场景输入重算；`cases.json` 只保存结果 |
| `input.scene_input_sha256` | 当前场景记录的摘要 | 当前场景记录重算 |
| `input.frontend_artifact_sha256` | 当前页面和路由实际可加载的不可变前端文件闭包摘要 | 前端运行产物清单中的 `artifact_closures`，不递归整个项目 |
| `input.environment` | 时钟、随机种子、语言、时区、主题、视口、DPR、浏览器、GPU、颜色空间、动效偏好、固定数据和资源回放条件 | `criteria.json`、场景记录和浏览器运行环境 |
| `input.asset_dependencies` | 当前场景实际读取的实体、状态、字体、模型材质、动画和降级文件 | `build_scene_payload()` |
| `input.target_summary_sha256` | 从规范化动作参数投影得到的目标摘要 | 请求动作；不接受调用者单独填写另一份目标事实 |
| `output_contract` | 已有文件和捕获文件的摘要模式、动作绑定和用途 | 请求构建器 |

`RunInputBinding` 由 `prepare_scene_run()` 从当前权威文件生成，至少包含 `project_id`、`revision`、`page_id`、`scene_id`、`case_id`、`criteria_sha256`、`complex_input_sha256`、`scene_input_sha256`、`scene_payload_sha256`、`renderer_payload_sha256` 和 `frontend_artifact_sha256`。`frontend_artifact_sha256` 的规范化正文固定为版本、项目、修订、页面、路由、入口，以及按安全相对路径排序的 `{path, role, size, sha256}`；它不能包含 `.pixsembly/verification`、报告、缓存、未加载的其他页面文件、运行结果、证据路径和签名字段。源码清单和生产构建产物清单分开保存；浏览器实际加载资源的摘要必须与前端运行产物清单一致。

### 4.2 动作展开

请求动作按以下顺序展开，并保留每一步的目标参数。目标实体、状态、事件、时间轴和采样点只以动作参数为事实来源；`target_summary_sha256` 由这些参数规范化后计算，不单独接受 `input.target`。

```text
prepare -> load -> ready -> state/scene_transition ->
scene_assert_state -> scene_timeline_trigger -> scene_timeline_mode ->
seek -> capture -> teardown
```

失败注入、页面隐藏、路由离开、上下文丢失和取消都必须作为明确动作出现。动作序号从 0 连续递增；请求构建器遇到缺少实体、状态、时间轴、采样点或输出文件时立即失败，不过滤缺失项继续构建。

## 5. 响应、回执和项目内场景记录

### 5.1 响应 Schema

新增 `scene-run-binding.schema.json`，并把项目内的 `*-renderer.binding.json` 纳入 Schema 校验。记录至少包括：

- 当前用例、执行、运行、场景和两份输入摘要；
- 请求副本、响应副本、每个输出副本和回执的项目内路径及 SHA-256；
- 与响应逐项相同的动作、目标参数、状态和观察；
- 浏览器结果摘要和场景结果摘要，明确两者不能互相替代；
- `published_status`、失败阶段和不可重试原因。

响应中每个动作都必须带请求中声明的目标参数。生产模式下，`passed` 和 `failed` 动作都必须带 `before`、`after`、`stable` 快照；`not_run` 动作必须带结构化原因。失败响应还必须保存已执行的前置动作，不能只保存顶层错误。

### 5.2 回执摘要

本阶段不升级生产协议版本，继续使用 `receipt_payload_version: "1.0"`。在 `1.0` 内把响应正文、动作观察和输出清单摘要列为生产必需字段；如果未来采用 `1.1`，必须先更新 `CONTEXT.md`、产品方案、Schema、版本常量和迁移测试。签名正文明确包含：

- 当前请求摘要和响应正文摘要；
- 每个动作的序号、动作名、目标参数、状态、错误和观察摘要；
- 输出的相对路径、用途、来源动作、大小和 SHA-256；
- 失败阶段、错误编号、重试性、确定性条件和性能采样窗口。

回执正文排除签名自身、密钥编号、正文摘要自身和传输临时字段。`verify_scene_renderer_receipt()` 在当前生产版本中拒绝缺少响应绑定字段、跨 `request_id`、跨 `execution_id`、过期或跨服务实例的回执；测试夹具可以显式标记为 `test_only`，不能进入生产报告。重放规则固定为：同一 `request_id + request_sha256` 的同一响应摘要可以幂等返回；同一 `request_id` 的不同请求或响应必须拒绝。

### 5.3 输出文件

输出白名单继续使用两种摘要模式：

- `declared`：输入或已有文件，必须提供请求预期 SHA-256；
- `generated`：运行时捕获文件，必须绑定具体 `capture` 动作和输出路径。

交接模块在响应到达时校验源文件，复制到项目内后再次读取和计算 SHA-256。响应中的输出路径、回执中的输出摘要、项目内副本和绑定记录四者不一致时，状态为 `failed`。

## 6. 浏览器和场景的同一次运行

运行顺序固定为“准备 `RunInputBinding` 和场景请求 → 浏览器观察页面行为 → 外部场景运行器观察绘制和资源 → 发布组合绑定”。浏览器签名证据只绑定运行开始前已经固定的输入绑定和 `request_sha256`，不要求事后改写浏览器证据。新增的 `scene-run-binding.schema.json` 只组合两份独立证据，交付时重新验证浏览器绑定、请求、响应、回执和输出副本。两者都绑定同一个 `case_id`、`execution_id`、`run_id`、`criteria_sha256`、`complex_input_sha256`、`scene_input_sha256` 和 `frontend_artifact_sha256`。场景响应不能覆盖浏览器失败，浏览器成功也不能覆盖场景 `not_run` 或 `runtime_unavailable`。

浏览器证据增加：

- 实际加载的前端入口、构建文件和素材摘要；
- 触发场景请求时的请求摘要；
- 场景响应和项目内绑定记录的摘要；
- 页面状态、实体状态、时间轴采样点和字体结果的对应关系。

真实 3D 页面还要检查 DOM、2D 和 3D 层共享同一坐标变换、焦点入口和事件回放；普通 DOM 页面成功不能替代 3D 层证据。

## 7. 交付重算和阶段门禁

`delivery.py` 在 `check` 和 `complete` 前重新执行：

1. 从当前权威页面、设计、实体、状态、时间轴、测量、素材和场景输入重算 `complex_input_sha256`，不读取用例中现成的摘要；
2. 从当前场景记录重建 `scene_payload` 和 `renderer_payload`；
3. 重新读取请求、响应、回执、项目内副本和浏览器绑定记录；
4. 重新计算动作、响应、输出和前端产物摘要；
5. 比较页面要求层级、阶段门禁、测试、构建、隔离和安装状态。

旧请求、旧前端清单、旧字体、旧素材、旧运行记录和部分输出只能作为历史诊断资料，不能参加当前交付。阶段 A-D 的门禁继续写入 `.pixsembly/verification/stage-gates.json`；`report`、`build-manifest`、`check` 和 `complete` 都要验证门禁输入和前置关系。门禁判定不能只读取报告中的布尔字段：A 必须有范围、设计、素材和前端动作及其结果；B 必须有当前浏览器或场景用例结果、负向用例结果和适用的运行记录；C 必须有交付重算、测试、构建和安全检查结果；D 必须有包外安装、manifest 和 CLI 检查结果。空文件、手写报告状态、失败命令或缺少适用测试时，阶段保持 `not_run`。

## 8. 模块实施顺序

### 阶段 1：权威输入和版本策略

先修订 `CONTEXT.md`、产品方案、`input_digest.py`、前端运行产物清单和请求/响应/回执/场景绑定 Schema，固定 `RunInputBinding`、页面级前端文件闭包、环境字段和生产回执仍使用 `1.0` 的规则。

通过条件：权威输入变化、当前页面入口或已加载文件变化会使旧绑定失效；无关页面文件变化不会改变当前页面摘要；伪造 `cases.json` 摘要不能通过准备和交付检查。

### 阶段 2：请求、响应和绑定 Schema

新增 `scene-run-binding.schema.json`，固定 `RunInputBinding`、响应版本、输出来源动作、失败状态和组合证据字段；增加纯规范化函数和篡改测试。生产回执保持版本 `1.0`，只在当前版本内把响应、动作和输出摘要列为必需字段。

通过条件：所有新请求和绑定都能由 Schema 校验；缺少 `criteria_sha256`、`scene_input_sha256`、响应摘要、动作观察或输出来源动作时拒绝；旧生产回执不因测试兼容路径而通过。

### 阶段 3：场景运行深模块

修改 `scene_execution.py`、`scene_renderer.py`、`renderer_bridge.py` 和请求/响应 Schema。先迁移现有 `workflow.py` 调用，再删除重复的请求等待和证据复制逻辑。

通过条件：所有场景请求只通过一个接口生成、等待、校验和发布；重复请求、超时、取消、缺少输出、非法路径和旧回执都有明确状态。

### 阶段 4：场景绑定记录和取消状态

新增 `scene-run-binding.schema.json`，让 `delivery.py` 和 `workflow.py` 使用同一个读取和校验函数。绑定记录必须覆盖失败、`not_run`、`runtime_unavailable` 和通过四种状态。

通过条件：替换任一请求、响应、动作观察、错误、输出、前端文件或绑定字段时，`check` 必须失败。

### 阶段 5：浏览器同运行绑定

修改 `browser_runner.py`、`browser-driver.mjs` 和 `cases.py`，把前端产物摘要、场景请求摘要、场景响应摘要和实体/时间轴观察写入同一用例结果。

通过条件：浏览器通过但场景不可用时，复杂页面不能通过；场景通过但浏览器交互失败时，复杂页面不能通过；两者来自不同运行编号时必须拒绝。

### 阶段 6：交付和包外安装

修改 `delivery.py`、`completion.py`、`stage_gates.py`、`references/renderer-provider.md` 和 Skill 打包测试。构建临时包后，在包外目录执行 CLI、Schema 加载和最小 `init -> build-cases` 流程。

通过条件：当前文件变化、门禁变化、包文件变化、依赖路径变化或运行记录过期时，`check` 和 `complete` 都拒绝；包外安装不依赖仓库路径。

## 9. 测试矩阵

| 测试类别 | 必须覆盖 |
| --- | --- |
| 请求构建 | 前端产物摘要、确定性条件、实体/状态/时间轴目标、动作顺序、输出模式和缺失输入 |
| 交接状态 | 幂等、重复响应、等待超时、取消宽限期、响应目录权限和符号链接 |
| 响应校验 | 目标参数、动作快照、失败前置动作、输出摘要、回执版本和响应摘要 |
| 证据重算 | 修改请求、响应、观察、错误、输出、前端文件、绑定记录和执行编号 |
| 浏览器合并 | 页面成功/失败与场景成功/失败的组合，运行编号和输入摘要不一致 |
| 交付门禁 | `report -> build-manifest -> check -> complete` 中任一记录变化或阶段未通过 |
| 包外安装 | manifest、Schema、CLI、最小流程和安装后文件修改 |

本地测试分成三组：纯协议和 Schema 测试、真实 Chromium WebGL 样例与受限 `canvas_2d` 运行测试、生产浏览器与外部运行器验收。测试适配器和临时 WebGL 样例的回执必须标为测试用途，不能将测试结果提升到 `3d_ready`。真实外部运行器仍需提供固定入口、同一前端产物、同一输入摘要、真实动作观察、输出文件和独立签名回执。

## 10. 停止条件

以下条件出现时停止提升页面层级，并保存已完成的输入和失败证据：

- 没有最终前端产物摘要，或外部渲染器使用的产物与浏览器加载的产物不同；
- 目标状态、时间轴、采样点或失败动作没有实际观察；
- 回执没有绑定响应、动作和输出，或签名已过期；
- 输出文件未通过白名单、来源动作和 SHA-256 校验；
- 浏览器、场景、字体、测量或资源生命周期证据来自不同运行；
- 没有真实外部运行器时，任何 `webgl_3d`、`mixed`、模型、Rive 或 Lottie 页面要求。

这些条件只会把结果保留为 `runtime_unavailable`、`not_run`、`failed` 或已验证的较低页面层级，不会自动生成默认 3D 画面。
