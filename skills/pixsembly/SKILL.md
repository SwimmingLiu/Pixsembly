---
name: pixsembly
description: 根据产品资料、已有设计和目标前端项目，补充页面与图片素材，生成前端代码并完成检查。
---

# Pixsembly

当用户需要根据产品资料、设计稿、截图或已有前端项目完成页面时，使用这个 Skill。

先读取项目资料，整理页面、状态、交互、键盘操作、动画和检查尺寸。页面清单需要用户确认以后，才开始批量制作设计稿、图片或前端代码。页面行为来自页面说明；指定尺寸下的视觉效果来自用户确认的设计稿。

所有重要内容写入目标项目的 `.pixsembly/` 目录。不要依赖聊天记录保存页面范围、用户确认、输入版本或检查结果。

使用 `next` 查看一个待处理任务。需要执行时先调用 `claim`，只读取该次执行保存的固定输入副本，并在执行期限内使用 `record` 提交结果。需要用户确认时，只能使用当前确认请求对应的事件；公开命令不接受 `actor` 参数。

项目说明没有提供 `actions` 时，`init` 先建立 `scope` 任务。范围确认成功后，按 `scope -> design -> assets -> frontend -> verification -> delivery` 建立其余任务；项目说明提供了任务依赖时，以用户提供的依赖为准。

项目命令使用 `execute`。它只接受已经领取的任务和通过校验的 `scope/authorization.json`。Docker 或 Podman 不可用时，`execute` 返回 `runtime_unavailable`，不会在宿主系统启动项目命令。

项目命令和浏览器只能通过当前授权交给 Docker 或 Podman。运行时不可用时停止，不要在宿主系统直接执行项目脚本，也不要使用 `--no-sandbox`。

图片生成需要宿主明确提供图片服务客户端。Skill 会检查请求、PNG、尺寸和透明度，并在发布前保护旧文件。生产模式只接受外部服务客户端返回的图片字节和签名记录；调用者传入的 `runner` 只用于本地测试。没有可用的图片服务时，`generate_image` 返回 `runtime_unavailable`，不能用任意字节或测试图片代替真实结果。图片服务的密钥和网络权限不写入 Skill 文件，由当前任务的授权记录控制。

前端实现模块只在 `.pixsembly/frontend/candidates/` 下生成候选文件，并返回 `write_plan_files`。正式流程必须先运行 `init`，再生成 `frontend/write-plan.json`；安全写入流程会检查授权、目标路径、原文件校验值、设备号、inode 和符号链接。

公开流程按以下顺序使用：`generate` 生成候选文件和写入方案，`publish` 重新检查输入和授权后发布源码并生成 `frontend/manifest.json`，`build-cases` 生成检查用例，`run-cases` 通过容器内的 Playwright 驱动运行用例，`renderer-admission` 重算外部运行器、独立执行、构建产物和浏览器资源证据，`report` 生成检查报告，`build-manifest` 生成交付清单，最后使用 `check` 和 `complete`。

复杂场景的 `renderer-admission` 必须读取完整证据包和独立执行创建的只读项目副本。典型调用如下：

```bash
pixsembly renderer-admission \
  --project-root /path/to/project \
  --request /outside/evidence/request.json \
  --registration /outside/evidence/registration.json \
  --response /outside/evidence/renderer-response.json \
  --execution-receipt /outside/evidence/execution-receipt.json \
  --build-manifest /outside/evidence/build-artifact-manifest.json \
  --browser-resources /outside/evidence/browser-resources.json \
  --browser-session-receipt /outside/evidence/browser-session-receipt.json \
  --gpu-capabilities /outside/evidence/gpu-capabilities.json \
  --evidence-root /outside/evidence/exec-id/run-id \
  --runtime-root /outside/executions/exec-id/project \
  --allowed-origin http://127.0.0.1:4173 \
  --report-path .pixsembly/verification/admission/case-id.json
```

