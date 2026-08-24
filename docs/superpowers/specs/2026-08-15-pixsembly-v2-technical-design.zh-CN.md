# Pixsembly V2 技术方案

日期：2026-08-17  
状态：代码和本地测试已覆盖主要规则；真实容器、浏览器、网络限制服务和图片服务尚未运行

本文只说明 Pixsembly 如何保存输入、限制写入、运行任务、记录结果和判断完成。产品范围和交付目标见 [产品与系统方案](2026-08-15-pixsembly-v2-product-and-architecture.zh-CN.md)，页面文件的分工见 [ADR 0001](../../adr/0001-experience-spec-is-authoritative.md)。

## 1. 判断标准

Pixsembly 最终交付的是能运行、能检查、能重新读取的前端项目。因此每条规则都回答一个具体问题：

| 问题 | 规则 |
| --- | --- |
| 这次处理的输入是什么？ | 保存文件相对路径、字节副本、SHA-256、设备号和 inode。输入变化会使依赖它的结果过期。 |
| 谁可以写文件？ | 生成阶段只写候选目录；发布阶段只写当前授权和写入方案列出的路径。 |
| 命令真的运行过吗？ | 生产命令由独立执行程序在隔离环境运行，并返回签名的 `runtime-receipt.json`。调用者提交的 JSON 不能证明运行发生。 |
| 浏览器真的检查过吗？ | 真实浏览器服务签名 `session_receipt`，并绑定执行编号、驱动、镜像和证据。 |
| 网络真的受到限制吗？ | 代理或防火墙返回签名的 `network_policy_receipt`，独立执行程序还要用受保护的网络实例编号核对实际连接的实例。容器 label 只能记录，不能限制连接。 |
| 文件结果是谁生成的？ | `runtime-receipt.json` 列出执行前后文件清单和输出详情；`record` 重新读取文件并核对校验值。 |
| 什么时候可以标记完成？ | `check` 和 `complete` 从磁盘重新读取交付内容、报告、任务和运行记录，不能接受调用者传入的完成布尔值。 |

## 2. 组件和权限

| 组件 | 可以读取 | 可以写入 | 明确不能做的事 |
| --- | --- | --- | --- |
| Pixsembly CLI | 项目记录、任务队列、授权和运行记录 | `.pixsembly/` 下的记录和候选文件 | 不在生产路径启动项目命令，不读取 secret，不生成生产签名 |
| 目标项目 | 用户资料和源代码 | 通过 `publish` 授权的前端文件 | 不修改 `.pixsembly/` 伪造运行结果 |
| 独立执行程序 | 任务、授权、项目副本和服务配置 | 隔离环境中的项目副本、`runtime-receipt.json` | 不接受调用者传入的命令、私钥、secret 或任意绝对路径 |
| 隔离环境 | 固定项目副本、授权环境变量和只读 secret | 项目副本中的输出 | 不访问未授权网络，不写宿主项目 |
| 网络限制服务 | 当前 `execution_id`、模式和目的地 | 网络限制记录 | 不以请求字段或 label 代替实际限制 |
| 浏览器服务 | 检查用例、固定数据和页面服务地址 | 截图、JSON 证据和 `session_receipt` | 不在宿主机启动页面服务，不接受未绑定执行的证据 |
| 图片服务 | 图片请求和授权 secret | 图片文件和图片服务记录 | 不返回与请求不一致的文件；记录无效时不能留下文件 |

## 3. 目录和文件归属

```text
.pixsembly/
  project.json
  scope/
    pages.json
    authorization.json
  design/
    version.json
    design-document.md
    scenes/...
    entities/...
    measurements/...
    timelines/...
  assets/
    registry.json
    ...图片素材...
  frontend/
    generation.json
    write-plan.json
    manifest.json
    candidates/<execution-id>/...
  actions/
    queue.json
    executions/<execution-id>/
      execution.json
      project-copy-manifest.json
      scratch/
        project/...
        outputs/...
        snapshots/...
  verification/
    criteria.json
    acceptance.json
    entrypoints.json
    cases.json
    runs/run-<id>.json
    screenshots/...
    evidence/...
  final-report.json
  delivery/
    manifest.json
    runbook.md
```

文件只能由负责它的模块写入：

