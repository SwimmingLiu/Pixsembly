#!/usr/bin/env python3
"""Verify the canonical Pixsembly plugin installation surface."""

from __future__ import annotations

import json
import ast
import re
import stat
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APPROVED_SKILLS = {
    "using-pixsembly",
    "writing-design-prompts",
    "generating-ui-mockups",
    "planning-image-assets",
    "writing-asset-prompts",
    "generating-image-assets",
    "preparing-transparent-assets",
    "extracting-ui-ir",
    "validating-ui-ir",
    "generating-frontend",
    "verifying-visual-fidelity",
}
SCRIPT_REFERENCE = re.compile(r"(?<![\w/.-])((?:scripts/)?[\w.-]+\.(?:py|sh))(?![\w/.-])")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def parse_frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)
    require(match is not None, f"missing frontmatter: {path.relative_to(ROOT)}")
    require(len(match.group(1)) <= 1024, f"frontmatter exceeds 1024 characters: {path.relative_to(ROOT)}")
    fields = {}
    for line in match.group(1).splitlines():
        key, separator, value = line.partition(":")
        if separator:
            fields[key.strip()] = value.strip()
    return fields


def _normalized_reference(value: str) -> str:
    return re.sub(r"/+", "/", value.replace("\\", "/").replace(".", "/").replace("_", "-").lower())


def _literal_sequences(tree: ast.AST) -> list[str]:
    values: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            prefix = f"{node.module}." if isinstance(node, ast.ImportFrom) and node.module else ""
            values.extend(prefix + alias.name for alias in node.names)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            values.append(node.value)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Call)):
            elements = node.elts if hasattr(node, "elts") else node.args
            parts = [item.value for item in elements if isinstance(item, ast.Constant) and isinstance(item.value, str)]
            if len(parts) >= 2:
                values.append("/".join(parts))
    return values


def sibling_script_references(owner: str, path: Path) -> list[str]:
    """Return sibling skill script references in a Python or shell source file."""
    source = path.read_text(encoding="utf-8")
    candidates = [source]
    if path.suffix == ".py":
        try:
            candidates.extend(_literal_sequences(ast.parse(source, filename=str(path))))
        except SyntaxError:
            pass
    hits: set[str] = set()
    for candidate in candidates:
        normalized = _normalized_reference(candidate)
        for skill in APPROVED_SKILLS - {owner}:
            skill_key = skill.lower()
            if re.search(rf"(?:^|[^a-z0-9-])(?:skills/)?{re.escape(skill_key)}/scripts(?:/|[^a-z0-9-]|$)", normalized):
                hits.add(skill)
    return sorted(hits)


def verify() -> None:
    skill_root = ROOT / "skills"
    discovered = {path.parent.name for path in skill_root.glob("*/SKILL.md")}
    require(discovered == APPROVED_SKILLS, f"skill set mismatch: expected {sorted(APPROVED_SKILLS)}, got {sorted(discovered)}")
    require("draw-ui" not in discovered, "root draw-ui must not be installed")

    for manifest_path in (ROOT / ".codex-plugin/plugin.json", ROOT / ".claude-plugin/plugin.json"):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        require(manifest.get("skills") == "./skills/", f"manifest must publish canonical ./skills/: {manifest_path.relative_to(ROOT)}")
        require((manifest_path.parent.parent / manifest["skills"]).resolve() == skill_root.resolve(), f"manifest skill path does not resolve to canonical source: {manifest_path.relative_to(ROOT)}")

    for schema_name in ("manifest", "design-brief", "assets-plan", "ui-ir"):
        schema_path = ROOT / "schemas" / f"{schema_name}.schema.json"
        require(schema_path.is_file(), f"missing public schema: {schema_path.relative_to(ROOT)}")
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        require(schema.get("$schema") == "https://json-schema.org/draft/2020-12/schema", f"unsupported schema dialect: {schema_path.relative_to(ROOT)}")
        require(schema.get("type") == "object", f"public schema must describe an object: {schema_path.relative_to(ROOT)}")

    for name in sorted(APPROVED_SKILLS):
        skill_dir = skill_root / name
        skill_path = skill_dir / "SKILL.md"
        fields = parse_frontmatter(skill_path)
        require(fields.get("name") == name, f"frontmatter name mismatch: {skill_path.relative_to(ROOT)}")
        require(fields.get("description", "").startswith("Use when"), f"description must start with 'Use when': {skill_path.relative_to(ROOT)}")
        text = skill_path.read_text(encoding="utf-8")
        for relative in set(SCRIPT_REFERENCE.findall(text)):
            script = skill_dir / relative
            require(script.is_file(), f"missing referenced script: {script.relative_to(ROOT)}")
            require(bool(script.stat().st_mode & stat.S_IXUSR), f"referenced script is not executable: {script.relative_to(ROOT)}")
        for script in skill_dir.rglob("*"):
            if script.suffix in {".py", ".sh"}:
                hits = sibling_script_references(name, script)
                require(not hits, f"sibling skill script reference ({', '.join(hits)}): {script.relative_to(ROOT)}")
                if script.read_bytes().startswith(b"#!"):
                    require(bool(script.stat().st_mode & stat.S_IXUSR), f"CLI script is not executable: {script.relative_to(ROOT)}")

    orchestrator = skill_root / "using-pixsembly"
    require(orchestrator.is_dir() and (ROOT / "schemas").is_dir(), "installed orchestrator cannot locate public schemas from plugin root")


def main() -> int:
    try:
        verify()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Pixsembly plugin verification failed: {error}", file=sys.stderr)
        return 1
    print(f"Pixsembly plugin verified: {len(APPROVED_SKILLS)} skills")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
