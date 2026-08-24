# Pixsembly V2 生产场景运行器准入技术方案评审

日期：2026-08-24  
评审对象：[生产场景运行器准入技术方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-24-pixsembly-v2-production-runtime-admission-plan.zh-CN.md)

## 结论

方案对 `3d_ready` 的原则判断基本正确，也正确区分了本机 Chromium WebGL 样例和生产运行证据。执行顺序改为先固定请求，再由浏览器观察，最后组合两份独立证据，符合上一阶段评审结论；生产回执继续使用 `1.0`，也与 `CONTEXT.md` 和产品方案一致。

当前版本仍不能作为生产实施清单。生产通过路径缺少几项必需事实：外部场景响应没有绑定独立执行程序和网络限制回执；前端文件闭包来自清单声明，未记录浏览器实际加载结果；`3d_ready` 和 `complete` 没有从已复核事实重新推导；现有组合记录的代码和 Schema 还存在直接冲突。仅按第 8 节准备外部环境，不能证明生产页面达到 `3d_ready`。

本轮记录 4 项 P0 和 5 项 P1。P2 不影响本轮生产准入结论，不再展开。P0 修订完成并增加完整链路测试前，不建议接入生产私钥或让真实项目进入 `3d_ready`。

优先级含义：P0 表示可能产生错误的生产通过结果，或会直接阻断生产链路；P1 表示主要协议、状态或实施步骤仍不闭合；P2 表示不会单独造成错误通过，但会增加歧义或验收成本。

## 已经成立的部分

| 项目 | 评审结果 | 依据 |
| --- | --- | --- |
| `3d_ready` 定义 | 方向正确 | `CONTEXT.md` 的“页面交付层级”和产品方案第 250—251 行都要求模型、材质、动画、相机、渲染器、WebGL 失败路径和生产环境证据，方案第 115—128 行没有把模型文件或截图当作完成证据 |
| 浏览器与场景顺序 | 正确 | 方案第 45—75 行先固定请求，再封存浏览器证据，最后生成组合记录，解决了上一阶段“事后改写浏览器证据”的问题 |
| 回执版本 | 正确 | 方案第 90—101 行保留 `receipt_payload_version: "1.0"`，与 `CONTEXT.md`、`receipt_crypto.py:SCENE_RECEIPT_PAYLOAD_VERSION` 和上一阶段修订一致 |
| 本机 WebGL 样例分层 | 正确 | `2026-08-24-pixsembly-v2-webgl-sample-validation.md` 明确写明临时项目、临时密钥、`production=False`、无容器和无生产网络记录；`test_webgl_renderer_sample.py` 也断言 `production_verified` 为 `False` |

## P0

### P0-1：生产场景响应没有绑定独立执行程序、受信运行器登记和网络限制事实

方案第 30—43 行要求不可变的运行器登记，第 77—88 行要求独立执行程序检查受信配置、项目副本、网络实例和输出文件。但方案没有规定登记记录保存在哪里、由谁签发、怎样取得固定公钥，也没有定义独立场景执行请求和回执的 Schema。现有 `scene.schema.json` 中的 `renderer` 是项目记录，不是受保护的生产登记；项目文件可以声明 `renderer_id`、`service_instance_id`、入口和依赖，不能据此证明服务已获准进入生产。

当前实现也没有补上这层关系：

- `scene-render-request.schema.json:network_policy` 只有模式、是否需要记录和可选网络实例编号，没有网络控制器签名记录的路径或摘要；
- `scene-render-response.schema.json` 和 `scene-run-binding.schema.json` 没有独立执行回执、项目副本清单、容器镜像、实际网络实例或网络限制回执；
- `renderer_bridge.py:consume_renderer_response()` 只要场景响应、固定公钥签名和输出校验通过，就把 `production_verified` 设为 `True`；
- `delivery.py:derive_page_delivery()` 会把这种 `production_verified: true` 当作 `3d_ready` 的外部场景证据；
- 通用的 `execution.py`、`runtime-receipt.schema.json` 和 `network-policy-receipt.schema.json` 已有独立命令执行规则，但场景交接没有引用这些记录。