| 文件 | 写入模块 | 发布前检查 |
| --- | --- | --- |
| `scope/pages.json` | `init` 和范围确认流程 | Schema、唯一的 `requirement_id`、`project_id`、`revision` 和输入校验值 |
| `scope/authorization.json` | 确认流程 | 命令、路径、网络、环境变量、secret、镜像和 `pages_sha256` |
| `design/version.json` | 设计任务和确认流程 | 引用文件存在、校验值一致、页面元素一致、没有未解决差异；复杂页面还要引用设计总说明、场景、实体、测量和时间轴记录 |
| `assets/registry.json` | 素材任务和确认流程 | 文件存在、格式、尺寸、透明度、公开路径和校验值 |
| `frontend/candidates/` | 三个前端适配器 | 只在当前执行目录内，不能覆盖用户源码 |
| `frontend/write-plan.json` | `generate` | 目标路径、原文件校验值、候选校验值、授权路径和 `requirement_id` 映射 |
| 用户项目源码 | `publish` | 授权、相对路径、符号链接、设备号、inode 和并发替换 |
| `frontend/manifest.json` | `publish` | 已发布源码、源码校验值、路由、入口和输入版本 |
| `verification/cases.json` | `build-cases` | 页面清单、criteria、入口、设计版本和固定数据 |
| `verification/runs/` | `run-cases` | `run_id`、`execution_id`、`case_id`、criteria、浏览器会话记录和证据校验值 |
| `final-report.json` | `report` | 只读取当前版本结果，不接受调用者传入完成状态 |
| `delivery/manifest.json`、`runbook.md` | `build-manifest` | 文件可重新读取，运行说明只引用实际执行记录 |

所有公开 JSON 使用 JSON Schema Draft 2020-12。对象明确列出 `properties`、`required` 和 `additionalProperties: false`；路径、版本、状态、时间、校验值和数组长度使用固定格式。Schema 只检查字段形状，模块还要检查跨文件引用、依赖、用户确认和结果唯一性。

### 3.1 复杂视觉页面

页面的静态图片只表示一个时刻，不能单独定义 3D 场景、角色状态、相机运动或字体。页面 `render_mode` 为 `canvas_2d`、`webgl_3d` 或 `mixed` 时，`design/version.json` 必须引用以下记录：

| 记录 | 必须写清楚的内容 |
| --- | --- |
| 设计总说明 | 全部页面、页面说明、参考图片、状态、交互说明和交互状态示例 |
| 场景记录 | 坐标系、参考画布到运行视口的缩放方式、相机、光照、父子变换、遮罩、混合、深度和透明排序、Z 层、实体编号、时间轴、帧时间、绘制调用、纹理内存和首屏就绪上限，以及降级画面 |
| 实体表 | 实体编号、父节点、锚点、局部和参考画布坐标、坐标空间、Z 层、素材 key、数据绑定、视觉范围、独立的交互热区、碰撞范围、交互方向和所有可见状态 |
| 测量记录 | 渐变端点、模糊、阴影、圆角、尺寸、字号、行高、字体、字重、字距、采样区域、颜色空间、提取方法和允许差异 |
| 时间轴记录 | 触发点、等待时间、持续时间、缓动、关键帧、循环方式、结束状态、动效优先级、同时运行上限、打断方式和 reduced-motion 行为 |

实体的单帧参考图不能直接变成循环动画或 3D 模型。加载、奔跑、庆祝、跳跃等动作需要透明序列帧、Rive 文件、模型或明确的程序化绘制规则；需要从平面图制作模型时，至少要有正面、侧面和背面参考，并固定这些视图共用的画布尺寸、投影方式、比例、锚点和中性姿态。每个状态都要在实体表中有素材 key，并能在素材清单中找到文件或生成规则。3D 素材的 `model_spec` 还要记录模型格式、单位、左手/右手坐标约定、上方向、前方向、原点、缩放、包围范围、法线、UV、材质、纹理颜色空间、透明模式、骨骼绑定姿势、动画片段、处理工具版本、参数、输出校验值和静态降级图；每个状态使用 `animation_clip_ids` 绑定片段。

测量记录中的字体是实际实现所用的字体，不是图片中的字形名称。无法确认原字体时，记录选择的替代字体、选择依据和测量误差；验收按记录的字体和误差检查，不把图片文字当作可直接复制的 CSS 字体。

复杂页面的五类记录必须相互引用并属于同一页面。场景记录引用的实体和时间轴必须存在，实体引用的时间轴必须存在，时间轴的目标必须指向已声明的实体、相机或场景。实体交互使用的热区要与视觉素材分开记录，输入坐标需要说明如何从屏幕坐标转换到画布或世界坐标。没有这些引用和坐标变换，页面无法在不同视口、DPR 或输入方式下重复实现。只保存最终屏幕坐标，无法处理相机运动、父节点变化或视口变化，也不能作为复杂场景记录。

