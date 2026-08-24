# Pixsembly V2 执行方案评审

日期：2026-08-19  
范围：[产品与系统方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/specs/2026-08-15-pixsembly-v2-product-and-architecture.zh-CN.md)、[复杂视觉页面方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/specs/2026-08-18-pixsembly-v2-complex-visual-technical-plan.zh-CN.md)、[执行与交付方案](/Users/swimmingliu/data/github-proj/Pixsembly/docs/superpowers/plans/2026-08-19-pixsembly-v2-execution-and-delivery-plan.zh-CN.md)，以及当前 `skills/pixsembly` 的实现和测试。

## 仍需处理的缺口

### P0：真实 3D 页面还没有可执行的渲染器

位置：[scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:439)

当前内置渲染器只覆盖使用屏幕坐标的 `canvas_2d` 静态图片、透明状态图片和序列帧。记录使用 `webgl_3d`、`mixed`、世界坐标、模型、Rive 或 Lottie 时，场景输入检查会要求外部渲染器；外部渲染器未登记或未提供时，前端生成会停止。项目现在没有真实 WebGL、模型、Rive 或 Lottie 运行记录，因此不能把当前结果写成“3D 已完成”。

### P1：生产运行证据仍未取得

当前测试覆盖字段、引用关系、受控浏览器替身和受限 `canvas_2d` 运行。工作区还没有固定容器中的安装、启动、构建和测试记录，也没有固定 Chromium、Firefox、WebKit 的截图与状态证据、真实渲染器性能记录，或生产测量、图片、网络限制服务的签名运行记录。没有这些证据时，复杂页面只能标记为资料已校验、候选生成、`not_run` 或 `runtime_unavailable`。

### P1：时间轴目前没有每个采样点的参考图像素比较

位置：

- [cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:450)
- [browser_runner.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/browser_runner.py:1596)

时间轴用例现在会在 `start`、`trigger`、`mid`、`end` 和 `reduced_motion` 采样，并检查实际时间、画布尺寸、DPR、画面内容摘要和轨道实际值。它能够阻止“只接受时间参数、画面完全不变”的实现，但当前记录没有为每个采样点保存参考画面、比较区域、差异图和像素容差。因此，这部分是结构化时间轴验收，不等同于每个时间点的一比一视觉验收。若产品要求中间画面也必须逐像素对齐，需要为采样点增加参考图和视觉比较记录。

### P1：生命周期已能触发事件，但上下文恢复和重新进入仍未完成

位置：

- [browser-driver.mjs](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/browser-driver.mjs:683)
- [scene_renderer.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/scene_renderer.py:1009)

页面隐藏现在通过 `visibilitychange` 触发暂停，路由离开通过 `pagehide` 触发释放；浏览器不支持相应能力时，运行器会记录 `not_run`。真实 WebGL 上下文丢失还需要浏览器提供 `WEBGL_lose_context` 扩展，内置 `canvas_2d` 渲染器对此返回不支持。当前没有上下文恢复、重新进入页面、缓存重新建立和重复清理的真实运行证据，所以不能把资源生命周期写成已经覆盖全部失败路径。

### P1：场景摘要的重新计算已经接入交付检查，但完整 3D 运行链仍待验证

位置：

- [input_digest.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/input_digest.py:62)
- [cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:739)
- [delivery.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/delivery.py:1344)

`build-cases`、运行结果和 `check` 现在使用同一套 `complex_input_sha256` 计算，摘要包含页面、检查标准、设计、素材、结构化记录、场景输入和当前读取的引用文件内容。交付检查会重新构建当前场景输入，并对性能用例比较 `scene_payload_sha256` 和 `renderer_payload_sha256`。这已经阻止旧的性能结果在场景输入变化后继续通过，但只有真实渲染器提供当前运行记录后，才能完成“当前文件 -> 实际渲染输入 -> 运行记录正文”的完整验证。

## 上轮问题处理结果

