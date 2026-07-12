#!/usr/bin/env python3
"""Validate and atomically persist framework-neutral Pixsembly UI IR."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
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
    expected_status = "completed" if stage == "design" else "awaiting_approval"
    if value.get("schema_version") != "1.0" or value.get("stage") != stage or value.get("status") != expected_status:
        raise UiIrError(f"{stage} manifest is not in its approved version 1.0 state")
    approval = value.get("approval")
    if not isinstance(approval, dict) or set(approval) != {"required", "status", "approved_by"}:
        raise UiIrError(f"{stage} manifest approval tuple is malformed")
    if approval.get("status") != "approved" or not isinstance(approval.get("approved_by"), str) or not approval["approved_by"]:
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
        if not isinstance(record, dict) or set(record) != {"path", "sha256"}:
            continue
        if pattern.fullmatch(str(record.get("path", ""))) and re.fullmatch(r"[0-9a-f]{64}", str(record.get("sha256", ""))):
            matches.append(record)
    if len(matches) != 1:
        raise UiIrError(f"confirmed mockup missing or duplicated: {screen_id}")
    record = matches[0]
    return {"path": record["path"], "checksum": "sha256:" + record["sha256"]}


def validate_component_tree(node: Any, ids: set[str], asset_components: dict[str, str],
                            breakpoint_ids: set[str]) -> None:
    if not isinstance(node, dict):
        raise UiIrError("component tree nodes must be objects")
    component_id = safe_id(node.get("id"), "component id")
    if component_id in ids:
        raise UiIrError(f"duplicate component id: {component_id}")
    ids.add(component_id)
    component_type = safe_id(node.get("type"), "component type")
    layout = node.get("layout")
    if layout is not None:
        if not isinstance(layout, dict) or layout.get("mode") not in LAYOUT_MODES:
            if isinstance(layout, dict) and isinstance(layout.get("mode"), str):
                raise UiIrError(f"unsupported layout mode: {layout['mode']}")
            raise UiIrError(f"component layout is malformed: {component_id}")
        if layout["mode"] == "absolute" and component_type not in LAYER_TYPES:
            raise UiIrError(f"absolute layout requires a layered component: {component_id}")
    if "responsive" in node:
        if not isinstance(node["responsive"], list):
            raise UiIrError(f"responsive rules must be an array: {component_id}")
        for rule in node["responsive"]:
            if not isinstance(rule, dict) or set(rule) != {"breakpoint", "changes"} or not isinstance(rule.get("changes"), dict) or not rule["changes"]:
                raise UiIrError(f"responsive rule is malformed: {component_id}")
            if rule.get("breakpoint") not in breakpoint_ids:
                raise UiIrError(f"unknown responsive breakpoint: {rule.get('breakpoint')}")
    if "asset_id" in node:
        asset_id = safe_id(node["asset_id"], "component asset id")
        asset_components[component_id] = asset_id
    children = node.get("children", [])
    if not isinstance(children, list):
        raise UiIrError(f"component children must be an array: {component_id}")
    for child in children:
        validate_component_tree(child, ids, asset_components, breakpoint_ids)


def validate_candidate(candidate: dict[str, Any], screen_id: str, mockup: dict[str, str],
                       confirmed: set[str], prepared: dict[str, dict[str, str]]) -> dict[str, Any]:
    if set(candidate) != CANDIDATE_FIELDS:
        raise UiIrError("unsupported candidate fields or missing required fields")
    if not isinstance(candidate.get("screen"), dict) or candidate["screen"].get("id") != screen_id:
        raise UiIrError("candidate screen id does not match requested screen")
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
    missing_tokens = required_tokens.difference(candidate["design_tokens"])
    if missing_tokens:
        raise UiIrError(f"design tokens missing: {', '.join(sorted(missing_tokens))}")
    if any(not isinstance(candidate["design_tokens"][key], dict) or not candidate["design_tokens"][key] for key in required_tokens):
        raise UiIrError("design token groups must be non-empty objects")
    if not candidate["breakpoints"]:
        raise UiIrError("breakpoints must be non-empty")
    breakpoint_ids = set()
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
        breakpoint_ids.add(breakpoint_id)
    component_ids: set[str] = set()
    asset_components: dict[str, str] = {}
    validate_component_tree(candidate["component_tree"], component_ids, asset_components, breakpoint_ids)
    bound_assets: set[str] = set()
    bound_components: set[str] = set()
    for binding in candidate["asset_bindings"]:
        if not isinstance(binding, dict):
            raise UiIrError("asset binding must be an object")
        asset_id = safe_id(binding.get("asset_id"), "binding asset id")
        component_id = safe_id(binding.get("component_id"), "binding component id")
        if asset_id not in confirmed:
            raise UiIrError(f"asset is not confirmed in plan: {asset_id}")
        if asset_id not in prepared:
            raise UiIrError(f"asset has no prepared artifact: {asset_id}")
        if binding.get("prepared_path") != prepared[asset_id]["path"]:
            raise UiIrError(f"prepared path does not match manifest: {asset_id}")
        if component_id not in component_ids or asset_components.get(component_id) != asset_id:
            raise UiIrError(f"asset binding does not match component tree: {asset_id}")
        if asset_id in bound_assets or component_id in bound_components:
            raise UiIrError("asset bindings must be one-to-one")
        bound_assets.add(asset_id)
        bound_components.add(component_id)
    if set(asset_components.values()) != bound_assets:
        raise UiIrError("every component asset must have one prepared binding")
    evidence = candidate["source_references"]
    mockup_matches = [item for item in evidence if isinstance(item, dict) and item.get("kind") == "confirmed_mockup"]
    if len(mockup_matches) != 1 or mockup_matches[0].get("path") != mockup["path"] or mockup_matches[0].get("checksum") != mockup["checksum"]:
        raise UiIrError("source evidence does not match confirmed mockup")
    for asset_id in bound_assets:
        matches = [item for item in evidence if isinstance(item, dict) and item.get("kind") == "prepared_asset" and item.get("asset_id") == asset_id]
        if len(matches) != 1 or matches[0].get("path") != prepared[asset_id]["path"] or matches[0].get("checksum") != prepared[asset_id]["checksum"]:
            raise UiIrError(f"source evidence does not match prepared asset: {asset_id}")
    return {"schema_version": "1.0", **candidate}


def atomic_create(path: Path, value: dict[str, Any]) -> None:
    project_root = path.parents[3].resolve()
    current = project_root
    for part in (".pixsembly", "ui-ir", "screens"):
        current = current / part
        if current.exists() or current.is_symlink():
            if current.is_symlink() or not current.is_dir() or current.resolve() != current:
                raise UiIrError("output directory escapes project root")
        else:
            current.mkdir()
    if path.exists():
        raise UiIrError(f"refusing to overwrite immutable UI IR: {path}")
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
        temporary.unlink()
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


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
