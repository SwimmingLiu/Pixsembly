# Pixsembly V2 实现说明

日期：2026-08-17  
状态：本地实现和单元测试已覆盖主要规则；真实执行环境尚未完成

本文对应仓库中的实现目录 `skills/pixsembly/`。它说明代码已经实现什么、各模块如何协作，以及哪些结果必须在真实环境中补做。方案要求见 [技术方案](2026-08-15-pixsembly-v2-technical-design.zh-CN.md)。

## 1. 实现边界

公开入口只有一个 `pixsembly` Skill。代码和 Schema 放在 Skill 安装目录内，运行时不依赖仓库相对路径。目标项目中的所有运行记录放在 `.pixsembly/`。

代码遵守以下限制：

| 限制 | 实现方式 | 失败结果 |
| --- | --- | --- |
| 输入可核对 | 保存相对路径、字节副本、SHA-256、设备号和 inode；跨文件记录绑定 `project_id`、`revision` 和源文件校验值 | 拒绝使用变化或越界的输入 |
| 写入可恢复 | 先写临时文件，完成校验后发布；记录事务和备份，只恢复本次事务仍拥有的文件 | 保留用户后来替换的文件 |
| 权限来自授权 | 命令、路径、网络、环境变量和 secret 只从当前 `scope/authorization.json` 读取 | 返回 `runtime_unavailable` 或 `ask_user` |
| 结果来自真实运行 | 生产命令需要独立执行程序签名的运行记录；浏览器需要真实服务签名的 `session_receipt` | 不发布结果，项目保持未完成 |
| 失败不变成成功 | 容器、浏览器、网络限制、图片服务或证据不可用时保存明确失败状态 | `runtime_unavailable`、`not_run`、`failed` 或未完成 |
| 完成可复核 | `check` 和 `complete` 从磁盘重新读取文件并计算校验值 | 缺文件或校验变化时停止 |

## 2. 目录和模块

公开文件：

```text
skills/pixsembly/
├── SKILL.md
├── browser-driver.mjs
├── requirements.txt
├── schemas/
├── references/
└── scripts/
    ├── pixsembly.py
    └── pixsembly/
```

内部模块按职责划分：

| 模块 | 文件 | 主要职责 |
| --- | --- | --- |
| 文件和 Schema | `contracts.py`、`schemas.py`、`__init__.py` | 读取 JSON、校验 Schema、固定序列化、计算 SHA-256、检查安全路径 |
| 项目和任务 | `state.py`、`actions.py`、`locks.py`、`snapshots.py`、`journal.py` | 初始化项目、领取任务、保存输入副本、租约、恢复和事务记录 |
| 用户确认 | `confirmations.py`、`event_protocol.py` | 生成确认请求、验证签名事件、记录答复和拒绝原因 |
| 授权 | `scope.py` | 生成和读取 `scope/authorization.json`，检查命令、路径、环境变量、secret 和网络 |
| 页面和设计 | `requirements.py`、`design_records.py`、`experience_records.py` | 校验页面清单、页面说明、设计版本、场景、实体、测量、时间轴、差异和 `requirement_id` |
| 图片 | `assets.py`、`image_tool.py`、`transparency.py` | 素材清单、图片服务请求、PNG 检查和透明背景处理 |
| 前端 | `frontend.py`、`react_adapter.py`、`vue_adapter.py`、`static_html_adapter.py`、`write_plan.py` | 技术栈检查、候选代码、路由、入口、数据接入和文件写入 |
| 运行 | `isolated.py`、`executor_worker.py`、`execution.py`、`receipt_crypto.py` | 容器参数、执行请求、签名运行记录、输出清单和生产失败处理 |
| 浏览器 | `browser_runner.py`、`browser-driver.mjs`、`verification.py`、`cases.py`、`entrypoints.py` | 检查用例、页面服务、步骤、截图、焦点、无障碍、动画和会话记录 |
| 交付 | `visual_compare.py`、`delivery.py`、`runbook.py`、`completion.py` | 视觉比较、运行说明、报告、交付清单和完成检查 |

公开 JSON Schema 位于 `skills/pixsembly/schemas/`，每个对象禁止未列出的字段。原样保存的页面数据、动画关键帧和工具结果使用递归 `json_value`，只作为数据保存，不改变执行规则。复杂页面另外使用 `scene.schema.json`、`entity.schema.json`、`measurement.schema.json` 和 `timeline.schema.json`；`experience_records.py` 会检查它们是否绑定当前页面和版本。

## 3. 记录的共同字段

公开记录使用 `schema_version: "2.0"`，并根据记录类型保存：

```json
{
  "schema_version": "2.0",
  "project_id": "project-example",
  "revision": 3,
  "source_path": ".pixsembly/verification/cases.json",
  "source_sha256": "sha256:..."
}
```