3D 页面只有在每个必需用例的准入报告为 `passed` 且 `production_eligible` 为 `true` 时，才能进入 `3d_ready`。缺少报告、证据包、只读项目副本、网络限制或真实 WebGL 观察时，结果保持 `runtime_unavailable`。

真正运行生产场景前先执行 `runtime-preflight`。它只检查 Node、Playwright、容器运行时、登记服务、网络策略回执、GPU 观察、固定浏览器驱动/镜像身份、固定运行器镜像和生产密钥配置，不启动项目代码，也不把预检通过写成页面通过：

```bash
pixsembly runtime-preflight --project-root /path/to/project \
  --registration /outside/registry/renderer.json \
  --network-policy-receipt /outside/network/exec-id.json \
  --gpu-capabilities /outside/browser/gpu.json
```

安装包通过 `pixsembly/bin/pixsembly` 提供上述命令。把这个目录加入 `PATH` 后即可运行；不需要设置 `PYTHONPATH`。`*_FILE` 密钥配置必须指向绝对路径下的受保护普通文件，登记、网络策略和 GPU 交接文件及其父目录也不能由组或其他用户写入；调用方创建的符号链接会被拒绝。

预检返回 `runtime_unavailable` 时，先补齐报告中列出的部署事实；不要改用本机进程、测试密钥或默认截图继续生产验收。

运行器接入包位于 `runner/`。它是项目外交接的独立 Node/Playwright 进程，不在宿主项目进程中启动；生产使用前必须固定 Node、Playwright、Chromium、登记、公钥、独立执行和网络限制。测试模式或缺少这些条件时只能返回 `runtime_unavailable`，不能进入 `3d_ready`。

没有容器运行时、固定浏览器镜像或浏览器驱动时，`run-cases` 只保存 `not_run` 记录；这类记录不能通过交付检查。

页面服务有两种来源：授权中的 `page_server`，或独立执行程序已经提供的 `base-url`。`run-cases` 不在宿主机启动项目服务。服务启动失败或没有浏览器服务签名记录时记录 `not_run`；浏览器已经启动但页面步骤失败记录 `failed`。

生产浏览器需要固定摘要的浏览器镜像、Docker 或 Podman、项目副本和 `browser-driver.mjs`。驱动在容器内运行，浏览器服务先为 `session_receipt` 签名，用例完成并写出证据后再为最终证据绑定记录签名，并把两份记录交给项目目录外的受保护交接文件。最终记录要绑定具体用例、执行后的项目副本清单和每个证据文件。测试注入 runner 产生的记录不能用于交付；`receipt_sha256` 只用于检查本地文件是否被替换，不能单独证明浏览器运行过。

生产场景运行器还必须先通过受保护的运行器登记记录。登记记录绑定入口、版本、服务实例、运行依赖、镜像、网络能力、公钥和有效期，并由登记服务签名。项目场景只能引用登记编号和登记文件校验值；没有签名登记、独立执行回执或适用的网络限制记录时，场景结果保持 `runtime_unavailable`。

浏览器驱动会记录当前路由实际收到的资源 URL、状态、内容类型、大小和字节 SHA-256。交付检查把构建产物、浏览器资源和场景运行器实际依赖按统一资源身份做双向差集比较。动态 chunk、CSS 引用、字体、Worker、Wasm、模型、纹理和着色器没有固定字节或没有登记时，不能进入生产通过路径。

场景等待超时后会写入带请求摘要、执行编号、运行编号、尝试编号和取消编号的取消记录，并等待取消确认。取消开始后到达的任何响应只能写入旧尝试诊断，不能发布或覆盖新尝试；协调器重启后先读取尝试记录，再处理响应。

生产用例还要同时保存绑定记录和结果 JSON。最终签名的文件清单必须正好覆盖绑定记录及其列出的截图等文件；结果 JSON 除最终浏览器运行记录外必须与绑定记录一致。

