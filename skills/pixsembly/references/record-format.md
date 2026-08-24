# Pixsembly 记录格式

公开 JSON 文件使用 JSON Schema Draft 2020-12。对象不允许额外字段，路径使用项目根目录下的相对路径，文件校验值写成 `sha256:<64 位小写十六进制>`。

`project.json` 只保存项目状态和其他记录的路径、版本与校验值。允许执行的命令、允许写入的路径、容器设置、网络和环境变量写在 `scope/authorization.json` 中。

复杂页面的检查用例、运行结果和证据要绑定 `complex_input_sha256`。该摘要覆盖页面、检查标准、设计、素材、结构化记录、场景输入以及实际读取的引用文件内容；构建、运行和交付检查使用同一套规范化计算，输入变化后旧结果不能继续作为当前结果。

外部场景运行还使用 `RunInputBinding` 绑定 `criteria_sha256`、`complex_input_sha256`、`scene_input_sha256`、`scene_payload_sha256`、`renderer_payload_sha256` 和当前页面的 `frontend_artifact_sha256`。页面级前端摘要只覆盖当前路由实际加载的不可变文件闭包。浏览器绑定、场景请求、场景响应和项目内组合记录都必须引用同一份运行输入；`scene-run-binding.schema.json` 负责校验组合记录的字段和状态。
