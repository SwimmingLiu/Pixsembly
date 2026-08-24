# Pixsembly V2 实施计划

日期：2026-08-15

这份计划把产品方案和技术方案拆成可以逐项检查的开发任务。每项任务先写行为测试，再完成通过测试所需的实现，最后重新运行同一组测试。测试失败、输入不明确或安全条件不满足时，停在当前任务并保存失败记录。

## 目标和范围

交付一个公开的 `pixsembly` Skill。它接收产品资料、已有设计和目标前端项目，保存页面清单、页面说明、设计稿、图片素材、前端代码和检查结果，并交付可以运行的前端项目。用户不需要选择内部模块。

## 当前状态

页面清单、设计文件、执行授权、项目状态、素材登记、透明处理、React、Vue 和静态 HTML 的前端实现、验收记录和完成检查已经有代码和单元测试。本地测试通过，Python 文件可以编译；这只说明已有测试覆盖的规则成立。

当前实现还不能作为完整交付。前端模块能够读取页面说明生成页面结构和交互，但真实浏览器、图片工具和隔离运行尚未执行，交付文件范围还需要在真实项目中复核。

本机没有 Docker 或 Podman，因此项目命令、浏览器、真实图片工具和三个代表项目都还没有在隔离环境中运行。相关步骤保持停止状态，不能用宿主 `subprocess` 或 `--no-sandbox` 替代。

首版需要直接支持 Node.js 24、npm 11、React 19、Vue 3.5、Vite 7、对应路由器、TypeScript，以及不使用包管理器的静态 HTML/CSS/ES Module 项目。其他技术栈先停止并说明原因，不自动改写。

项目命令和浏览器必须在 Docker 或 Podman 中运行。当前机器没有发现这两个运行时，因此先保留隔离运行检查；如果运行时不可用，相关功能保持停止状态，不能改用宿主 `subprocess` 或 `--no-sandbox` 浏览器伪造通过。

当前机器没有 Docker、Podman、Chromium 或 Firefox。Playwright 命令行工具存在，但没有可用于验收的 Python 浏览器模块和浏览器实例。因此任务 2、任务 9、任务 11 和任务 12 中的真实运行保持未完成。

## 开发规则

- 只公开一个 `pixsembly` Skill。内部模块通过 `.pixsembly/` 文件交流，不互相调用 Skill。
- 所有公开 JSON 都使用 JSON Schema Draft 2020-12，业务记录明确列出字段，并设置 `additionalProperties: false`；页面示例数据等原样保存的 JSON 值使用递归的 `json_value` 定义。
- `project.json` 只保存项目状态、记录引用以及 `scope/authorization.json` 的路径和校验值。允许执行的命令只从通过校验的 `scope/authorization.json` 读取。
- `next` 只返回一个任务，不领取；`claim` 在项目锁内签发一次性 `execution_id`；`record` 只接受未过期且输入校验值仍相同的执行结果。
- 输入必须复制成按内容命名的字节快照。不能用文件描述符、inode、硬链接或原路径代替快照。
- 用户确认不接受 `actor=user` 参数。能验证宿主签名事件时使用 `verified_host_event`；只有用户明确答复而宿主没有签名接口时才记录 `declared_user_response`，并在项目和运行说明中写明它不能阻止调用方伪造答复。
- 修改用户项目以前先写 `frontend/write-plan.json`，检查路径、原校验值、符号链接和并发替换，再用临时目录发布。
- 所有文档、Skill 说明和运行说明使用 `oil-tone`：直接说明对象、操作、条件和结果，保留 `requirement_id`、`case_id` 等字段，不给内部字段另造中文名称。

## 文件布局

实现放在仓库根目录的 `skills/pixsembly/`，测试放在 `tests/`。公开文件至少包括：

```text
skills/pixsembly/
├── SKILL.md
├── scripts/pixsembly.py
├── scripts/pixsembly/
├── schemas/
└── references/
```

项目运行时在目标项目中创建：

