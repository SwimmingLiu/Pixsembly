# Pixsembly V2 具体实施与交付方案

日期：2026-08-20  
状态：已独立评审；协议、证据和交付门禁已接入，真实外部 3D 运行仍待接入

这份方案把产品方案、业务词汇和体验规范转换为可执行的工程任务。它只描述当前代码可以逐步接入的能力，不把测试替身、登记的入口文件或外部服务的请求输入写成真实 3D 已完成。

## 1. 目标和边界

页面交付需要形成一条可以复核的记录链：

```text
设计记录和素材
  -> 规范化输入摘要
  -> 页面与场景检查用例
  -> 浏览器或受信场景运行
  -> 状态、时间轴、资源和截图证据
  -> 当前版本的交付检查
  -> Skill 包安装检查
```

每一层都必须绑定当前 `project_id`、`revision` 和执行编号。缺少实际运行证据时，只能使用 `not_run`、`runtime_unavailable` 或 `failed`。`passed` 只表示该项在当前输入和当前环境中已经执行并且证据完整。

当前实现边界如下：

| 能力 | 当前状态 | 可写入交付结论 |
| --- | --- | --- |
| DOM 页面、静态素材和受限 `canvas_2d` | 已有实现和测试 | 可以达到 `static_ready` 或 `2d_ready` |
| `canvas_2d` 状态图和序列帧 | 协议和参考渲染器已有，需按页面资料验证 | 资料、运行和视觉证据都齐全时达到 `dynamic_2d_ready` |
| WebGL、模型、Rive、Lottie、`mixed` | 只有外部请求边界和关闭式占位入口 | 没有受信外部运行记录时只能是 `runtime_unavailable` |
| Skill 打包和包外安装 | 已有独立构建器和 manifest 校验 | 可以单独标记 `installable`，不能替代页面完成 |

本阶段不把以下内容伪装成已经具备：真实 WebGL 或模型运行时、Rive/Lottie 生产运行时、固定浏览器矩阵、GPU 性能记录、独立外部渲染服务和生产签名密钥。

## 2. 不可改变的判断规则

### 2.1 输入与输出分离

输入摘要只能包含会改变页面结果的声明性内容，不得包含运行结果、签名、证据路径或性能观察。运行结果必须引用输入摘要，不能反向修改输入摘要。

`skills/pixsembly/scripts/pixsembly/input_digest.py` 的 `complex_input_sha256()` 作为唯一入口。摘要至少覆盖：

- 页面、设计总说明、页面状态、交互和时间轴记录；
- 当前页面实际使用的实体、素材、字体、模型、材质、动画和降级素材；
- 视口、DPR、浏览器、语言、时区、主题、动效偏好、固定数据和失败注入条件；
- 场景输入、渲染器入口、运行依赖及其文件校验值。

以下字段始终从输入投影排除：`receipt`、`signature`、`key_id`、`performance_observation`、`renderer_receipt_path`、`renderer_receipt_sha256`、运行结果和证据路径。文件引用必须先解析为项目内安全相对路径，再绑定实际文件 SHA-256。

任何页面结构、状态、时间轴、字体、实际引用素材、渲染器文件或验收标准改变，都必须改变摘要；只改变历史运行记录或未被当前场景引用的素材，不得改变摘要。

### 2.2 实际状态优先

状态用例必须按登记的事件执行，再从浏览器插桩或场景渲染器观察读取最终状态。页面返回“已完成”、外部响应返回空 `observation`、或报告中的布尔字段，都不能替代实际观察。

### 2.3 渲染能力不能越级

参考渲染器只执行声明范围内的平面 `canvas_2d`：屏幕坐标、普通透明合成、静态图、状态图和序列帧。出现父子变换、世界坐标、相机投影、遮罩、非普通混合、深度测试、光照、后处理、模型、Rive、Lottie 或 `webgl_3d` 时，必须选择受信外部渲染器；没有可用外部运行时就返回 `runtime_unavailable`，不能生成一个 2D Canvas 来冒充结果。

### 2.4 证据必须绑定运行

外部响应、生命周期快照、捕获文件清单和签名回执必须相互绑定：