## 4. 项目和任务状态

项目状态只能使用：`not_started`、`ready`、`running`、`waiting_for_user`、`completed`、`failed`、`stale`、`abandoned`。

| 当前状态 | 事件 | 条件 | 下一状态 |
| --- | --- | --- | --- |
| `not_started` | `init` | 项目说明有效，目标目录允许初始化 | `ready` |
| `ready` | `claim` | 任务可处理、依赖完成、授权有效 | `running` |
| `running` | 需要用户决定 | 当前任务仍在租约内 | `waiting_for_user` |
| `waiting_for_user` | `confirm` | 事件绑定当前任务、文件和校验值 | `ready` |
| `waiting_for_user` | `reject` | 事件绑定当前任务且有原因 | `ready` 或 `failed` |
| `running` | `record` | 结果、运行记录和输出通过检查 | `ready`、`waiting_for_user` 或 `completed` |
| 任意非 `completed` | 输入或授权变化 | 依赖校验值、版本或确认失效 | `stale` |
| `ready`、`stale`、`abandoned` | `complete` | 当前报告和交付清单通过 | `completed` |

任务状态只能使用：`ready`、`running`、`waiting_for_user`、`completed`、`failed`、`abandoned`、`stale`。每个任务保存 `phase`、`kind`、`depends_on`、输入快照、`scope_required`、`output_contract` 和 `action_spec_sha256`。

默认依赖为：

```text
scope -> design -> assets -> frontend -> verification -> delivery
```

领取任务时创建一次性的 `execution_id`，保存执行期限和项目副本。租约过期后只能由 `recover` 放弃旧执行并创建新的任务；旧执行永远不能提交结果。

## 5. 公开命令

下表省略所有命令共有的 `--project-root`：

| 命令 | 前置条件 | 成功结果 | 必须停止的情况 |
| --- | --- | --- | --- |
| `init --project-file` | 项目说明有效，目录尚未初始化 | 建立 `.pixsembly/`、`project.json`、`queue.json` 和初始任务 | 文件缺失、Schema 无效、已有冲突目录 |
| `next` | 项目和队列可读 | 返回一个可处理任务，或明确说明等待、运行、失败或完成 | 队列损坏、依赖循环、输入读不到 |
| `claim --action-id` | 任务为 `ready`，依赖完成 | 创建 `execution_id`、输入快照、项目副本和租约 | 输入变化、授权过期、复制失败、已有运行任务 |
| `execute --execution-id` | 执行未过期，任务和授权校验值一致 | 保存 `execute_response` 和生产运行记录 | 没有独立执行程序、容器或网络限制不可用、记录签名不匹配 |
| `record --execution-id --result` | 结果来自当前执行的 scratch | 校验并发布允许的输出 | 结果越界、输出不在记录清单、校验值变化、执行编号不匹配 |
| `confirm --action-id --event` | 当前确认请求有效 | 保存确认事件并推进任务 | 事件不匹配、nonce 重用、内容变化 |
| `reject --action-id --event` | 当前确认请求有效且有原因 | 保存拒绝事件并建立后续任务 | 事件不匹配、原因为空、请求已消费 |
| `status` | 项目记录可读 | 返回项目、任务、租约和完成状态 | 记录损坏或版本不一致 |
| `recover` | 有过期或中断的执行 | 放弃旧执行并建立可重试任务 | 执行未过期或目录无法隔离 |
| `generate --adapter` | 页面、设计、素材和确认记录有效 | 生成候选文件、`generation.json` 和 `write-plan.json` | 输入不是当前版本、确认缺失、技术栈不支持 |
| `publish` | 写入方案、授权和原文件校验值有效 | 发布源码并生成 `frontend/manifest.json` | 候选变化、原文件被替换、路径越界、输入未确认 |
| `build-cases` | 页面清单和 `criteria.json` 有效 | 生成绑定当前 revision 的 `cases.json` 和入口 | 要求编号、设计引用或验收记录缺失 |
| `run-cases` | 有当前 `execution_id`、页面服务和浏览器环境 | 保存运行记录、截图、证据和浏览器会话记录 | 缺少执行编号直接停止；环境不可用写 `not_run`；断言失败写 `failed` |
| `report` | 当前源码、用例、结果和运行记录可读 | 生成当前 `final-report.json` | 结果过期、证据缺失、要求未覆盖、记录不匹配 |
| `build-manifest` | 报告和交付文件可读 | 生成 `delivery/manifest.json` 和 `runbook.md` | 文件缺失、报告失败、运行说明没有来源 |
| `check` | 交付清单存在 | 重新读取清单、报告、证据并返回结果 | 任意校验值变化、报告和清单不一致、缺生产运行记录 |
| `complete` | `check` 通过，任务和授权有效 | 标记 `project.json.status=completed` | 有未完成任务、缺真实执行或浏览器证据、只有调用者自报结果 |

