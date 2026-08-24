# Pixsembly V2 生产交付执行批次进度

本报告记录[执行方案评审](2026-08-24-pixsembly-v2-production-delivery-execution-plan-review.md)之后的实现，不把测试夹具或本机 WebGL 样例写成生产 3D 证据。

## 本批次已完成

### 场景交接和台账

- 新增 `scene_coordinator.py`，请求准备、尝试复用和取消边界使用共享协调器。
- `SceneRunAttemptLedger` 使用项目内写锁保护追加，记录连续序号、前一阶段、前一事件摘要和当前事件摘要。
- 追加操作校验合法阶段转移；`published` 必须是 `passed` 并绑定响应路径。
- `workflow.py` 和 `scene_execution.py` 都使用共享协调器准备请求，并在交付阶段重新验证完整事件链。
- 取消后的重启、迟到响应、事件篡改和非法转移都有回归测试。

### 构建产物和资源

- 新增 `build_artifact_manifest.py` 和 `build-artifact-manifest.schema.json`。
- 页面输入绑定保存构建产物清单及其摘要；发布阶段为页面生成对应清单。
- 浏览器资源比较现在要求大小、字节摘要和允许来源域；生产比较没有来源域时直接失败。
- 构建清单闭包引用不存在或未发布的文件时直接失败。
- 交付重算会重新读取构建文件、清单正文和清单摘要。

### 运行器准入和 Skill 包

- 新增 `renderer_admission.py`、`renderer-admission.schema.json` 和 `renderer-admission` CLI 命令。
- 准入报告同时检查请求响应、运行器登记、独立执行依赖、构建产物、浏览器资源、证据包、GPU 观察和网络实例；非 `passed` 场景响应、缺少只读运行目录或测试来源不会进入生产可用状态。
- 交付层重新读取每个复杂场景用例的准入报告；缺少当前准入报告或报告不是生产通过时，不推导 `3d_ready`。
- WebGL 运行器现在使用浏览器插桩读取 WebGL 上下文和资源计数，拦截网络策略之外的请求，并检查登记文件摘要和目标动作接口。
- 新增完整测试来源证据包，所有摘要和签名可以重算，但准入结果固定为 `runtime_unavailable`。
- 双 Skill 发布改为临时目录构建、完整验证后原子移动；失败不会留下半个发布目录。
- 包外测试覆盖 `pixsembly init -> build-cases`、`pixsembly-cut` 素材计划和本地后处理最小流程。

## 验证结果

- `rtk python3 -m unittest discover -s tests -q`：414 项通过。
- Python 编译检查：通过。
- `node --check skills/pixsembly/browser-driver.mjs`：通过。
- 两个 Skill 包外构建、CLI smoke、最小流程和篡改检查：通过。
- `$oil-tone` lint：方案、独立评审、进度报告和 Skill 文档：通过。

## 当前不能声称的内容

当前仍没有固定生产 WebGL / mixed 运行器、GPU 基准、独立执行服务、网络控制器、生产浏览器服务、登记服务部署和生产私钥。因此：

- `renderer-admission` 的测试来源只能用于协议校验；
- 没有生产来源的 3D 响应只能得到 `failed` 或 `runtime_unavailable`；
- `3d_ready` 和 `complete` 仍不能由本机样例、普通 DOM、单张图片或页面自报指标产生。

下一批应在真实登记服务、固定浏览器/GPU、独立执行服务和网络控制器环境中运行真实项目预发布验收；本地代码只负责保持缺少这些部署事实时的 `runtime_unavailable`。
