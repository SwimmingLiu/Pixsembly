# Pixsembly V2 WebGL 运行器接入批次进度

本批次依据[WebGL 运行器接入方案评审](2026-08-24-pixsembly-v2-webgl-runner-adapter-plan-review.md)推进。

## 已完成

- 新增 `skills/pixsembly/runner/`，包含 Node/Playwright 运行器、`package.json`、锁文件和部署说明。
- 运行器使用项目外交接目录、只读项目副本和受控本地 HTTP 服务，不在宿主项目进程内启动。
- 运行器执行 `prepare`、`load`、`ready`、状态/时间轴、`seek`、`capture` 和 `teardown`，记录结构化动作观察和资源响应。
- 运行器校验入口和依赖字节，缺少 Playwright、WebGL 或签名私钥时返回 `runtime_unavailable`，不伪造成功回执。
- 运行器回执绑定响应正文、动作观察、输出清单、请求摘要和输入摘要；生产登记要求使用独立公钥验证，`--test-only` 只能用于协议测试。
- 新增实际运行器入口测试：缺少私钥时返回 `runtime_unavailable`；配置临时密钥时，Python 现有回执验证器可以重新验证运行器签名和响应摘要。
- `renderer-admission` 现在还会比较登记依赖、请求依赖和独立执行实际依赖，并要求运行器返回资源记录。

## 验证结果

- `node --check skills/pixsembly/runner/webgl-runner.mjs`：通过。
- `tests.test_webgl_runner_entrypoint`：2 项通过。
- 全量测试：406 项通过。
- 两个 Skill 包外构建和最小功能流程：通过。
- `$oil-tone` lint：方案、评审、进度报告和 Skill 文档：通过。

## 仍需接入的生产事实

当前运行器包是可部署的协议入口，但当前环境仍没有生产登记服务、固定浏览器镜像、GPU 基准、独立执行服务、网络控制器和与固定公钥对应的生产私钥。因此它还不能让项目进入 `3d_ready`。

下一步是把运行器资源日志、浏览器会话身份和独立执行回执接入真实项目的 `renderer-admission` 三方重算，并执行完整状态、时间轴、失败和释放矩阵。