这与 `CONTEXT.md` 第 69 行“没有独立执行程序、服务签名或受保护网络限制时只能标记 `runtime_unavailable`”以及产品方案第 293、304、314 行不一致。当前持有场景签名私钥的服务可以在没有独立执行回执和网络证明时产生可被视为生产通过的响应。

修订建议：

1. 增加受信运行器登记 Schema 和受保护登记来源。登记至少绑定 `renderer_id`、允许版本、入口及依赖摘要、容器或服务镜像、能力、允许网络模式、服务公钥编号、执行账号和有效期。项目内 `scene.renderer` 只能引用登记编号，不能自行定义生产身份。
2. 明确场景执行如何接入现有独立执行协议。可以扩展 `executor-request.schema.json` 和 `runtime-receipt.schema.json`，也可以新增专用的场景执行请求和回执，但生产 `passed` 必须同时引用已验证的独立执行回执。
3. 独立执行回执必须绑定 `request_id`、`request_sha256`、项目副本文件清单摘要、运行器登记摘要、镜像、实际入口、实际依赖、网络限制回执摘要、执行前后文件清单和输出详情。
4. `allowlist` 必须验证 `network-policy-receipt.schema.json`、受保护的实际网络实例编号和独立执行回执中的网络实例；`offline` 也要由独立执行环境证明没有外部出口，不能只相信请求字段。
5. 修改 `scene_execution.py`、`renderer_bridge.py:consume_renderer_response()`、`delivery.py:_verify_scene_renderer_binding()` 和 `delivery.py:derive_page_delivery()`：缺少任一受信登记、独立执行或适用网络记录时只能得到 `runtime_unavailable`。
6. 增加负向测试：只有场景签名、伪造项目内登记、网络实例不一致、网络记录过期、执行镜像或入口变化、项目副本摘要不一致时均不得进入 `3d_ready`。

### P0-2：前端文件闭包仍是项目清单声明，不能证明浏览器和运行器实际读取了同一组字节

方案第 10—18、43、59、67、121 行把前端文件闭包作为 `3d_ready` 的主要等式，但没有给出“实际加载闭包”的产生方式。当前 `frontend.py:frontend_artifact_binding()` 从 `frontend/manifest.json` 的 `artifact_closures` 选取文件并重新计算摘要；`workflow.py:publish_frontend()` 又从前端生成结果的 `requirement_map` 和 `entrypoint_map` 生成这份闭包。两者都只能证明清单中的文件没有变化，不能证明清单完整。

`browser-driver.mjs` 当前没有记录页面请求、响应字节、动态 import、CSS 引用、字体、Wasm、shader、source map 排除结果或远程资源内容。`scene_renderer.py:build_external_renderer_request()` 将场景记录中的入口和 `runtime_dependencies` 写入请求，但 `scene_execution.py` 和 `delivery.py` 没有检查这些依赖是否属于浏览器闭包。浏览器可能实际加载额外 chunk，运行器也可能使用清单外依赖，两侧摘要仍然各自通过。

修订建议：

1. 把源码清单、构建产物清单和浏览器实际加载清单分开。生产构建结束后由独立执行程序生成构建产物清单；浏览器服务再记录本次路由实际加载的本地响应路径、用途、大小和 SHA-256。
2. 对动态 import、CSS 的 `url()`、字体、worker、Wasm、shader、模型、纹理和资源回放文件制定递归闭包规则。远程资源必须固定字节并通过内容寻址或受信回放进入闭包；只有 URL 时返回 `runtime_unavailable`。
3. 浏览器签名绑定“实际加载清单摘要”；场景回执绑定“实际读取依赖清单摘要”。`publish-and-check` 比较两者与生产构建产物清单，并检查场景入口和运行依赖是当前页面闭包的明确成员。
4. `frontend_artifact_sha256` 的正文增加路由、入口、构建编号和闭包类型，不能把源码候选与生产构建产物使用同一摘要名称。
5. 增加负向测试：漏记动态 chunk、替换 CSS 字体、增加未登记 worker、运行器读取清单外 shader、远程资源字节变化、同路径不同字节时均失败；修改其他页面未加载文件不应使当前页面失效。

