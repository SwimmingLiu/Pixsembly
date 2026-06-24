# Pixsembly 素材拆分阶段设计

日期：2026-06-24
状态：待用户审阅
范围：Pixsembly 工作流的第二阶段

## 目标

`pixsembly-assets` 接收已经确认好的 UI 设计稿图片，从中识别那些难以用 HTML/CSS 高保真复刻的视觉元素，生成一份可人工审核的素材拆分计划。审核确认后，它会为这些元素生成独立图片素材，并输出说明文档，供后续页面还原阶段使用。

这个阶段的职责要保持清晰：它不负责决定最终设计稿，也不负责还原 HTML 页面。它只负责准备后续还原阶段需要用到的复杂视觉素材。

## 输入

- 一张或多张已经确认的设计稿图片。
- 可选的用户约束：
  - 哪些元素必须拆分；
  - 哪些元素不要拆分；
  - 生成素材希望最终放到哪个项目路径；
  - 透明处理时偏好的背景色或 key color。
- 可选的项目信息，例如页面名称、项目名称、目标设备或画布规格。

源设计稿图片从用户提供的原始路径读取。完整源图不长期复制到 `.pixsembly/` 里。运行过程中可以在临时目录创建规范化副本，例如 `/tmp/pixsembly-<run-id>/`，但这些只是临时文件。

## 输出

默认所有产物都放到项目根目录的 `.pixsembly/` 下，避免污染用户源码目录。

```text
<project-root>/
  .pixsembly/
    project.json
    assets/
      assets-plan.json
      assets-review.md
      refs/
        <screen-id>/
          <asset-id>-crop.png
      asset-prompts/
        <screen-id>/
          <asset-id>.md
      generated/
        <screen-id>/
          raw/
            <asset-id>.png
          <asset-id>.png
      reports/
        assets-summary.md
```

各文件职责如下：

- `.pixsembly/project.json`：记录项目级元数据、源图路径、尺寸和校验值。它不保存完整源图副本。
- `.pixsembly/assets/assets-plan.json`：机器可读的核心计划文件，后续还原阶段主要读取它。
- `.pixsembly/assets/assets-review.md`：人工审核用文档。
- `.pixsembly/assets/refs/`：局部参考裁图。它们只用于图生图参考和审计，不是最终素材。
- `.pixsembly/assets/asset-prompts/`：每个确认素材对应的图像生成提示词。
- `.pixsembly/assets/generated/`：最终生成的独立素材。
- `.pixsembly/assets/generated/<screen-id>/raw/`：如果素材需要透明处理，这里保存模型生成的原始图。
- `.pixsembly/assets/reports/assets-summary.md`：最终说明文档，记录决策、生成结果、路径和后续还原建议。

## 拆分边界

只有那些用 HTML/CSS 难以稳定高保真复刻的元素，才进入本阶段的图像生成链路。

默认需要拆分的候选：

- logo mark、品牌符号、特殊 wordmark；
- hero 插画、3D 图、复杂装饰图；
- 玻璃质感、拟物质感、半透明复杂光效；
- 复杂的数据装饰图、集成网络图、小型产品 mockup；
- 空状态插画、手绘风格或插画风格素材；
- 难以用普通 SVG 或图标库稳定匹配的 AI 风格图标。

默认不拆分的内容：

- 普通文本、标题、按钮、输入框、表单控件；
- 卡片、表格、列表、导航栏、侧边栏；
- 可以用图标库提供的常规线性图标；
- 简单颜色、边框、阴影、圆角和布局结构。

## Source Bbox 的含义

每个候选元素可以带一个 `source_bbox`。它表示该元素在原始设计稿里的矩形区域，也就是 bounding box。

`source_bbox` 不是最终生成素材的画布，也不会让素材在生成图里保持原页面位置。

它只有三个用途：

- 从源设计稿中裁出局部参考图；
- 让审核文档能准确说明 AI 指的是哪个元素；
- 给后续页面还原阶段一个初始布局参考。

例子：

```json
{
  "source_bbox": {
    "x": 820,
    "y": 180,
    "width": 460,
    "height": 360,
    "purpose": "reference_crop_and_reconstruction_hint"
  }
}
```

如果这个 bbox 对应的是右侧 hero 插画，最终生成的素材应该只包含 hero 插画本体，以及必要的透明边距或矩形背景。它不应该是一张完整页面尺寸的大图，也不应该把插画放在 `x=820, y=180` 的位置。

## 审核流程

本阶段采用“结构化计划 + 人工审核 + 脚本执行”的流程。

1. 用户提供一张或多张设计稿图片路径。
2. Skill 读取图片尺寸、计算校验值，并准备临时模型输入。
3. AI 分析每张设计稿，只提出符合拆分边界的候选元素。
4. Skill 写入 `.pixsembly/assets/assets-plan.json` 和 `.pixsembly/assets/assets-review.md`。
5. 所有新候选初始状态都是 `proposed`。
6. 用户可以多轮审核，批准、拒绝、修改或新增候选。
7. 每轮反馈后，计划文件和审核文档都会更新。
8. 只有 `confirmed` 状态的候选才会进入提示词生成和图片生成。