```text
request_id
  -> 请求正文摘要
  -> response 正文摘要
  -> 每个动作 observation 摘要
  -> 输出文件路径、大小和 SHA-256 摘要
  -> receipt 正文摘要和签名
```

修改响应动作、观察、错误或输出文件后，原回执必须验证失败。重复 `request_id` 要么返回同一响应，要么明确拒绝；不能覆盖旧响应。

## 3. 记录和 Schema 设计

### 3.1 页面、实体和资料

权威输入文件仍然是：

| 记录 | 文件或入口 | 责任 |
| --- | --- | --- |
| 页面、状态、交互和时间轴 | `scope/pages.json`、`design/design.json` | 页面结构、状态迁移、键盘和路由 |
| 实体表 | `design/entities.json` 或设计记录引用 | 实体 ID、父子关系、锚点、局部/世界变换、视觉范围、热区、碰撞范围、数据绑定 |
| 素材清单 | `.pixsembly/assets/assets.json` | 原始文件、透明背景、统一画布、状态素材、序列帧、三视图、模型和降级文件 |
| 测量记录 | `design/measurements.json` | 采样区域、读数、单位、字体候选、工具版本、置信度和容差 |
| 状态矩阵 | `design/state-matrix.json` | 初始状态、事件、目标状态、打断、恢复、失败和降级 |
| 时间轴记录 | `design/timelines.json` | 关键帧、循环边界、采样点、动效偏好和参考图绑定 |

动态实体的最小资料不是一张单帧图，而是可运行状态集合：每个 `state_id` 要有进入/离开条件、打断和恢复规则、统一画布、根锚点、透明关键帧或动画片段、结束帧和降级素材。序列帧要记录帧率、循环边界、DPR 和 alpha 处理。3D 实体还要记录模型、材质、纹理、骨骼、动画、单位、坐标约定、正/侧/背参考、相机和处理记录。资料不完整时，页面层级只能停留在资料登记或平面结果。

### 3.2 场景请求

`scene-render-request.schema.json` 版本保持 `1.0`。`scene_renderer.py:build_external_renderer_request()` 负责把当前场景转换为请求，不负责执行外部程序。请求必须包含：

- 项目、版本、执行、运行、用例、页面和场景 ID；
- `criteria_sha256`、`complex_input_sha256`、`scene_input_sha256`、`scene_payload_sha256`、`renderer_payload_sha256` 和页面级 `frontend_artifact_sha256`；这些值由当前权威文件重新计算，不能直接采用 `cases.json` 中的摘要；
- 渲染器 ID、版本、入口、运行时 SHA-256、依赖文件及传输/隔离方式；
- `scene_input_sha256`、`scene_payload_sha256`、`renderer_payload_sha256`；
- 实体、实体状态、状态事件、时间轴目标、时间轴模式、采样点和失败注入；
- 完整动作序列：`prepare`、`load`、`ready`、`state`、`seek`、`capture`、`teardown`，以及实际用到的 `scene_transition`、`scene_assert_state`、`scene_timeline_trigger`、`scene_timeline_mode`、`scene_assert_timeline`、`lifecycle`、`inject_failure` 和 `cancel`；
- 捕获文件允许目录、输出约束、超时、取消宽限期和网络策略。

输出白名单中的每个文件必须声明 `sha256_mode`：已有输入文件使用 `declared` 并提供 `sha256`，运行时捕获文件使用 `generated`，并绑定到具体的 `capture` 动作和输出路径。运行时生成文件的摘要由响应和签名回执提供，交付时重新读取文件计算并比较；不能把一个可选的摘要字段同时解释为两种含义。

请求构建时如果实体、时间轴、状态或允许输出文件缺失，必须立即失败。不得过滤掉找不到的时间轴或动作后继续构建。

### 3.3 场景响应和生命周期观察

`scene-render-response.schema.json` 要求响应逐项返回请求动作的 `sequence`、动作名、目标参数、状态、观察时间和结构化 `observation`。已完成动作的 `observation` 必须通过 `validate_lifecycle_observation()`，并包含：

- `before`、`after`、`stable` 三个完整快照；
- `observed`、来源、状态、作用域、单位、完整性和时间戳；
- 图片、字体、缓冲区、画布、监听器、计时器、纹理数量和纹理内存；
- 目标实体/状态/时间轴/采样点的实际结果。

