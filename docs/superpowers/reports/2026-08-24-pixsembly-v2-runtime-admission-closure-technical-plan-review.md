# Pixsembly V2 生产运行准入技术方案独立评审

评审日期：2026-08-24  
评审对象：`docs/superpowers/plans/2026-08-24-pixsembly-v2-runtime-admission-closure-technical-plan.zh-CN.md`  
评审范围：当前 `skills/pixsembly/scripts/pixsembly`、`skills/pixsembly/runner` 和相关测试

## 评审结论

方案中的证据包、请求绑定和失败关闭方向是正确的，但当前实现还不能证明真实的 WebGL 或混合场景已经运行。至少有两条路径仍可能把页面自报的状态、默认资源快照或未经过准入检查的结果当成生产证据。

因此，当前实现不能把页面标记为 `3d_ready`，也不能把 `renderer-admission` 的报告当成生产通过。下面的 P0 和 P1 问题修复并通过带篡改的端到端验证前，生产准入应保持 `runtime_unavailable`。

## P0 问题

### P0-1：运行器没有观察真实 WebGL 和资源状态

位置：

- `skills/pixsembly/runner/webgl-runner.mjs:54-83`
- `skills/pixsembly/runner/webgl-runner.mjs:220-251`
- `skills/pixsembly/runner/webgl-runner.mjs:263-285`

`snapshot()` 把图片、字体、缓冲区、监听器、计时器和纹理都固定为零，只把画布数量固定为一。`load` 动作虽然读取了 `getContext("webgl2")` 或 `getContext("webgl")` 的结果，但没有在结果为 `false` 时失败。`ready` 依赖页面写入 `globalThis.__SCENE_READY__`，状态和时间轴依赖页面提供的 `__SCENE__` 方法，`teardown` 也接受页面自己返回的资源快照。

这意味着一个没有真正初始化 WebGL 的页面，只要设置这些全局变量和方法，就可以生成通过动作和签名回执。签名只能证明运行器签了这份数据，不能证明数据来自真实 GPU 和真实资源。这个问题直接破坏了 `3d_ready` 的事实基础。

修复建议：

1. 在运行器控制的浏览器注入层采集 WebGL 上下文、实际画布、图片、字体、缓冲区、纹理、监听器和计时器；采集不到某项时返回 `incomplete`，不得填零。
2. `load` 必须要求目标画布成功创建指定 WebGL 上下文，并记录 WebGL 版本、扩展、最大纹理尺寸和上下文身份。没有上下文时只能失败或返回 `runtime_unavailable`。
3. `ready`、实体状态和时间轴必须来自受控运行接口的实际读取结果。页面自报的布尔值只能作为提示，不能单独作为通过条件。
4. `teardown`、页面隐藏、路由离开和重复进入都要在同一个浏览器上下文中比较释放前后的实际快照。缺少释放观察或资源没有回到基线时必须失败。

### P0-2：页面交付没有把 `renderer-admission` 作为必要事实

位置：

- `skills/pixsembly/scripts/pixsembly/delivery.py:2041-2214`
- `skills/pixsembly/scripts/pixsembly/delivery.py:2341-2358`

`derive_page_delivery()` 要求的是 `VerifiedCaseEvidence`，但 `_derive_page_delivery_from_results()` 只检查结果中的 `production_verified`、响应路径、浏览器来源和 `scene_binding`。它没有读取或重新计算 `renderer-admission` 报告，也没有要求证据包摘要、`admission_status` 和 `production_eligible`。

所以，某个结果文件只要看起来像有生产响应和浏览器记录，即使当前准入检查没有运行、失败或使用的是另一份证据包，仍可能进入 `3d_ready` 的推导路径。磁盘重验本身不能替代准入规则；它只证明引用的文件没有被当前检查发现改变。

修复建议：

1. 为 `VerifiedCaseEvidence` 增加由磁盘重验创建的准入记录，记录准入报告路径、证据包摘要和输入摘要。
2. 在 `_verify_evidence_files()` 中从当前证据包和受保护的构建/运行目录重新调用 `evaluate_renderer_admission()`；不能读取结果里的 `production_verified` 作为替代。
3. 对 `webgl_3d` 和 `mixed` 页面，只有当前 `admission_status == "passed"` 且 `production_eligible == true` 的每个必需用例，才允许推导 `3d_ready`。缺少准入报告或准入输入时返回 `runtime_unavailable`。
4. 增加回归测试：删除准入报告、修改准入报告、把准入报告换成另一执行编号、把 `production_eligible` 手工改为 `true`，都必须阻止 `3d_ready`。

### P0-3：准入检查没有要求场景响应本身是 `passed`

位置：

- `skills/pixsembly/scripts/pixsembly/renderer_admission.py:182-230`
- `skills/pixsembly/scripts/pixsembly/renderer_admission.py:415-423`