涉及文件和函数：`frontend.schema.json`、`frontend.py:frontend_artifact_binding()`、`workflow.py:publish_frontend()`、`browser-driver.mjs:start()` 及导航操作、`browser_runner.py:BrowserRunner.run_case()`、`scene_renderer.py:build_external_renderer_request()`、`delivery.py:_verify_scene_renderer_binding()`。

### P0-3：`check` 和 `complete` 没有重新推导 `3d_ready`，当前层级函数还允许过弱的通过事实

方案第 25—26、115—126 行要求 `check` 和 `complete` 从当前文件重新判断页面层级。当前 `workflow.py:build_final_report()` 会调用 `delivery.py:derive_page_delivery()`，但 `delivery.py:verify_completion_evidence()` 只读取报告中的 `page_delivery`，检查 `actual_level == required_level`，没有再次调用 `derive_page_delivery()` 并比较当前结果。

现有层级函数本身也过弱：`derive_page_delivery()` 只要求页面全部用例为 `passed` 或 `waived`，再查找任意一条 `production_verified: true` 的场景响应或生产场景性能回执，就把整个 `webgl_3d` 或 `mixed` 页面标记为 `3d_ready`。它没有要求每个适用的 3D 用例都有唯一、当前、已验证的场景组合记录，也不检查独立执行、网络、前端实际加载闭包、失败路径覆盖和运行器登记。`tests/test_delivery_manifest.py:test_page_delivery_accepts_only_production_verified_external_response()` 只构造一个内存对象 `{"status": "passed", "production_verified": true}`，没有请求、回执、浏览器或证据文件，也能得到 `3d_ready`。

修订建议：

1. 将页面层级推导输入改为已经通过完整复核的用例事实，不直接读取 `renderer_response.production_verified`。每个事实应标明浏览器签名、场景签名、独立执行、网络、输入闭包、动作覆盖、失败路径和性能是否通过。
2. 为页面生成明确的“适用 3D 用例集合”：实体状态、时间轴采样、性能、资源失败、WebGL 不可用、上下文丢失、页面隐藏、路由离开、释放和重新进入。未声明为适用的条件要有当前场景记录依据，不能因没有生成用例而默认通过。
3. `verify_completion_evidence()` 重新调用层级推导，比较重新计算值和报告值；`complete` 只使用重新计算结果。报告中的 `page_delivery` 只是显示结果。
4. 明确 `waived` 是否允许参与 3D 层级。产品要求的模型、浏览器、失败路径、独立执行、网络和签名证据应列为不可豁免条件。
5. 增加负向测试：仅一条场景回执、只有浏览器成功、缺少一个失败路径、报告手写 `3d_ready`、场景记录变化、旧运行仍在磁盘时，`check` 和 `complete` 都必须失败。

涉及文件和函数：`delivery.py:derive_page_delivery()`、`delivery.py:verify_completion_evidence()`、`workflow.py:build_final_report()`、`completion.py:mark_completed()`、`final-report.schema.json`、`tests/test_delivery_manifest.py`、`tests/test_completion.py`。

### P0-4：现有组合记录路径有两个直接实现错误，但方案没有把修复和完整链路测试列为前置条件

当前生产组合记录不能只靠部署外部服务解决：

1. `workflow.py:_copy_renderer_evidence()` 写入的 `browser` 对象字段是 `path` 和 `sha256`；`scene-run-binding.schema.json` 只允许 `binding_path`、`binding_sha256` 和 `request_sha256`，并设置了 `additionalProperties: false`。带 `RunInputBinding` 的生产通过记录会在 `validate_scene_run_binding()` 阶段因 Schema 不匹配而失败。`delivery.py:_verify_scene_renderer_binding()` 又读取 `path` 和 `sha256`，说明 Schema 与两个调用方没有统一。
2. `delivery.py:_verify_evidence_files()` 中 `artifact_values.append(artifact)` 缩进在抛出步骤不一致异常的分支之后，实际不可执行。随后通过结果要求 `artifact_values` 恰好有一项，因此真实的通过结果会在交付复核中被拒绝。

