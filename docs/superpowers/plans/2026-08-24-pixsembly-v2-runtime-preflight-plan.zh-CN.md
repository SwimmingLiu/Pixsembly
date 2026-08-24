# Pixsembly V2 生产运行条件预检方案

日期：2026-08-24  
状态：已按评审意见修订，待具备生产条件的环境验证

## 1. 目的

真实场景运行前，先确认运行条件是否存在。预检只回答“条件是否齐全”，不启动项目代码，不读取页面结论，也不把预检结果写成 `3d_ready`。

## 2. 检查对象

`runtime-preflight` 接收项目根目录，以及可选的登记文件、网络策略回执和 GPU 观察文件。它只读取文件和部署配置，检查以下事实：

| 检查项 | 事实来源 | 缺失结果 |
| --- | --- | --- |
| 项目根目录 | 文件系统 | `failed` |
| Node 和运行器语法 | `node --check` 与运行器包 | `runtime_unavailable` |
| Playwright | 运行器依赖目录的模块导入 | `runtime_unavailable` |
| Docker 或 Podman | 宿主可执行文件 | `runtime_unavailable` |
| 固定浏览器身份 | `PIXSEMBLY_BROWSER_DRIVER_SHA256` 与 `PIXSEMBLY_BROWSER_IMAGE_DIGEST` | `runtime_unavailable` |
| 固定运行器镜像 | `PIXSEMBLY_RENDERER_IMAGE_DIGEST` | `runtime_unavailable` |
| 独立执行项目根 | `PIXSEMBLY_EXECUTOR_PROJECT_ROOT` | `runtime_unavailable` |
| 生产私钥配置 | 直接密钥值，或绝对路径的受保护普通密钥文件；文件及父目录不能由组或其他用户写入，密钥文件本身还必须是私有权限 | `runtime_unavailable` |
| 运行器登记 | 登记服务签发文件、固定公钥和有效期 | `failed` 或 `runtime_unavailable` |
| 网络策略 | 控制器签发的策略回执 | `failed` 或 `runtime_unavailable` |
| GPU 观察 | 浏览器服务签发的 WebGL 能力文件 | `failed` 或 `runtime_unavailable` |

密钥内容永远不进入预检报告。报告只记录检查状态、缺失项和输入摘要。

## 3. 输出契约

```json
{
  "schema_version": "1.0",
  "kind": "runtime_preflight",
  "status": "runtime_unavailable",
  "production_ready": false,
  "project_root": "/protected/project",
  "checks": {},
  "missing": ["container_runtime", "registration"],
  "input_sha256": "sha256:..."
}
```

`status` 只有在所有检查都为 `passed` 时才是 `passed`；任何部署条件缺失时为 `runtime_unavailable`，配置或签名不合法时为 `failed`。`production_ready` 只由当前检查重新计算，不接受调用方填写。

## 4. 安全边界

- 预检不执行项目命令、页面脚本、模型加载或浏览器导航；
- 不从项目目录读取私钥，不打印密钥内容；
- 直接配置的密钥值可以来自受保护环境；`*_FILE` 配置必须是绝对路径，文件及其父目录不能是调用方创建的符号链接或由组、其他用户写入，密钥文件本身还必须使用私有权限；系统维护且目标受保护的路径别名可以通过；
- 登记、网络和 GPU 文件必须是普通文件，不能是符号链接或可被其他用户写入，父目录也必须不能由组或其他用户写入；系统维护且目标受保护的路径别名可以通过；
- 生产文件如果带 `test_only: true`，预检失败；
- 预检报告不能替代运行器回执、浏览器会话、独立执行回执或证据包。

## 5. 包外验收

两个 Skill 安装到临时目录后，把 `pixsembly/bin` 加入 `PATH`，再执行：

```bash
PATH=/path/to/installed/pixassembly/bin:$PATH \
pixsembly runtime-preflight --project-root /tmp/project
```

发布包中的 `pixsembly/bin/pixsembly` 是自包含的可执行入口，会固定使用同一安装目录下的 Python 模块，不要求调用方预先设置 `PYTHONPATH`。

在没有生产服务的环境中，命令必须返回结构化 `runtime_unavailable` 并列出缺失项，退出码保持为 `0`，以便上层流程保存报告。该报告不能让 `check` 或 `complete` 通过。

## 6. 停止条件

预检不能把本机 Node、普通 Chromium、测试密钥、页面自报 GPU 或单元测试结果当成生产条件。缺少独立执行、网络控制器、固定浏览器/GPU、登记服务或生产私钥时，系统继续保持 `runtime_unavailable`。