`validate_external_renderer_response()` 允许验证失败响应和未运行响应，以便记录诊断。但 `evaluate_renderer_admission()` 在验证完成后无条件写入 `checks["response"] = "passed"`。只要失败响应带有足够的字段、资源日志和独立执行回执，所有子检查就可能通过，最终 `admission_status` 变成 `passed`，`production_eligible` 也变成 `true`。

这把“失败过程有完整证据”和“场景已经成功交付”混成了同一个状态。失败证据可以用于说明为什么停止，但不能授予生产准入。

修复建议：

1. 准入入口先区分响应状态；只有 `response.status == "passed"` 才可以继续生产准入，`failed`、`not_run` 和 `runtime_unavailable` 必须返回非通过状态。
2. 对非通过响应仍可验证错误动作和释放观察，但报告中使用独立的诊断结果，不得写入 `production_eligible: true`。
3. 增加一个带完整签名字段但 `status: "failed"` 的回归用例，确认准入永远不会通过。

## P1 问题

### P1-1：登记文件的字节摘要没有和请求绑定

位置：

- `skills/pixsembly/scripts/pixsembly/renderer_admission.py:234-258`
- `skills/pixsembly/scripts/pixsembly/renderer_admission.py:262-294`
- `skills/pixsembly/runner/webgl-runner.mjs:177-185`

准入只比较登记记录中的若干字段和请求字段，没有把证据包中 `registration.json` 的实际文件摘要与 `request.renderer.registration_sha256` 比较。运行器也只读取登记 JSON 并比较字段，不检查登记文件的字节摘要是否等于请求声明的摘要。登记记录的签名能够证明某份记录由登记服务签发，但不能证明它就是本次请求引用的那一份文件。

修复建议：

- 把登记文件的相对路径、大小、权限和字节摘要纳入请求、证据包和独立执行回执；准入时用证据包清单重新比较。
- 运行器要求登记文件来自受保护的登记目录，拒绝项目副本内的登记文件，并重新计算其摘要。
- 保持登记签名、有效期、服务实例和依赖闭包校验，同时检查原始文件摘要，而不是只比较解析后的 JSON。

### P1-2：浏览器会话的证据绑定允许不完整或错用的文件集合

位置：

- `skills/pixsembly/scripts/pixsembly/renderer_admission.py:152-160`
- `skills/pixsembly/scripts/pixsembly/renderer_admission.py:360-390`
- `skills/pixsembly/scripts/pixsembly/receipt_crypto.py:495-593`

准入目前只检查签名绑定列出的每个路径是否存在于证据包，以及摘要是否相同。它没有要求绑定的 `case_id`、`project_copy_files_sha256` 和外层会话记录完全相同，也没有要求绑定覆盖本次浏览器运行、资源闭包、截图和场景绑定的完整集合。绑定列表还没有统一的重复路径和相对路径检查。

这样，一份签名有效但只列出少量文件，或者内部用例编号与外层记录不同的绑定，仍可能通过浏览器身份检查。`browser-resources.json` 也是调用方单独传入的列表，没有被签名会话明确绑定。

修复建议：

1. 校验绑定内部的执行编号、运行编号、用例编号和项目副本摘要，并逐项与请求和独立执行回执比较。
2. 从当前证据目录推导应绑定的文件集合，要求签名列表与它完全相同；拒绝重复、绝对路径、路径穿越和包外路径。
3. 把浏览器资源记录摘要、动作摘要和证据绑定文件摘要加入浏览器服务签名，并在准入时重新计算。

### P1-3：运行器没有执行请求中的网络策略

位置：

- `skills/pixsembly/runner/webgl-runner.mjs:197-213`
- `skills/pixsembly/runner/webgl-runner.mjs:295-306`

运行器启动了本地 HTTP 服务和普通 Chromium 上下文，但没有根据 `request.network_policy` 配置离线或允许列表拦截，也没有产生网络控制器回执。资源日志只能记录请求发生了什么，不能证明未发生未授权请求，更不能阻止页面把数据发送到外部服务。

修复建议：

- 生产运行必须由独立执行服务和网络控制器提供；运行器提交请求编号、网络模式、网络实例、规则摘要和控制器回执。
- 没有外部网络控制器、策略签名或请求绑定时，运行器返回 `runtime_unavailable`，不签发生产回执。
- 准入重新校验网络实例、规则摘要、实际资源来源和执行回执之间的绑定。

### P1-4：依赖和证据目录只检查了末端文件，没有拒绝符号链接的中间目录

位置：

- `skills/pixsembly/scripts/pixsembly/evidence_package.py:27-45`
- `skills/pixsembly/scripts/pixsembly/evidence_package.py:82-122`
- `skills/pixsembly/scripts/pixsembly/renderer_admission.py:42-71`
- `skills/pixsembly/runner/webgl-runner.mjs:105-129`

多个位置使用 `resolve()`，或只检查最终文件是否为符号链接。证据包根目录的父级、中间目录，以及运行时根目录和项目副本内的中间目录可以是符号链接。这样会把包外或项目副本外的文件读进摘要和资源日志，违反“只读项目副本是唯一来源”的边界。

修复建议：

