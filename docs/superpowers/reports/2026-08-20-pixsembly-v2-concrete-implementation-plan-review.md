# Pixsembly V2 具体实施与交付方案独立评审

日期：2026-08-21  
评审范围：[具体实施与交付方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-20-pixsembly-v2-concrete-implementation-plan.zh-CN.md)、[产品与系统方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/specs/2026-08-15-pixsembly-v2-product-and-architecture.zh-CN.md)、[业务词汇](/Users/swimmingliu/data/github-proj/Pixsembly/CONTEXT.md)、[ADR 0001](/Users/swimmingliu/data/github-proj/Pixsembly/docs/adr/0001-experience-spec-is-authoritative.md)、[复杂场景记录格式](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/references/complex-scene-records.md)，以及当前 `skills/pixsembly` 实现和测试。

## 评审结论

方案的边界已经明确：设计资料、结构化记录、运行观察和交付判定分别保存；受限的 `canvas_2d` 可以进入相应页面层级；`webgl_3d`、`mixed`、模型、Rive 和 Lottie 没有受信外部运行记录时只能标记为 `runtime_unavailable`。本轮评审发现的证据完整性和阶段接入问题已经落实到 Schema、代码、测试和文档中。

当前实现提供的是外部渲染器的请求、响应和交接协议，不提供真实 WebGL、模型、Rive 或 Lottie 运行时。没有外部运行器、固定浏览器与 GPU 环境、独立签名服务和实际输出时，不能把协议测试或占位入口写成 3D 完成结果。

## 发现与处理

### P1：失败响应不能只留下一个错误

失败发生在生命周期中段时，前置动作已经改变了资源和状态。如果响应只返回最后一个失败动作，交付检查无法判断哪些步骤实际执行，也无法确认失败后的清理结果。

当前处理：

- 响应按连续动作序号返回已经执行的动作；未执行动作返回 `not_run` 和结构化原因。
- 已执行的 `passed` 或 `failed` 动作都必须有 `before`、`after`、`stable` 快照。
- 失败动作必须有错误编号和错误信息；失败响应必须包含终止动作，不能只放顶层错误。
- `validate_external_renderer_response()` 在生产模式逐项检查这些条件，回归测试覆盖空观察、动作缺失、序号中断和失败动作缺少错误信息。

### P1：输出摘要的含义不能依赖上下文猜测

已有文件和运行时捕获文件的摘要来源不同。把两者都写成可选的 `sha256`，会让同一字段有两种含义，也无法证明捕获文件来自本次 `capture`。

当前处理：

- `sha256_mode: "declared"` 只用于已有输入文件，并要求请求提供预期摘要。
- `sha256_mode: "generated"` 只用于运行时捕获文件，必须绑定具体的 `capture` 动作和输出路径。
- `renderer_bridge.py` 在交接前检查白名单、动作绑定、文件类型和实际文件摘要；复制到项目内后再次计算摘要。
- 生产响应的签名回执同时绑定响应正文摘要、每个动作观察摘要和输出清单摘要。修改观察、错误、输出路径或输出内容会使回执校验失败。

### P1：阶段 A-D 不能停留在文档计划

如果阶段只写在计划中，`report`、`check` 和 `complete` 仍可能沿用旧记录，无法证明输入、命令和交付清单来自同一轮执行。

当前处理：

- 新增 `.pixsembly/verification/stage-gates.json` 及其 Schema。
- 阶段 A 绑定范围、设计、素材和前端输入；阶段 B 绑定浏览器与场景检查；阶段 C 绑定交付重算；阶段 D 绑定 Skill 包的包外安装检查。
- `report` 生成门禁记录；`build-manifest`、`check` 和 `complete` 都重新计算输入文件、动作定义、命令结果和前置门禁摘要。
- 门禁记录缺失、过期、摘要变化或阶段未通过时，不能验证交付清单。阶段 D 只证明包可以安装，不提升页面层级。

### P1：外部响应必须绑定回执

只验证一份合法回执的身份和有效期，不验证它对应的响应内容，仍然可以在响应中替换动作观察或输出路径。

当前处理：

- `scene_renderer_response_binding()` 为响应正文、动作观察和输出清单分别计算规范化摘要。
- 外部响应校验会将这些摘要与签名回执逐项比较，再验证项目、版本、执行、运行、用例、场景和渲染器绑定。
- 交付阶段重新读取响应和输出文件，比较复制前后的摘要，防止使用同一回执替换截图或观察结果。

### P1：执行副本路径必须使用同一种规范形式

macOS 会把临时目录的逻辑路径和解析后的真实路径分别表示为 `/var/...` 与 `/private/var/...`。直接对两种形式调用 `relative_to()` 会让带执行编号的 `run-cases` 在浏览器运行前失败。

当前处理：

- 工作流对项目根目录和浏览器项目副本统一使用 `os.path.realpath()` 后再计算相对路径。
- 回归测试覆盖带 `execution_id` 的运行路径。

## 第一性原理检查

复杂页面只有在以下事实都能被同一份记录链回答时，才具有可交付性：

| 要回答的事实 | 必须有的记录 | 当前边界 |
| --- | --- | --- |
| 画面中的对象是什么、在哪里 | 实体表、锚点、坐标变换、Z 层、视觉范围和热区 | 已有 Schema 与关系校验 |
| 对象如何进入、离开和切换状态 | 状态矩阵、事件、时间轴、状态素材和失败替代 | 已接入用例生成与目标状态校验 |
| 设计稿的读数如何落到实现 | 测量记录、颜色空间、字体文件、工具版本和数值容差 | 已写入资料格式；生产测量仍需独立服务 |
| 实际渲染器执行了什么 | 请求、动作、生命周期快照、输出清单和签名回执 | 已有协议与校验；真实外部运行器未接入 |
| 交付是否来自当前版本 | 输入摘要、运行摘要、阶段门禁和交付清单重算 | 已接入 `report -> build-manifest -> check -> complete` |
| 失败后是否可恢复 | 错误阶段、用户可见降级、重试、清理快照和恢复结果 | 规则已定义；真实 WebGL 失败路径仍待运行记录 |

因此，静态位图、模型文件、默认截图、页面自报指标或单元测试都只能证明局部事实，不能单独提升复杂页面层级。

## 当前验证

本轮执行结果：

- `rtk python3 -m unittest discover -s tests -q`：366 项通过。
- `rtk python3 -m compileall -q skills tests`：通过。
- `rtk git diff --check`：通过。
- 文档和 `skills/pixsembly/SKILL.md` 通过 `oil-tone` 检查。

这些结果证明当前协议、Schema、受限参考渲染器、交付重算和拒绝路径按测试输入工作，不证明真实 3D 运行时已经存在。

## 未完成条件

要把页面层级提升到 `3d_ready`，还必须取得与最终交付前端相同入口、相同依赖和相同场景输入的外部运行记录，并在固定浏览器、DPR、字体、时钟、随机种子和 GPU 条件下完成状态、时间轴、生命周期、资源释放、性能、降级和签名回执检查。当前环境没有这些生产条件，相关页面应继续保持 `runtime_unavailable` 或 `not_run`。
