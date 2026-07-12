#!/usr/bin/env python3
"""Validate persisted Pixsembly UI IR and publish an immutable report."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import sys
from pathlib import Path, PurePosixPath
from typing import Any


SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
CHECKSUM = re.compile(r"^sha256:[0-9a-f]{64}$")
TOKEN_REF = re.compile(r"^\$(colors|spacing|typography|radii)\.([a-z0-9][a-z0-9_-]*)$")
TOP_FIELDS = {"schema_version", "project", "screen", "viewport", "breakpoints", "design_tokens",
              "component_tree", "asset_bindings", "interactions", "confidence", "source_references"}
NODE_FIELDS = {"id", "type", "layer", "layout", "responsive", "children", "text", "asset_id"}
LAYOUT_FIELDS = {"mode", "direction", "columns", "anchor", "gap", "padding"}
EVENTS = {"click", "submit", "change", "hover", "focus"}
ACTIONS = {"navigate", "toggle", "open", "close", "submit", "select"}
LAYOUT_MODES = {"flow", "grid", "flex", "absolute"}
LAYER_TYPES = {"asset", "decorative", "layer", "overlay"}
FORBIDDEN_FIELDS = {
    "framework_code", "react_code", "jsx", "css", "javascript", "validation_correction",
    "validation_corrections", "validation_fix", "validation_fixes", "visual_diff_fix",
    "visual_diff_correction", "correction_instructions", "fix_instructions",
}
FORBIDDEN_FIELD_PATTERNS = (
    re.compile(r"^validation_(?:correction|fix)(?:es|s)?$"),
    re.compile(r"^visual_diff_(?:correction|fix|instructions?)$"),
    re.compile(r"^(?:react|jsx|css|javascript|framework)_(?:code|source|payload)$"),
)
PAYLOAD_MARKERS = (
    re.compile(r"\bvalidation\s+(?:correction|fix)\b", re.I),
    re.compile(r"\bvisual\s+diff\s+(?:correction|fix|instructions?)\b", re.I),
    re.compile(r"\bcorrection\s+instructions?\b", re.I),
    re.compile(r"\b(?:import|export)\s+(?:default\s+)?(?:function|class|const)\b", re.I),
    re.compile(r"\bclassName\s*=|<\s*[A-Za-z][^>]*\/?>", re.I),
    re.compile(r"\bReact\.createElement\s*\(", re.I),
    re.compile(r"\b(?:const|let)\s+[A-Za-z_$][\w$]*\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>", re.I),
    re.compile(r"(?:^|\s)[.#][A-Za-z_-][\w-]*\s*\{\s*[\w-]+\s*:\s*[^}]+\}", re.I),
    re.compile(r"(?:^|\s)[\w-]+\s*:\s*[^;{}]+;\s*[\w-]+\s*:\s*[^;{}]+;", re.I),
)


class ValidationError(RuntimeError):
    pass


def public_schema_fields() -> set[str]:
    schema_path = Path(__file__).resolve().parents[3] / "schemas/ui-ir.schema.json"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("could not read public UI IR schema") from exc
    if (schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema"
            or schema.get("type") != "object" or schema.get("additionalProperties") is not False):
        raise ValidationError("public UI IR schema contract is malformed")
    required = schema.get("required")
    if not isinstance(required, list) or set(required) != TOP_FIELDS:
        raise ValidationError("public UI IR schema contract is incompatible")
    return set(required)


class Collector:
    def __init__(self) -> None:
        self.errors: list[dict[str, Any]] = []

    def add(self, code: str, message: str, path: str, *, retryable: bool = True) -> None:
        self.errors.append({"code": code, "message": message, "path": path,
                            "retryable": retryable, "owner_stage": "extracting-ui-ir"})

    def closed(self, value: Any, allowed: set[str], path: str) -> bool:
        if not isinstance(value, dict):
            self.add("invalid_type", "expected an object", path)
            return False
        for key in sorted(set(value).difference(allowed)):
            self.add("closed_shape", f"unsupported field: {key}", f"{path}/{key}")
        return True

    def identifier(self, value: Any, path: str) -> str | None:
        if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
            self.add("invalid_id", "expected a stable lowercase id", path)
            return None
        return value


def json_path(path: str, part: str | int) -> str:
    return f"{path}/{part}"


def sha256_bytes(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def confined_file(root: Path, path: Path) -> Path:
    root = root.expanduser().resolve()
    resolved = path.expanduser().resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValidationError("UI IR must be inside project root") from exc
    if not resolved.is_file():
        raise ValidationError("UI IR does not exist")
    return resolved


def read_confined_asset(root: Path, relative: PurePosixPath) -> bytes:
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptors: list[int] = []
    try:
        current = os.open(root, directory_flags); descriptors.append(current)
        for part in relative.parts[:-1]:
            current = os.open(part, directory_flags, dir_fd=current); descriptors.append(current)
        descriptor = os.open(relative.name, file_flags, dir_fd=current); descriptors.append(descriptor)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("prepared asset is not a regular file")
        chunks: list[bytes] = []
        while chunk := os.read(descriptor, 1024 * 1024): chunks.append(chunk)
        return b"".join(chunks)
    finally:
        for descriptor in reversed(descriptors): os.close(descriptor)


def reject_reserved(value: Any, collector: Collector, path: str = "") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = json_path(path, key)
            normalized = str(key).lower().replace("-", "_")
            if normalized in FORBIDDEN_FIELDS or any(pattern.fullmatch(normalized) for pattern in FORBIDDEN_FIELD_PATTERNS):
                collector.add("reserved_payload", f"reserved field is forbidden: {key}", child_path)
            reject_reserved(child, collector, child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value): reject_reserved(child, collector, json_path(path, index))
    elif isinstance(value, str) and any(pattern.search(value) for pattern in PAYLOAD_MARKERS):
        collector.add("reserved_payload", "forbidden stage or code payload in UI IR", path)


def number(value: Any, collector: Collector, path: str, *, positive: bool = False) -> bool:
    minimum = 1 if positive else 0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < minimum:
        collector.add("invalid_bounds", f"expected a number at least {minimum}", path)
        return False
    return True


def token_or_number(value: Any, tokens: dict[str, set[str]], collector: Collector, path: str) -> None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number(value, collector, path)
        return
    match = TOKEN_REF.fullmatch(value) if isinstance(value, str) else None
    if not match:
        collector.add("invalid_token_reference", "expected a non-negative number or $group.token reference", path)
    elif match.group(2) not in tokens.get(match.group(1), set()):
        collector.add("missing_token", f"unknown token reference: {value}", path)


def validate_layout(value: Any, component_type: str | None, layered: bool, tokens: dict[str, set[str]],
                    collector: Collector, path: str, *, responsive: bool = False) -> None:
    if not collector.closed(value, LAYOUT_FIELDS, path):
        return
    if not value or (not responsive and "mode" not in value):
        collector.add("closed_shape", "layout is missing required fields", path)
    mode = value.get("mode")
    if mode is not None and mode not in LAYOUT_MODES:
        collector.add("invalid_layout", f"unsupported layout mode: {mode}", json_path(path, "mode"))
    if mode == "absolute":
        if component_type not in LAYER_TYPES and not layered:
            collector.add("invalid_layout", "absolute layout requires a layered component", path)
        if not isinstance(value.get("anchor"), str):
            collector.add("invalid_layout", "absolute layout requires an anchor", json_path(path, "anchor"))
    if "direction" in value and value["direction"] not in {"row", "column"}:
        collector.add("invalid_layout", "direction must be row or column", json_path(path, "direction"))
    if "columns" in value and (isinstance(value["columns"], bool) or not isinstance(value["columns"], int) or value["columns"] < 1):
        collector.add("invalid_bounds", "columns must be a positive integer", json_path(path, "columns"))
    for key in ("gap", "padding"):
        if key in value:
            token_or_number(value[key], tokens, collector, json_path(path, key))


def validate_nodes(node: Any, ids: set[str], asset_components: dict[str, str], evidence_layers: set[str], breakpoint_ids: set[str],
                   tokens: dict[str, set[str]], collector: Collector, path: str) -> None:
    if not collector.closed(node, NODE_FIELDS, path):
        return
    for required in ("id", "type"):
        if required not in node:
            collector.add("closed_shape", f"missing required field: {required}", json_path(path, required))
    component_id = collector.identifier(node.get("id"), json_path(path, "id"))
    if component_id:
        if component_id in ids:
            collector.add("duplicate_id", f"duplicate component id: {component_id}", json_path(path, "id"))
        ids.add(component_id)
    component_type = collector.identifier(node.get("type"), json_path(path, "type"))
    layered = node.get("layer", False)
    if "layer" in node and not isinstance(layered, bool):
        collector.add("invalid_type", "layer must be a boolean", json_path(path, "layer")); layered = False
    if layered and component_id: evidence_layers.add(component_id)
    if "text" in node and (not isinstance(node["text"], str) or not node["text"].strip()):
        collector.add("invalid_type", "text must be non-empty", json_path(path, "text"))
    if "layout" in node:
        validate_layout(node["layout"], component_type, layered, tokens, collector, json_path(path, "layout"))
    responsive = node.get("responsive", [])
    if not isinstance(responsive, list):
        collector.add("invalid_type", "responsive must be an array", json_path(path, "responsive"))
    else:
        for index, rule in enumerate(responsive):
            rule_path = json_path(json_path(path, "responsive"), index)
            if not collector.closed(rule, {"breakpoint", "changes"}, rule_path):
                continue
            if set(rule) != {"breakpoint", "changes"}:
                collector.add("closed_shape", "responsive rule requires breakpoint and changes", rule_path)
            if rule.get("breakpoint") not in breakpoint_ids:
                collector.add("unknown_breakpoint", f"unknown breakpoint: {rule.get('breakpoint')}", json_path(rule_path, "breakpoint"))
            validate_layout(rule.get("changes"), component_type, layered, tokens, collector,
                            json_path(rule_path, "changes"), responsive=True)
    if "asset_id" in node:
        asset_id = collector.identifier(node["asset_id"], json_path(path, "asset_id"))
        if component_id and asset_id:
            asset_components[component_id] = asset_id
    children = node.get("children", [])
    if not isinstance(children, list):
        collector.add("invalid_type", "children must be an array", json_path(path, "children"))
    else:
        for index, child in enumerate(children):
            validate_nodes(child, ids, asset_components, evidence_layers, breakpoint_ids, tokens, collector,
                           json_path(json_path(path, "children"), index))


def validate_document(value: Any, root: Path, screen_id: str) -> list[dict[str, Any]]:
    c = Collector()
    reject_reserved(value, c)
    schema_fields = public_schema_fields()
    if not c.closed(value, schema_fields, ""):
        return c.errors
    for field in sorted(schema_fields.difference(value)):
        c.add("closed_shape", f"missing required field: {field}", f"/{field}")
    if value.get("schema_version") != "1.0":
        c.add("unsupported_schema_version", "UI IR schema_version must be 1.0", "/schema_version", retryable=False)
    for field, allowed in (("project", {"id", "name"}), ("screen", {"id", "name"}),
                           ("viewport", {"width", "height", "unit"})):
        c.closed(value.get(field), allowed, f"/{field}")
    project = value.get("project") if isinstance(value.get("project"), dict) else {}
    screen = value.get("screen") if isinstance(value.get("screen"), dict) else {}
    c.identifier(project.get("id"), "/project/id"); c.identifier(screen.get("id"), "/screen/id")
    if screen.get("id") != screen_id:
        c.add("screen_mismatch", "screen id does not match requested report", "/screen/id")
    for obj, path in ((project, "/project/name"), (screen, "/screen/name")):
        if not isinstance(obj.get("name"), str) or not obj.get("name", "").strip():
            c.add("invalid_type", "name must be non-empty text", path)
    viewport = value.get("viewport") if isinstance(value.get("viewport"), dict) else {}
    width_ok = number(viewport.get("width"), c, "/viewport/width", positive=True)
    number(viewport.get("height"), c, "/viewport/height", positive=True)
    if viewport.get("unit") != "px": c.add("invalid_bounds", "viewport unit must be px", "/viewport/unit")

    groups = value.get("design_tokens")
    required_groups = {"colors", "spacing", "typography", "radii"}
    token_ids: dict[str, set[str]] = {group: set() for group in required_groups}
    if c.closed(groups, required_groups, "/design_tokens"):
        for group in required_groups:
            entries = groups.get(group)
            if not isinstance(entries, dict) or not entries:
                c.add("invalid_tokens", "token group must be a non-empty object", f"/design_tokens/{group}"); continue
            for key, token in entries.items():
                token_id = c.identifier(key, f"/design_tokens/{group}/{key}")
                if token_id: token_ids[group].add(token_id)
                path = f"/design_tokens/{group}/{key}"
                if group == "colors" and (not isinstance(token, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", token)):
                    c.add("invalid_tokens", "color token must be hex", path)
                elif group in {"spacing", "radii"}: number(token, c, path)
                elif group == "typography":
                    if c.closed(token, {"family", "size", "weight"}, path):
                        if set(token) != {"family", "size", "weight"}: c.add("closed_shape", "typography token is incomplete", path)
                        if not isinstance(token.get("family"), str) or not token.get("family", "").strip():
                            c.add("invalid_tokens", "typography family must be non-empty text", path + "/family")
                        number(token.get("size"), c, path + "/size", positive=True)
                        weight = token.get("weight")
                        if isinstance(weight, bool) or not isinstance(weight, int) or not 1 <= weight <= 1000:
                            c.add("invalid_tokens", "typography weight must be between 1 and 1000", path + "/weight")

    breakpoints = value.get("breakpoints")
    breakpoint_ids: set[str] = set(); previous_end = -1
    viewport_width = viewport.get("width") if width_ok else 0
    if not isinstance(breakpoints, list) or not breakpoints:
        c.add("invalid_breakpoints", "breakpoints must be a non-empty array", "/breakpoints")
    else:
        for index, bp in enumerate(breakpoints):
            path = f"/breakpoints/{index}"
            if not c.closed(bp, {"id", "min_width", "max_width"}, path): continue
            bp_id = c.identifier(bp.get("id"), path + "/id")
            if bp_id:
                if bp_id in breakpoint_ids: c.add("duplicate_id", f"duplicate breakpoint id: {bp_id}", path + "/id")
                breakpoint_ids.add(bp_id)
            if len(bp) < 2: c.add("closed_shape", "breakpoint needs a width bound", path)
            for key in ("min_width", "max_width"):
                if key in bp: number(bp[key], c, path + "/" + key)
            start = bp.get("min_width", 0); end = bp.get("max_width", viewport_width)
            if isinstance(start, (int, float)) and isinstance(end, (int, float)):
                if start > end or end > viewport_width: c.add("invalid_bounds", "breakpoint exceeds valid viewport bounds", path)
                if start <= previous_end: c.add("breakpoint_order", "breakpoints overlap or are out of order", path)
                previous_end = max(previous_end, end)

    component_ids: set[str] = set(); asset_components: dict[str, str] = {}; evidence_layers: set[str] = set()
    validate_nodes(value.get("component_tree"), component_ids, asset_components, evidence_layers, breakpoint_ids, token_ids, c, "/component_tree")

    bindings = value.get("asset_bindings")
    asset_checksums: dict[str, str] = {}
    bound_assets: set[str] = set(); bound_components: set[str] = set()
    if not isinstance(bindings, list): c.add("invalid_type", "asset_bindings must be an array", "/asset_bindings")
    else:
        for index, binding in enumerate(bindings):
            path = f"/asset_bindings/{index}"
            if not c.closed(binding, {"asset_id", "component_id", "prepared_path", "fit", "alt"}, path): continue
            if set(binding) != {"asset_id", "component_id", "prepared_path", "fit", "alt"}: c.add("closed_shape", "asset binding is incomplete", path)
            asset_id = c.identifier(binding.get("asset_id"), path + "/asset_id")
            component_id = c.identifier(binding.get("component_id"), path + "/component_id")
            if asset_id:
                if asset_id in bound_assets: c.add("duplicate_id", f"duplicate bound asset: {asset_id}", path + "/asset_id")
                bound_assets.add(asset_id)
            if component_id:
                if component_id in bound_components: c.add("duplicate_id", f"duplicate bound component: {component_id}", path + "/component_id")
                bound_components.add(component_id)
                if component_id not in component_ids or asset_components.get(component_id) != asset_id:
                    c.add("component_relationship", "asset binding does not match component tree", path)
            if binding.get("fit") not in {"contain", "cover", "fill", "none"} or not isinstance(binding.get("alt"), str):
                c.add("closed_shape", "asset binding presentation is malformed", path)
            prepared_path = binding.get("prepared_path")
            pure = PurePosixPath(prepared_path) if isinstance(prepared_path, str) else None
            expected = f"assets/prepared/{screen_id}/{asset_id}.png"
            if not pure or pure.is_absolute() or ".." in pure.parts or prepared_path != expected:
                c.add("asset_path", "prepared asset path is not canonical", path + "/prepared_path")
            else:
                try:
                    asset_bytes = read_confined_asset(root / ".pixsembly", pure)
                except OSError:
                    c.add("asset_missing", f"prepared asset does not exist: {prepared_path}", path + "/prepared_path")
                else:
                    if asset_id: asset_checksums[asset_id] = sha256_bytes(asset_bytes)
    if set(asset_components.values()) != bound_assets:
        c.add("component_relationship", "every component asset must have one prepared binding", "/asset_bindings")
    for component_id in sorted(evidence_layers.difference(bound_components)):
        c.add("component_relationship", f"layer true requires bound source evidence: {component_id}", "/component_tree")

    references = value.get("source_references"); refs_by_asset: dict[str, list[dict[str, Any]]] = {}; reference_ids: set[str] = set(); mockups: list[dict[str, Any]] = []
    if not isinstance(references, list): c.add("invalid_type", "source_references must be an array", "/source_references")
    else:
        for index, ref in enumerate(references):
            path = f"/source_references/{index}"; kind = ref.get("kind") if isinstance(ref, dict) else None
            allowed = {"id", "kind", "path", "checksum"} if kind == "confirmed_mockup" else {"id", "kind", "asset_id", "path", "checksum"}
            if not c.closed(ref, allowed, path): continue
            if set(ref) != allowed:
                c.add("closed_shape", "source reference is incomplete", path)
            ref_id = c.identifier(ref.get("id"), path + "/id")
            if ref_id:
                if ref_id in reference_ids: c.add("duplicate_id", f"duplicate source reference id: {ref_id}", path + "/id")
                reference_ids.add(ref_id)
            if kind not in {"confirmed_mockup", "prepared_asset"}: c.add("closed_shape", "unsupported source reference kind", path + "/kind")
            checksum = ref.get("checksum")
            if not isinstance(checksum, str) or not CHECKSUM.fullmatch(checksum): c.add("invalid_checksum", "checksum must be sha256", path + "/checksum")
            if kind == "prepared_asset": refs_by_asset.setdefault(str(ref.get("asset_id")), []).append(ref)
            elif kind == "confirmed_mockup": mockups.append(ref)
        if len(mockups) != 1:
            c.add("component_relationship", "source evidence requires exactly one confirmed mockup", "/source_references")
        else:
            mockup = mockups[0]; mockup_path = mockup.get("path")
            pattern = re.compile(rf"^design/mockups/{re.escape(screen_id)}/[1-9][0-9]*\.png$")
            pure_mockup = PurePosixPath(mockup_path) if isinstance(mockup_path, str) else None
            if not pure_mockup or pure_mockup.is_absolute() or ".." in pure_mockup.parts or not pattern.fullmatch(mockup_path):
                c.add("asset_path", "confirmed mockup path is not canonical", "/source_references")
            else:
                try: mockup_bytes = read_confined_asset(root / ".pixsembly", pure_mockup)
                except OSError: c.add("asset_missing", f"confirmed mockup does not exist: {mockup_path}", "/source_references")
                else:
                    if mockup.get("checksum") != sha256_bytes(mockup_bytes):
                        c.add("asset_checksum_mismatch", "confirmed mockup checksum mismatch", "/source_references")
        prepared_evidence_ids = [ref.get("asset_id") for refs in refs_by_asset.values() for ref in refs]
        if len(prepared_evidence_ids) != len(bound_assets) or set(prepared_evidence_ids) != bound_assets:
            c.add("component_relationship", "prepared evidence ids must exactly match bound assets", "/source_references")
        for asset_id in bound_assets:
            matches = refs_by_asset.get(asset_id, [])
            if len(matches) != 1:
                c.add("component_relationship", f"asset needs exactly one prepared source reference: {asset_id}", "/source_references")
                continue
            ref = matches[0]; prepared_path = ref.get("path")
            expected_paths = [binding.get("prepared_path") for binding in bindings or []
                              if isinstance(binding, dict) and binding.get("asset_id") == asset_id]
            if expected_paths != [prepared_path]:
                c.add("component_relationship", f"prepared source path does not match binding: {asset_id}", "/source_references")
            actual = asset_checksums.get(asset_id)
            if actual and ref.get("checksum") != actual:
                c.add("asset_checksum_mismatch", f"prepared asset checksum mismatch: {asset_id}", "/source_references")

    interactions = value.get("interactions"); interaction_ids: set[str] = set()
    if not isinstance(interactions, list): c.add("invalid_type", "interactions must be an array", "/interactions")
    else:
        for index, interaction in enumerate(interactions):
            path = f"/interactions/{index}"
            if not c.closed(interaction, {"id", "event", "action", "target_id"}, path): continue
            interaction_id = c.identifier(interaction.get("id"), path + "/id")
            if interaction_id:
                if interaction_id in interaction_ids: c.add("duplicate_id", f"duplicate interaction id: {interaction_id}", path + "/id")
                interaction_ids.add(interaction_id)
            if interaction.get("event") not in EVENTS or interaction.get("action") not in ACTIONS:
                c.add("invalid_interaction", "unsupported interaction event or action", path)
            if interaction.get("target_id") not in component_ids: c.add("unknown_target", "interaction target does not exist", path + "/target_id")
    confidence = value.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        c.add("invalid_bounds", "confidence must be between zero and one", "/confidence")
    return c.errors


def atomic_create(path: Path, value: dict[str, Any], project_root: Path | None = None) -> None:
    absolute = path.absolute()
    if project_root is None:
        parts = absolute.parts; index = parts.index(".pixsembly"); project_root = Path(*parts[:index])
    root = project_root.resolve(); relative = absolute.relative_to(root)
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    descriptors: list[int] = []; temporary = f".{path.name}.{secrets.token_hex(12)}.tmp"; promoted: tuple[int, int] | None = None
    try:
        current = os.open(root, flags); descriptors.append(current)
        for part in relative.parts[:-1]:
            try: next_fd = os.open(part, flags, dir_fd=current)
            except FileNotFoundError:
                os.mkdir(part, dir_fd=current); next_fd = os.open(part, flags, dir_fd=current)
            except OSError as exc: raise ValidationError("output directory escapes project root") from exc
            descriptors.append(next_fd); current = next_fd
        try: existing = os.open(path.name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=current)
        except FileNotFoundError: pass
        else: os.close(existing); raise ValidationError(f"refusing to overwrite immutable validation report: {path}")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=current); identity = os.fstat(fd)
        expected = (identity.st_dev, identity.st_ino)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, sort_keys=True); handle.write("\n"); handle.flush(); os.fsync(handle.fileno())
        os.link(temporary, path.name, src_dir_fd=current, dst_dir_fd=current, follow_symlinks=False); promoted = expected
        published = os.stat(path.name, dir_fd=current, follow_symlinks=False)
        if (published.st_dev, published.st_ino) != expected: raise ValidationError("publication ownership conflict")
        os.unlink(temporary, dir_fd=current); os.fsync(current)
    except BaseException:
        if descriptors:
            if promoted is not None:
                try:
                    current = os.stat(path.name, dir_fd=descriptors[-1], follow_symlinks=False)
                    if (current.st_dev, current.st_ino) == promoted: os.unlink(path.name, dir_fd=descriptors[-1])
                except FileNotFoundError: pass
            try: os.unlink(temporary, dir_fd=descriptors[-1])
            except FileNotFoundError: pass
        raise
    finally:
        for descriptor in reversed(descriptors): os.close(descriptor)


def validate_ui_ir(project_root: Path, ui_ir_path: Path, screen_id: str) -> Path:
    root = project_root.expanduser().resolve()
    if not SAFE_ID.fullmatch(screen_id): raise ValidationError("screen id must be a stable lowercase id")
    source = confined_file(root, ui_ir_path); source_bytes = source.read_bytes(); source_checksum = sha256_bytes(source_bytes)
    try: value = json.loads(source_bytes)
    except json.JSONDecodeError as exc:
        errors = Collector(); errors.add("invalid_json", f"could not parse UI IR: {exc.msg}", "", retryable=False)
        report_errors = errors.errors
    else: report_errors = validate_document(value, root, screen_id)
    report = {"schema_version": "1.0", "screen_id": screen_id, "valid": not report_errors,
              "source_path": source.relative_to(root).as_posix(), "source_checksum": source_checksum, "errors": report_errors}
    destination = root / ".pixsembly/ui-ir/validation" / f"{screen_id}.json"; atomic_create(destination, report, root)
    if report["valid"]:
        manifest = {"schema_version": "1.0", "stage": "ui-ir", "status": "completed", "mode": "interactive",
            "revision": 1, "inputs": [], "outputs": [
                {"kind": "ui_ir", "status": "completed", "path": source.relative_to(root / ".pixsembly").as_posix(), "checksum": source_checksum},
                {"kind": "ui_ir_validation", "status": "completed", "path": destination.relative_to(root / ".pixsembly").as_posix(), "checksum": sha256_bytes(destination.read_bytes())}],
            "approval": {"required": False, "status": "not_required", "approved_by": None},
            "errors": [], "created_by": "validating-ui-ir"}
        manifest_path = root / ".pixsembly/ui-ir/manifest.json"
        atomic_create(manifest_path, manifest, root)
    return destination


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a persisted Pixsembly UI IR screen.")
    parser.add_argument("--project-root", required=True); parser.add_argument("--ui-ir", required=True); parser.add_argument("--screen-id", required=True)
    args = parser.parse_args(argv)
    try:
        destination = validate_ui_ir(Path(args.project_root), Path(args.ui_ir), args.screen_id)
        report = json.loads(destination.read_text(encoding="utf-8")); print(destination)
        return 0 if report["valid"] else 1
    except (ValidationError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr); return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
