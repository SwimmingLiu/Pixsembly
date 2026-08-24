---
name: draw-ui
description: >
  Generate UI design mockups and help reconstruct generated UI screenshots into HTML/CSS. Prefer built-in image generation when available; use the local provider-aware script only as fallback or for scripted local outputs.
  TRIGGER when the user says "生成图片", "画图", "设计 UI", "UI 设计", "出图", "create an image", "design a screen",
  "landing page", "设计稿还原", "截图还原 HTML", "把图片复刻成网页", or when another skill needs image generation.
---

# Draw UI Skill

Prefer the built-in image generation tool when it is available in the current agent/runtime. It is usually simpler, avoids provider drift, and produced landing page mockups at the same quality level as ZenMux in our comparison.

Use `scripts/ask_draw.sh` only when built-in image generation is unavailable, when the user explicitly asks to use a specific provider, or when you need scripted local output paths. If `.env` / `.env.local` contains `OPENAI_SUB_BASE_URL` and `OPENAI_SUB_KEY`, the script routes `gpt-image-2` through the Right Code/OpenAI Image 2 draw protocol. Otherwise it defaults to ZenMux with model alias `gpt-image-2`; it also supports `nano-banana-v2` and direct `openai` / `gemini` providers when those API keys are configured.

---

## Onboarding：开始前先问用户这些问题

如果用户只是泛泛地说“设计一个页面”，先用下面的问题引导用户，收集到足够信息再动手。用户已经给出明确页面、风格或参考图时，可以直接执行，不要为了流程感反复追问。

### 必问（缺少任何一项都会影响质量）

> **1. 你想设计哪个页面？这个页面的核心功能是什么？**
> 不能只靠页面名称猜功能——业务理解错了，AI 会画出完全错误的东西。

> **2. 你有现有的 App 截图或设计稿可以上传吗？**
> 有截图 → 可以保持导航/侧边栏的视觉一致性。没有也可以生成，但每次结果会有差异。

> **3. 如果有截图，里面有没有你不希望 AI 改动的区域（比如侧边栏、顶部导航）？**
> 这决定了用哪种参考图策略（见下方）。

### 选问（根据情况）

> **你偏向什么风格？** 比如：分析型工具、温暖品牌感、极简、游戏感……
> **需要生成多张保持一致的屏幕吗？**

---

## 根据用户回答，选择参考图策略

**核心原则：参考图里有什么内容，AI 就会倾向于模仿什么——包括你不想让它模仿的部分。**

| 用户情况 | 策略 |
|---------|------|
| 没有截图，纯创意探索 | 不传参考图，完全自由生成 |
| 有截图，但只想锁定导航/侧边栏 ⭐ | 让用户提供或制作**纯净边框图**（把内容区涂成纯色），只传边框 |
| 有截图，需要整体风格保持一致 | 传完整截图，但告知用户内容区创意会受影响 |

**纯净边框图怎么做**：截一张 App 刚打开时内容区为空白的截图，或用任意工具把内容区覆盖为纯色。

如果需要生成多张一致的屏幕：**必须串行执行**（一张完成后再开始下一张），不能并行。

---

## 设计稿还原为 HTML 的素材策略

当用户想把生成图、截图或设计稿还原成 HTML/CSS 时，先读取 `references/html-reconstruction.md`。核心原则：页面结构优先代码化；logo、品牌符号、复杂插画、3D/玻璃质感、半透明渐变等难复刻视觉元素要素材化。裁图只作为图生图参考和定位依据，最终放进 HTML 的复杂资产要用图生图重绘，再裁边、抠图和清理边缘。

透明素材策略：厂商 logo、深色 wordmark、小号深色图标优先生成大尺寸纯白底素材，再用保守白底转 alpha；复杂彩色插画、hero 装饰、产品图优先绿幕或真实透明输出。不要把小 logo 和大插画塞进同一张素材板。

---

## Pixsembly 素材拆分阶段

当用户已经确认设计稿图片，并希望拆分其中需要素材化的复杂视觉元素时，使用 `scripts/pixsembly_assets.py` 管理第二阶段产物。

默认规则：

- 完整源图不持久复制到 `.pixsembly/`。
- 所有阶段产物默认写入 `.pixsembly/assets/`。
- 核心计划文件是 `.pixsembly/assets/assets-plan.json`。
- 人工审核文档是 `.pixsembly/assets/assets-review.md`。
- 最终素材默认写入 `.pixsembly/assets/generated/<screen-id>/<asset-id>.png`。
- 生成素材图片只包含被拆分出来的元素本体，不保持原页面位置。
- `source_bbox` 只用于裁参考图、审核定位和第三阶段初始布局参考。
- 默认 key color 候选不包含 `#ffffff`。

典型命令：

```bash
scripts/pixsembly_assets.py init \
  --project-root /path/to/user-project \
  --project-name demo \
  --screen home=/absolute/path/to/home.png

scripts/pixsembly_assets.py import-candidates \
  --project-root /path/to/user-project \
  --candidates /path/to/candidates.json

scripts/pixsembly_assets.py review \
  --project-root /path/to/user-project \
  --confirm home-hero-illustration

scripts/pixsembly_assets.py crop-refs --project-root /path/to/user-project
scripts/pixsembly_assets.py write-prompts --project-root /path/to/user-project
scripts/pixsembly_assets.py generate --project-root /path/to/user-project --dry-run
```

## 复杂页面和 3D 场景的交付资料

如果页面包含 WebGL、混合 2D/3D、连续运镜或多个动态角色，单张设计图不能作为实现依据。开始生成素材前，先建立一份设计总说明，按页面记录布局、实体、交互、状态、时间轴、参考图和验收截图。设计图用于确认视觉方向，设计总说明用于确认页面实际要实现的内容。

