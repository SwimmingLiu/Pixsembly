# Pixsembly V2 生产运行准入技术方案

日期：2026-08-24  
状态：已独立评审，按 P0/P1 修订中

独立评审见[生产运行准入技术方案评审](../reports/2026-08-24-pixsembly-v2-runtime-admission-closure-technical-plan-review.md)。评审要求补充真实浏览器观察协议、交付层的准入接口、登记原始字节摘要、网络控制器回执、固定动作集合和生产来源端到端篡改测试。

本文把现有运行器、浏览器会话、独立执行回执、构建产物清单和证据包组织成可执行的预发布流程。目标不是让测试夹具看起来像生产 3D，而是让系统在证据不足时稳定停在 `runtime_unavailable`，在证据完整时从同一份只读项目副本重新计算结果。

## 1. 从事实关系开始

页面能否标记 `3d_ready`，取决于下面这些事实是否来自同一次执行：

```text
设计版本与页面要求
  -> 当前页面输入摘要
  -> 最终前端构建文件
  -> 独立执行创建的只读项目副本
  -> 浏览器会话与实际资源
  -> 场景运行器动作、状态、时间轴和输出
  -> 独立执行回执与网络记录
  -> 证据包逐文件重算
  -> check 重新计算页面层级
```

任何一项只能由调用方填写、只能从默认截图推断、只能从旧报告读取，或不能从当前文件重算，都不能支持生产 `3d_ready`。

## 2. 本批次的范围

本批次只闭合当前工作区能够实现的部分：

1. 证据包可以由记录生成，并在准入时完整读取；
2. 请求、登记、响应、浏览器会话、独立执行和 GPU 记录可以逐项交叉绑定；
3. 运行器实际入口、依赖、资源、目标状态、时间轴和输出可以重算；
4. 测试来源明确返回 `runtime_unavailable`，不能进入页面交付层级；
5. 包外安装和最小命令链仍然可执行。

真实 GPU 基准、生产登记服务、网络控制器、独立执行服务和生产私钥不在本地生成。没有这些部署事实时，不得把本批次结果写成真实项目 3D 交付。

## 3. 证据包数据结构

每次尝试使用唯一目录：

```text
<evidence-root>/<execution_id>/<run_id>/
  request.json
  registration.json
  renderer-response.json
  renderer-resources.json
  execution-receipt.json
  browser-session-receipt.json
  browser-resources.json
  gpu-capabilities.json
  build-artifact-manifest.json
  browser-evidence/
  outputs/
  checksums.json
```

`checksums.json` 记录除自身以外每个文件的相对路径、大小、权限和 SHA-256，并记录当前 `execution_id`、`run_id` 和整个清单摘要。证据包加载器必须：

- 拒绝根目录、父目录和任一中间目录的符号链接；
- 拒绝绝对路径、路径穿越、反斜杠、重复路径和额外文件；
- 逐个重新计算大小、权限和字节摘要；
- 检查包内请求、登记、响应和执行回执的身份字段一致；
- 检查浏览器证据绑定和输出引用都指向包内文件；
- 不读取 `admission-report.json` 或其他旧报告中的结论字段。

增加 `build_evidence_package_checksums()` 只负责生成清单，不负责判断通过；`load_evidence_package()` 只负责验证清单，不负责推导页面层级。

## 4. 身份和摘要绑定

### 4.1 请求与登记

`renderer-admission` 重新校验请求和登记的 Schema、签名、有效期、服务实例和依赖闭包。入口作为 `role: entrypoint` 参与比较，不能从 `runtime_dependencies` 中省略。以下三组必须相同：

```text
registration.entrypoint + registration.dependencies
  = request.renderer.entrypoint + request.renderer.runtime_dependencies
  = execution.runtime.actual_dependencies
```

比较字段为路径、用途、大小、权限和 SHA-256。实际文件必须从 `runtime-root` 重新读取；不能只比较回执中写入的字符串。

### 4.2 场景响应与独立执行

场景回执签名覆盖：

- 响应正文摘要；
- 每个动作的 `before`、`after`、`stable` 观察摘要；
- 输出清单摘要；
- 实际资源日志；
- 请求编号和请求正文摘要。

独立执行回执还要在其 `runtime` 中保存同一组响应摘要、动作摘要、输出摘要和实际依赖摘要。准入重新计算响应摘要，再与独立执行回执比较。重写响应、动作观察、输出路径或捕获文件时，比较必须失败。

### 4.3 浏览器会话与 GPU

浏览器最终会话回执必须绑定执行编号、运行编号、用例编号、项目副本摘要、动作/证据摘要、浏览器版本、驱动摘要和镜像摘要。GPU 记录必须包含 WebGL 版本、浏览器版本、驱动摘要和镜像摘要，并与浏览器会话逐项相同。

测试来源时，登记记录、场景回执、浏览器会话和独立执行回执都必须明确 `test_only: true`；生产来源出现该字段必须拒绝。准入报告的 `test_only` 不能单独决定生产资格。

## 5. 运行器行为

### 5.1 固定运行环境

运行器从请求读取视口、DPR、语言、时区、主题、字体、固定时钟和随机种子；部署配置固定 Node、Playwright、Chromium 和 GPU 能力。运行器启动的本地 HTTP 服务只能服务只读项目副本，所有请求都记录 URL、状态、内容类型、大小和字节摘要。

