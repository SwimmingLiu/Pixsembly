# Pixsembly V2 运行条件预检评审

评审范围：运行条件预检方案、`runtime_preflight.py`、CLI 分发、输出 schema 和现有预检测试。

结论：当前实现不建议按方案进入包外验收。发现 3 个问题，均会影响生产条件判断或验收可执行性。

## 问题

### P1：`*_FILE` 密钥配置检查没有验证文件

位置：`skills/pixsembly/scripts/pixsembly/runtime_preflight.py:31-40`。

`_secret_configured()` 先对所有非空环境变量直接返回 `True`，因此设置任意非空的 `PIXSEMBLY_*_PRIVATE_KEY_FILE` 字符串，就不会执行后续的绝对路径、普通文件和权限检查。预检可能把不存在、符号链接或对其他用户可写的密钥路径报告为 `passed`，与方案中“受保护密钥文件”的安全边界不符；实际执行器随后仍可能无法读取密钥。

建议：把直接密钥值和 `*_FILE` 分支分开；文件分支必须检查 `lstat`、普通文件、非符号链接和 `mode & 0o077 == 0`，并补充对应回归测试。

### P1：登记、网络和 GPU 交接文件未检查写权限

位置：`skills/pixsembly/scripts/pixsembly/runtime_preflight.py:22-23、111-149`。

`_regular_file()` 只拒绝符号链接并检查 `is_file()`，登记、网络策略和 GPU 文件都通过该检查后直接读取。方案明确要求这些文件不能被其他用户写入，但当前实现接受 `0644`、`0666` 等可写文件。攻击者可替换已签名输入，预检仍可能基于可变交接文件给出通过结果；即使签名校验本身正确，也没有落实文件交接的保护边界。

建议：增加受保护普通文件检查，同时校验父目录权限并拒绝符号链接路径组件；读取和校验时使用稳定的文件句柄或等价的防 TOCTOU 方案。

### P1：包外验收声明的 `pixsembly` 命令不可直接使用

位置：`docs/superpowers/plans/2026-08-24-pixsembly-v2-runtime-preflight-plan.zh-CN.md:47-52`、`skills/pixsembly/scripts/pixsembly.py`、`tests/test_installation.py:89`。

方案要求安装两个 Skill 后运行 `pixsembly runtime-preflight ...`，但包内只有普通权限的 `scripts/pixsembly.py`，没有 `pixsembly` 可执行包装器或安装入口。现有安装测试实际使用 `python <安装目录>/pixsembly/scripts/pixsembly.py` 并手工设置 `PYTHONPATH`，没有验证方案声明的调用方式。因此包外用户按文档无法启动预检，验收目标与测试覆盖不一致。

建议：在发布包中提供可执行入口（或明确并固定安装命令），并在临时目录中用方案中的原始 `pixsembly runtime-preflight` 命令验证退出码和结构化输出。

