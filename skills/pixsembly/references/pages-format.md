# 页面清单格式

`scope/pages.json` 保存页面范围和需要检查的行为。顶层记录 `project_id`、`revision`、`target_viewports` 和 `pages`。

每个页面记录 `id`、`requirement_id`、`name`、`route`、`entry`、`required`、`states`、`interactions` 和 `motion`。每条 state、interaction 和 motion 都有自己的 `requirement_id`。键盘操作在 interaction 中使用 `type: keyboard`，并明确记录 `key`、`start_focus`、`result_focus` 和 `return_focus`。指针、触摸和路由交互还要说明稳定目标、坐标空间、默认行为、指针捕获、取消条件和最终状态；拖拽或多指输入要覆盖开始、持续、结束和取消。

动画记录 `duration_ms`、`delay_ms`、`easing`、`keyframes`、`intermediate` 和 `reduced_motion`。如果 reduced-motion 下不播放动画，检查记录还要直接写明无动画是通过条件。

页面包含 `canvas_2d`、`webgl_3d` 或 `mixed` 时，还要为每个页面列出加载、空数据、失败、降级和无障碍状态。交互热区与实体视觉范围分开记录，热区的坐标空间必须能通过场景记录转换到屏幕、画布或世界坐标。页面状态、数据状态、实体状态和绘制状态分别记录更新顺序、优先级、互斥关系和取消条件。动态验收至少固定开始、触发前、过渡中、结束和 `reduced-motion` 的采样点；`criteria.json` 还要列出内容变化、视口、设备能力和失败条件的覆盖组合。