- 对根目录到目标文件的每一级使用 `lstat`，拒绝任一符号链接；不要把 `resolve()` 当作安全检查。
- 读取文件时使用不跟随符号链接的方式，并验证实际路径仍在受保护根目录内。
- 运行时根目录和构建根目录还应检查所有者、写权限和只读快照摘要。

### P1-5：准入没有强制完整的动作顺序和目标动作集合

位置：

- `skills/pixsembly/scripts/pixsembly/scene_renderer.py:1145-1161`
- `skills/pixsembly/schemas/scene-render-request.schema.json:31-54`
- `skills/pixsembly/scripts/pixsembly/receipt_crypto.py:817-819`

请求 Schema 只要求至少有一个动作，响应校验只要求请求与响应的序号连续。回执中的 `lifecycle` 字段虽然要求固定的七个名称，但没有检查响应动作确实执行了 `prepare`、`load`、`ready`、`state`、`seek`、`capture` 和 `teardown`，也没有检查用例要求的实体状态和时间轴动作全部出现。

因此，直接构造一个缺少状态、时间轴或释放动作的合法请求，仍可能得到带完整生命周期字段的回执。

修复建议：

- 在请求构造和准入两处都执行同一份动作合同：固定生命周期动作、目标实体/时间轴动作、捕获动作和失败动作必须与当前用例一致。
- 对动作列表计算摘要，并让请求、运行器、独立执行回执、浏览器绑定和准入报告全部引用同一摘要。
- 缺少目标动作时返回 `not_run` 或失败，不能使用回执中的固定生命周期名称补足。

### P1-6：GPU 记录不是浏览器服务签发的实际观察

位置：

- `skills/pixsembly/scripts/pixsembly/renderer_admission.py:394-412`

准入只检查 GPU 记录里的 WebGL 版本、浏览器版本、驱动摘要和镜像摘要，并将后三者与浏览器会话字段比较。GPU 记录自身没有来源、签名、会话编号或上下文编号，也没有证明它来自本次页面的实际 WebGL 上下文。

修复建议：

- 由同一个受信浏览器服务在创建 WebGL 上下文后生成 GPU 记录，并签名绑定请求、运行、用例、会话和项目副本摘要。
- 记录 WebGL 版本、实际上下文能力、供应商/渲染器信息、最大纹理尺寸和上下文丢失结果；准入重算并比较这些值。
- 没有签名 GPU 观察时保持 `runtime_unavailable`。

## P2 问题和验证缺口

### P2-1：当前测试没有覆盖生产通过路径和端到端篡改矩阵

位置：

- `tests/test_pre_release_evidence_package.py:26-57`
- `tests/test_webgl_runner_entrypoint.py:17-123`
- `tests/test_renderer_admission.py:24-59`

预发布证据包测试只验证一个故意不完整的包会失败，没有构造完整包并验证所有子检查重新计算。运行器入口测试使用 `--test-only`，不能证明生产签名、网络策略、真实 GPU 或独立执行。准入测试也没有覆盖一个完整的生产通过样本。

需要补充一个明确标记为测试来源的端到端夹具，并验证：所有摘要和签名可以重算，但最终结果仍是 `runtime_unavailable`；修改任一响应动作、输出、依赖、登记、浏览器绑定、GPU 记录、网络回执或项目副本文件都会失败。这个夹具不能被描述为真实生产 3D 验收。

### P2-2：证据包加载器和准入器的职责边界还不够清楚

`load_evidence_package()` 目前主要验证清单、文件集合和字节摘要；必需文件和 JSON 记录之间的关系由 `renderer_admission.py` 另外检查。两个入口分别使用时容易漏掉其中一层。建议保留“加载器不推导页面等级”的边界，但把包的固定文件集合、包内引用和身份一致性封装成一个可复用的验证结果，准入和交付都只能消费这个结果。

## 需要修改方案的地方

方案应在实施任务中明确增加以下交付物：

1. 运行器拥有的真实浏览器观察协议，以及缺少观察时的失败状态；
2. `renderer-admission` 与 `derive_page_delivery()` 之间的强制接口；
3. 登记文件原始字节摘要、浏览器资源摘要、GPU 记录和网络控制器回执的签名绑定；
4. 固定生命周期与当前用例动作的共同校验器；
5. 生产来源成功路径、失败路径和文件篡改路径的端到端测试。

在这些修改完成并获得真实登记服务、固定浏览器/GPU、独立执行服务、网络控制器和生产私钥前，测试夹具只能证明协议拒绝了不完整证据，不能证明生产 3D 已经交付。

## 修订进展

已开始落实本报告：准入现在拒绝非 `passed` 的场景响应，交付层开始要求当前准入报告，运行器增加了浏览器 WebGL 上下文和资源观察、外部网络拦截、登记文件摘要检查及目标动作接口检查，证据包增加了受保护文件组装和中间路径校验。GPU 观察签名和浏览器资源摘要已经进入准入输入。真实 GPU、网络控制器和生产来源端到端夹具仍未完成，因此当前仍不能标记生产 `3d_ready`。