375 项现有测试全部通过，说明测试没有覆盖“生产浏览器绑定 + 当前 `RunInputBinding` + 生产场景响应 + 组合记录 + `check`”这条路径。本机 WebGL 样例使用 `production=False`，不会触发上述生产组合条件。

修订建议：

1. 把修复当前 Schema/代码不一致列为生产环境建设前的阶段 0，不要等到接入真实私钥后再发现协议无法发布。
2. `scene-run-binding.schema.json`、`_copy_renderer_evidence()`、`validate_scene_run_binding()` 和 `_verify_scene_renderer_binding()` 只保留一套字段名，并为 `passed` 强制要求 `published_status: "published"`、浏览器引用和两份独立签名。
3. 修复浏览器结果读取逻辑，增加一次从真实文件读取的完整 `report -> build-manifest -> check -> complete` 测试。测试服务可使用临时私钥和明确的 `test_only` 部署，但必须经过与生产相同的 Schema 和组合路径；生产准入另行在受信环境执行。
4. 增加 Schema 与写入器一致性测试：每个写入函数生成的正向记录立即按对应 Schema 校验，读取函数使用同一字段表。

## P1

### P1-1：取消、迟到响应、重试和恢复的终态规则不完整

方案第 103—113 行给出失败表和一条重试限制，但没有定义取消确认、迟到响应和多次尝试的确定规则。当前 `scene_execution.py:ProtectedDirectoryHandoff.cancel()` 只写入包含 `request_id`、`mode` 和 `grace_ms` 的取消文件，没有取消编号、请求摘要、尝试编号、签发时间或运行器签名确认。`execute_or_resume_scene_run()` 和 `workflow.py:_run_external_renderer_case()` 在宽限期内收到响应后会按普通响应处理，未规定“取消请求已生效后又收到 `passed`”应接受还是拒绝。

重试也没有记录 `attempt`、`previous_run_id`、原失败摘要、最大次数和发布状态。场景记录中的 `loading.retry` 只描述资源加载重试，不等于生产场景任务重试。

修订建议：增加取消请求和取消确认的严格 Schema，绑定 `request_id`、`request_sha256`、`execution_id`、`run_id`、尝试编号、时间和最终已执行动作；定义收到取消前、取消后宽限期内、宽限期后和发布后的响应处理。重试使用新 `run_id` 和新 `request_id`，记录前一次尝试，只允许前一次没有发布生产输出且错误为可重试；任何旧尝试的迟到响应只能进入诊断记录。使用假时钟测试超时、取消确认丢失、迟到成功、崩溃后重试和重复发布。

### P1-2：阶段、结果、发布状态和失败证据没有形成一张统一状态表

方案同时使用执行阶段、`passed/failed/not_run/runtime_unavailable`、页面层级和交付完成状态，但没有说明这些值怎样落到现有 Schema。当前 `verification.schema.json` 的用例状态没有 `runtime_unavailable`，`workflow.py` 会把外部场景的 `runtime_unavailable` 转成用例 `not_run`；`scene-run-binding.schema.json` 的 `published_status` 不是必需字段；`validate_scene_run_binding()` 只拒绝非通过结果使用 `published`，没有要求通过结果一定已经发布。

生产签名当前也只对 `passed` 强制。若失败记录用于证明降级、取消或恢复是否执行，必须区分“受信运行器签名的失败事实”和“协调器因没有可信响应写入的本地诊断”。两者不能共用一个含糊的 `failed`。

修订建议：在方案中增加状态转换表，分别列出场景执行阶段、场景结果、检查用例状态、页面层级和项目状态；对每个组合明确必需文件、是否签名、是否允许重试、是否允许发布、怎样映射到最终报告。`passed` 组合记录必须是 `published`；未发布、部分输出和本地超时诊断不能成为页面通过事实。