交付前需要完成真实的功能、键盘、焦点、无障碍、响应式、视觉、安装、测试和构建检查。命令用途必须在授权记录中明确标为 `install`、`start`、`test` 或 `build`，不能从命令参数猜测。最终报告分别保存 `install_status`、`test_status` 和 `build_status`；`delivery/manifest.json` 重新读取并校验通过以后，才可以把项目标记为完成。

报告还要生成 `.pixsembly/verification/stage-gates.json`，把协议和输入、浏览器与场景、交付重算、Skill 包四个阶段绑定到现有的 `scope -> design -> assets -> frontend -> verification -> delivery` 动作。`build-manifest`、`check` 和 `complete` 会重新计算门禁记录的输入文件、动作定义、命令摘要和前置关系；记录缺失或过期时不能生成或验证交付清单。Skill 包通过门禁只表示包外安装成功，不表示页面已经完成。

页面清单中的每个页面、state、interaction、keyboard 和 motion 都有唯一的 `requirement_id`。`criteria.json` 独立于设计版本；修改 criteria 后，使用旧校验值的检查结果不能继续使用。

页面包含 2D 画布、3D 或复杂合成时，把页面的 `render_mode` 写成 `canvas_2d`、`webgl_3d` 或 `mixed`，并先准备设计总说明、场景、实体、测量、时间轴和状态矩阵记录。设计版本还要提供 `design_index`，覆盖页面、参考图、交互要求、实体、状态、时间轴和测量记录。设计总说明包含全部页面、参考图片、状态和交互示例；场景记录坐标系、参考画布到运行视口的缩放方式、相机、父子变换、遮罩、混合、深度和透明排序、层级、帧时间、绘制调用、纹理内存、首屏就绪上限和降级画面；实体表记录父节点、锚点、局部和参考画布坐标、Z 层、素材 key、数据绑定、视觉范围、独立的交互热区、碰撞范围、交互方向和所有状态；测量记录渐变、模糊、阴影、圆角、字号、字体、排版、采样区域、颜色空间、单位换算、工具版本和允许差异；时间轴记录触发点、等待时间、关键帧、持续时间、循环、结束状态、动效优先级、同时运行上限、打断方式和 reduced-motion。场景、实体、时间轴和状态矩阵的编号必须互相引用，坐标变换和交互热区必须能追溯。

填写这些记录时，先阅读包内的 `references/complex-scene-records.md`、`references/design-record-format.md` 和 `references/record-format.md`。其中的字段说明与 `scene.schema.json`、`entity.schema.json`、`measurement.schema.json`、`timeline.schema.json`、`state-matrix.schema.json` 和 `scene-run-binding.schema.json` 一致；记录之间的引用、文件校验值和动态验收采样点不能省略。安装后的 Skill 不依赖仓库外的方案文件；仓库中的产品方案和技术方案只作为维护时的背景资料。

一张参考图不能代替角色循环或 3D 素材。动态实体需要透明序列帧、Rive、模型或程序化绘制规则；需要制作模型时至少提供正面、侧面和背面参考，并保证这些参考共用画布尺寸、投影方式、比例、锚点和姿态编号。还要记录模型格式、单位、左手/右手坐标约定、材质、纹理颜色空间、骨骼绑定姿势、动画片段、处理工具和输出校验值。模型的 `content_status` 为 `validated` 才能进入交付；`registered_only` 只能表示已登记，不能作为 3D 运行结果。图片中直接画出的文字不能直接复制为网页字体，必须记录实际字体和替代依据。资料不完整时，只能单独整理已经明确的静态部分，不能把复杂视觉页面标记为完成。

动态状态用例必须执行从初始状态到目标状态的已登记事件，再读取渲染器或页面返回的实际状态并保存状态截图。状态矩阵要为每个动态实体状态记录进入条件、离开条件、可观察结果和稳定的验收要求编号，交付阶段不能只覆盖默认状态。这里的验收要求编号不是包含输入摘要的运行用例 `case_id`；后者由 `build-cases` 生成并绑定当前环境。只打开页面观察默认画面，不能证明其他状态存在。状态记录还要保证从初始状态可达，并固定循环、打断、恢复位置、根节点位移和锚点。场景输入只传入当前页面从实体、状态、时间轴目标、模型材质与动画、字体及降级画面实际引用的素材；素材清单中未被当前页面使用的文件不能被浏览器加载。