```text
.pixsembly/
├── project.json
├── actions/
├── confirmations/
├── scope/
├── design/
├── assets/
├── frontend/
├── verification/
├── delivery/
├── journal/
└── locks/
```

## 任务 1：确认事件原型

**目的：** 先确定 Skill 能否在不接受伪造身份参数的情况下保存确认请求、确认和拒绝记录。

**文件：**

- 新建 `prototypes/confirmation_event.py`；
- 新建 `tests/test_confirmation_event.py`；
- 新建 `prototypes/README.md`。

**步骤：**

- [x] 写测试：请求包含 `action_id`、一次性 `nonce`、确认类型、完整展示内容校验值和被确认文件的校验值；缺少字段或增加未知字段时拒绝。
- [x] 写测试：`verified_host_event` 必须验证事件签名、事件编号、nonce 和内容校验值；签名不对、nonce 再次使用或内容变化时拒绝。
- [x] 写测试：`declared_user_response` 只保存用户答复原文和宿主消息编号，不能把它标记成已验证事件。
- [x] 写测试：公开 `confirm`、`reject` 命令不接受 `actor` 参数，自动检查不能直接写确认目录。
- [x] 运行测试并确认先失败。
- [x] 实现最小的请求生成、事件验证和拒绝记录；事件内容先写入临时文件，再原子发布。
- [x] 运行测试，保存两种 `assurance` 确认方式的限制和示例输出。

**通过条件：** 能够验证签名事件，也能够明确记录没有签名接口时的限制；不能把声明答复描述为密码学证明。

## 任务 2：Docker/Podman 隔离原型

**目的：** 确定项目命令和浏览器能否在没有宿主文件、密钥、外部网络和未结束后台进程的容器中运行。

**文件：**

- 新建 `prototypes/isolated_runner.py`；
- 新建 `tests/test_isolated_runner.py`；
- 新建 `tests/security/` 下的恶意项目脚本和恶意页面；
- 新建 `docs/superpowers/reports/2026-08-15-pixsembly-v2-feasibility.md`。

**步骤：**

- [x] 写测试：没有 Docker 或 Podman、版本不支持、必要安全参数不能启用时返回明确的 `runtime_unavailable`，不调用宿主进程。
- [x] 写测试：容器使用非 root 用户、只读根文件系统、临时 `tmpfs`、`no-new-privileges`、不授予额外的 Linux 内核权限（capability）、资源限制和最长运行时间。
- [x] 写测试：只挂载这次执行使用的临时目录为可写目录，不挂载用户项目原目录、主目录、SSH、云服务配置、系统密钥或其他工作区。
- [ ] 写恶意安装脚本，尝试读取未挂载文件、越界写入、读取环境变量、访问未允许网络、创建后台进程和输出密钥；每种行为都必须被拒绝或被清理。
- [ ] 写恶意页面，尝试访问容器外文件、第三方地址和宿主服务；浏览器需要保持沙箱，不能使用 `--no-sandbox`。
- [x] 在当前机器运行原型。没有运行时就保存“直接停止”的结果，不更改技术方案来绕过它。
- [ ] 如果有运行时，在隔离容器中运行全部恶意用例，记录镜像摘要、挂载、网络、环境和退出状态。

**通过条件：** 容器可用时所有越界行为失败，容器结束后没有后台进程；容器不可用时相关操作明确停止。

## 任务 3：公开 Skill、CLI 和 JSON Schema

**文件：**

- 新建 `skills/pixsembly/SKILL.md`；
- 新建 `skills/pixsembly/scripts/pixsembly.py` 及内部模块；
- 新建 `skills/pixsembly/schemas/` 下的 `project`、`scope`、`action`、`confirmation`、`design`、`asset`、`frontend`、`verification` 和 `delivery` Schema；
- 新建 `tests/test_skill_layout.py`、`tests/test_schema_contracts.py`。

**步骤：**