路径必须是目标项目内的相对路径，拒绝绝对路径、`..`、`.`、反斜杠、设备文件和符号链接。输入记录同时保存设备号和 inode；文件被替换后，即使内容相同也需要重新领取或确认。

时间字段用于记录顺序，不进入内容校验值。固定输入产生的结构化结果使用稳定排序和固定序列化，便于比较和测试。

## 4. 任务和项目状态

`state.py` 维护 `project.json`；`actions.py` 维护 `.pixsembly/actions/queue.json`。`locks.py` 在项目锁内执行 `claim`、`record`、`confirm`、`reject` 和 `recover`，防止两个进程同时领取或发布同一个任务。

`claim` 执行以下操作：

1. 从磁盘重新读取项目、队列、授权和任务定义；
2. 检查任务为 `ready`、依赖已完成且没有其他运行任务；
3. 复制输入文件和目标项目的实际字节，保存 `project-copy-manifest.json`；
4. 生成一次性的 `execution_id` 和执行期限；
5. 原子更新任务状态为 `running`。

`recover` 只处理已过期或明确中断的执行。旧 `execution_id` 标记为 `abandoned`，旧目录中的结果不能再次提交。`record` 只接受当前租约内、任务定义校验值和输入快照都一致的执行。

## 5. 用户确认和授权

确认请求保存 `action_id`、一次性 `nonce`、确认类型、展示内容校验值、被确认文件校验值和过期时间。

- `verified_host_event`：验证宿主签名、事件编号、nonce 和展示内容校验值；nonce 只能消费一次。
- `declared_user_response`：保存用户答复原文和宿主消息编号；它能记录流程，不能证明调用者一定是用户。

公开 `confirm`、`reject` 不接受 `actor` 参数，也没有模块可以直接把文件写入确认目录。拒绝必须包含原因，并建立新的 `action_id`。页面清单、设计版本、素材清单、命令、路径、隔离设置、网络、环境变量、secret 或 `criteria.json` 发生变化时，旧确认失效。

授权文件至少包含：允许命令和参数、工作目录、修改和创建路径、镜像摘要、网络模式和目的地、普通环境变量名称、secret 名称、`page_server`、页面清单校验值和设计版本校验值。执行程序每次重新读取它，不接受调用者传入的授权副本。

## 6. 执行记录和容器

生产 `execute` 只向独立执行程序提交：

```json
{
  "schema_version": "2.0",
  "kind": "execute_request",
  "execution_id": "exec-...",
  "action_spec_sha256": "sha256:...",
  "project_root": "/服务配置的项目路径",
  "project_copy": ".pixsembly/actions/executions/exec-.../scratch/project"
}
```

`project_root` 只是定位信息，`project_copy` 必须由 `execution_id` 推导，不能接受调用者提供的任意执行目录。独立执行程序必须与自身配置的受信项目根目录比较。请求不包含命令、网络、环境变量、secret 值、私钥或任意输出路径；执行程序从任务和授权记录重新读取这些内容。

生产 `runtime-receipt.json` 由独立执行程序签名，至少包含：

- `execution_id`、`action_spec_sha256`、项目编号和版本；
- 实际命令、工作目录、镜像摘要、网络模式和网络限制记录；
- 普通环境变量名称和值摘要、secret 名称；
- 执行开始和结束时间、退出码；
- 执行前后文件清单，以及输出文件的相对路径、大小、权限和 SHA-256。输出复制不跟随符号链接，并在复制前后检查设备号、inode、大小、权限和 SHA-256。

`receipt_crypto.py` 使用固定公钥验证签名。运行记录缺失、来源错误、签名错误、任务定义不一致或输出文件校验不一致时，`record` 不发布文件，结果为 `runtime_unavailable` 或 `failed`。测试注入记录必须带 `test_only: true`，不能参加生产报告和 `complete`。

`isolated.py` 生成 Docker/Podman 参数：固定镜像摘要、非 root、只读根文件系统、临时 `/tmp`、`no-new-privileges`、删除额外 capability、进程和资源上限、只挂载本次执行目录和只读 secret。项目原目录、用户主目录、SSH、云配置、系统密钥和其他工作区不会挂载。没有容器或必要网络限制服务时，生产命令直接停止。

普通环境变量从授权的 `env_snapshot` 读取，没有实际值的名称不传入。secret 不进入 argv、普通环境变量、日志或运行记录。带外部目的地时，签名网络限制记录必须与 `execution_id`、任务定义校验值、网络模式、网络名称、目的地和 `network_instance_id` 一致；独立执行程序还要从受保护的 `PIXSEMBLY_NETWORK_INSTANCE_ID` 核对同一编号。页面服务的授权记录如果声明环境变量或 secret，当前浏览器驱动无法转发这些值，检查直接停止。

