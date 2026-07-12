#!/usr/bin/env python3
"""Validate and atomically persist framework-neutral Pixsembly UI IR."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import secrets
from pathlib import Path
from typing import Any


SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
CHECKSUM = re.compile(r"^sha256:[0-9a-f]{64}$")
CANDIDATE_FIELDS = {
    "project", "screen", "viewport", "breakpoints", "design_tokens", "component_tree",
    "asset_bindings", "interactions", "confidence", "source_references",
}
MANIFEST_FIELDS = {
    "schema_version", "stage", "status", "mode", "revision", "inputs", "outputs",
    "approval", "errors", "created_by",
}
LAYER_TYPES = {"asset", "decorative", "layer", "overlay"}
LAYOUT_MODES = {"flow", "grid", "flex", "absolute"}
NODE_FIELDS = {"id", "type", "layer", "layout", "responsive", "children", "text", "asset_id"}
LAYOUT_FIELDS = {"mode", "direction", "columns", "anchor", "gap", "padding"}
CHANGE_FIELDS = {"mode", "direction", "columns", "anchor", "gap", "padding"}
EVENTS = {"click", "submit", "change", "hover", "focus"}
ACTIONS = {"navigate", "toggle", "open", "close", "submit", "select"}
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


class UiIrError(RuntimeError):
    pass


def read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UiIrError(f"could not read JSON object: {path}") from exc
    if not isinstance(value, dict):
        raise UiIrError(f"expected JSON object: {path}")
    return value


def confined_file(root: Path, path: Path, label: str) -> Path:
    root = root.expanduser().resolve()
    resolved = path.expanduser().resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise UiIrError(f"{label} must be inside project root") from exc
    if not resolved.is_file():
        raise UiIrError(f"{label} does not exist")
    return resolved


def safe_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise UiIrError(f"{label} must be a stable lowercase id")
    return value


def validate_approved_manifest(value: dict[str, Any], stage: str) -> None:
    if set(value) != MANIFEST_FIELDS:
        raise UiIrError(f"{stage} manifest does not match the upstream contract")
    if value.get("schema_version") != "1.0" or value.get("stage") != stage or value.get("status") != "completed":
        raise UiIrError(f"{stage} manifest is not in its approved version 1.0 state")
    approval = value.get("approval")
    if not isinstance(approval, dict) or set(approval) != {"required", "status", "approved_by"}:
        raise UiIrError(f"{stage} manifest approval tuple is malformed")
    if approval.get("required") is not True or approval.get("status") != "approved" or not isinstance(approval.get("approved_by"), str) or not approval["approved_by"]:
        raise UiIrError(f"{stage} manifest approval tuple must be required and approved")
    mode = value.get("mode")
    approver = approval["approved_by"]
    if mode not in {"interactive", "automatic"} or (mode == "automatic") != (approver == "automation"):
        raise UiIrError(f"{stage} manifest approval is not mode-matched")
    if mode == "interactive" and approver == "automation":
        raise UiIrError(f"{stage} manifest is not approved")
    if not isinstance(value.get("outputs"), list):
        raise UiIrError(f"{stage} manifest outputs must be an array")


def confirmed_assets(plan: dict[str, Any], screen_id: str) -> set[str]:
    required = {"schema_version", "stage", "status", "review_round", "project_name", "screens"}
    if set(plan) != required or plan.get("schema_version") != "1.0" or plan.get("stage") != "assets":
        raise UiIrError("asset plan does not match the upstream contract")
    if plan.get("status") != "awaiting_approval" or not isinstance(plan.get("screens"), list):
        raise UiIrError("asset plan is not in the persisted reviewed state")
    matches = [screen for screen in plan["screens"] if isinstance(screen, dict) and screen.get("id") == screen_id]
    if len(matches) != 1 or not isinstance(matches[0].get("assets"), list):
        raise UiIrError(f"asset plan screen missing or duplicated: {screen_id}")
    result: set[str] = set()
    for asset in matches[0]["assets"]:
        if not isinstance(asset, dict) or "id" not in asset or "status" not in asset:
            raise UiIrError("asset plan entry is malformed")
        asset_id = safe_id(asset["id"], "asset id")
        if asset.get("status") == "confirmed":
            if asset_id in result:
                raise UiIrError(f"confirmed asset is duplicated: {asset_id}")
            result.add(asset_id)
    return result


def prepared_assets(manifest: dict[str, Any], screen_id: str) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for record in manifest["outputs"]:
        if not isinstance(record, dict) or record.get("kind") != "prepared_asset" or record.get("status") != "completed":
            continue
        if record.get("screen_id") != screen_id:
            continue
        asset_id = safe_id(record.get("asset_id"), "prepared asset id")
        expected = f"assets/prepared/{screen_id}/{asset_id}.png"
        if record.get("path") != expected or not CHECKSUM.fullmatch(str(record.get("checksum", ""))):
            raise UiIrError(f"prepared asset record is malformed: {asset_id}")
        if asset_id in result:
            raise UiIrError(f"prepared asset is duplicated: {asset_id}")
        result[asset_id] = {"path": expected, "checksum": record["checksum"]}
    return result


def confirmed_mockup(manifest: dict[str, Any], screen_id: str) -> dict[str, str]:
    matches = []
    pattern = re.compile(rf"^design/mockups/{re.escape(screen_id)}/[1-9][0-9]*\.png$")
    for record in manifest["outputs"]:
        if not isinstance(record, dict):
            continue
        checksum = record.get("checksum") if record.get("kind") == "ui_mockup" else record.get("sha256")
        checksum = "sha256:" + checksum if isinstance(checksum, str) and re.fullmatch(r"[0-9a-f]{64}", checksum) else checksum
        if pattern.fullmatch(str(record.get("path", ""))) and CHECKSUM.fullmatch(str(checksum)):
            matches.append({"path": record["path"], "checksum": checksum})
    matches = list({(item["path"], item["checksum"]): item for item in matches}.values())
    if len(matches) != 1:
        raise UiIrError(f"confirmed mockup missing or duplicated: {screen_id}")
    record = matches[0]
    return record


def reject_reserved(value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = str(key).lower().replace("-", "_")
            if normalized in FORBIDDEN_FIELDS or any(pattern.fullmatch(normalized) for pattern in FORBIDDEN_FIELD_PATTERNS):
                raise UiIrError(f"reserved field is forbidden: {key}")
            reject_reserved(child)
    elif isinstance(value, list):
        for child in value:
            reject_reserved(child)
    elif isinstance(value, str) and any(pattern.search(value) for pattern in PAYLOAD_MARKERS):
        raise UiIrError("forbidden stage or code payload in UI IR")


def number(value: Any, label: str, *, positive: bool = False) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < (1 if positive else 0):
        raise UiIrError(f"{label} must be a normalized number")


def validate_layout(layout: Any, component_id: str, component_type: str, layered: bool,
                    *, responsive: bool = False) -> None:
    label = "responsive changes" if responsive else "component layout"
    allowed = CHANGE_FIELDS if responsive else LAYOUT_FIELDS
    if not isinstance(layout, dict) or not layout or not set(layout).issubset(allowed):
        raise UiIrError(f"{label} is malformed: {component_id}")
    if not responsive and "mode" not in layout:
        raise UiIrError(f"component layout is malformed: {component_id}")
    mode = layout.get("mode")
    if mode is not None and mode not in LAYOUT_MODES:
        raise UiIrError(f"unsupported layout mode: {mode}")
    if mode == "absolute" and component_type not in LAYER_TYPES and not layered:
        raise UiIrError(f"absolute layout requires a layered component: {component_id}")
    if mode == "absolute" and not isinstance(layout.get("anchor"), str):
        raise UiIrError(f"absolute layout requires an anchor: {component_id}")
    if "direction" in layout and layout["direction"] not in {"row", "column"}:
        raise UiIrError(f"layout direction is malformed: {component_id}")
    if "columns" in layout and (isinstance(layout["columns"], bool) or not isinstance(layout["columns"], int) or layout["columns"] < 1):
        raise UiIrError(f"layout columns are malformed: {component_id}")
    for key in ("gap", "padding"):
        if key in layout:
            number(layout[key], f"layout {key}")


def validate_component_tree(node: Any, ids: set[str], asset_components: dict[str, str],
                            breakpoint_ids: set[str], evidence_layers: set[str]) -> None:
    if not isinstance(node, dict):
        raise UiIrError("component tree nodes must be objects")
    if not {"id", "type"}.issubset(node) or not set(node).issubset(NODE_FIELDS):
        raise UiIrError("unsupported component fields")
    component_id = safe_id(node.get("id"), "component id")
    if component_id in ids:
        raise UiIrError(f"duplicate component id: {component_id}")
    ids.add(component_id)
    component_type = safe_id(node.get("type"), "component type")
    layered = node.get("layer", False)
    if "layer" in node and not isinstance(layered, bool):
        raise UiIrError("layer must be a boolean")
    if layered:
        evidence_layers.add(component_id)
    if "text" in node and (not isinstance(node["text"], str) or not node["text"].strip()):
        raise UiIrError(f"component text is malformed: {component_id}")
    layout = node.get("layout")
    if layout is not None:
        validate_layout(layout, component_id, component_type, layered)
    if "responsive" in node:
        if not isinstance(node["responsive"], list):
            raise UiIrError(f"responsive rules must be an array: {component_id}")
        for rule in node["responsive"]:
            if not isinstance(rule, dict) or set(rule) != {"breakpoint", "changes"} or not isinstance(rule.get("changes"), dict) or not rule["changes"]:
                raise UiIrError(f"responsive rule is malformed: {component_id}")
            if rule.get("breakpoint") not in breakpoint_ids:
                raise UiIrError(f"unknown responsive breakpoint: {rule.get('breakpoint')}")
            validate_layout(rule["changes"], component_id, component_type, layered, responsive=True)
    if "asset_id" in node:
        asset_id = safe_id(node["asset_id"], "component asset id")
        asset_components[component_id] = asset_id
    children = node.get("children", [])
    if not isinstance(children, list):
        raise UiIrError(f"component children must be an array: {component_id}")
    for child in children:
        validate_component_tree(child, ids, asset_components, breakpoint_ids, evidence_layers)


def validate_candidate(candidate: dict[str, Any], screen_id: str, mockup: dict[str, str],
                       confirmed: set[str], prepared: dict[str, dict[str, str]]) -> dict[str, Any]:
    reject_reserved(candidate)
    if set(candidate) != CANDIDATE_FIELDS:
        raise UiIrError("unsupported candidate fields or missing required fields")
    if not isinstance(candidate.get("project"), dict) or set(candidate["project"]) != {"id", "name"}:
        raise UiIrError("project must contain only id and name")
    safe_id(candidate["project"].get("id"), "project id")
    if not isinstance(candidate["project"].get("name"), str) or not candidate["project"]["name"].strip():
        raise UiIrError("project name must be non-empty text")
    if not isinstance(candidate.get("screen"), dict) or set(candidate["screen"]) != {"id", "name"} or candidate["screen"].get("id") != screen_id:
        raise UiIrError("candidate screen id does not match requested screen")
    safe_id(candidate["screen"].get("id"), "screen id")
    if not isinstance(candidate["screen"].get("name"), str) or not candidate["screen"]["name"].strip():
        raise UiIrError("screen name must be non-empty text")
    for field in ("project", "viewport", "design_tokens", "component_tree"):
        if not isinstance(candidate.get(field), dict) or not candidate[field]:
            raise UiIrError(f"candidate {field} must be a non-empty object")
    for field in ("breakpoints", "asset_bindings", "interactions", "source_references"):
        if not isinstance(candidate.get(field), list):
            raise UiIrError(f"candidate {field} must be an array")
    confidence = candidate.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        raise UiIrError("candidate confidence must be between zero and one")
    viewport = candidate["viewport"]
    if set(viewport) != {"width", "height", "unit"}:
        raise UiIrError("viewport must contain only width, height, and unit")
    if viewport["unit"] != "px" or any(isinstance(viewport[key], bool) or not isinstance(viewport[key], int) or viewport[key] < 1 for key in ("width", "height")):
        raise UiIrError("viewport dimensions must be positive integer pixels")
    required_tokens = {"colors", "spacing", "typography", "radii"}
    if set(candidate["design_tokens"]) != required_tokens:
        raise UiIrError("design tokens must contain exactly colors, spacing, typography, and radii")
    missing_tokens = required_tokens.difference(candidate["design_tokens"])
    if missing_tokens:
        raise UiIrError(f"design tokens missing: {', '.join(sorted(missing_tokens))}")
    if any(not isinstance(candidate["design_tokens"][key], dict) or not candidate["design_tokens"][key] for key in required_tokens):
        raise UiIrError("design token groups must be non-empty objects")
    for group, values in candidate["design_tokens"].items():
        for token_id, token_value in values.items():
            safe_id(token_id, "token id")
            if group == "colors":
                if not isinstance(token_value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", token_value):
                    raise UiIrError(f"color token is malformed: {token_id}")
            elif group in {"spacing", "radii"}:
                number(token_value, f"{group[:-1] if group.endswith('s') else group} token {token_id}")
            else:
                if not isinstance(token_value, dict) or set(token_value) != {"family", "size", "weight"}:
                    raise UiIrError(f"typography token is malformed: {token_id}")
                if not isinstance(token_value["family"], str) or not token_value["family"].strip():
                    raise UiIrError(f"typography token is malformed: {token_id}")
                number(token_value["size"], f"typography token {token_id} size", positive=True)
                if isinstance(token_value["weight"], bool) or not isinstance(token_value["weight"], int) or not 1 <= token_value["weight"] <= 1000:
                    raise UiIrError(f"typography token is malformed: {token_id}")
    if not candidate["breakpoints"]:
        raise UiIrError("breakpoints must be non-empty")
    breakpoint_ids = set()
    previous_end = -1
    for breakpoint in candidate["breakpoints"]:
        if not isinstance(breakpoint, dict):
            raise UiIrError("breakpoint must be an object")
        breakpoint_id = safe_id(breakpoint.get("id"), "breakpoint id")
        if breakpoint_id in breakpoint_ids:
            raise UiIrError(f"duplicate breakpoint id: {breakpoint_id}")
        if not set(breakpoint).issubset({"id", "min_width", "max_width"}) or len(breakpoint) < 2:
            raise UiIrError(f"breakpoint constraints are malformed: {breakpoint_id}")
        for key in ("min_width", "max_width"):
            if key in breakpoint and (isinstance(breakpoint[key], bool) or not isinstance(breakpoint[key], int) or breakpoint[key] < 0):
                raise UiIrError(f"breakpoint constraints are malformed: {breakpoint_id}")
        if "min_width" in breakpoint and "max_width" in breakpoint and breakpoint["min_width"] > breakpoint["max_width"]:
            raise UiIrError(f"breakpoint constraints are malformed: {breakpoint_id}")
        start = breakpoint.get("min_width", 0)
        end = breakpoint.get("max_width", viewport["width"])
        if end > viewport["width"]:
            raise UiIrError(f"breakpoint exceeds viewport: {breakpoint_id}")
        if start <= previous_end:
            raise UiIrError(f"breakpoints overlap or are out of order: {breakpoint_id}")
        previous_end = end
        breakpoint_ids.add(breakpoint_id)
    component_ids: set[str] = set()
    asset_components: dict[str, str] = {}
    evidence_layers: set[str] = set()
    validate_component_tree(candidate["component_tree"], component_ids, asset_components, breakpoint_ids, evidence_layers)
    bound_assets: set[str] = set()
    bound_components: set[str] = set()
    for binding in candidate["asset_bindings"]:
        if not isinstance(binding, dict):
            raise UiIrError("asset binding must be an object")
        if set(binding) != {"asset_id", "component_id", "prepared_path", "fit", "alt"}:
            raise UiIrError("unsupported asset binding fields")
        asset_id = safe_id(binding.get("asset_id"), "binding asset id")
        component_id = safe_id(binding.get("component_id"), "binding component id")
        if asset_id not in confirmed:
            raise UiIrError(f"asset is not confirmed in plan: {asset_id}")
        if asset_id not in prepared:
            raise UiIrError(f"asset has no prepared artifact: {asset_id}")
        if binding.get("prepared_path") != prepared[asset_id]["path"]:
            raise UiIrError(f"prepared path does not match manifest: {asset_id}")
        if binding.get("fit") not in {"contain", "cover", "fill", "none"} or not isinstance(binding.get("alt"), str):
            raise UiIrError(f"asset binding presentation is malformed: {asset_id}")
        if component_id not in component_ids or asset_components.get(component_id) != asset_id:
            raise UiIrError(f"asset binding does not match component tree: {asset_id}")
        if asset_id in bound_assets or component_id in bound_components:
            raise UiIrError("asset bindings must be one-to-one")
        bound_assets.add(asset_id)
        bound_components.add(component_id)
    if set(asset_components.values()) != bound_assets:
        raise UiIrError("every component asset must have one prepared binding")
    for component_id in evidence_layers:
        if component_id not in bound_components:
            raise UiIrError(f"layer true requires bound source evidence: {component_id}")
    evidence = candidate["source_references"]
    evidence_ids: set[str] = set()
    for item in evidence:
        if not isinstance(item, dict):
            raise UiIrError("source reference must be an object")
        reference_id = safe_id(item.get("id"), "source reference id")
        if reference_id in evidence_ids:
            raise UiIrError(f"duplicate source reference id: {reference_id}")
        evidence_ids.add(reference_id)
        expected_fields = ({"id", "kind", "path", "checksum"} if item.get("kind") == "confirmed_mockup"
                           else {"id", "kind", "asset_id", "path", "checksum"})
        if item.get("kind") not in {"confirmed_mockup", "prepared_asset"} or set(item) != expected_fields:
            raise UiIrError("unsupported source reference fields")
        if not CHECKSUM.fullmatch(str(item.get("checksum", ""))):
            raise UiIrError(f"source reference checksum is malformed: {reference_id}")
    prepared_evidence = [item for item in evidence if item.get("kind") == "prepared_asset"]
    prepared_evidence_ids = [item.get("asset_id") for item in prepared_evidence]
    if len(prepared_evidence_ids) != len(bound_assets) or set(prepared_evidence_ids) != bound_assets:
        raise UiIrError("prepared evidence ids must exactly match bound assets")
    mockup_matches = [item for item in evidence if isinstance(item, dict) and item.get("kind") == "confirmed_mockup"]
    if len(mockup_matches) != 1 or mockup_matches[0].get("path") != mockup["path"] or mockup_matches[0].get("checksum") != mockup["checksum"]:
        raise UiIrError("source evidence does not match confirmed mockup")
    for asset_id in bound_assets:
        matches = [item for item in evidence if isinstance(item, dict) and item.get("kind") == "prepared_asset" and item.get("asset_id") == asset_id]
        if len(matches) != 1 or matches[0].get("path") != prepared[asset_id]["path"] or matches[0].get("checksum") != prepared[asset_id]["checksum"]:
            raise UiIrError(f"source evidence does not match prepared asset: {asset_id}")
    interaction_ids: set[str] = set()
    for interaction in candidate["interactions"]:
        if not isinstance(interaction, dict) or set(interaction) != {"id", "event", "action", "target_id"}:
            raise UiIrError("interaction fields are malformed")
        interaction_id = safe_id(interaction.get("id"), "interaction id")
        if interaction_id in interaction_ids:
            raise UiIrError(f"duplicate interaction id: {interaction_id}")
        interaction_ids.add(interaction_id)
        if interaction.get("event") not in EVENTS:
            raise UiIrError(f"unsupported interaction event: {interaction.get('event')}")
        if interaction.get("action") not in ACTIONS:
            raise UiIrError(f"unsupported interaction action: {interaction.get('action')}")
        if interaction.get("target_id") not in component_ids:
            raise UiIrError(f"unknown interaction target: {interaction.get('target_id')}")
    return {"schema_version": "1.0", **candidate}


def atomic_create(path: Path, value: dict[str, Any]) -> None:
    project_root = path.parents[3].resolve()
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    descriptors: list[int] = []
    temporary_name = f".{path.name}.{secrets.token_hex(12)}.tmp"
    promoted_identity: tuple[int, int] | None = None
    try:
        current_fd = os.open(project_root, flags)
        descriptors.append(current_fd)
        for part in (".pixsembly", "ui-ir", "screens"):
            try:
                next_fd = os.open(part, flags, dir_fd=current_fd)
            except FileNotFoundError:
                os.mkdir(part, dir_fd=current_fd)
                next_fd = os.open(part, flags, dir_fd=current_fd)
            except OSError as exc:
                raise UiIrError("output directory escapes project root") from exc
            descriptors.append(next_fd)
            current_fd = next_fd
        try:
            existing = os.open(path.name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=current_fd)
        except FileNotFoundError:
            pass
        else:
            os.close(existing)
            raise UiIrError(f"refusing to overwrite immutable UI IR: {path}")
        descriptor = os.open(temporary_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=current_fd)
        temporary_stat = os.fstat(descriptor)
        expected_identity = (temporary_stat.st_dev, temporary_stat.st_ino)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary_name, path.name, src_dir_fd=current_fd, dst_dir_fd=current_fd, follow_symlinks=False)
        promoted_identity = expected_identity
        promoted_stat = os.stat(path.name, dir_fd=current_fd, follow_symlinks=False)
        if (promoted_stat.st_dev, promoted_stat.st_ino) != expected_identity:
            raise UiIrError("publication ownership conflict")
        os.unlink(temporary_name, dir_fd=current_fd)
        os.fsync(current_fd)
    except BaseException:
        if descriptors:
            if promoted_identity is not None:
                try:
                    current_stat = os.stat(path.name, dir_fd=descriptors[-1], follow_symlinks=False)
                    if (current_stat.st_dev, current_stat.st_ino) == promoted_identity:
                        os.unlink(path.name, dir_fd=descriptors[-1])
                except FileNotFoundError:
                    pass
            try:
                os.unlink(temporary_name, dir_fd=descriptors[-1])
            except FileNotFoundError:
                pass
        raise
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def write_ui_ir(project_root: Path, candidate_path: Path, design_manifest_path: Path,
                asset_plan_path: Path, assets_manifest_path: Path, screen_id: str) -> Path:
    root = project_root.expanduser().resolve()
    safe_id(screen_id, "screen id")
    candidate_path = confined_file(root, candidate_path, "candidate")
    design_manifest_path = confined_file(root, design_manifest_path, "design manifest")
    asset_plan_path = confined_file(root, asset_plan_path, "asset plan")
    assets_manifest_path = confined_file(root, assets_manifest_path, "assets manifest")
    design_manifest = read_object(design_manifest_path)
    assets_manifest = read_object(assets_manifest_path)
    validate_approved_manifest(design_manifest, "design")
    validate_approved_manifest(assets_manifest, "assets")
    mockup = confirmed_mockup(design_manifest, screen_id)
    confirmed = confirmed_assets(read_object(asset_plan_path), screen_id)
    prepared = prepared_assets(assets_manifest, screen_id)
    value = validate_candidate(read_object(candidate_path), screen_id, mockup, confirmed, prepared)
    destination = root / ".pixsembly/ui-ir/screens" / f"{screen_id}.json"
    atomic_create(destination, value)
    return destination


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Write a validated framework-neutral Pixsembly UI IR screen.")
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--design-manifest", default=".pixsembly/design/manifest.json")
    parser.add_argument("--asset-plan", default=".pixsembly/assets/assets-plan.json")
    parser.add_argument("--assets-manifest", default=".pixsembly/assets/manifest.json")
    parser.add_argument("--screen-id", required=True)
    return parser


def cli_main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.project_root).expanduser().resolve()
    try:
        destination = write_ui_ir(root, Path(args.candidate), root / args.design_manifest,
                                  root / args.asset_plan, root / args.assets_manifest, args.screen_id)
        print(destination)
        return 0
    except (UiIrError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