失败响应也要返回已执行动作的观察、失败阶段、错误编号、是否可重试和上下文恢复结果。动作序号必须从 `0` 连续到最后一个已执行动作，之后未执行的动作要以 `not_run` 和原因表示；已执行的 `passed` 或 `failed` 动作都必须有 `before`、`after`、`stable` 快照。仅返回一个 `failed` 动作或任意空对象不能通过。

### 3.4 运行记录和签名

`receipt_crypto.py` 的场景回执正文固定包含：项目绑定、渲染器版本、输入摘要、动作观察摘要、输出清单摘要、生命周期顺序、性能记录和有效期。签名内容不包括签名自身，但包括：

- 规范化的完整响应摘要；
- 每个动作的 `before`、`after`、`stable` 快照摘要；
- 每个输出的相对路径、大小、SHA-256 和用途；
- 错误对象和失败阶段（如果存在）。

`renderer_bridge.py:consume_renderer_response()` 在复制响应前重新计算这些摘要，验证回执和每个输出文件。生产模式没有受信签名密钥、协议版本或独立执行身份时，结果必须是 `runtime_unavailable`。

## 4. 模块实施任务

### 4.1 输入摘要和记录验证

文件：`input_digest.py`、`design_records.py`、`experience_records.py`。

实施顺序：

1. 为页面、实体、状态矩阵、时间轴和场景输入建立稳定投影测试；
2. 对文件引用统一使用安全相对路径，并在摘要中记录当前字节校验值；
3. 在 `build-cases`、`run-cases`、`check` 和 `build-manifest` 中调用同一个摘要入口；
4. 输入变化时标记旧用例和旧运行结果为 stale，不能删除历史证据；
5. 检查未被当前场景引用的素材不会进入当前摘要。

停止条件：任一运行结果可以在输入摘要不变的情况下绑定到另一份页面、场景、素材或渲染器文件时，停止交付检查并先修复摘要边界。

### 4.2 场景 payload 和动作展开

文件：`scene_renderer.py`、`cases.py`。

实施顺序：

1. `build_scene_payload()` 先加载并校验场景、实体、测量、时间轴和状态矩阵；缺少被引用记录直接抛出 `SceneRendererError`；
2. 从浏览器步骤中保留目标实体、目标状态、事件、时间轴 ID、时间轴模式、采样点和失败参数；
3. `build_external_renderer_request()` 按请求动作顺序展开所有步骤，不再只提取 `scene_seek`；
4. 为每个动作生成唯一序号，并在响应校验中逐个比较动作名、序号、目标参数和采样点；
5. 对 `capture` 生成项目内安全的相对输出路径，路径必须落在请求允许目录内。

停止条件：目标状态为 `celebrating` 的用例在外部响应只报告默认状态时仍能被标记通过，停止并补充响应参数和实际状态比较。

### 4.3 外部渲染交接

文件：`renderer_bridge.py`、`executor.py`、`executor_worker.py`、`isolated.py`。

实施顺序：

1. `persist_renderer_request()` 使用 `request_id` 做幂等写入，拒绝同 ID 的不同正文；
2. 独立执行程序只读取请求并返回响应，不接收项目进程提供的生产私钥；
3. 传输层限制在 `stdio_jsonl`、`unix_socket` 或已登记的本地服务；网络策略和取消方式写入请求；
4. `consume_renderer_response()` 校验响应 Schema、动作完整性、生命周期观察、签名身份、有效期、输入摘要、响应摘要和输出摘要；
5. 输出文件复制到当前执行目录后重新计算 SHA-256，再保存响应、回执和文件清单；
6. 超时先发送 `cancel`，超过宽限期标记 `failed` 或 `runtime_unavailable`，禁止把部分捕获文件作为成功结果。

生产执行的停止条件：没有固定版本的外部入口、完整依赖清单、服务实例、隔离身份、签名密钥和响应摘要绑定时，不得把结果提升到 `3d_ready`。

### 4.4 浏览器事件和资源观察

文件：`browser-driver.mjs`、`browser_runner.py`、`workflow.py`。

浏览器驱动要支持并记录：