用户反馈示例：

- “确认第 1 和第 3 个。”
- “删除第 2 个。”
- “第 4 个是 logo，不是插画。”
- “第 1 个用黑色背景。”
- “右下角那个玻璃球也要拆出来。”
- “最终 hero 图导出到 `src/assets/hero/`。”

被拒绝的候选仍然保留在计划历史里，但不会进入最终生成列表。

## 计划文件结构

实现时可以在此基础上继续加字段，但第一版必须包含这些核心字段：

```json
{
  "stage": "assets",
  "status": "draft",
  "review_round": 2,
  "screens": [
    {
      "id": "home",
      "source_image": "/absolute/path/to/home.png",
      "width": 1440,
      "height": 1000,
      "checksum": "sha256:<value>",
      "assets": [
        {
          "id": "home-hero-illustration",
          "label": "Hero illustration",
          "category": "complex_illustration",
          "status": "confirmed",
          "source_bbox": {
            "x": 820,
            "y": 180,
            "width": 460,
            "height": 360,
            "purpose": "reference_crop_and_reconstruction_hint"
          },
          "rationale": "Soft 3D glass illustration is costly to recreate with CSS.",
          "background_strategy": {
            "needs_transparency": true,
            "mode": "key_color",
            "color": "#ff00ff",
            "candidate_colors": ["#00ff00", "#ff00ff", "#000000", "#0000ff", "#ffff00"],
            "rejected_colors": [
              {
                "color": "#00ff00",
                "reason": "Subject includes green accent glow."
              }
            ],
            "reason": "Magenta is absent from the subject and edge glow."
          },
          "storage": {
            "default_path": "assets/generated/home/home-hero-illustration.png",
            "raw_path": "assets/generated/home/raw/home-hero-illustration.png",
            "user_requested_path": "",
            "final_path": "assets/generated/home/home-hero-illustration.png",
            "copied_from_pixsembly": false
          },
          "reference_crop": "assets/refs/home/home-hero-illustration-crop.png",
          "prompt_file": "assets/asset-prompts/home/home-hero-illustration.md",
          "history": [
            {
              "round": 1,
              "action": "proposed",
              "note": "Initial AI analysis."
            },
            {
              "round": 2,
              "action": "confirmed",
              "note": "User confirmed asset 1."
            }
          ]
        }
      ]
    }
  ]
}
```

`assets-plan.json` 里的路径默认都相对于 `.pixsembly/`。源图路径和用户指定导出路径可以使用绝对路径或项目内路径。

## 背景策略

不是所有生成图都需要变成透明图。

通常不需要透明处理的素材：

- 铺满区域的背景图；
- 纹理块；
- 矩形产品截图或面板；
- 本来就应该作为矩形图片使用的复杂可视化。

通常需要透明处理的素材：

- logo mark；
- 独立插画；
- 漂浮 3D 元素；
- 装饰物；
- 需要叠放到 HTML/CSS 背景上的非矩形 hero 主体。

对于需要透明处理的素材，背景色应该选择一个不会出现在主体里的 key color。选择时要避开主体主色、辅色、边缘色、发光色和半透明区域颜色。

默认 key color 候选：

- `#00ff00` green；
- `#ff00ff` magenta；
- `#000000` black；
- `#0000ff` blue；
- `#ffff00` yellow。

`#ffffff` 不作为默认候选，因为白色在 UI 图片、高光、玻璃效果、卡片和抗锯齿边缘里非常常见，容易误伤主体。

如果找不到安全的 key color，流程必须让用户选择：

- 把素材拆得更细；
- 生成不透明矩形图；
- 使用支持真实透明输出的模型或 provider；
- 接受更高的后处理风险。

## 提示词生成

审核确认后，skill 为每个确认素材生成一个独立 prompt 文件。Prompt 从结构化计划字段生成，不直接依赖对话里的口头描述。

透明 key-color 素材模板：

```markdown
# <asset-id>

## Goal
Recreate only <asset description> from the reference crop as a standalone image asset.

## Reference
Use the provided crop as visual reference for shape, composition, proportions, material, lighting, and style.

## Subject
<structured description of the subject>

## Background
Place the subject on a perfectly flat solid <key-color> background for background removal.
The background must be one uniform <key-color> color with no shadows, gradients, texture, reflections, floor plane, or lighting variation.
Do not use <key-color> anywhere in the subject.

## Constraints
No surrounding dashboard UI.
No text labels unless the asset is explicitly a wordmark.
No border.
No mockup frame.
No watermark.
Leave generous padding around the subject.
Preserve the original asset's proportions and visual weight.
```

不透明矩形素材模板：

```markdown
# <asset-id>

## Goal
Recreate the full rectangular visual asset from the reference crop.

## Reference
Use the provided crop as visual reference for color, texture density, lighting, and composition.

## Subject
<structured description of the subject>

## Background
Render as an opaque rectangular image. Do not use chroma key background. Do not add transparency.

## Constraints
Fill the entire canvas edge to edge.
No unrelated UI controls.
No watermark.
```

## 图像生成执行流程

图像生成只在用户确认审核计划后执行。