- [x] 写安装测试：Codex 和 Claude 的公开发现结果只有一个 `pixsembly` Skill，SKILL.md、脚本、Schema 和 references 可以从安装位置读取。
- [x] 写 CLI 测试：`init`、`next`、`claim`、`execute`、`record`、`confirm`、`reject`、`status`、`recover` 都能解析参数，未知参数和 `actor` 参数直接失败。
- [x] 写 Schema 测试：公开对象禁止未知字段；版本、项目编号、校验值、路径和状态不正确时拒绝；内部文件不能写入绝对路径、父目录、设备文件或符号链接。
- [x] 写 `SKILL.md`：只说明触发条件、输入要求、需要询问用户的节点和如何继续 `next`，不把关键规则只放在自然语言中。
- [x] 实现 Schema 加载、统一 JSON 读取、SHA-256、固定序列化和错误输出替换。
- [x] 运行安装和接口规则测试。

## 任务 4：项目状态、锁和任务队列

**文件：**

- 新建 `skills/pixsembly/scripts/pixsembly/state.py`、`locks.py`、`actions.py`、`snapshots.py`、`journal.py`；
- 新建 `tests/test_state_machine.py`、`tests/test_claim_recover.py`、`tests/test_transactions.py`。

**步骤：**

- [x] 写 `init` 测试：建立 `.pixsembly/`、保存输入路径和校验值、生成 `project.json`，输入目录、设备文件和符号链接直接失败。
- [x] 写 `next` 测试：只返回一个 ready 项，不领取、不改变状态；等待用户确认时只返回 ask_user。
- [x] 写并发测试：`claim` 在 `project.lock` 内原子地把 ready 改成 running；同一 `action_id` 只能得到一个 `execution_id`。
- [x] 写快照测试：claim 复制每个输入的实际字节并重新计算校验值；原文件、inode 或硬链接变化不能改变已领取的输入。
- [x] 写执行期限测试：过期执行只能由 `recover` 标记为 abandoned 并生成新的 action；旧 execution 永远不能提交。
- [x] 写事务测试：多文件发布按临时文件、同步、校验、发布、备份、记录、project.json 的顺序完成；中断、并发替换和校验不一致都可恢复且不覆盖用户文件。
- [x] 实现状态、锁、claim、record、recover 和事务记录模块。
- [x] 运行状态、并发和恢复测试。

## 任务 5：授权范围和用户确认

**文件：**

- 新建 `skills/pixsembly/scripts/pixsembly/scope.py`、`confirmations.py`；
- 新建 `tests/test_scope_authorization.py`、`tests/test_confirmation_contract.py`。

**步骤：**

- [x] 写测试：页面清单通过后生成 `scope/authorization.json`，列出命令、修改和创建路径、容器镜像、网络、环境变量和 secret 名称。
- [x] 写测试：project.json 只保存 authorization 的路径和校验值；命令执行器只接受通过校验的 scope/authorization.json 中列出的命令。
- [x] 写测试：页面范围、命令、路径、隔离设置、网络、环境变量、设计版本或 criteria 改变时旧确认失效。
- [x] 写测试：confirm/reject 只能使用当前 nonce 和当前内容校验值；拒绝需要原因并生成新的 action_id。
- [x] 实现范围生成、事件校验和确认记录。
- [x] 运行测试，并检查没有模块可以直接写 `confirmations/`。
- [ ] 增加负向检查：未确认的授权文件不能执行命令、生成设计、生成图片或写入用户项目；环境变量、密钥文件和网络目的地必须逐项受授权记录限制。

## 任务 6：页面清单、页面说明和设计文件

**文件：**

- 新建 `skills/pixsembly/scripts/pixsembly/requirements.py`、`design_records.py`；
- 新建 `tests/test_requirements.py`、`tests/test_design_records.py`；
- 新建 `skills/pixsembly/references/` 中的页面说明和设计稿格式说明。

**步骤：**