涉及文件和函数：`scene_execution.py:execute_or_resume_scene_run()`、`workflow.py:_run_external_renderer_case()`、`verification.schema.json`、`scene-run-binding.schema.json`、`final-report.schema.json`。

### P1-3：`RunInputBinding.environment` 的字段和来源仍未固定

方案第 59 行正确列出了字体、语言、时区、主题、固定数据、时钟、随机种子和资源回放条件，第 132—138 行又提出 WebGL/GPU 基准。但现有 `scene_execution.py:build_run_input_binding()` 只保存浏览器编号和版本、视口、DPR、fixture 编号和 `reduced_motion`；`scene-run-binding.schema.json` 对 `environment` 允许任意字段。浏览器实际观察到的 GPU、WebGL 版本、颜色空间、字体加载、语言、时区、页面可见性和资源顺序没有与请求值逐项比较。

修订建议：固定环境字段表、规范化方式和事实来源。请求值与浏览器/运行器实际值分开保存；浏览器和运行器都必须返回自身观察值，组合检查再比较。至少覆盖浏览器及版本、镜像、GPU/WebGL 能力、视口、DPR、颜色空间、字体文件、语言、时区、主题、动效偏好、页面可见性、固定数据摘要、时钟、随机种子和资源响应回放摘要。未能固定或观察的字段应使对应用例保持 `not_run` 或 `runtime_unavailable`。

### P1-4：回执和输出 Schema 没有覆盖方案声明的请求及文件绑定

方案第 90—101 行要求回执绑定请求、响应、动作、输出和输入摘要，并要求输出包含路径、用途、来源动作、大小和 SHA-256。当前生产回执会绑定响应摘要、动作摘要和输出清单摘要，但 `receipt_crypto.py:_validate_scene_renderer_shape()` 不要求 `request_id` 或 `request_sha256`；`scene-render-response.schema.json` 的输出没有 `size`，`scene_renderer_response_binding()` 的独立输出摘要只包含路径和 SHA-256；响应中的 `receipt` 和组合记录中的 `receipt` 仍是开放对象。

响应正文摘要可以间接保护部分字段，但不能替代方案明确提出的请求字节证明和可独立重算的输出清单。尤其是独立执行程序领取的是请求摘要，生产回执必须证明它执行的就是这份请求。

修订建议：在协议 `1.0` 的生产条件中明确新增必需字段，或增加严格的生产回执 Schema。回执至少直接包含 `request_id`、`request_sha256`、完整 `RunInputBinding` 摘要、运行器登记摘要、独立执行回执摘要和规范化输出清单摘要；输出项固定为路径、用途、来源动作、大小、权限和 SHA-256。若在 `1.0` 内收紧字段，必须补充兼容性矩阵，说明旧 `1.0` 只能读取还是可以进入生产，避免同一版本存在两种生产含义。

### P1-5：第 8 节是环境愿望清单，不是可执行的实施顺序

方案第 130—140 行只列出固定浏览器、独立执行程序、签名服务、网络控制器和端到端项目，没有列出先改哪些 Schema、函数和测试，也没有每阶段的通过条件。上一阶段方案第 179—226 行已有模块实施顺序和测试矩阵，但没有包含本轮新增的受信运行器登记、独立场景执行回执、网络实例绑定和浏览器实际加载闭包。直接沿用上一阶段顺序会先遇到 P0-4 的现有实现错误，也无法判断什么时候可以安装生产密钥。

建议把下一步改成以下顺序：

1. 阶段 0：修复组合记录字段和交付读取缺陷，增加当前代码的完整组合路径测试。
2. 阶段 1：固定受信运行器登记、生产回执、独立执行、网络限制、取消和重试 Schema；先完成纯规范化和篡改测试。
3. 阶段 2：实现独立场景执行程序和网络控制器绑定，生产路径在缺少任一记录时关闭。
4. 阶段 3：生成独立的生产构建产物清单，浏览器记录实际加载资源，运行器记录实际依赖，并完成闭包比较。
5. 阶段 4：统一 `scene_execution.py` 的等待、取消、验证和发布，删除 `workflow.py` 中重复的交接逻辑。
6. 阶段 5：让 `delivery.py` 和 `completion.py` 从已复核事实重新推导页面层级，完成所有负向测试。
7. 阶段 6：在受信预发布环境运行最终前端、真实模型、完整状态矩阵和故障注入；先取得可重复的 `check`，再允许安装生产私钥和执行 `complete`。