`claim` 返回的 `execution_id` 必须原样传给 `execute`、`record` 和带执行上下文的 `run-cases`。`generate` 产生的写入方案只能被 `publish` 消费一次；输入或授权变化后必须重新生成。

## 6. 执行和隔离

### 6.1 项目副本

`claim` 按 `execution_id` 创建：

```text
.pixsembly/actions/executions/<execution-id>/
  execution.json
  project-copy-manifest.json
  scratch/project/
  scratch/snapshots/
  scratch/outputs/
```

复制完成后保存每个文件的实际字节和 SHA-256。独立执行程序启动前重新校验全部输入；执行结束后比较前后清单，只把新增或修改文件复制到规范的 `scratch/outputs/`。复制时不跟随符号链接，并在复制前后检查设备号、inode、大小、权限和 SHA-256。

### 6.2 执行请求和运行记录

生产 CLI 只提交以下定位信息：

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

`project_root` 不能改变服务配置的受信根目录，`project_copy` 必须由 `execution_id` 推导，不能接受调用者提供的任意执行目录。独立执行程序必须重新读取任务和授权，不接受请求中的命令、网络、环境变量、secret、私钥或任意绝对路径。

生产 `runtime-receipt.json` 必须由独立执行程序签名，并绑定 `execution_id`、`action_spec_sha256`、实际命令、工作目录、固定镜像摘要、网络模式、网络限制记录、环境变量名称和值摘要、开始和结束时间、退出码、执行前后文件清单以及输出文件详情。Pixsembly 用固定公钥验证签名；私钥不能进入 CLI 进程、项目目录、argv、普通环境变量、日志或交付文件。

来源为 `injected-executor` 或 `test_only: true` 的运行记录只能用于测试断言，不能参加报告、交付检查和完成判断。

### 6.3 容器参数

生产容器使用不可变镜像摘要、非 root 用户、删除全部 Linux capability、`no-new-privileges`、只读根文件系统、临时 `/tmp`、进程数和 CPU/内存上限、只读 secret 挂载，以及本次执行的项目副本作为唯一可写目录。项目原目录、用户主目录、SSH、云服务配置、系统密钥和其他工作区不能挂载。浏览器保持沙箱，不使用 `--no-sandbox`。

没有 Docker、Podman 或必要的网络限制服务时，生产 `execute` 返回 `runtime_unavailable`，不退回普通 subprocess。

### 6.4 网络和环境变量

网络模式只有：

| 模式 | 条件 |
| --- | --- |
| `none` | 目的地为空，容器没有网络。 |
| `isolated` | 使用明确的隔离网络，没有外部出口。 |
| `proxy` | 只能连接已授权代理，并取得签名的网络限制记录。 |

带外部目的地的任务必须验证 `network_policy_receipt` 的来源、`execution_id`、`action_spec_sha256`、模式、`network_name`、`network_instance_id`、`rules_sha256`、目的地、`enforced` 和有效期。独立执行程序还必须从受保护的 `PIXSEMBLY_NETWORK_INSTANCE_ID` 取得同一个网络实例编号，并核对运行记录中的编号。网络名称和 label 不能代替验证。

普通环境变量从授权的 `env_snapshot` 读取。快照中没有值的名称不传入；secret 以只读文件提供，执行结束后删除。

## 7. 页面检查和证据

`build-cases` 根据 `pages.json`、`criteria.json`、设计版本、入口和固定数据生成检查用例。每条用例包含 `case_id`、`requirement_id`、路由、浏览器、视口、DPR、固定数据、操作步骤、预期可观察结果和所需证据。

必需检查按页面要求展开：

| 页面要求 | 最低检查 |
| --- | --- |
| `page` | `route`、`responsive`、`accessibility`；需要视觉检查时增加 `visual` |
| `state` 或弹层 | `state`；需要视觉检查时增加 `visual` |
| `interaction` | `interaction` |
| `keyboard` | `interaction`、`keyboard_focus` |
| `motion` | `motion`、`reduced_motion` |