| 事项 | 当前处理 | 仍然需要注意的边界 |
| --- | --- | --- |
| 结构化用例没有页面入口 | [entrypoints.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/entrypoints.py:157) 为 `entity-state:*`、`timeline:*` 和 `scene-failure:*` 使用独立的结构化绑定检查，验证页面路由、步骤、定位器、环境和摘要；普通页面用例仍走页面入口表。 | 绑定规则已通过本地测试，仍需真实浏览器执行这些步骤。 |
| 时间轴只检查请求时间 | 用例生成预期轨道值，浏览器驱动返回并检查实际轨道值、采样点、内容摘要、画布宽高和 DPR；实体目标转换为 `[data-entity-id="..."]`，场景目标使用 `[data-scene-id="..."]`。 | 见上面的时间轴参考图缺口；真实 3D 相机和模型状态仍未运行。 |
| 状态矩阵引用不存在的运行编号 | [cases.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/cases.py:650) 将状态矩阵关联到稳定的 `acceptance_requirement_ids`，检查实体状态对应的要求是否存在、是否悬空；兼容旧字段时仍按稳定要求编号解释，不接受哈希运行编号。 | 环境相关的 `case_id` 由固定输入和环境生成，不能回填到用户已确认的状态矩阵。 |
| 结构化记录摘要不完整 | [input_digest.py](/Users/swimmingliu/data/github-proj/Pixsembly/skills/pixsembly/scripts/pixsembly/input_digest.py:62) 统一覆盖页面、标准、设计、素材、结构化记录、场景输入和引用文件当前字节；文件变化会使摘要变化。 | 真实外部服务的版本和运行记录仍必须纳入生产证据，不能只依靠本地摘要。 |
| 场景摘要没有绑定当前结果 | `expand_cases` 使用当前场景构建结果生成绑定字段；交付阶段会重新读取当前场景，并对性能用例比较场景摘要；浏览器和性能记录还检查运行编号、场景编号和运行记录摘要。 | 内置渲染器不代表真实 3D 渲染器，生产性能仍需受信运行记录。 |
| 动态状态只检查截图存在 | 状态用例会解析设计版本中的状态参考图，保存参考路径和校验值；交付阶段把状态截图送入同尺寸视觉比较，检查尺寸、差异图、比较区域和容差。 | 状态参考图仍应覆盖每个需要验收的状态，缺少参考图会停在资料检查阶段。 |
| 失败用例没有实际生命周期动作 | 页面隐藏和路由离开使用真实页面事件；上下文丢失使用浏览器的 WebGL 扩展能力；驱动不支持时记录 `not_run`，不再用初始化字符串代替事件。 | 事件触发已覆盖，恢复、重新进入和资源缓存清理仍需要真实环境证据。 |

## 方案判断

方案的基本方向合理。复杂页面的交付对象应当是固定输入、固定时间和固定运行环境下可以重复观察的页面状态系统，而不是一张设计稿或一张模型生图。当前文档已经把设计总说明、页面说明、设计稿、场景记录、实体表、动态素材、测量记录、时间轴、状态矩阵、资源生命周期、性能预算、降级画面和验收证据连成一条记录链，并且明确了资料不足时的降级范围。

从第一性原理看，下面几条需要继续作为硬性条件：

- 一张静态图只能说明一个时刻。角色循环、跳跃、庆祝、加载和失败画面必须有透明状态素材、序列帧、Rive/Lottie 状态入口、模型动画片段或明确的程序化绘制规则。
- 3D 还需要模型的单位、坐标方向、原点、比例、材质、纹理、骨骼姿势、动画片段、三视图和处理过程。只有最终模型文件，不能复现或核对这些内容。
- 实体的视觉范围、交互热区和碰撞范围必须分开记录；坐标、锚点、父子变换、Z 层和数据绑定必须能回到同一页面和同一版本。
- 渐变、毛玻璃、阴影、圆角、字体和排版必须保存测量来源、颜色空间、采样区域、实际字体文件和允许差异。设计稿中的字形不能直接当作网页字体。
- 验收必须覆盖初始、触发、过渡、结束、`reduced-motion`、资源失败、WebGL 不可用、上下文丢失、页面隐藏、路由离开和释放；未执行的环境组合必须写出原因。
- 每条结果都要能回答“使用了哪一版输入、在什么环境、观察到了什么”。因此页面、状态、场景、运行编号、浏览器、视口、DPR、字体、证据文件和摘要不能分开保存后再靠人工猜测关联。

## 本轮验证

`python3 -m unittest discover -s tests -q`：325 项通过。  
`python3 -m compileall -q skills/pixsembly`：通过。  
`node --check skills/pixsembly/browser-driver.mjs`：通过。  
相关中文文档运行 `tone_lint.py`：通过。  
`git diff --check`：通过。

这些结果证明当前本地规则、记录关系、受控浏览器替身和受限 `canvas_2d` 参考运行能够工作；它们不等同于真实 WebGL/3D、Rive/Lottie、固定浏览器矩阵、生产测量服务或签名运行记录已经通过。