复杂页面还必须带版本化的场景渲染器契约。契约生命周期是 `prepare`、`load`、`ready`、`state`、`seek`、`capture`、`teardown`，并绑定场景、素材和字体校验值、渲染器版本、DOM 镜像、降级路径以及六项性能指标。外部渲染器还要声明入口文件、`runtime_dependencies` 及每个文件的 SHA-256，并通过 `scene-render-request.schema.json` 和 `scene-render-response.schema.json` 交换执行请求、动作观察、输出和失败状态。运行记录中的 `scene_payload_sha256`、`renderer_payload_sha256` 和 `receipt_payload_sha256` 分别绑定场景输入、实际渲染输入和运行记录正文；`receipt_payload_sha256` 使用版本化正文规则排除自身、签名字段和传输临时字段，旧的 `payload_sha256` 只用于迁移兼容。外部运行器的传输、取消、输入绑定和回执要求见 `references/renderer-provider.md`。内置参考渲染器只支持使用屏幕坐标的 `canvas_2d` 静态图片、透明状态图片和序列帧，不执行父子变换、相机投影、遮罩、裁剪、非普通混合、深度测试、光照或后处理；记录包含这些内容时直接停止。`webgl_3d`、`mixed`、世界坐标、模型、Rive 和 Lottie 需要受信任的外部渲染器。没有对应渲染器时，只生成请求输入并记录 `runtime_unavailable`；适配器不把普通 DOM、单张图片或页面自报指标写成复杂页面完成结果。

外部渲染器的生产交接按固定顺序进行：先保存请求，再在项目目录外的受保护目录中等待同一 `request_id` 的响应。等待时间不能超过请求的 `timeout_ms`，命令参数只能缩短等待；没有响应时保留请求并记为 `not_run`。响应必须绑定项目、执行、运行和用例编号，以及请求声明的渲染器编号、版本和服务实例编号；还必须通过签名、签发时间和失效时间校验。验证输出白名单和 SHA-256 后，才把响应和输出文件复制到 `.pixsembly/verification/evidence`，并把复制后的路径和校验值写入当前用例，同时生成场景证据绑定。交付检查重新读取请求和响应，验证动作顺序、输出和收据；它不会把场景响应当成浏览器结果。响应目录不能是项目目录、符号链接或全局可写目录，项目外原始输出不能直接进入交付清单。

外部交接开始前先生成 `RunInputBinding`，绑定当前页面的验收标准、页面输入、场景输入、渲染器输入和页面级前端文件闭包摘要。浏览器证据先绑定运行输入和请求摘要；场景响应到达后再生成项目内组合记录，`check` 重新读取两份独立证据。页面级前端摘要只包含当前路由实际加载的入口和构建文件，不包含其他页面、缓存、报告或验收证据。

场景请求中的每个输出白名单项都要声明 `sha256_mode`。已有文件使用 `declared` 并提供摘要；运行时捕获文件使用 `generated`，并绑定到具体的 `capture` 动作和输出路径。失败响应要按连续动作序号返回已执行动作；已执行的成功或失败动作都要有 `before`、`after`、`stable` 资源快照，未执行动作要有 `not_run` 原因。只返回一个错误对象、空观察或响应中自报的文件摘要不能通过。