`render_mode` 为 `canvas_2d`、`webgl_3d` 或 `mixed` 的页面，除了页面、状态、交互和动画用例，还要做同尺寸、同 DPR 的场景截图和测量比较。场景中的每个实体都要检查位置、父子变换、Z 层、当前状态、透明边缘、数据绑定和交互方向；时间轴要检查触发点、持续时间、循环和结束状态；3D 还要检查材质、光照、相机裁剪面和模型降级。没有真实 3D 或复杂场景运行条件时，记录 `not_run`，不能用单张设计稿或普通 DOM 截图代替。

浏览器检查必须在当前执行副本中运行。页面服务只能来自授权的 `page_server`，或独立执行程序提供的 `base-url`；`page_server.network` 必须等于浏览器授权的网络模式。当前浏览器驱动不会转发页面服务声明的环境变量或 secret，因此这些字段只要非空就停止检查；`run-cases` 不在宿主机启动服务。

浏览器驱动必须来自固定镜像，或与服务配置中的 SHA-256 一致。浏览器服务先签名 `session_receipt`，记录浏览器类型和版本、会话编号、镜像摘要、驱动 SHA-256、`execution_id`、`action_spec_sha256` 和 `run_id`；用例完成后再签最终证据绑定记录，记录具体 `case_id`、执行后的项目副本清单和每个证据文件的校验值。两份记录都验证通过后，结果才可参加完成检查。

`receipt_sha256` 只检查本地运行记录文件是否被替换，不代替服务签名。截图和 JSON 证据先写入执行目录，再作为输出发布到 `.pixsembly/verification/`。只在内存中生成证据或只保存 expected 字段，不能参加完成检查。最终证据绑定记录缺失或只由本地程序补写时，结果保持 `not_run` 或 `failed`。

结果状态为：

| 状态 | 条件 | 能否通过完成检查 |
| --- | --- | --- |
| `passed` | 浏览器、页面服务、步骤、断言和所需证据都成功 | 可以，前提是其他条件也通过 |
| `failed` | 浏览器已启动，但步骤、断言、截图、动画、无障碍或控制台检查失败 | 不可以 |
| `not_run` | 浏览器、页面服务、固定镜像或执行环境没有启动 | 不可以 |
| `waived` | 有当前 exception，且问题不属于必需页面、构建、安全或隔离失败 | 按报告规则处理 |
| `not_applicable` | 检查标准明确说明技术栈不适用，并有替代检查 | 按报告规则处理 |

页面必须读取浏览器注入的 `window.__PIXSEMBLY_FIXTURE__`。`undefined` 表示没有注入数据，`null` 是明确的空值；生成代码不能把二者改成默认对象。

## 8. React、Vue 和静态 HTML

首版只支持以下组合：

| 类型 | 支持范围 |
| --- | --- |
| React | Node.js 24、npm 11、React 19、Vite 7、React Router 7、TypeScript、单个客户端应用根目录 |
| Vue | Node.js 24、npm 11、Vue 3.5、Vite 7、Vue Router 4、TypeScript、单个客户端应用根目录 |
| 静态 HTML | HTML、CSS、浏览器 ES Module，不使用包管理器或构建工具，由固定静态服务器打开 |

适配器读取当前页面说明、设计版本、素材清单、数据接入方式和已有项目文件，输出路由、入口、状态、交互、数据读取、焦点、动画、响应式规则和 `requirement_id` 到源码文件的映射。布局、文字和普通控件使用代码实现；未登记素材不能作为整页或大块背景图。已初始化的复杂场景会先校验场景、实体、测量、时间轴和渲染器契约；具备内置参考渲染器的 `canvas_2d` 页面生成真实画布、DOM 镜像和场景脚本。`webgl_3d`、`mixed` 或需要模型、Rive、Lottie 的页面，在外部渲染器契约、入口文件和运行时校验值完整时生成不执行 2D 绘制的桥接候选入口，并标记 `runtime_unavailable`；缺少这些记录时停止。桥接候选不属于复杂页面完成结果，普通 DOM 文件也不能替代它。

`data_access.mode` 只能使用 `api`、`fixture`、`local` 或 `none`。`api` 列出授权地址；`fixture` 列出固定数据或 `fixture_id`；`local` 列出项目内文件；`none` 不得有数据来源。来源缺失时停止生成，运行说明写“待确认”。

