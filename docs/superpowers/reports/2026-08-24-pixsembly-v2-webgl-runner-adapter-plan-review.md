# Pixsembly V2 WebGL 运行器接入执行方案评审

评审对象：[WebGL 运行器接入执行方案](../plans/2026-08-24-pixsembly-v2-webgl-runner-adapter-plan.zh-CN.md)。

## 结论

方案已经把运行器入口、项目副本、动作、状态、资源、签名、取消和准入放到同一个执行顺序中，可以作为实现起点。但它还不能直接宣称“接入完成”，因为当前代码已经有一部分响应签名校验，却还没有方案中描述的 Node 运行器包和调用链；此外，准入报告仍需要更严格地绑定登记依赖、浏览器身份和运行器实际资源。

## P0：先修复

### P0-1：运行器包尚未存在，方案缺少真实调用链

方案定义了 `pixsembly-webgl-runner`、`webgl-runner.mjs`、`resource-log.mjs` 和项目副本 HTTP 服务，但当前仓库只有测试夹具 `tests/fixtures/scene_renderer_webgl_worker.mjs`。生产路径仍由 `BrowserRunner`、`browser-driver.mjs`、`renderer_bridge.py` 和独立执行回执组成，二者没有可执行适配层。

修复要求：

- 在 Skill 包内提供明确的运行器入口、Node 依赖锁定和部署说明；
- 运行器输出必须符合现有 `scene-render-request` / `scene-render-response` 协议；
- 运行器必须通过独立执行程序提供的项目副本和响应目录工作；
- 包外 smoke 至少能验证入口解析、缺少浏览器、缺少私钥和非法项目副本的失败结果。

### P0-2：登记依赖没有和请求、实际依赖三方严格比较

当前 `renderer_admission.py` 会比较登记的基本身份字段，也会比较请求依赖和独立执行回执的实际依赖；评审要求再明确一层：

```text
registration.dependencies
  = request.renderer.runtime_dependencies
  = execution_receipt.runtime.actual_dependencies（扣除明确登记的入口项）
```

每项至少比较路径、用途和 SHA-256；登记或实际记录有大小时还必须比较大小。入口文件不能被运行时依赖清单悄悄替换。

## P1：随后修复

### P1-1：浏览器和运行器身份没有进入准入输入

方案要求固定 Node、Playwright、浏览器、镜像和 GPU 能力，但当前准入函数只接收浏览器资源列表和来源域，没有接收 `session_receipt`、驱动摘要、镜像摘要和 GPU 能力。

修复要求：把浏览器会话回执、驱动 SHA-256、镜像摘要、浏览器版本、GPU/WebGL 能力和网络实例加入准入输入摘要，并与登记记录和独立执行回执比较。

### P1-2：三份资源清单还没有全部进入准入报告

当前准入已经比较构建清单和浏览器资源；运行器依赖比较只覆盖入口和登记的运行依赖，尚未把运行器实际资源日志中的 URL、用途、大小、SHA-256、来源动作与构建清单一起比较。

修复要求：把签名的运行器实际资源清单作为准入输入，执行构建、浏览器、运行器三方逐项比较。任一清单缺项、多项、来源不同、大小不同或字节不同都失败。

### P1-3：测试来源与生产来源必须在响应 Schema 级别区分

现有 `validate_external_renderer_response()` 和 `receipt_crypto.py` 已在生产路径校验响应回执的正文、动作和输出摘要，这部分不能删除。下一步应在 Schema 和准入报告中明确 `source`、`key_id`、`test_only`、服务实例和有效期字段，避免只有结构正确的任意 `receipt` 被读者误认为生产证据。

## 已确认的实现事实

- `scene_renderer.py` 已通过 `scene_renderer_response_binding()` 和 `verify_scene_renderer_receipt(..., response=response)` 绑定响应摘要、动作摘要和输出摘要；P0-2 的缺口在登记依赖三方一致性，而不是重复实现已经存在的响应绑定。
- 生产浏览器路径仍由 `BrowserRunner`、`browser-driver.mjs` 和浏览器会话回执控制；新的运行器适配不能绕过这些身份和隔离约束。
- 没有固定运行器私钥、生产浏览器、独立执行服务、网络控制器和登记服务时，任何新运行器只能产生 `runtime_unavailable` 或测试来源报告。

## 方案调整

实现顺序调整为：

1. 先加入运行器包的协议入口和明确的失败关闭行为；
2. 接入登记依赖三方比较和浏览器/执行身份摘要；
3. 再接入实际资源日志和 `renderer-admission`；
4. 最后用一个真实项目执行完整状态、时间轴、失败和释放矩阵。

独立评审不批准使用测试 WebGL 页面、临时密钥或默认截图提升生产页面层级。
