# Pixsembly V2 WebGL 运行样例验证

日期：2026-08-24  
验证对象：[WebGL 运行器样例](/Users/swimmingliu/data/github-proj/Pixsembly/tests/fixtures/scene_renderer_webgl_worker.mjs)、[WebGL 交接测试](/Users/swimmingliu/data/github-proj/Pixsembly/tests/test_webgl_renderer_sample.py)

## 验证结果

本机 Playwright 和 Chromium 可用。测试创建临时场景页面，由 Chromium 打开页面并创建 WebGL 上下文，执行一个最小三角形绘制，随后执行 `prepare`、`load`、`ready`、`state`、`seek`、`capture` 和 `teardown` 动作。运行器返回结构化生命周期观察和 PNG 捕获文件，Python 侧使用现有的响应 Schema、输出白名单和 SHA-256 校验重新验证响应。

验证命令：

```bash
python3 -m unittest tests.test_webgl_renderer_sample -v
```

结果：1 项通过，截图文件以 PNG 字节写入项目外交接目录，响应中的输出路径和摘要与实际文件一致。全量测试随后为 377 项通过。

## 证据边界

这个样例只证明 Chromium 能够在当前机器中执行一个受限 WebGL 场景，并证明场景响应可以进入现有协议校验。它没有证明生产 3D 交付，原因如下：

- 使用临时测试项目和临时 Ed25519 密钥；
- 通过 `production=False` 消费响应，未经过独立执行程序和容器；
- 只绘制一个测试三角形，没有加载 GLB/GLTF、材质、骨骼、Rive 或 Lottie；
- 没有取得生产浏览器服务、GPU 基准、网络限制记录和外部服务签名回执。

因此该测试属于“真实浏览器 WebGL 样例”，不能让页面进入 `3d_ready`。生产接入仍需使用最终前端同一份产物、受保护运行器、独立签名服务和固定环境重新执行完整状态、时间轴、资源、性能和失败路径检查。