### 5.2 动作观察

每个请求动作都必须返回当前动作序号和结构化观察：

| 动作 | 必须读取的事实 |
| --- | --- |
| `ready` | 页面实际就绪状态和场景入口 |
| `scene_assert_state` | 指定实体的实际状态与目标状态 |
| `scene_timeline_trigger`、`scene_timeline_mode` | 实际时间轴或动作接口返回值 |
| `scene_assert_timeline` | 实际轨道值、采样点和目标值 |
| `seek` | 实际时间位置和时间轴状态 |
| `capture` | 输出文件、来源动作、大小和字节摘要 |
| `teardown` | 监听器、计时器、纹理、缓冲区、模型实例和画布的释放快照 |

缺少目标状态、时间轴目标或实际读取接口时，动作必须是 `failed` 或 `not_run`；不能回退到默认状态后标记通过。请求要求释放快照时，没有快照或资源没有回到基线必须失败。

### 5.3 失败和取消

资源失败、WebGL 不可用、上下文丢失、页面隐藏、路由离开和取消都必须有请求动作、当前状态、错误编号、恢复结果和稳定快照。取消确认落盘后到达的响应只能记录为迟到响应，不能进入 `verified` 或 `published`。

## 6. 准入接口

公开命令继续使用 `pixsembly renderer-admission`，但生产判断必须同时提供：

```text
--request
--registration
--response
--execution-receipt
--build-manifest
--browser-resources
--browser-session-receipt
--gpu-capabilities
--evidence-root
--runtime-root
--allowed-origin
```

缺少 `evidence-root` 或 `runtime-root` 时，准入不能为 `passed`。准入报告只记录每个子检查的实际结果、当前身份和输入摘要；`production_eligible` 只能在所有检查通过且不是测试来源时为 `true`。

## 7. 交付层级规则

`delivery.derive_page_delivery()` 只能接收磁盘重验后的 `VerifiedCaseEvidence`。对于 `webgl_3d` 和 `mixed` 页面，以下条件缺一不可：

- 当前所有必需用例都有结果；
- 浏览器会话和场景响应都不是测试来源；
- 当前场景响应有独立执行回执、完整动作观察和实际资源；
- 输出文件、请求、响应、回执和证据绑定均由当前文件重算；
- `renderer-admission` 为 `passed` 且 `production_eligible` 为 `true`；
- 失败、恢复、隐藏、路由离开和释放用例都已执行。

否则页面只能是 `runtime_unavailable`、`not_run` 或已经验证的较低层级。

## 8. 实施任务和验收

### 任务 A：证据包校验

修改 `evidence_package.py`、`renderer_admission.py`、准入 Schema 和 CLI；把固定文件集合、包内引用和身份一致性封装成一个可复用的验证结果；新增包内引用、输出摘要和浏览器证据的篡改测试。

验收：复制证据包到另一目录可以重算；修改任一文件、权限、身份、证据引用、输出摘要或增加额外文件都会失败。

### 任务 B：依赖和身份校验

修改运行器登记 Schema、独立执行回执 Schema、`receipt_crypto.py`、`renderer_bridge.py` 和 `delivery.py`；新增登记原始文件摘要、网络控制器回执、浏览器资源摘要、GPU 观察签名、登记依赖、运行依赖和测试来源交叉篡改测试。

验收：登记、请求、执行实际依赖和项目副本字节不一致时失败；测试回执不能进入 `3d_ready`。

### 任务 C：运行器观察校验

修改 `webgl-runner.mjs` 和运行器文档；增加受控浏览器观察接口，禁止固定零资源快照和页面自报状态单独通过；新增动态实体、时间轴目标、失败路径、释放快照和重复进入测试。

验收：运行器不能仅凭页面存在 canvas、默认状态或页面自报指标通过；缺目标动作、目标状态不一致、资源泄漏和重复进入泄漏都失败。

### 任务 D：包外交付校验

修改 `delivery.py`，让 3D 页面必须消费当前 `renderer-admission` 结果；扩展 `tests/test_installation.py` 和预发布夹具，在干净临时目录执行两个 Skill 的安装、`init -> build-cases`、运行器语法检查、证据包命令和失败关闭检查。

验收：包内不依赖仓库路径、私钥或本地链接；篡改任一 Skill 文件、Schema、运行器依赖或文档清单都会被发现。

## 9. 停止条件

出现下列任一情况，停止生产资格推导并返回明确状态：

- 没有独立执行服务、网络控制器、固定浏览器/GPU 或生产私钥；
- 证据包不是从当前只读项目副本生成，或无法逐文件重算；
- 运行器只返回默认画面、页面自报状态或静态截图；
- 任一目标实体、时间轴、失败路径或释放路径没有当前观察；
- 浏览器、运行器和构建清单无法按 URL、用途、大小和字节摘要逐项比较；
- `check` 需要读取旧报告、手写 `3d_ready` 或调用方布尔值才能通过。

本方案完成后，两个 Skill 的协议和失败关闭链路可以在包外重复验证；只有真实生产部署完成并生成当前证据，才允许把页面标记为 `3d_ready`。

部署前使用 `runtime-preflight` 检查 Node、Playwright、容器运行时、登记记录、网络策略回执、GPU 观察和生产密钥配置。预检只说明运行条件是否齐全，不改变页面层级，也不代替真实项目运行。