- 真实点击、键盘、拖拽、触摸、焦点、路由和 URL；
- `visibilitychange`、`pagehide`、路由离开、`webglcontextlost` 和恢复；
- 字体加载完成后的实际字体族、字号、字重、行高和字距；
- 完整可访问性树、焦点路径、画布实体的 DOM 镜像或等效控件；
- 页面截图、场景截图、差异图、控制台错误、资源加载和释放结果。

不能实现的动作必须返回带原因的 `not_run`，不能调用页面同名方法作为替代。挂载、卸载、重新进入至少各执行一次；监听器、计时器、纹理、缓冲区和画布数量在稳定等待后比较，无法取得完整计数时保持 `not_run`。

### 4.5 视觉和时间轴验收

文件：`cases.py`、`verification.py`、`visual_compare.py`、`delivery.py`。

每条时间轴至少展开 `start`、`trigger`、`mid`、`end`、`reduced_motion`，再合并关键帧、循环边界、打断点和取消点。每个采样点明确：

- 是否有同尺寸参考图；
- 参考图 SHA-256、比较区域、DPR、颜色空间和差异阈值；
- 只有轨道值和不变量检查，还是需要像素比较。

字体、渐变、毛玻璃、阴影、圆角、排版和实体锚点的读数必须绑定输入图、测量区域、工具版本、候选字体、实际加载结果和容差。没有实际事件或实际截图时，视觉用例不能通过。

### 4.6 交付判定

文件：`delivery.py`、`completion.py`、`workflow.py`。

交付检查必须重新读取当前文件并重新计算：

1. 设计、页面、素材、前端和检查用例的校验值；
2. 当前场景 payload 和渲染器 payload；
3. 最新运行结果、响应、回执、输出文件和浏览器证据；
4. 页面层级、所需用例、测试、构建、安全和隔离状态；
5. Skill bundle manifest 和包外安装结果。

页面层级按实际证据重新计算：

| 页面要求 | 必须全部满足 |
| --- | --- |
| `static_ready` | 页面结构、静态素材和静态视觉用例通过 |
| `2d_ready` | 受限 Canvas 实际运行、截图和资源观察通过 |
| `dynamic_2d_ready` | 状态、时间轴、动效偏好和动态视觉用例通过 |
| `3d_ready` | 外部运行记录与当前前端使用同一入口、同一依赖、同一输入摘要，且动作、快照、输出和签名全部通过 |

页面要求的层级高于当前实际层级时，项目保持 `incomplete`。Skill 包 `installable` 只能说明包自身可安装。

## 5. Skill 交付

公开 Skill 只包含 `skills/pixsembly`，由 `scripts/build_skill_bundle.py` 生成到全新目录 `pixsembly/`。构建步骤固定为：

1. 检查 `SKILL.md`、`scripts/`、`schemas/`、`requirements.txt` 和 references 存在；
2. 拒绝符号链接、字节码、`__pycache__` 和非普通文件；
3. 复制后生成 `manifest.json`，记录每个文件的相对路径、大小和 SHA-256；
4. 在包外目录运行 `verify_bundle()`，确认 manifest 与实际文件逐一相等；
5. 执行包内 CLI 的 `--help`、Schema 加载和最小 `init -> build-cases` 流程；
6. 修改任意安装文件后，验证必须失败。

`.codex/skills/pixsembly-cut` 是独立的素材裁切 Skill，不能通过链接依赖项目外文件；其脚本和文档要分别运行测试。两个 Skill 的安装状态分别记录，不把素材裁切通过写成 Pixsembly 页面通过。

## 6. 分阶段执行和测试门槛

### 阶段 A：协议和输入边界

修改：输入摘要、场景 Schema、动作展开、回执摘要。  
测试：`test_scene_renderer.py`、`test_receipt_crypto.py`、`test_renderer_bridge.py`、`test_schema_contracts.py`、`test_verification_cases.py`。  
门槛：缺失时间轴、错误目标状态、空 observation、改写响应和改写输出都必须失败。

### 阶段 B：浏览器和资源生命周期

修改：`browser-driver.mjs`、`browser_runner.py`、浏览器证据合并。  
测试：`test_browser_checks.py`、`test_workflow_evidence.py`、`test_frontend_adapters.py`。  
门槛：真实事件、字体、焦点、路由离开、上下文丢失和重复挂载的证据缺失时保持 `not_run` 或 `failed`。

