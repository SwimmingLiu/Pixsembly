# Pixsembly V2 Skill 交付实现完整性复核

## 结论

本轮修改已经把“证据必须来自当前磁盘和真实运行记录”的边界落实到主要交付路径，两个公开 Skill 也可以在仓库外分别打包、校验和启动。当前测试结果为 393 项通过。

这不等于真实 WebGL 或混合场景已经可交付。当前环境仍没有具体的生产场景运行器、固定运行镜像、受信登记服务、生产浏览器服务和生产密钥。因此 `webgl_3d`、`mixed` 页面没有真实运行器回执时仍只能记录为 `runtime_unavailable`，不能标记为 `3d_ready` 或 `complete`。

## 已复核的实现边界

### 场景请求和尝试记录

- 场景请求、响应和运行编号保持绑定，重复请求不能覆盖原始字节。
- 尝试记录保存排队、等待、取消、收到响应、验证、发布和迟到响应等阶段。
- 重启时会扫描整个尝试记录，而不是只看最后一个文件。进入取消边界的尝试不会恢复为可发布状态；迟到响应只进入诊断记录。
- 取消请求和取消确认都必须包含请求校验值、执行编号、运行编号和尝试编号。
- 交付绑定引用最终的 `published` 或 `verified` 记录。交付复核会再次扫描同一尝试的完整记录，发现取消、迟到响应或终止阶段不一致时直接失败。

相关实现：`scene_execution.py`、`workflow.py`、`scene-run-attempt.schema.json`、`scene-render-cancel.schema.json`、`scene-render-cancel-ack.schema.json`。

### 外部场景响应和回执

- 每个签名响应动作都必须有与请求一致的动作编号、参数和目标信息。
- `prepare`、`load`、`ready`、`state`、`seek`、`capture`、`teardown` 以及失败或未执行动作都要求 `before`、`after`、`stable` 快照；失败动作还必须带结构化错误。
- 渲染器回执绑定响应正文摘要、每个动作观察摘要和输出清单摘要。交付阶段会重算这些摘要，不能复用同一份合法回执去替换响应动作或输出文件。
- 独立执行回执中的实际依赖清单会在交付阶段重新读取，并与入口和登记记录声明的依赖逐项比较。

相关实现：`scene_renderer.py`、`receipt_crypto.py`、`renderer_bridge.py`、`delivery.py`、`scene-render-response.schema.json`、`scene-execution-receipt.schema.json`。

### 页面层级和资源清单

- 生产页面层级只能由磁盘重验后的用例证据推导，不能直接传入普通结果对象。
- 同一 3D 或混合页面的每个适用用例都必须有当前、通过的外部运行器证据和生产浏览器证据；其中任何一个缺失，页面都不能进入 `3d_ready`。
- 3D 必需用例不能使用 `waived`。
- 浏览器资源清单保留 URL 来源，并在已知页面来源时校验允许的来源域。构建产物与浏览器实际收到的资源仍按路径、用途、大小和字节校验值逐项比较。
- 发布前生成的页面资源闭包包含当前发布文件清单中的文档、入口、样式、场景脚本和共享文件，避免把浏览器实际加载的基础文件误判为未声明资源。

相关实现：`resource_manifest.py`、`frontend.py`、`workflow.py`、`delivery.py`、`tests/test_resource_manifest.py`、`tests/test_delivery_manifest.py`。

### Skill 包交付

- `pixsembly` 和 `pixsembly-cut` 都可以独立复制到仓库外的安装目录。
- 发布清单逐项记录文件字节摘要和大小，拒绝符号链接、字节码、额外目录和被篡改文件。
- `pixsembly-cut` 的 `requirements.txt` 会随包交付，`ask_draw.sh` 不再隐式创建环境或联网安装依赖；缺少已授权环境时直接返回错误。
- 包外 smoke 检查覆盖两个 CLI 的 `--help`、本地链接、依赖清单和 Skill 文件篡改。

相关实现：`build_skill_bundle.py`、`.codex/skills/pixsembly-cut/requirements.txt`、`.codex/skills/pixsembly-cut/scripts/ask_draw.sh`、`tests/test_installation.py`。

## 验证结果

- `rtk python3 -m unittest discover -s tests -q`：393 项通过。
- `python3 -m compileall`：通过。
- `node --check skills/pixsembly/browser-driver.mjs`：通过。
- 两个 Skill 仓库外打包、清单复核、CLI smoke：通过。
- `$oil-tone` lint：技术方案、评审报告和产品方案均通过。

测试中的 `unrecognized arguments: --actor user` 来自 CLI 负向用例的预期错误输出，不是 unittest 失败。

## 仍未满足的生产条件

1. 还没有一个具体的、可部署的 WebGL 或混合场景运行器准入实例，因而没有真实模型、材质、动画、相机和 GPU 资源的端到端证据。
2. 还没有固定的生产浏览器服务、独立执行程序、网络控制器、登记服务、公钥轮换和撤销流程。
3. 当前严格协议夹具只用于测试请求、回执和输出的串联，不能证明容器隔离、网络限制、真实资源读取或生产密钥安全。

在这些条件具备前，交付系统应继续保持 `runtime_unavailable`，而不是用参考画布、普通 DOM、单张图片或页面自报指标替代真实 3D 运行结果。