## 7. 页面、浏览器和证据

`requirements.py` 校验每个页面、state、弹层、interaction、keyboard 和 motion 的 `requirement_id`、入口、预期结果、视口、`render_mode` 和 `required`。`design_records.py` 校验页面说明、设计稿、设计版本和差异记录；`experience_records.py` 校验复杂页面的场景、实体、测量和时间轴文件，以及参考画布、性能预算和跨文件引用；未解决差异或缺少复杂页面资料不能确认设计版本。

复杂页面的校验还要确认动态素材可以执行，而不是只有一张参考图：序列帧检查统一画布、锚点、帧数、帧率、透明背景和边缘残留；Rive/Lottie 检查运行时版本、入口、输入映射和外部引用；3D 模型检查模型格式、材质、纹理、单位、左手/右手坐标约定、朝向、原点、缩放、包围范围、法线、UV、骨骼绑定姿势、动画片段、处理工具、补充视图和降级图；程序化绘制检查规则、参数范围、固定随机种子或时间和预算。实体的 `asset_contract`、场景降级素材和素材清单必须能够互相解析。

`cases.py` 为必需要求生成最低检查：

| 要求类型 | 检查 |
| --- | --- |
| `page` | `route`、`responsive`、`accessibility`，需要视觉检查时增加 `visual` |
| `state` 或弹层 | `state`，需要视觉检查时增加 `visual` |
| `interaction` | `interaction` |
| `keyboard` | `interaction`、`keyboard_focus` |
| `motion` | `motion`、`reduced_motion` |

`browser_runner.py` 只接受当前 `execution_id` 对应的项目副本。页面服务来自授权的 `page_server`，或独立执行程序提供的 `base-url`；宿主机不启动项目服务。

生产浏览器服务先对 `session_receipt` 签名，记录绑定浏览器版本、会话、视口、镜像摘要、驱动 SHA-256、`execution_id`、`action_spec_sha256` 和 `run_id`。用例完成并写出证据后，服务再对最终证据绑定记录签名，绑定具体 `case_id`、执行后的项目副本清单和每个证据文件的校验值。`receipt_sha256` 只检查本地记录是否被替换，不能替代这两份签名。

证据先写入执行目录，再发布到 `.pixsembly/verification/`。浏览器不能启动时记录 `not_run`；浏览器已经启动但步骤或断言失败时记录 `failed`。两种结果都不能通过完成检查。`source: injected-runner` 的测试结果不能进入生产报告。

浏览器驱动把固定数据注入 `window.__PIXSEMBLY_FIXTURE__`。生成的 React、Vue 和静态 HTML 页面必须实际读取这个值，并保留 `undefined` 和 `null` 的区别。

动画检查记录实际 `delay`、`duration`、`easing`、关键帧、结束状态和所需中间画面；复杂页面的时间轴验收还要记录时间轴编号、触发点、等待时间、动效优先级、同时运行上限、打断方式和结束状态。`reduced_motion` 单独使用 `prefers-reduced-motion: reduce` 检查。页面要求不播放动画时，结果明确写为“无动画为通过”。复杂场景还要记录实体状态、父子变换、局部和世界位置、Z 层、透明边缘、相机、材质、光照、坐标变换和性能结果。

动态视觉至少固定开始、触发前、过渡中、结束和 `reduced-motion` 五个采样点，并对资源加载、资源失败、WebGL 不可用、上下文丢失、视口变化、断网和性能超预算各执行一次检查。每个采样点保存截图、画布或 DOM 状态、当前时间、实际字体、资源加载结果、控制台错误和数值差异。画布还必须有 DOM 镜像或等效键盘入口，不能把画布像素当作唯一的可访问内容。

验收记录用 `capture_points` 保存这五个采样点。复杂场景性能用例用 `performance_budget` 写明阈值，执行结果用 `performance_observation` 保存实际值、比较结果、测量来源和采样时间；缺少实际值，或任一实际值超出阈值，都不能记为通过。性能预算只描述允许范围，不能代替浏览器运行记录。

## 8. 前端适配器和文件写入

`frontend.py` 只支持：React 19/Vite 7/React Router 7、Vue 3.5/Vite 7/Vue Router 4，以及不使用包管理器的静态 HTML。Node.js 24、npm 11、TypeScript、单客户端应用根目录和锁文件要求按技术栈严格检查；SSR、monorepo、其他包管理器和未识别版本直接停止。