生成文件先进入候选目录。`frontend/write-plan.json` 保存目标路径、原文件校验值、候选校验值、设备号、inode、允许路径和 `requirement_id` 映射。发布时发现符号链接、并发替换或校验值变化，立即停止并返回 `ask_user`，不能覆盖用户文件。

## 9. 图片素材

`assets/registry.json` 为每个可见图片元素记录来源、文件路径、SHA-256、尺寸、格式、透明度、使用位置和检查结果。设计来源、页面说明和素材清单中的元素编号必须完全一致，多余、遗漏或未标注区域直接失败。

图片生成请求必须保存 `request_id`、`action_id`、请求校验值、模型、尺寸、格式、透明度和输出路径。生产代码只能通过外部图片服务客户端取得图片字节和签名记录；调用者提供的 `runner` 只用于本地测试。记录验证失败、输出路径越界或服务不可用时，不写图片文件。

透明处理只移除与画布边缘相连的背景，保留主体内部同色区域和白色高光；需要检查白边、背景残留、主体缺口和多背景显示。真实图片工具和多背景检查没有执行时，图片集成不能写成已完成。

## 10. 确认、授权和变化

用户确认只绑定当前文件和校验值。`verified_host_event` 要验证签名、事件编号、nonce 和内容校验值；`declared_user_response` 只保存用户答复原文和宿主消息编号，不能写成密码学证明。公开 `confirm`、`reject` 不接受 `actor` 参数，自动检查不能直接写确认目录。

授权记录至少列出：允许命令、工作目录、修改和创建路径、镜像摘要、网络模式和目的地、普通环境变量名称、secret 名称、`page_server`、页面清单校验值和设计版本校验值。命令执行器只接受当前授权中列出的命令和路径。

下列内容变化后，依赖它们的结果必须重新处理：页面清单、页面说明、设计稿、共享设计规则、素材文件、数据接入方式、固定测试数据、前端代码、浏览器或字体版本、视口或 DPR、`criteria.json`、验收步骤、检查器、隔离镜像、授权命令、授权路径和运行说明。旧结果保留用于记录，但不能参加当前完成检查。

## 11. 完成检查

`report`、`check` 和 `complete` 使用同一个结果选择规则：先按当前 `revision` 过滤，再按 `created_at`、`run_id` 和文件名选择每个 `case_id` 最近的一次结果。每个必需 `case_id` 必须恰好有一个当前结果；旧结果不能因为仍有 `current=true` 就参加检查。`final-report.json` 必须同时写入 `install_status`、`test_status` 和 `build_status`，三者都只能来自带有对应 `purpose` 的已验证运行记录。

完成检查从磁盘重新读取并校验：

1. `project.json`、任务队列和所有依赖任务；
2. 当前页面清单、设计版本、素材清单、授权和 `criteria.json`；
3. 前端源码、图片、`entrypoints.json`、`cases.json` 和当前运行结果；
4. 生产运行记录、网络限制记录、浏览器会话记录、证据和输出文件；
5. `final-report.json`、`delivery/manifest.json` 和 `runbook.md`。

缺少源码、图片、设计资料、页面清单、检查报告、运行说明、真实运行记录、真实浏览器会话记录或必需结果时，保持未完成。调用者传入的 `passed`、测试注入 runner、容器 label、任意非空文件和单元测试通过都不能替代缺失证据。

安装、测试和构建分别写入 `install_status`、`test_status` 和 `build_status`。这些字段只能来自带有对应 `purpose` 的已验证运行记录；从命令参数或 `package.json` 猜测步骤不算结果。静态 HTML 没有包管理器和构建工具时，可以记录 `not_applicable`，但仍需完成页面服务和浏览器检查。

## 12. 当前实现和剩余工作

本地代码已经覆盖 Schema、任务状态、确认事件、输入快照、授权、三个前端适配器、图片校验、浏览器步骤格式、安装/测试/构建状态、结果选择和交付清单的主要规则。当前环境尚未取得 Docker/Podman、网络限制服务、真实图片服务和固定浏览器的运行结果。

交付前仍需完成：

- 在没有仓库开发依赖的临时目录安装 Skill，并运行 CLI、Schema、图片解码和浏览器基本检查；
- 用恶意安装脚本和恶意页面检查宿主文件、越界写入、环境变量、未授权网络和后台进程；
- 在三个干净项目中完成 React、Vue 和静态 HTML 的安装、启动、测试、构建和浏览器检查；
- 取得真实执行程序、网络限制服务、浏览器服务和图片服务的签名记录；
- 从真实项目目录重新建立交付清单并执行 `check` 和 `complete`。