- [x] 写测试：`pages.json` 为每个页面、state、弹层、interaction、keyboard 和 motion 保存唯一 `requirement_id`、入口、预期结果、尺寸和 `required`。
- [x] 写测试：interaction 引用的起始和结果 state 存在；keyboard 记录起始焦点、按键、结果焦点和关闭后的焦点返回。
- [x] 写测试：motion 记录目标、起止 state、duration、delay、easing、必要画面和 reduced-motion 行为。
- [x] 写测试：页面说明、设计稿和设计版本中的差异记录引用和校验值一致；未解决差异不能确认设计版本。
- [x] 写测试：`criteria.json` 独立于设计版本，不进入前端生成输入；修改 criteria 会使相关检查和 exception 失效。
- [x] 实现字段校验、子记录校验、依赖关系生成和按页面/记录重新处理变化。
- [x] 运行测试并检查共享颜色、字体、间距变化会影响所有使用它们的页面。
- [x] 增加关系检查：拒绝重复路由、页面路由与进入 URL 不一致、必需页面缺少视口，以及入口记录的 revision 早于页面清单版本。
- [ ] 拒绝多个必需页面共用同一份页面说明或设计稿，并确认差异记录已经从磁盘读取且没有未解决项。

## 任务 7：图片素材和透明处理

**文件：**

- 迁移并整理 `scripts/pixsembly_assets.py` 和当前主工作区已有的白边提示规则到 `skills/pixsembly/scripts/pixsembly/`；
- 新建 `assets.py`、`image_tool.py`、`transparency.py`；
- 新建 `tests/test_assets_registry.py`、`tests/test_image_tool.py`、`tests/test_transparency.py`。

**步骤：**

- [x] 写测试：设计来源、页面说明和 `assets/registry.json` 的可见元素编号完全相同；遗漏、多余或未标注区域直接失败。
- [x] 写测试：现有图片、不透明图片、真正透明图片和纯色背景图片都能导入并记录来源、校验值、使用位置和检查结果。
- [x] 写测试：只移除与画布边缘相连的背景，保留主体内部同色区域和白色高光；检查白色贴纸边、背景色残留、主体缺口和多背景显示。
- [x] 写测试：图片工具请求不包含密钥，调用次数、输出文件、透明处理和失败原因都被记录；失败重试生成新的 action_id。
- [x] 迁移已验证的像素处理代码，保留主工作区新增的白边提示和对应测试。
- [x] 实现素材清单、来源检查、生成请求和透明处理。
- [x] 运行图片单元测试；真实图片工具检查留到任务 12。
- [x] 要求已确认图片素材都有真实文件、来源、校验值、尺寸、使用位置和质量检查；前端生成前检查来源文件仍在项目内且校验值一致。
- [ ] 在真实项目中确认公共图片路径存在，并执行真实图片工具和多背景检查。

## 任务 8：前端实现和安全写入

**文件：**

- 新建 `frontend.py`、`react_adapter.py`、`vue_adapter.py`、`static_html_adapter.py`、`write_plan.py`；
- 新建 `tests/test_frontend_adapters.py`、`tests/test_safe_project_write.py`。

**步骤：**

- [x] 写支持范围检查：严格识别 Node 24/npm 11、React 19/Vite 7/React Router 7、Vue 3.5/Vite 7/Vue Router 4、TypeScript 和静态 HTML；其他版本、包管理器、SSR 和 monorepo 直接停止。
- [x] 写测试：React、Vue 和静态 HTML 实现都读取页面说明、设计版本、素材清单、数据接入方式和现有项目文件，并输出路由、可复现入口和 requirement_id 到代码文件的对应关系。
- [x] 写测试：页面布局、文字和普通控件使用代码实现，未登记素材不能作为整页或大块背景图。
- [x] 写测试：`frontend/write-plan.json` 检查原校验值、从通过校验的 scope/authorization.json 读取允许路径、检查符号链接、inode 和并发替换；冲突时不写入并返回 ask_user。
- [x] 写测试：多文件事务发布失败时只回滚仍由本次事务拥有的文件，用户后来替换的文件保持不动。
- [x] 实现 React、Vue 和静态 HTML 的前端生成流程以及安全写入；测试不使用假的前端实现，直接运行这三种实现。
- [x] 运行前端实现、路径和事务测试。
- [ ] 让 React、Vue 和静态 HTML 实现读取页面说明、设计稿、素材清单和数据接入方式，并实际实现页面状态、交互、数据、焦点、动画和响应式变化；生成的代码必须包含每个 `requirement_id` 的入口。