每个需要运动或升维的实体都要单独登记。静态位图至少补充透明背景的初始、加载、选中、庆祝、跳跃和失败等状态；角色动画还要提供关键帧、循环序列帧、三视图或 Rive 文件，并记录统一画布尺寸、锚点、颜色空间、alpha 处理和文件摘要。只有一帧图而没有状态素材时，该实体只能按静态元素实现，不能在验收中声称已经完成动态或 3D 化。

视觉参数通过测量记录保存，不凭肉眼估计。记录渐变端点、毛玻璃模糊半径、阴影偏移和扩散、圆角、字号、字重、行高、字距、颜色和透明度。设计图中的模型字体必须替换为项目可加载的真实字体，并记录替代字体、文件摘要和字形差异；没有可用字体时，验收应明确标记为待确认。

页面实体使用实体表记录，至少包含实体编号、参考画布坐标、锚点、尺寸、旋转、缩放、Z 层、素材 Key、状态集合、数据绑定、可交互区域、键盘焦点和路由行为。实体表、时间轴记录和验收用例必须互相引用，不能只存在于图片或聊天记录中。

一比一验收同时检查字形、排版、交互状态、触发点、键盘、热区、路由、弹窗和 toast，以及运镜、时间轴、动效参数和释放结果。复杂场景必须在真实运行器中读取实体状态和时间轴值；签名回执、默认截图、单元测试或页面自报的性能数字不能替代运行观察。缺少真实运行器、固定浏览器/GPU、独立执行记录或生产密钥时，只能完成测试来源的协议验收，不能标记为生产 3D 页面。

---

## 构建提示词

### 两种经过验证有效的写法

**类比法（创意效果最好）**
说"这个工具像什么"，让 AI 借用那个参照物的设计语言，而不是描述布局。

```
像乐谱一样解码爆款视频——Think Notion's calm focus meets a music producer's session notes.
```

**清单法（适合需要准确实现的页面）**
列出页面上有哪些信息，不说怎么排，让 AI 自己决定布局。

```
页面包含：用户名和头像、近30天数据趋势图、活跃 Campaign 列表（名称/状态/触达数）、快捷操作入口。
```

### 质量规则

- **不写排版规格**（像素、列数、padding）— 描述越具体，AI 越像在执行指令而不是做设计，结果反而更差
- **给真实示例数据**，不用 placeholder — `"2.3M views, 180K saves"` 比 `"显示播放量"` 效果好十倍
- **颜色用 HEX**，不用 HSL — `#f9f5f0` 比 `hsl(28 25% 97%)` 对模型更准确
- 如果传了参考图，在 prompt 开头明确说明哪些区域需要保持不变
- **Prompt 控制在 800 字以内** — 超长会导致 server disconnect

---

## 执行命令

优先级：

1. 有内置生图工具时，优先直接使用内置生图工具。
2. 用户明确要求 ZenMux，或需要脚本化批量生成、本地固定输出路径时，再使用 `scripts/ask_draw.sh`。
3. 内置工具和 ZenMux 质量接近时，选择内置工具，减少额外 provider 依赖。

```bash
# 无参考图
scripts/ask_draw.sh --type wide --name "screen-name" --prompt "..."

# 使用 Nano Banana 2
scripts/ask_draw.sh --model nano-banana-v2 --type wide --name "screen-name" --prompt "..."

# 使用 .env 的 OpenAI Image 2 绘图协议做低成本 smoke test
scripts/ask_draw.sh --model gpt-image-2 --size 1024x1024 --name "smoke-test" --prompt "..."

# 传参考图（--frame 自动作为第一个参考）
scripts/ask_draw.sh \
  --frame /path/to/reference.png \
  --type wide \
  --name "screen-name" \
  --prompt "..."

# 查看模型别名
scripts/ask_draw.sh --list-models
```

**多张屏幕**：必须串行执行（一张完成再开下一张），不能并行。偶发 disconnect 属正常，重试即可。

---

## Options

| Flag | 说明 | 默认 |
|------|------|------|
| `--type` | `wide`(16:9) / `square`(1:1) / `portrait`(3:4) / `classic`(4:3) | `wide` |
| `--prompt` | 提示词 | 必填 |
| `--frame` | 参考图路径 | — |
| `--ref` | 额外参考图（可重复）| — |
| `--name` | 输出文件名 | auto |
| `--model` | 模型别名或 provider 原始模型 ID，例如 `gpt-image-2` / `nano-banana-v2` | `gpt-image-2` |
| `--provider` | `auto` / `zenmux` / `zenmux-openai` / `zenmux-gemini` / `right-code` / `openai` / `gemini` | `auto` |
| `--size` | 显式 provider 尺寸，例如 `1024x1024`；用于覆盖 `--type` 推导出的默认尺寸 | — |
| `--list-models` | 输出已知模型别名并退出 | — |
| `-o` | 自定义输出路径 | `~/.local/share/draw/outputs/YYYY-MM-DD/` |

成功输出：`output_path=<path>`

默认 provider 的 API Key 查找顺序：环境变量 → `.env` / `.env.local`（当前目录往上找）→ `~/.config/see/api_key`（仅 ZenMux）。
Right Code/OpenAI Image 2 draw provider 使用 `OPENAI_SUB_BASE_URL` 和 `OPENAI_SUB_KEY`，并默认读取 `OPENAI_SUB_IMAGE_MODEL`。直连 OpenAI provider 使用 `OPENAI_API_KEY`；直连 Gemini provider 使用 `GEMINI_API_KEY` 或 `GOOGLE_API_KEY`。后续增加新供应商时，在 `scripts/image_providers.py` 中新增 provider spec、模型别名和 adapter，再复用同一 CLI。
