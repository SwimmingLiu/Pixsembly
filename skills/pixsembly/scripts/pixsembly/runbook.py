"""Render a runbook from recorded project facts and execution records."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


_PURPOSES = ("install", "start", "test", "build")


def _command_text(argv: list[str]) -> str:
    return " ".join(argv)


def _purpose(command: Mapping[str, Any]) -> str | None:
    declared = command.get("purpose")
    if isinstance(declared, str) and declared in _PURPOSES:
        return declared
    # Action ids are part of the recorded task definition.  Only an exact
    # suffix is used here; an arbitrary command is never assigned a purpose
    # from a loose keyword match.
    action_id = command.get("action_id")
    if isinstance(action_id, str):
        suffix = action_id.rsplit(":", 1)[-1].split("-retry-", 1)[0]
        if suffix in _PURPOSES:
            return suffix
    return None


def _format_command(command: Mapping[str, Any]) -> str | None:
    argv = command.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(item, str) and item for item in argv):
        return None
    cwd = command.get("cwd") if isinstance(command.get("cwd"), str) and command.get("cwd") else "."
    status = command.get("status")
    exit_code = command.get("exit_code")
    result = f"；结果：{status}" if isinstance(status, str) and status else ""
    if isinstance(exit_code, int):
        result += f"，退出码：{exit_code}"
    return f"`{_command_text(argv)}`（工作目录：`{cwd}`{result}）"


def _data_access_lines(value: Any) -> list[str]:
    if not isinstance(value, Mapping):
        return [
            "数据接入方式：待确认",
            "读取接口：待确认",
            "写入方式：待确认",
        ]
    mode = value.get("mode")
    if mode == "api":
        endpoint = value.get("endpoint")
        method = value.get("method", "GET")
        read = f"{method} {endpoint}" if isinstance(endpoint, str) and endpoint else "待确认"
        write_endpoint = value.get("write_endpoint")
        write = f"通过 `POST {write_endpoint}` 写入" if isinstance(write_endpoint, str) and write_endpoint else "待确认"
        return ["数据接入方式：API", f"读取接口：{read}", f"写入方式：{write}"]
    if mode == "fixture":
        fixture_id = value.get("fixture_id")
        label = f"固定测试数据（{fixture_id}）" if isinstance(fixture_id, str) and fixture_id else "固定测试数据"
        return [f"数据接入方式：{label}", "读取接口：不适用", "写入方式：本地状态更新，不写入外部接口"]
    if mode == "local":
        source = value.get("source_path")
        read = f"项目文件 `{source}`" if isinstance(source, str) and source else "项目内记录的数据"
        return ["数据接入方式：项目内数据", f"读取方式：{read}", "写入方式：本地状态更新，不写入外部接口"]
    if mode == "none":
        return ["数据接入方式：不接入数据", "读取方式：不适用", "写入方式：不适用"]
    return ["数据接入方式：待确认", "读取接口：待确认", "写入方式：待确认"]


def render_runbook(metadata: Mapping[str, Any]) -> str:
    lines = ["# 运行说明", ""]
    stack = metadata.get("stack")
    package_manager = metadata.get("package_manager")
    lines.extend([
        f"技术栈：{stack if isinstance(stack, str) and stack else '待确认'}",
        f"包管理器：{package_manager if isinstance(package_manager, str) and package_manager else '待确认'}",
        "",
        "命令记录：",
        "",
    ])
    commands = [item for item in metadata.get("commands", []) if isinstance(item, Mapping)] if isinstance(metadata.get("commands"), list) else []
    by_purpose: dict[str, list[str]] = {purpose: [] for purpose in _PURPOSES}
    other: list[str] = []
    for command in commands:
        formatted = _format_command(command)
        if formatted is None:
            continue
        purpose = _purpose(command)
        if purpose is None:
            other.append(formatted)
        else:
            by_purpose[purpose].append(formatted)
    labels = {"install": "安装命令", "start": "启动命令", "test": "测试命令", "build": "构建命令"}
    for purpose in _PURPOSES:
        values = by_purpose[purpose]
        lines.append(f"{labels[purpose]}：")
        lines.extend(f"- {value}" for value in values or ["待确认"])
        lines.append("")
    if other:
        lines.extend(["其他已记录命令：", ""])
        lines.extend(f"- {value}" for value in other)
        lines.append("")
    lines.extend(_data_access_lines(metadata.get("data_access")))
    lines.extend(["", "没有对应的实际执行记录时，以上命令保持为“待确认”。"])
    return "\n".join(lines).rstrip() + "\n"


__all__ = ["render_runbook"]
