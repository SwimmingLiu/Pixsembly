#!/usr/bin/env python3
"""Validate Pixsembly design briefs and render bounded per-screen prompts."""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from pathlib import Path


REQUIRED_FIELDS = frozenset({"schema_version", "project", "screens", "mode", "references"})
SAFE_SCREEN_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
PLACEHOLDER = re.compile(r"(?:lorem ipsum|\btbd\b|待定|示例内容|\[[^\]]+\])", re.IGNORECASE)
LAYOUT_DIRECTIVE = re.compile(
    r"(?:"
    r"\b\d+(?:\.\d+)?\s*px\b|"
    r"\b(?:x|y)\s*=\s*-?\d+|"
    r"\bcoordinates?\b|"
    r"\babsolute(?:ly)?\s+position(?:ed|ing)?\b|"
    r"\bposition\s*:\s*absolute\b|"
    r"\bgrid-(?:column|row|template|area|gap)\b|"
    r"\b\d+\s*[- ]column\s+grid\b|"
    r"\bgrid\s+layout\b[^.;\n]*\b\d+\s+columns?\b"
    r")",
    re.IGNORECASE,
)
MAX_PROMPT_LENGTH = 800
TEMPLATE = Path(__file__).resolve().parents[1] / "templates/screen-prompt.md"


def validate_brief(value: dict) -> None:
    if not isinstance(value, dict):
        raise ValueError("brief must be an object")
    missing = REQUIRED_FIELDS.difference(value)
    if missing:
        raise ValueError(f"brief missing required fields: {', '.join(sorted(missing))}")
    extra = set(value).difference(REQUIRED_FIELDS)
    if extra:
        raise ValueError(f"brief has unsupported fields: {', '.join(sorted(extra))}")
    if value["schema_version"] != "1.0":
        raise ValueError("schema_version must be '1.0'")
    if not isinstance(value["project"], dict):
        raise ValueError("project must be an object")
    project = value["project"]
    for field in ("name", "purpose", "style"):
        _require_text(project.get(field), f"project.{field}")
        _reject_layout_directive(project[field], f"project.{field}")
    if not re.search(r"#[0-9A-Fa-f]{6}\b", project["style"]):
        raise ValueError("project.style must include a six-digit HEX color")
    if value["mode"] not in {"interactive", "automatic"}:
        raise ValueError("mode must be interactive or automatic")
    if not isinstance(value["references"], list):
        raise ValueError("references must be an array")
    if not isinstance(value["screens"], list) or not value["screens"]:
        raise ValueError("screens must be a non-empty array")
    seen = set()
    for index, screen in enumerate(value["screens"]):
        path = f"screens[{index}]"
        if not isinstance(screen, dict):
            raise ValueError(f"{path} must be an object")
        screen_id = screen.get("id")
        if not isinstance(screen_id, str) or not SAFE_SCREEN_ID.fullmatch(screen_id):
            raise ValueError(f"{path}.id screen id is unsafe: {screen_id!r}")
        if screen_id in seen:
            raise ValueError(f"{path}.id is duplicated: {screen_id!r}")
        seen.add(screen_id)
        _require_text(screen.get("viewport"), f"{path}.viewport")
        _require_text(screen.get("business_goal"), f"{path}.business_goal")
        _reject_layout_directive(screen["business_goal"], f"{path}.business_goal")
        if "name" in screen:
            _require_text(screen["name"], f"{path}.name")
            _reject_layout_directive(screen["name"], f"{path}.name")
        real_content = screen.get("real_content")
        if not isinstance(real_content, (dict, list)) or not real_content:
            raise ValueError(f"{path}.real_content must be a non-empty object or array")
        leaves = list(_walk_text(real_content, f"{path}.real_content"))
        if not leaves:
            raise ValueError(f"{path}.real_content must contain real visible values")
        for field_path, text in leaves:
            _require_text(text, field_path)
            if PLACEHOLDER.search(text):
                raise ValueError(f"{field_path} must contain real example content")
            _reject_layout_directive(text, field_path)

    reference_ids = set()
    for index, reference in enumerate(value["references"]):
        path = f"references[{index}]"
        if not isinstance(reference, dict):
            raise ValueError(f"{path} must be an object")
        reference_id = reference.get("id")
        if not isinstance(reference_id, str) or not SAFE_SCREEN_ID.fullmatch(reference_id):
            raise ValueError(f"{path}.id is unsafe: {reference_id!r}")
        if reference_id in reference_ids:
            raise ValueError(f"{path}.id is duplicated: {reference_id!r}")
        reference_ids.add(reference_id)
        reference_path = reference.get("path")
        _require_text(reference_path, f"{path}.path")
        candidate = Path(reference_path)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise ValueError(f"{path}.path must be a safe project-relative path")
        regions = reference.get("protected_regions")
        if not isinstance(regions, list) or not regions:
            raise ValueError(f"{path}.protected_regions must be non-empty; use ['none'] explicitly")
        for region_index, region in enumerate(regions):
            field_path = f"{path}.protected_regions[{region_index}]"
            _require_text(region, field_path)
            _reject_layout_directive(region, field_path)


