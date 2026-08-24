# Pixsembly WebGL runner

这是一个独立进程运行器。它读取独立执行程序提供的只读项目副本和场景请求，在受控 HTTP 页面服务中启动 Playwright Chromium，执行请求动作并把响应写入项目外交接目录。

运行器不会修改项目内请求、检查结果或交付报告，也不会从项目目录读取私钥。生产运行需要部署方提供：

- 固定 Node、Playwright 和 Chromium 版本；
- 受信运行器登记记录；
- 与登记记录对应的 `PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY`；
- 独立执行程序创建的只读项目副本和项目外交接目录。

本地协议检查可以使用 `--test-only` 和临时密钥。测试登记和所有测试回执都必须明确 `test_only: true`；测试回执不能进入生产 `3d_ready`。

场景请求中的 `network_policy.allowed_origins` 必须由授权页面服务写入。运行器和准入检查会把这个列表与浏览器、场景资源记录逐项比较；不能根据已经读取的 URL 重新生成允许列表。

```bash
npm ci --ignore-scripts
node webgl-runner.mjs \
  --request /outside/requests/scene-request-abc.json \
  --project-copy /outside/executions/exec-abc/project \
  --handoff /outside/responses \
  --registration /outside/registry/renderer.json \
  --execution-receipt /outside/executions/exec-abc/scene-execution-receipt.json
```

运行器先把场景响应写入交接目录。独立执行程序读取这份响应，计算响应、动作观察和输出摘要，签发 `scene-execution-receipt`，再执行：

```bash
pixsembly renderer-attach-receipt \
  --project-root /outside/executions/exec-abc/project \
  --response /outside/responses/scene-request-abc.json \
  --execution-receipt /outside/executions/exec-abc/scene-execution-receipt.json
```

这个命令会先验证回执，再以原子方式把回执附到响应。响应在附回执前只能作为交接中的记录，不能交给桥接层或标记为生产通过。`--execution-receipt` 仍可用于运行器结束前已经存在的回执；通常的生产路径应使用上面的两步交接。

运行器会在状态、时间轴和捕获动作后读取页面实际结果。请求设置 `require_release_snapshot: true` 时，`teardown` 还必须返回资源释放快照，并确认监听器、计时器、纹理和缓冲区回到基线。缺少 Playwright、入口、登记、私钥、依赖文件或 WebGL 上下文时，运行器返回结构化 `runtime_unavailable` 或 `failed`，不会伪造 `passed`。

生产模式还必须接收独立执行程序签发的 `scene-execution-receipt`。没有记录时运行器会返回 `runtime_unavailable`；即使页面动作成功，也必须完成上面的附回执步骤后才能进入生产验证。

前端生成的外部场景入口由登记记录中的 `browser_entrypoint` 和 `browser_runtime_sha256` 指定。该模块必须导出 `createPixsemblySceneRenderer({ host, payload, scene, renderer })`，并返回包含 `prepare`、`load`、`ready`、状态/时间轴操作和 `teardown` 的运行接口。入口文件必须属于当前构建文件闭包，浏览器和场景运行器使用同一份字节。

## 部署交接

仓库内的 `Dockerfile` 只提供可复现的镜像构建起点。部署方构建后必须把镜像推送到受信仓库，记录最终镜像摘要，并把该摘要写入运行器登记记录。生产容器至少需要以下只读挂载：

- 当前执行创建的项目副本；
- 当前请求、登记记录和独立执行回执；
- 生产密钥通过受保护的运行时密钥注入，不写入镜像或项目副本；
- 项目目录外的响应交接目录作为唯一可写目录。

容器应使用固定镜像摘要、只读根文件系统、丢弃额外能力、禁止提权和授权网络策略。不得使用 `--no-sandbox`，不得把宿主项目目录作为可写工作目录，也不得让运行器自行安装依赖。部署环境还必须设置 `PIXSEMBLY_RENDERER_IMAGE_DIGEST`、`PIXSEMBLY_BROWSER_DRIVER_SHA256`、`PIXSEMBLY_BROWSER_IMAGE_DIGEST`，并让它们分别与登记记录、浏览器会话和 GPU 观察记录一致。