## 任务 9：浏览器检查和验收记录

**文件：**

- 新建 `verification.py`、`entrypoints.py`、`cases.py`、`browser_runner.py`、`visual_compare.py`；
- 新建 `tests/test_verification_cases.py`、`tests/test_browser_checks.py`、`tests/test_visual_compare.py`；
- 新建独立于生成结果的 `tests/fixtures/acceptance/` 文件。

**步骤：**

- [x] 写测试：每个 required requirement 按类型展开最低检查：page 使用 route、responsive、accessibility，并在标明需要视觉检查的尺寸时增加 visual；state 或弹层使用 state，并在标明需要视觉检查的尺寸时增加 visual；interaction 使用 interaction；keyboard 使用 interaction 和 keyboard_focus；motion 使用 motion 和 reduced_motion。每类检查都要按适用浏览器、视口和固定测试场景或数据展开。
- [x] 写测试：`not_applicable` 只用于技术栈没有对应步骤的安装或构建检查；必需业务检查不能变成 not_applicable。
- [x] 写测试：每个结果引用页面清单子记录、设计版本、代码、criteria、entrypoints、实际测试步骤或测试包、检查器、镜像、浏览器、视口和测试数据的校验值。
- [x] 写验收记录：每条记录包含 `requirement_id`、`requirement_type`、`required`、原始需求位置、`expected_check_kinds` 数组、路由、`fixture_id`、操作、locator、可见结果、焦点、URL、数据变化、浏览器、视口和设计参考。面向读者的说明使用“固定测试场景或数据”，`fixture_id` 只保留为文件字段。
- [x] 写 motion 检查记录：包括 duration、delay、easing、关键帧、中间画面和 reduced-motion 预期；无动画必须明确写成通过条件。
- [x] 写复杂页面验收记录：包括参考画布、缩放方式、父子变换、实体编号、Z 层、素材 key、时间轴编号、触发点、等待时间、结束状态、资源失败、视口变化和坐标变换；各项记录必须引用同一页面。
- [x] 实现浏览器调用边界、键盘、焦点、无障碍、响应式、motion/reduced-motion 和同尺寸视觉比较的记录接口；真实 Playwright 运行保持停止。
- [x] 运行本地可执行的单元和接口规则测试；真实浏览器运行留到任务 12。
- [x] 统一浏览器步骤的字符串和结构化格式，执行 locator、断言、焦点、URL、截图和无障碍证据，并把证据文件作为交付输出发布。
- [ ] 在真实浏览器中实际设置视口，执行动画、响应式和完整无障碍检查；不能只保存步骤字符串或非空快照。

## 任务 10：完成检查和恢复

**文件：**

- 新建 `delivery.py`、`runbook.py`、`completion.py`；
- 新建 `tests/test_completion.py`、`tests/test_delivery_manifest.py`。

**步骤：**