def _require_text(value, path: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{path} must be non-empty text")


def _reject_layout_directive(value: str, path: str) -> None:
    if LAYOUT_DIRECTIVE.search(value):
        raise ValueError(f"{path} contains a pixel-level or absolute-layout directive")


def _walk_text(value, path: str):
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError(f"{path} contains an invalid content label")
            _reject_layout_directive(key, f"{path}.<key:{key}>")
            yield from _walk_text(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk_text(item, f"{path}[{index}]")
    elif isinstance(value, str):
        yield path, value
    else:
        yield path, str(value)


def _flatten_content(value) -> list[str]:
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            rendered = "、".join(_flatten_content(item))
            if rendered:
                parts.append(f"{key}: {rendered}")
        return parts
    if isinstance(value, list):
        return [part for item in value for part in _flatten_content(item)]
    if value is None:
        return []
    return [str(value)]


def render_screen_prompt(brief: dict, screen: dict) -> str:
    validate_brief(brief)
    if screen not in brief["screens"]:
        raise ValueError("screen must belong to brief.screens")

    content_parts = _flatten_content(screen.get("real_content"))
    real_parts = [part for part in content_parts if not PLACEHOLDER.search(part)]
    if not real_parts or len(real_parts) != len(content_parts):
        raise ValueError("screen requires real example content; placeholders are not allowed")

    protected = []
    for reference in brief["references"]:
        if not isinstance(reference, dict):
            raise ValueError("each reference must be an object")
        regions = reference.get("protected_regions", [])
        if regions:
            protected.append(f"{reference.get('id', 'reference')}: {', '.join(map(str, regions))}")
    protection = "；".join(protected) if protected else "无；不要臆造参考图中未声明的品牌资产"

    project = brief["project"]
    style = project.get("style")
    if not isinstance(style, str) or not re.search(r"#[0-9A-Fa-f]{6}\b", style):
        raise ValueError("project.style must include at least one six-digit HEX color")

    values = {
        "screen_name": str(screen.get("name", screen["id"])),
        "project_name": str(project.get("name", "未命名项目")),
        "purpose": str(project.get("purpose", "")),
        "business_goal": str(screen.get("business_goal", "")),
        "viewport": str(screen.get("viewport", "mobile")),
        "protected_regions": protection,
        "content": "；".join(content_parts),
        "style": style,
    }
    prompt = TEMPLATE.read_text(encoding="utf-8").format_map(values).strip() + "\n"
    if len(prompt) > MAX_PROMPT_LENGTH:
        raise ValueError(f"rendered prompt exceeds {MAX_PROMPT_LENGTH} characters")
    return prompt


def _read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def init(requirement_path: Path, project_root: Path) -> Path:
    brief = _read_json(requirement_path)
    validate_brief(brief)
    destination = project_root / ".pixsembly/design/brief.json"
    _atomic_write(destination, json.dumps(brief, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return destination


def write_prompts(project_root: Path) -> list[Path]:
    brief_path = project_root / ".pixsembly/design/brief.json"
    brief = _read_json(brief_path)
    validate_brief(brief)
    written = []
    for screen in brief["screens"]:
        destination = project_root / ".pixsembly/design/prompts" / f"{screen['id']}.md"
        _atomic_write(destination, render_screen_prompt(brief, screen))
        written.append(destination)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    init_parser = subparsers.add_parser("init", help="validate and persist a design brief")
    init_parser.add_argument("requirement", type=Path)
    init_parser.add_argument("--project-root", type=Path, default=Path.cwd())
    write_parser = subparsers.add_parser("write-prompts", help="render prompts from persisted brief")
    write_parser.add_argument("--project-root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    if args.command == "init":
        print(init(args.requirement, args.project_root))
    else:
        for path in write_prompts(args.project_root):
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