三个通用适配器读取当前页面说明、设计版本、素材清单、数据接入方式和已有项目文件，生成路由、状态、交互、数据读取、焦点、动画、响应式规则以及 `requirement_id` 到源码文件的映射。页面布局、文字和普通控件使用代码实现，未登记素材不能作为整页或大块背景图。已初始化的复杂视觉页面会先校验场景、实体、测量、时间轴和渲染器契约；具备内置参考渲染器的 `canvas_2d` 页面生成真实画布、DOM 镜像和场景脚本。`webgl_3d`、`mixed` 或需要模型、Rive、Lottie 的页面，在外部渲染器契约、入口文件和运行时校验值完整时生成不执行 2D 绘制的桥接候选入口，并标记 `runtime_unavailable`；缺少这些记录时停止。桥接候选不属于复杂场景交付，普通 DOM 文件也不能替代它。

`data_access.mode` 只能是 `api`、`fixture`、`local` 或 `none`。来源缺失时停止生成，运行说明写“待确认”。

`write_plan.py` 生成 `frontend/write-plan.json`，其中记录候选文件、目标相对路径、原文件校验值、候选校验值、设备号、inode、授权路径和 `requirement_id` 映射。发布前重新读取所有输入；符号链接、并发替换、原文件校验值变化或路径越界时，不写入用户项目并返回 `ask_user`。

## 9. 图片处理

`assets.py` 要求设计来源、页面说明和素材清单中的可见元素编号完全一致，并检查来源文件仍在项目内。每项图片记录真实文件、SHA-256、尺寸、格式、透明度、使用位置和检查结果。

`image_tool.py` 生成请求时不包含密钥，记录 `request_id`、`action_id`、请求校验值、调用次数、输出路径和失败原因。生产代码只能通过 `service_client` 取得图片字节和服务记录；记录必须绑定 `request_id`、`action_id`、`output_path` 和输出文件校验值，并由图片服务签名。没有服务时返回 `runtime_unavailable`，记录验证失败时不创建图片文件。

`transparency.py` 只移除与画布边缘相连的背景，保留主体内部同色区域和白色高光，并检查白边、背景残留、主体缺口和多背景显示。

## 10. 报告、运行说明和完成检查

`verification.py`、`delivery.py` 和 `completion.py` 使用当前 revision 的文件和结果。`report`、`check` 和 `complete` 先按 revision 过滤，再按时间、`run_id` 和文件名为每个 `case_id` 选择最近结果；旧结果只保留用于记录。

`runbook.py` 只从已执行记录读取技术栈、包管理器、安装、启动、测试、构建和数据接入方式。没有实际记录时写“待确认”，不根据 `package.json` 猜测命令。

`delivery.py` 生成 `delivery/manifest.json`，列出源码、图片、设计资料、页面清单、检查报告和运行说明的相对路径、大小、权限和 SHA-256。`completion.py` 从磁盘重新读取这些文件，验证任务依赖、运行记录签名、证据和输出清单；缺少任何必需内容时拒绝 `completed`。

安装、测试和构建分别写入 `install_status`、`test_status` 和 `build_status`。这些字段只能来自带有 `purpose` 的已验证运行记录；命令参数或 `package.json` 不能代替执行结果。包管理器也只从实际执行记录中的命令判断，不能从 `package.json` 的字段猜测。静态 HTML 没有包管理器和构建工具时，安装和构建可以是 `not_applicable`，但仍需完成页面服务和浏览器检查。

## 11. 本地测试和真实缺口

本地测试覆盖：

- Schema、版本、路径、符号链接和未知字段；
- 任务领取、输入快照、租约、并发、事务和恢复；
- 用户确认、nonce、授权路径、环境变量和网络目的地；
- 图片请求、PNG 解码、尺寸、透明度和失败不写文件；
- React、Vue、静态 HTML 的路由、固定数据和文件写入；
- 浏览器步骤、键盘、焦点、动画、无障碍、截图和结果选择；
- 报告、运行说明、交付清单和输入变化后的过期处理。
- 复杂页面的 `render_mode`、场景、实体、测量、时间轴 Schema 以及动态实体透明状态、三视图共同比例和 `model_spec.reference_context` 要求。

当前环境仍缺少：

1. Docker/Podman 真实隔离运行和恶意脚本、恶意页面测试；
2. 独立执行程序、网络限制服务和生产签名运行记录；
3. 三个干净代表项目的安装、启动、测试、构建和真实浏览器检查；
4. Chromium、Firefox、WebKit 的截图、动画、reduced-motion、无障碍和控制台结果；
5. 真实图片服务、透明图片和多背景检查；
6. 从真实项目目录重新建立交付清单并执行 `check`、`complete`。

复杂页面还需要在真实环境补做三项独立检查：浏览器运行期间项目副本不能被页面或页面服务修改；浏览器服务签名必须覆盖具体用例和最终证据，而不是由本地协调器追加字段；网络限制服务必须证明容器实际加入签名记录中的网络实例。只有这些记录取得以后，性能、动画和截图证据才可以进入生产交付。

在这些结果取得以前，文档只能写“已实现规则”“本地测试通过”或“未执行”，不能写成生产交付已经完成。