每个阶段应列出修改文件、正向命令、必需负向用例、产物路径和停止条件。真实环境暂不可用时，阶段 6 的结果必须明确为 `not_run` 或 `runtime_unavailable`。

## P2

本轮不列 P2。术语整理、测试样例标签和环境检查记录可以在 P0/P1 修订后处理，不影响当前“不准入生产”的结论。

## 建议的最小生产通过矩阵

| 验证对象 | 正向条件 | 必需负向条件 |
| --- | --- | --- |
| 受信运行器登记 | 登记、服务身份、入口、依赖、镜像和公钥全部匹配 | 项目自报登记、版本越界、入口或依赖变化、登记过期均拒绝 |
| 独立执行和网络 | 请求、项目副本、镜像、输出和实际网络实例由独立回执绑定 | 只有场景签名、网络 JSON 无实际实例、离线模式出现外部连接均拒绝 |
| 前端资源依赖 | 构建产物清单、浏览器实际加载清单和运行器实际依赖可以逐项比较 | 漏记 chunk、字体、worker、Wasm、shader、模型、纹理或远程字节均拒绝 |
| 浏览器与场景组合 | 两份独立签名共享请求摘要、输入绑定、执行编号和运行编号 | 任一共享字段不同、浏览器失败、场景不可用或运行期间输入变化均拒绝 |
| 取消和重试 | 取消与确认绑定同一请求；重试有新运行编号并保留历史 | 迟到成功覆盖取消、旧尝试覆盖新尝试、发布后重试均拒绝 |
| `3d_ready` | 每个适用 3D 用例都有唯一当前组合事实，模型和失败路径均通过 | 任一用例、失败路径、性能窗口、签名或生产环境记录缺失均不得升级 |
| `check` 和 `complete` | 从当前文件和已验证用例事实重新推导层级 | 手写报告层级、旧报告、旧绑定或只有单元测试通过均拒绝 |

## 验证记录

本轮执行了以下检查：

```bash
python3 -m unittest tests.test_scene_execution tests.test_renderer_bridge \
  tests.test_delivery_manifest tests.test_webgl_renderer_sample \
  tests.test_receipt_crypto tests.test_isolated_runner_production -v

python3 -m unittest discover -s tests -q
```

定向测试 39 项通过；全量测试 378 项通过；本机 WebGL 样例通过。全量测试输出包含一个 CLI 负向测试预期产生的参数错误提示，但测试总结果为 `OK`。这些结果证明当前单元测试基线和本机 WebGL 开发样例可运行，不证明生产运行器准入已经闭合。

## 评审后修订状态

评审意见已推动以下修改：

- 统一场景组合记录的浏览器引用字段，并修复交付检查漏收集通过浏览器记录的问题。
- 生产组合记录现在统一浏览器引用字段，并在交付复核阶段重新读取场景请求、响应、输出、签名回执和浏览器关联记录；`derive_page_delivery()` 的直接调用仍只适合计算候选层级，生产 `check` 不会把它当作独立证据。
- 新增并启用受保护的场景运行器登记签名；带当前 `RunInputBinding` 的生产请求必须绑定登记摘要、独立执行回执、项目副本摘要、入口、网络实例、实际依赖和输出清单。
- 场景回执签名现在绑定响应正文、动作观察摘要和输出清单摘要；浏览器驱动记录本次路由实际读取的资源字节；取消记录、取消确认和迟到响应状态已经加入交接协议。
- 本机 WebGL 样例仍明确使用测试用途，不进入生产通过判定。

仍未取得的生产证据包括固定浏览器服务的真实资源加载记录、独立执行程序、网络控制器、受信运行器登记文件和真实模型/Rive/Lottie 运行记录。因此当前结果仍不能提升到生产 `3d_ready`。