### 阶段 C：交付重算和失败关闭

修改：`delivery.py`、`completion.py`、`workflow.py`、最终报告 Schema。  
测试：`test_delivery_manifest.py`、`test_completion.py`、`test_execute_fail_closed.py`、`test_end_to_end.py`。  
门槛：旧运行、旧缓存、部分输出、未签名外部响应和 `runtime_unavailable` 都不能提升页面层级。

### 阶段 D：Skill 包和包外验证

修改：`build_skill_bundle.py`、Skill 文档、references 和安装测试。  
测试：`test_installation.py`、`test_skill_layout.py`、`test_pixsembly_assets.py`。  
门槛：全新目录可安装、manifest 完整、包内 CLI 可加载，包外运行不依赖项目路径。

### 每个阶段的共同检查

```bash
rtk python3 -m unittest discover -s tests -q
rtk python3 -m compileall -q skills tests
rtk git diff --check
python3 /Users/swimmingliu/.agents/skills/oil-tone/scripts/tone_lint.py <changed-markdown-files>
```

测试输出中负向 CLI 用例预期打印错误并不等于测试失败；最终报告要同时记录退出码和测试摘要，不能只复制终端文本。

### 阶段门禁记录

阶段 A-D 不另设一套任务队列，而是写入 `.pixsembly/verification/stage-gates.json`，并绑定现有动作阶段：A 绑定 `scope`、`design`、`assets`、`frontend`，B 绑定 `verification`，C 绑定 `verification` 和 `delivery`，D 绑定 `delivery` 的 Skill 安装检查。记录保存阶段状态、输入文件摘要、动作定义摘要、命令结果摘要、负向条件和前一阶段门禁摘要。`report` 生成记录，`build-manifest`、`check` 和 `complete` 重新计算并比较；记录缺失、输入文件变化、命令结果变化、前置摘要不一致或任一阶段不是 `passed` 时，不能生成或验证交付清单。阶段 D 只证明 Skill 包可以在包外目录安装，不能提升页面层级。

## 7. 外部 3D 接入的准入清单

只有下列条件全部满足，才实现或接入真实 3D 运行时：

- 外部入口和全部运行依赖有固定版本和 SHA-256；
- 运行器接收的请求摘要与最终交付前端当前摘要相等；
- 浏览器实际加载同一入口和依赖，能够报告 WebGL 上下文、模型、纹理和字体状态；
- 目标实体、目标状态、事件、时间轴和采样点逐项可观察；
- 每个生命周期动作有完整 `before`、`after`、`stable` 快照；
- 回执签名绑定响应正文、动作观察、错误对象和输出文件；
- 固定浏览器、视口、DPR、字体、时钟、随机种子、GPU 和颜色空间已经记录；
- 重复挂载、路由离开、上下文丢失、资源失败和取消路径有真实观察；
- 失败时页面有设计中登记的降级状态，且错误编号、资源清单和恢复结果可复核。

任一条件缺失，结果保持 `runtime_unavailable` 或 `not_run`，不能使用普通 DOM、单帧位图、测试替身或外部报告中的自报字段补齐。

## 8. 最终交付检查

交付前按以下顺序运行：

1. `init`、范围确认、设计确认和素材登记；
2. `generate` 生成前端候选，检查复杂场景状态；
3. `build-cases` 生成当前版本全部用例；
4. `run-cases` 执行浏览器用例和可用的场景运行；
5. `report` 生成报告，确认缺失环境被标记为 `not_run` 或 `runtime_unavailable`；
6. `check` 重新读取并校验所有当前输入、运行结果和证据；
7. `build-manifest` 生成交付清单；
8. 在全新临时目录构建并验证 Pixsembly Skill 包；
9. 只有所有必需页面达到要求层级、所有必需用例通过、测试/构建/安全/隔离状态通过时，才允许 `complete`。

当前环境没有真实外部 3D 运行时，因此本项目的实际交付结论应保持为可安装 Skill、可执行协议和受限 2D 能力；任何 3D 页面都必须在引入受信运行时后重新执行完整检查。