复杂性能用例在 `ready` 后预热 `500 ms`，再连续采样 `1,000 ms`，至少取得 `30` 帧；`frame_ms` 记录 P95，绘制调用、最大纹理尺寸和纹理内存记录采样窗口内的最大值，`initial_ready_ms` 从 `prepare` 到首次 `ready`。运行结果必须同时写入采样窗口、采样帧数和帧样本，缺少这些数据时保持 `not_run`。`prepare`、`load`、`ready`、`state`、`seek`、`capture`、`teardown` 每一步都保存前后和稳定等待后的资源快照，至少检查图片、字体、缓冲区、画布、监听器、计时器、纹理数量和纹理内存；页面隐藏、路由离开、上下文恢复和释放后的快照要与记录的释放条件比较。

`build-cases` 会从场景、实体和时间轴记录自动生成实体状态、时间轴目标、`start`、`trigger`、`mid`、`end`、`reduced_motion` 以及适用的失败用例。失败用例按 `render_mode`、设备能力和资源生命周期策略生成；`canvas_2d` 不生成 WebGL 上下文丢失检查，未声明页面隐藏暂停或路由释放的场景不生成对应检查。每条生成用例、运行结果和证据还绑定 `complex_input_sha256`；摘要覆盖页面、检查标准、设计、素材、结构化记录、场景输入和实际读取的引用文件内容，`build-cases`、`run-cases` 和 `check` 使用同一套计算。失败路径使用协议版本 `1.0` 的受控注入，校验失败类型、参数、注入结果和预期状态；浏览器驱动没有对应注入能力或协议不完整时，`run-cases` 直接保存带明确原因的 `not_run`，不执行普通导航，也不能按正常画面通过。

`complex_input_sha256` 按页面计算，只保留当前页面会读取的需求、设计、结构化记录、场景输入、素材闭包和引用文件内容；运行结果、签名、证据路径和性能观测不属于输入。当前页面输入变化后，旧用例和证据必须失效；其他页面或未引用素材的变化不能让当前页面沿用错误的结果，也不能无条件触发当前页面的通过。

场景渲染器运行记录保存 `asset_dependencies`，只包含当前场景从实体、实体状态、时间轴目标、模型材质和动画、字体及降级画面实际读取的文件，并记录每项的来源、项目内路径和 SHA-256。素材清单中未被当前场景使用的文件不能进入本次运行记录。实体表中的非根世界变换要根据父节点世界变换、当前实体局部变换和 `transform_order` 重新计算，再按数值容差比较；只保存最终坐标不能通过关系检查。GLB/GLTF 校验还要检查二进制缓冲区、访问器边界和外部 URI，不能只比较 JSON 中的数量。

输入事件、内容变化和缓存也属于复杂页面输入。指针、触摸、键盘和路由事件要记录来源、目标、坐标空间、指针捕获、焦点前后状态、取消条件和最终状态；拖拽、多指输入和路由离开要覆盖开始、持续、结束和取消。页面、数据、实体和绘制状态分开记录，不能让动画文件或组件内部的隐藏状态成为唯一规则。`criteria.json` 还要记录安全区域、横竖屏、系统字号、语言方向、文字长度、字体回退、断点、最小/最大范围和未执行的组合。资源缓存 key 必须绑定版本或校验值，设计变化、页面隐藏、路由离开、重新进入和上下文恢复时要有失效和清理证据。

每次同尺寸比较都要保存视觉比较基线：参考图编号和校验值、实际图校验值、视口、DPR、颜色空间、比较区域、硬性区域、阈值、允许差异比例、抗锯齿处理、忽略区域和差异图。截图还要声明 `screenshot_mode`：`viewport`、`element` 或 `full-page`；`element` 必须绑定稳定的 `screenshot_locator`，范围和定位器会写入证据。资源、数据、渲染器和页面生命周期的失败要保存故障阶段、对象、错误编号、用户可见结果、重试、恢复条件和清理结果；只有控制台错误或普通导航不能冒充失败路径证据。验收矩阵必须列出状态、数据、视口、设备能力、动效偏好和失败条件的已执行、排除及未执行组合，未执行组合不能默认通过。

复杂页面还要遵守以下边界：