- [x] 写测试：交付前检查逐项确认 required requirements、required cases、设计覆盖、素材覆盖、前端文件、安装/测试/构建、冲突和安全状态。
- [x] 写测试：标记为 `waived` 必须引用当前 exception；必需页面、功能、入口、构建、写入冲突、密钥泄漏和隔离失败不能标记为 `waived`，也不能豁免。
- [x] 写测试：交付前检查通过后生成 `delivery/manifest.json`；从磁盘重新读取并重新计算所有校验值后，才允许 `project.json.status=completed`。
- [x] 写测试：任何输入、criteria、设计、代码、浏览器、镜像或运行说明变化都会使受影响结果过期。
- [x] 实现交付清单、运行说明、逐项完成检查和文件重新读取。
- [x] 运行完成检查、manifest、输入变化后的重新检查和恢复测试。
- [ ] 交付检查必须从磁盘重新建立必需交付内容，递归收集场景渲染器入口、模型处理工具、字体文件、测量输入和证据、实体状态来源与降级素材，拒绝调用方只提供一个文件或缺少源码、图片、设计资料、页面清单、检查报告和运行说明的清单。

## 任务 11：安装检查和安全回归

**文件：**

- 新建 `tests/test_installation.py`、`tests/test_security_regression.py`；
- 新建 `scripts/build_skill_bundle.py` 或等价的安装辅助脚本；
- 新建 `docs/superpowers/reports/2026-08-15-pixsembly-v2-installation.md`。

**步骤：**

- [ ] 在没有仓库开发依赖的临时目录安装一个 `pixsembly` Skill，建立独立 Python 环境，运行 CLI、Schema、图片解码和浏览器基本检查。当前测试只检查目录复制和入口文件。
- [x] 检查 Codex 和 Claude 的安装目录只出现一个公开 Skill，脚本和 Schema 使用安装位置的文件，不依赖仓库相对路径。
- [ ] 再次执行符号链接替换、用户并发修改、路径越界、密钥写入、恶意安装脚本、恶意页面和未结束后台进程测试。
- [x] 若 Docker/Podman 仍不可用，安装报告必须写明隔离相关测试未执行以及 CLI 的“直接停止”结果，不能把安装成功写成完整验收通过。

## 任务 12：三个代表项目和真实验收

**文件：**

- 新建 `tests/fixtures/projects/react/`；
- 新建 `tests/fixtures/projects/vue/`；
- 新建 `tests/fixtures/projects/static-html/`；
- 新建 `tests/test_end_to_end.py`；
- 新建 `docs/superpowers/reports/2026-08-15-pixsembly-v2-acceptance.md`。

**步骤：**

- [x] 准备 React、Vue 和静态 HTML 三个代表项目，并使用三个实现模块生成多路由页面。
- [x] 为三个项目准备固定测试入口；接口接入和真实浏览器步骤等待 Docker 或 Podman 可用以后执行。
- [x] 使用 `ReactAdapter`、`VueAdapter`、`StaticHtmlAdapter` 生成和写入项目，不能替换成测试专用实现。
- [x] 先比较生成的页面清单和验收记录，再比较 `entrypoints.json` 与 `cases.json`，最后通过公开 CLI 执行流程；真实 CLI 执行保持停止。
- [ ] 在可用的隔离容器中启动三个项目，逐条执行验收记录，保存截图、视觉比较、无障碍结果、测试、构建或静态项目替代检查。
- [ ] 在受控项目中执行一次真实图片工具基本运行检查，保存请求、输出、调用次数、透明处理和多背景结果。
- [ ] 重新计算 `delivery/manifest.json` 和全部交付文件的校验值，记录通过、失败和未执行项。

## 执行批次和检查点

按 `executing-plans` 的流程执行，每批最多三个任务。第一批固定为任务 1、任务 2、任务 3；任务 1 和任务 2 的可行性结果会决定是否需要先回到技术方案调整产品承诺。每批完成后运行该批测试并报告结果，再进入下一批。

每批都需要回答四个问题：

1. 这批新增了哪些用户可以直接使用的功能？
2. 哪些测试直接证明了这些功能？
3. 哪些环境条件尚未满足？
4. 是否有输入、范围或安全条件发生变化？

只有任务 12 的真实图片工具、真实浏览器、三个项目和隔离运行结果都保存后，才可以进行最终审计。审计需要逐项对照产品方案、技术方案、业务词汇和 ADR；任何缺少直接结果的项目都保持未完成。