1. 读取所有 `confirmed` 且尚未生成的素材。
2. 为每个素材生成 prompt 文件。
3. 如果素材有 `source_bbox`，从源图裁出参考图，放到 `.pixsembly/assets/refs/<screen-id>/`。
4. 如果有参考裁图，调用 `scripts/ask_draw.sh --ref <crop>`。
5. 如果素材需要透明处理，先把模型原始输出写到 `.pixsembly/assets/generated/<screen-id>/raw/<asset-id>.png`。
6. 对需要透明处理的素材，调用 `scripts/prepare_image_asset.py`，使用选定 key color 生成最终透明素材。
7. 对不需要透明处理的素材，直接把生成图作为最终素材。
8. 更新 `assets-plan.json`，记录模型、provider、命令、输出路径和状态。
9. 生成或刷新 `reports/assets-summary.md`。

素材生成应该串行执行，不并行执行。原因是图像 provider 可能有限流，而且逐个检查更利于保证多屏幕素材一致性。

每个素材的状态包括：

- `proposed`
- `needs_review`
- `rejected`
- `confirmed`
- `prompt_ready`
- `generating`
- `generated_raw`
- `post_processed`
- `generated`
- `failed`

失败时不能删除 prompt、参考裁图、raw 输出或之前已经成功生成的素材。

## 存储与导出

默认最终素材保留在 `.pixsembly/assets/generated/`。

如果用户要求把生成文件放到某个项目路径，skill 先记录这个路径为 `user_requested_path`。默认行为是先在 `.pixsembly/` 内生成，再在用户确认后复制到指定路径。

如果目标文件已经存在，默认不能覆盖。流程应该要求用户确认，或者自动使用带后缀的新文件名。

这里说的“位置”只表示文件存储路径，不表示把元素放回原页面布局。本阶段生成的每张图片都应该只包含被拆分出来的元素本体。

## Summary 文档

`reports/assets-summary.md` 应该简洁，并且同时方便用户和第三阶段读取。

它应该包含：

- 源设计稿路径和画布尺寸；
- 已确认素材和最终路径；
- key color 或不透明背景决策；
- 参考裁图路径；
- prompt 文件路径；
- 被拒绝候选及拒绝原因；
- 生成命令或命令摘要；
- 后处理参数；
- 给还原阶段的建议。

示例：

```markdown
# Pixsembly Asset Summary

## Inputs
- Screen: home
- Source image: /absolute/path/to/home.png
- Canvas: 1440 x 1000

## Confirmed Assets

### 1. home-hero-illustration
- Category: complex_illustration
- Transparency: yes
- Key color: #ff00ff
- Reference crop: ../refs/home/home-hero-illustration-crop.png
- Prompt: ../asset-prompts/home/home-hero-illustration.md
- Generated asset: ../generated/home/home-hero-illustration.png
- Reason: Glass 3D illustration is costly to recreate with CSS.

## Rejected Candidates
- home-small-calendar-icon: rejected because it can be implemented with an icon library.

## Notes For Reconstruction
- Use HTML/CSS for cards, text, buttons, navigation, and common icons.
- Use the generated hero illustration as a standalone image asset.
- Use source bounding boxes only as initial reconstruction hints.
```

## 错误处理

图片读取失败：
报告图片路径不可读、格式不支持或尺寸无法识别，不创建不完整计划。

AI 分析不确定：
候选标记为 `needs_review`，用户确认或修改前不能生成。

`source_bbox` 不合理：
超出画布、尺寸过小、或者覆盖了大面积普通 UI 的 bbox 都要标记为待审核。

Key color 冲突：
记录被拒绝的 key color，并让用户选择更安全的颜色、拆细素材、保留不透明矩形，或者使用真实透明输出路径。

图像生成失败：
保留 prompt、参考裁图和错误信息。用户可以修改 prompt 或背景策略后重试。

透明后处理失败：
保留 raw 输出并记录问题。可能的修复方式是更换 key color、增加 padding、重新生成 raw 图，或者拆细素材。

存储路径冲突：
除非用户明确允许，否则不覆盖已有文件。

## 测试策略

实现时应重点测试：

- `assets-plan.json` schema 校验；
- 从 `proposed` 到 `confirmed` 或 `rejected` 的审核状态流转；
- key color 选择规则，尤其是默认不选择 `#ffffff`；
- `source_bbox` 校验；
- `.pixsembly/` 下的路径处理；
- 用户指定导出路径；
- 重复执行时不覆盖已确认计划或已生成素材，除非用户明确要求；
- 从结构化计划生成 prompt 文件；
- `scripts/ask_draw.sh` 和 `scripts/prepare_image_asset.py` 的 dry-run 命令生成。

## 交给还原阶段的内容

后续页面还原阶段只应依赖：

- `.pixsembly/project.json`
- `.pixsembly/assets/assets-plan.json`
- `.pixsembly/assets/generated/<screen-id>/<asset-id>.png`
- `.pixsembly/assets/reports/assets-summary.md`

还原阶段可以把 `source_bbox` 作为初始布局参考，但不能假设生成素材是整页画布。生成素材是独立图片，只包含被拆分出来的元素本体。