- 动态素材必须有运行时格式、版本、入口、状态素材、透明检查、锚点、帧率或状态机输入、失败替代图和项目内文件校验值。实体状态还要写进入条件、离开条件、打断事件和回到哪个状态。Rive、Lottie、GLB 和 GLTF 不能引用未登记的外部资源。
- 场景记录必须固定参考画布、DPR、缩放、屏幕到画布和画布到世界的坐标转换、浏览器和 WebGL 能力、字体和颜色空间、资源就绪门槛、预加载与释放策略、超时、重试、绘制和纹理预算、WebGL 上下文丢失处理以及降级画面。
- 复杂合成还必须固定父子关系、局部到世界的变换顺序、裁剪、遮罩、混合模式、深度测试、透明排序和后处理；只保存最终屏幕坐标不能处理相机、视口或父节点变化。
- 实体表必须把视觉范围、交互热区和碰撞范围分开。交互热区使用场景记录中的坐标转换；需要碰撞或重叠触发时，还要记录坐标空间、形状、边界、图层遮罩和响应方式；非交互实体不能因为图片边界而自动获得点击区域。画布内容还要有 DOM 镜像或等效键盘入口。
- 测量记录必须保存输入文件的 `input_path`、`input_sha256`、测量工具和版本、证据文件的 `evidence_path`、`evidence_sha256`、采样区域、缩放比例、取色方式、颜色空间、单位换算、置信度、复核状态、实际字体文件的 `font_file`、`font_sha256`、允许差异和 `measurement_proof`。`fixed_tool` 只绑定本地工具文件，不能证明工具已经在独立环境中执行；生产验收使用带签名运行记录的 `signed_service` 或等效独立执行服务。`reference_only` 只能人工参考，不能进入同尺寸验收或交付通过。系统会重新读取输入、工具、运行记录和证据，比较来源、方法、工具、版本、读数和具体测量字段；图片中文字不能直接作为 CSS 字体。
- 动态验收至少检查开始、触发前、过渡中、结束和 `reduced-motion` 五个最低采样点，并合并全部关键帧、循环边界、离散变化前后、打断和取消点；还要覆盖资源失败、WebGL 不可用和降级画面。没有截图、结构化状态、资源加载结果和数值差异的记录不能标记为通过。
- 动态验收记录使用带稳定编号的 `capture_points` 保存上述最低采样点和全部变化点。复杂场景性能用例使用 `performance_budget` 保存阈值，并在浏览器执行后保存 `performance_observation`；缺少实际帧率、帧时间、绘制调用、纹理占用或首帧就绪时间时不能通过，超出阈值时必须失败或进入单独验收的降级画面。
- 时间轴记录同时保存 `sample_points` 中的 `start`、`trigger`、`mid`、`end` 和 `reduced_motion`，前四个点必须出现在 `sample_points_ms` 中，并且不能超过持续时间或打乱顺序。
- 如果某个时间轴采样点还需要同尺寸画面比较，在时间轴记录的 `sample_visuals` 中把采样点绑定到设计版本的参考图；`build-cases` 会生成独立视觉用例。没有参考图的采样点只能做轨道值和状态检查，不能写成完整的一比一视觉通过。
- 性能指标必须记录可验证的测量来源和采样时间；复杂性能用例还要绑定 `scene_id` 和 `scene_input_sha256`，运行结果、性能观测和渲染器运行记录绑定 `execution_id`、`run_id` 及输入校验值，并逐项比较运行记录中的六项指标。场景记录中的 `performance_observation` 还要绑定 `renderer_receipt_path` 和 `renderer_receipt_sha256`。页面自行写入的指标只能用于调试，不能作为生产通过依据。动画采样必须保存时间戳、实体或相机状态、资源状态以及画布或 DOM 结果。浏览器使用只读项目副本，证据写入独立目录，运行结束后重新检查副本清单。
- 浏览器服务的签名运行记录必须绑定具体用例、执行后的项目副本和最终证据；网络限制运行记录还要由外部控制器证明实际使用的网络实例。只有这些外部证据存在时，结果才能进入生产交付。
