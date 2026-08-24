#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

DEFAULT_KEY_COLORS = ["#00ff00", "#ff00ff", "#000000", "#0000ff", "#ffff00"]
REVIEW_MUTABLE_STATUSES = {"proposed", "needs_review", "confirmed", "rejected"}
CROP_REF_STATUSES = {"confirmed", "prompt_ready", "generated_raw", "post_processed", "generated"}
VALID_STATUSES = {
    "proposed",
    "needs_review",
    "rejected",
    "confirmed",
    "prompt_ready",
    "generating",
    "generated_raw",
    "post_processed",
    "generated",
    "failed",
}
SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
HANDOFF_FIELDS = {
    "entity_id",
    "source_page",
    "reference_canvas",
    "anchor",
    "size",
    "rotation",
    "scale",
    "z_layer",
    "asset_key",
    "data_binding",
    "hit_area",
    "focus_behavior",
    "route_behavior",
    "states",
    "state_materials",
    "animation",
    "frame_sequence",
    "three_views",
    "rive",
    "lottie",
    "model_spec",
    "asset_contract",
    "dynamic",
}


class PixsemblyError(RuntimeError):
    pass


@dataclass(frozen=True)
class WorkspacePaths:
    project_root: Path
    pixsembly_dir: Path
    project_json: Path
    assets_dir: Path
    assets_plan: Path
    assets_review: Path
    refs_dir: Path
    prompts_dir: Path
    generated_dir: Path
    reports_dir: Path
    summary: Path


def default_paths(project_root: Path) -> WorkspacePaths:
    root = project_root.resolve()
    pixsembly = root / ".pixsembly"
    assets = pixsembly / "assets"
    return WorkspacePaths(
        project_root=root,
        pixsembly_dir=pixsembly,
        project_json=pixsembly / "project.json",
        assets_dir=assets,
        assets_plan=assets / "assets-plan.json",
        assets_review=assets / "assets-review.md",
        refs_dir=assets / "refs",
        prompts_dir=assets / "asset-prompts",
        generated_dir=assets / "generated",
        reports_dir=assets / "reports",
        summary=assets / "reports" / "assets-summary.md",
    )


def ensure_workspace(paths: WorkspacePaths) -> None:
    for directory in (
        paths.pixsembly_dir,
        paths.assets_dir,
        paths.refs_dir,
        paths.prompts_dir,
        paths.generated_dir,
        paths.reports_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def verify_generated_asset(path: Path, asset: dict[str, Any]) -> dict[str, Any]:
    """Validate the generated PNG before marking the asset complete."""

    if path.is_symlink() or not path.is_file():
        raise PixsemblyError(f"generated asset is missing: {path}")
    try:
        with Image.open(path) as image:
            image.load()
            width, height = image.size
            mode = image.mode
            has_alpha = mode in {"RGBA", "LA"} or "transparency" in image.info
            if width <= 0 or height <= 0 or image.format != "PNG":
                raise PixsemblyError(f"generated asset is not a valid PNG: {path}")
            if asset["background_strategy"].get("needs_transparency") and not has_alpha:
                raise PixsemblyError(f"generated transparent asset has no alpha channel: {path}")
            state_sizes = {
                (state["frame_size"]["width"], state["frame_size"]["height"])
                for state in asset.get("states", [])
                if isinstance(state, dict) and isinstance(state.get("frame_size"), dict)
            }
            if state_sizes and (width, height) not in state_sizes:
                raise PixsemblyError(f"generated asset dimensions do not match the state frame_size: {path}")
    except PixsemblyError:
        raise
    except Exception as exc:
        raise PixsemblyError(f"unable to validate generated asset: {path}") from exc
    return {
        "path": str(path),
        "sha256": sha256_file(path),
        "width": width,
        "height": height,
        "mode": mode,
        "has_alpha": has_alpha,
    }


def image_metadata(path: Path) -> dict[str, Any]:
    source = path.expanduser().resolve()
    if not source.is_file():
        raise PixsemblyError(f"source image not found: {path}")
    try:
        with Image.open(source) as img:
            width, height = img.size
    except Exception as exc:
        raise PixsemblyError(f"unable to read image dimensions: {path}") from exc
    return {
        "id": source.stem.replace(" ", "-").lower(),
        "source_image": str(source),
        "width": width,
        "height": height,
        "checksum": sha256_file(source),
    }


def validate_source_bbox(bbox: dict[str, Any], *, canvas_width: int, canvas_height: int) -> None:
    required = ("x", "y", "width", "height")
    missing = [key for key in required if key not in bbox]
    if missing:
        raise PixsemblyError(f"source_bbox missing fields: {', '.join(missing)}")
    invalid = [key for key in required if not isinstance(bbox[key], int) or isinstance(bbox[key], bool)]
    if invalid:
        raise PixsemblyError(f"source_bbox fields must be integers: {', '.join(invalid)}")
    x = bbox["x"]
    y = bbox["y"]
    width = bbox["width"]
    height = bbox["height"]
    if width < 2 or height < 2:
        raise PixsemblyError("source_bbox is too small")
    if x < 0 or y < 0 or x + width > canvas_width or y + height > canvas_height:
        raise PixsemblyError("source_bbox is outside canvas")


def build_empty_plan(*, project_name: str, screens: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "stage": "assets",
        "status": "draft",
        "review_round": 1,
        "project_name": project_name,
        "screens": [{**screen, "assets": list(screen.get("assets", []))} for screen in screens],
    }


def validate_safe_slug(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str) or not SAFE_SLUG_RE.fullmatch(value):
        raise PixsemblyError(f"{field_name} must start with an ASCII letter or digit and contain only ASCII letters, digits, underscores, or hyphens")
    return value


def validate_str(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise PixsemblyError(f"{field_name} must be a non-empty string")
    return value


def validate_int(value: Any, *, field_name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise PixsemblyError(f"{field_name} must be an integer")
    return value


def single_line_text(value: Any) -> str:
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())


def markdown_escape_text(value: Any) -> str:
    text = single_line_text(value)
    replacements = (
        ("\\", "\\\\"),
        ("`", "\\`"),
        ("[", "\\["),
        ("]", "\\]"),
        ("(", "\\("),
        (")", "\\)"),
        ("<", "\\<"),
        (">", "\\>"),
        ("!", "\\!"),
        ("#", "\\#"),
    )
    for old, new in replacements:
        text = text.replace(old, new)
    return text


def screen_by_id(plan: dict[str, Any], screen_id: str) -> dict[str, Any]:
    for screen in plan.get("screens", []):
        if screen.get("id") == screen_id:
            return screen
    raise PixsemblyError(f"unknown screen id: {screen_id}")


def find_asset(plan: dict[str, Any], asset_id: str) -> dict[str, Any]:
    for screen in plan.get("screens", []):
        for asset in screen.get("assets", []):
            if asset.get("id") == asset_id:
                return asset
    raise PixsemblyError(f"unknown asset id: {asset_id}")


def rel_asset_paths(screen_id: str, asset_id: str) -> dict[str, Any]:
    validate_safe_slug(screen_id, field_name="screen id")
    validate_safe_slug(asset_id, field_name="asset id")
    default_path = f"assets/generated/{screen_id}/{asset_id}.png"
    return {
        "storage": {
            "default_path": default_path,
            "raw_path": f"assets/generated/{screen_id}/raw/{asset_id}.png",
            "user_requested_path": "",
            "final_path": default_path,
            "copied_from_pixsembly": False,
        },
        "reference_crop": f"assets/refs/{screen_id}/{asset_id}-crop.png",
        "prompt_file": f"assets/asset-prompts/{screen_id}/{asset_id}.md",
    }


def normalize_background_strategy(raw_strategy: Any) -> dict[str, Any]:
    if raw_strategy is None:
        raw_strategy = {}
    if not isinstance(raw_strategy, dict):
        raise PixsemblyError("background_strategy must be a dict")
    needs_transparency = raw_strategy.get("needs_transparency", False)
    if not isinstance(needs_transparency, bool):
        raise PixsemblyError("background_strategy.needs_transparency must be a boolean")
    mode = raw_strategy.get("mode", "key_color" if needs_transparency else "opaque")
    color = str(raw_strategy.get("color", DEFAULT_KEY_COLORS[0])).lower()
    candidate_colors = raw_strategy.get("candidate_colors", DEFAULT_KEY_COLORS)
    rejected_colors = raw_strategy.get("rejected_colors", [])
    if not isinstance(candidate_colors, list):
        raise PixsemblyError("background_strategy.candidate_colors must be a list")
    if not isinstance(rejected_colors, list):
        raise PixsemblyError("background_strategy.rejected_colors must be a list")
    for index, rejected_color in enumerate(rejected_colors):
        if not isinstance(rejected_color, dict):
            raise PixsemblyError(f"background_strategy.rejected_colors[{index}] must be a dict")
    strategy = {
        "needs_transparency": needs_transparency,
        "mode": mode,
        "color": color,
        "candidate_colors": list(candidate_colors),
        "rejected_colors": list(rejected_colors),
        "reason": raw_strategy.get("reason", "Imported candidate did not include a background strategy reason."),
    }
    validate_background_strategy(strategy)
    return strategy


def normalize_source_bbox(raw_bbox: Any) -> dict[str, Any] | None:
    if raw_bbox is None:
        return None
    if not isinstance(raw_bbox, dict):
        raise PixsemblyError("source_bbox must be a dict")
    bbox = dict(raw_bbox)
    bbox.setdefault("purpose", "reference_crop_and_reconstruction_hint")
    return bbox


def normalize_asset(raw: dict[str, Any], *, screen: dict[str, Any], review_round: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PixsemblyError("candidate asset must be a dict")
    screen_id = validate_safe_slug(screen["id"], field_name="screen id")
    asset_id = validate_safe_slug(raw.get("id"), field_name="asset id")
    paths = rel_asset_paths(screen_id, asset_id)
    asset = {
        "id": asset_id,
        "label": validate_str(raw.get("label"), field_name="asset.label"),
        "category": validate_str(raw.get("category"), field_name="asset.category"),
        "status": "proposed",
        "rationale": validate_str(raw.get("rationale"), field_name="asset.rationale"),
        "background_strategy": normalize_background_strategy(raw.get("background_strategy")),
        "storage": paths["storage"],
        "reference_crop": paths["reference_crop"],
        "prompt_file": paths["prompt_file"],
        "history": [{
            "round": review_round,
            "action": "proposed",
            "note": "Imported structured candidate.",
        }],
    }
    source_bbox = normalize_source_bbox(raw.get("source_bbox"))
    if source_bbox is not None:
        asset["source_bbox"] = source_bbox
    if "subject" in raw:
        asset["subject"] = raw["subject"]
    known_fields = {
        "id", "label", "category", "status", "rationale", "background_strategy",
        "source_bbox", "subject",
    } | HANDOFF_FIELDS
    unknown_fields = sorted(set(raw) - known_fields)
    if unknown_fields:
        raise PixsemblyError("unsupported candidate fields: " + ", ".join(unknown_fields))
    for field in sorted(HANDOFF_FIELDS):
        if field in raw:
            try:
                json.dumps(raw[field], ensure_ascii=False)
            except (TypeError, ValueError) as exc:
                raise PixsemblyError(f"asset.{field} must contain JSON data") from exc
            asset[field] = raw[field]
    validate_asset(asset, screen=screen)
    return asset


def validate_background_strategy(strategy: dict[str, Any]) -> None:
    if not isinstance(strategy, dict):
        raise PixsemblyError("background_strategy must be a dict")
    if "needs_transparency" not in strategy:
        raise PixsemblyError("background_strategy.needs_transparency is required")
    candidate_colors = strategy.get("candidate_colors", DEFAULT_KEY_COLORS)
    rejected_colors = strategy.get("rejected_colors", [])
    if not isinstance(candidate_colors, list):
        raise PixsemblyError("background_strategy.candidate_colors must be a list")
    for index, candidate_color in enumerate(candidate_colors):
        if not isinstance(candidate_color, str):
            raise PixsemblyError(f"background_strategy.candidate_colors[{index}] must be a string")
        if candidate_color.lower() not in DEFAULT_KEY_COLORS:
            raise PixsemblyError(f"unsupported candidate color: {candidate_color}")
    if not isinstance(rejected_colors, list):
        raise PixsemblyError("background_strategy.rejected_colors must be a list")
    for index, rejected_color in enumerate(rejected_colors):
        if not isinstance(rejected_color, dict):
            raise PixsemblyError(f"background_strategy.rejected_colors[{index}] must be a dict")
        if not isinstance(rejected_color.get("color"), str):
            raise PixsemblyError(f"background_strategy.rejected_colors[{index}].color must be a string")
        if rejected_color["color"].lower() not in DEFAULT_KEY_COLORS:
            raise PixsemblyError(f"unsupported rejected color: {rejected_color['color']}")
        if not isinstance(rejected_color.get("reason"), str):
            raise PixsemblyError(f"background_strategy.rejected_colors[{index}].reason must be a string")
    needs_transparency = strategy["needs_transparency"]
    if not isinstance(needs_transparency, bool):
        raise PixsemblyError("background_strategy.needs_transparency must be a boolean")
    if needs_transparency is True:
        if strategy.get("mode") != "key_color":
            raise PixsemblyError("transparent assets must use key_color mode")
        color = str(strategy.get("color", "")).lower()
        if color == "#ffffff":
            raise PixsemblyError("#ffffff is not allowed as a default key color")
        if color not in DEFAULT_KEY_COLORS:
            raise PixsemblyError(f"unsupported key color: {color}")
    else:
        if strategy.get("mode") != "opaque":
            raise PixsemblyError("opaque assets must use opaque mode")


def validate_storage_path_under(value: str, *, field_name: str, expected_prefix: tuple[str, ...]) -> None:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise PixsemblyError(f"asset.storage.{field_name} must be a safe relative path")
    if path.parts[:len(expected_prefix)] != expected_prefix or len(path.parts) <= len(expected_prefix):
        raise PixsemblyError(f"asset.storage.{field_name} must be under {'/'.join(expected_prefix)}/")


def validate_storage(storage: dict[str, Any], *, screen_id: str, project_root: Path | None = None) -> None:
    if not isinstance(storage, dict):
        raise PixsemblyError("asset.storage must be a dict")
    for field in ("default_path", "raw_path", "user_requested_path", "final_path"):
        if field not in storage:
            raise PixsemblyError(f"asset.storage missing field: {field}")
        if not isinstance(storage[field], str):
            raise PixsemblyError(f"asset.storage.{field} must be a string")
    if "copied_from_pixsembly" not in storage:
        raise PixsemblyError("asset.storage missing field: copied_from_pixsembly")
    if not isinstance(storage["copied_from_pixsembly"], bool):
        raise PixsemblyError("asset.storage.copied_from_pixsembly must be a boolean")
    generated_prefix = ("assets", "generated", screen_id)
    raw_prefix = ("assets", "generated", screen_id, "raw")
    validate_storage_path_under(storage["default_path"], field_name="default_path", expected_prefix=generated_prefix)
    validate_storage_path_under(storage["raw_path"], field_name="raw_path", expected_prefix=raw_prefix)
    user_requested_path = storage["user_requested_path"]
    final_path = storage["final_path"]
    if user_requested_path:
        try:
            validate_export_path(user_requested_path, project_root=project_root)
        except PixsemblyError as exc:
            raise PixsemblyError(f"asset.storage.user_requested_path is invalid: {exc}") from exc
        try:
            validate_export_path(final_path, project_root=project_root)
        except PixsemblyError as exc:
            raise PixsemblyError(f"asset.storage.final_path is invalid: {exc}") from exc
    else:
        validate_storage_path_under(final_path, field_name="final_path", expected_prefix=generated_prefix)


def validate_internal_asset_path(value: Any, *, field_name: str, expected_prefix: tuple[str, ...]) -> str:
    if not isinstance(value, str) or not value:
        raise PixsemblyError(f"asset.{field_name} must be a non-empty string")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise PixsemblyError(f"asset.{field_name} must be a safe .pixsembly-relative path")
    if path.parts[:len(expected_prefix)] != expected_prefix or len(path.parts) != len(expected_prefix) + 1:
        raise PixsemblyError(f"asset.{field_name} must be under {'/'.join(expected_prefix)}/")
    return value


def validate_asset(asset: dict[str, Any], *, screen: dict[str, Any], project_root: Path | None = None) -> None:
    if not isinstance(asset, dict):
        raise PixsemblyError("asset must be a dict")
    for field in ("id", "label", "category", "status", "rationale", "background_strategy", "storage", "reference_crop", "prompt_file"):
        if field not in asset:
            raise PixsemblyError(f"asset {asset.get('id', '<unknown>')} missing field: {field}")
    screen_id = validate_safe_slug(screen["id"], field_name="screen id")
    validate_safe_slug(asset["id"], field_name="asset id")
    validate_str(asset["label"], field_name="asset.label")
    validate_str(asset["category"], field_name="asset.category")
    validate_str(asset["status"], field_name="asset.status")
    validate_str(asset["rationale"], field_name="asset.rationale")
    validate_storage(asset["storage"], screen_id=screen_id, project_root=project_root)
    validate_internal_asset_path(asset["reference_crop"], field_name="reference_crop", expected_prefix=("assets", "refs", screen_id))
    validate_internal_asset_path(asset["prompt_file"], field_name="prompt_file", expected_prefix=("assets", "asset-prompts", screen_id))
    if asset["status"] not in VALID_STATUSES:
        raise PixsemblyError(f"invalid asset status: {asset['status']}")
    if "source_bbox" in asset:
        if not isinstance(asset["source_bbox"], dict):
            raise PixsemblyError("asset.source_bbox must be a dict")
        validate_source_bbox(asset["source_bbox"], canvas_width=screen["width"], canvas_height=screen["height"])
    validate_background_strategy(asset["background_strategy"])
    states = asset.get("states")
    if states is not None:
        if not isinstance(states, list) or not states:
            raise PixsemblyError("asset.states must be a non-empty list")
        state_ids: set[str] = set()
        frame_sizes: set[tuple[int, int]] = set()
        for index, state in enumerate(states):
            if not isinstance(state, dict):
                raise PixsemblyError(f"asset.states[{index}] must be a dict")
            state_id = state.get("state_id")
            if not isinstance(state_id, str) or not state_id:
                raise PixsemblyError(f"asset.states[{index}].state_id is required")
            if state_id in state_ids:
                raise PixsemblyError(f"asset.states contains duplicate state_id: {state_id}")
            state_ids.add(state_id)
            frame_size = state.get("frame_size")
            if frame_size is not None:
                if not isinstance(frame_size, dict) or not all(
                    isinstance(frame_size.get(field), int) and not isinstance(frame_size.get(field), bool) and frame_size[field] > 0
                    for field in ("width", "height")
                ):
                    raise PixsemblyError(f"asset.states[{index}].frame_size is invalid")
                frame_sizes.add((frame_size["width"], frame_size["height"]))
        if len(frame_sizes) > 1:
            raise PixsemblyError("asset states must use one frame_size")


def validate_plan(plan: dict[str, Any], *, project_root: Path | None = None) -> None:
    if not isinstance(plan, dict):
        raise PixsemblyError("plan must be a dict")
    if plan.get("stage") != "assets":
        raise PixsemblyError("plan.stage must be assets")
    if not isinstance(plan.get("screens"), list) or not plan["screens"]:
        raise PixsemblyError("plan.screens must be a non-empty list")
    screen_ids = set()
    plan_asset_ids = set()
    for screen in plan["screens"]:
        if not isinstance(screen, dict):
            raise PixsemblyError("screen must be a dict")
        for field in ("id", "source_image", "width", "height", "checksum", "assets"):
            if field not in screen:
                raise PixsemblyError(f"screen missing field: {field}")
        screen_id = validate_safe_slug(screen["id"], field_name="screen id")
        if screen_id in screen_ids:
            raise PixsemblyError(f"duplicate screen id: {screen_id}")
        screen_ids.add(screen_id)
        validate_str(screen["source_image"], field_name="screen.source_image")
        validate_int(screen["width"], field_name="screen.width")
        validate_int(screen["height"], field_name="screen.height")
        validate_str(screen["checksum"], field_name="screen.checksum")
        if not isinstance(screen["assets"], list):
            raise PixsemblyError("screen.assets must be a list")
        asset_ids = set()
        for asset in screen["assets"]:
            validate_asset(asset, screen=screen, project_root=project_root)
            asset_id = asset["id"]
            if asset_id in plan_asset_ids:
                raise PixsemblyError(f"duplicate asset id: {asset_id}")
            plan_asset_ids.add(asset_id)
            if asset_id in asset_ids:
                raise PixsemblyError(f"duplicate asset id in screen {screen_id}: {asset_id}")
            asset_ids.add(asset_id)


def parse_screen_arg(raw: str) -> tuple[str, Path]:
    if "=" not in raw:
        raise PixsemblyError("--screen must look like screen-id=/path/to/image.png")
    screen_id, path = raw.split("=", 1)
    screen_id = screen_id.strip()
    validate_safe_slug(screen_id, field_name="screen id")
    return screen_id, Path(path)


def parse_assignment(raw: str) -> tuple[str, str]:
    if "=" not in raw:
        raise PixsemblyError("assignment must look like asset-id=path")
    asset_id, value = raw.split("=", 1)
    asset_id = validate_safe_slug(asset_id.strip(), field_name="asset id")
    value = value.strip()
    if not value:
        raise PixsemblyError("assignment path must be a non-empty string")
    return asset_id, value


def resolve_export_target(path: str, *, project_root: Path) -> Path:
    candidate = Path(path)
    return candidate.resolve() if candidate.is_absolute() else (project_root / candidate).resolve()


def validate_export_path(path: str, *, project_root: Path | None = None) -> str:
    if not isinstance(path, str) or not path:
        raise PixsemblyError("export path must be a non-empty string")
    candidate = Path(path)
    if ".." in candidate.parts:
        raise PixsemblyError("export path cannot contain '..' segments")
    if candidate.is_absolute():
        if project_root is None:
            raise PixsemblyError("absolute export path requires project root validation")
        root = project_root.resolve()
        target = candidate.resolve()
        if root not in (target, *target.parents):
            raise PixsemblyError("absolute export path must resolve under project root")
        relative_parts = target.relative_to(root).parts
    else:
        relative_parts = candidate.parts
    if any(part.startswith(".") for part in relative_parts):
        raise PixsemblyError("export path cannot target hidden or internal project directories")
    return path


def validate_review_status(asset: dict[str, Any]) -> None:
    status = asset.get("status")
    if status not in REVIEW_MUTABLE_STATUSES:
        raise PixsemblyError(f"asset {asset.get('id', '<unknown>')} cannot be confirmed or rejected from status {status}")


def validate_export_status(asset: dict[str, Any]) -> None:
    status = asset.get("status")
    if status not in REVIEW_MUTABLE_STATUSES:
        raise PixsemblyError(f"asset {asset.get('id', '<unknown>')} cannot set export path from status {status}")


def abs_pixsembly_path(paths: WorkspacePaths, relative_path: str) -> Path:
    if not isinstance(relative_path, str) or not relative_path:
        raise PixsemblyError("pixsembly path must be a non-empty relative string")
    path = Path(relative_path)
    if path.is_absolute() or ".." in path.parts:
        raise PixsemblyError(f"unsafe .pixsembly-relative path: {relative_path}")
    target = (paths.pixsembly_dir / path).resolve()
    pixsembly_root = paths.pixsembly_dir.resolve()
    if pixsembly_root not in (target, *target.parents):
        raise PixsemblyError(f"unsafe .pixsembly-relative path: {relative_path}")
    return target


def verify_screen_source_image(screen: dict[str, Any]) -> Path:
    source = Path(screen["source_image"])
    if not source.is_file():
        raise PixsemblyError(f"source image not found: {source}")
    try:
        with Image.open(source) as img:
            width, height = img.size
    except Exception as exc:
        raise PixsemblyError(f"unable to read source image: {source}") from exc
    if width != screen["width"] or height != screen["height"]:
        raise PixsemblyError(f"source image dimensions changed: {source}")
    if sha256_file(source) != screen["checksum"]:
        raise PixsemblyError(f"source image checksum changed: {source}")
    return source


def crop_asset_reference(paths: WorkspacePaths, screen: dict[str, Any], asset: dict[str, Any]) -> Path:
    if "source_bbox" not in asset:
        raise PixsemblyError(f"asset has no source_bbox: {asset['id']}")
    source = verify_screen_source_image(screen)
    bbox = asset["source_bbox"]
    validate_source_bbox(bbox, canvas_width=screen["width"], canvas_height=screen["height"])
    target = abs_pixsembly_path(paths, asset["reference_crop"])
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with Image.open(source) as img:
            x = bbox["x"]
            y = bbox["y"]
            width = bbox["width"]
            height = bbox["height"]
            img.crop((x, y, x + width, y + height)).save(target)
    except Exception as exc:
        raise PixsemblyError(f"unable to crop reference for asset {asset['id']}: {exc}") from exc
    return target


def record_history(asset: dict[str, Any], *, round_number: int, action: str, note: str) -> None:
    history = asset.setdefault("history", [])
    if not isinstance(history, list):
        raise PixsemblyError("asset.history must be a list")
    history.append({
        "round": round_number,
        "action": action,
        "note": note,
    })


def render_review_markdown(plan: dict[str, Any]) -> str:
    lines = [
        "# Pixsembly Asset Review",
        "",
        f"Project: {markdown_escape_text(plan.get('project_name', ''))}",
        f"Status: {plan.get('status', '')}",
        f"Review round: {plan.get('review_round', '')}",
        "",
    ]
    for screen in plan.get("screens", []):
        lines.extend([
            f"## Screen: {screen['id']}",
            "",
            f"Source image: {markdown_escape_text(screen['source_image'])}",
            f"Canvas: {screen['width']} x {screen['height']}",
            "",
        ])
        assets = screen.get("assets", [])
        if not assets:
            lines.extend(["No proposed assets.", ""])
            continue
        for asset in assets:
            strategy = asset["background_strategy"]
            storage = asset["storage"]
            bbox = asset.get("source_bbox")
            label = markdown_escape_text(asset.get("label", ""))
            category = markdown_escape_text(asset["category"])
            rationale = markdown_escape_text(asset["rationale"])
            subject = markdown_escape_text(asset.get("subject", ""))
            if bbox:
                bounds = f"x={bbox['x']}, y={bbox['y']}, w={bbox['width']}, h={bbox['height']}"
            else:
                bounds = "none"
            lines.extend([
                f"### {asset['id']}",
                "",
                f"Label: {label}",
                f"Status: {asset['status']}",
                f"Category: {category}",
                f"Bounds: {bounds}",
                f"Transparency: {strategy['needs_transparency']}",
                f"Key color: {strategy.get('color', '')}",
                f"Storage: {markdown_escape_text(storage['final_path'])}",
                f"Raw storage: {markdown_escape_text(storage['raw_path'])}",
                f"Reference crop: {markdown_escape_text(asset.get('reference_crop', ''))}",
                f"Prompt file: {markdown_escape_text(asset.get('prompt_file', ''))}",
                f"Rationale: {rationale}",
            ])
            if subject:
                lines.append(f"Subject: {subject}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_user_review_list(assets: list[dict[str, Any]]) -> str:
    if not assets:
        return "No proposed assets for human review."
    lines = ["Proposed assets for human review:"]
    for index, asset in enumerate(assets, start=1):
        bbox = asset.get("source_bbox", {})
        if bbox:
            bounds = f"bbox x={bbox['x']}, y={bbox['y']}, w={bbox['width']}, h={bbox['height']}"
        else:
            bounds = "bbox none"
        strategy = asset["background_strategy"]
        transparency = "yes" if strategy["needs_transparency"] else "no"
        key_color = strategy.get("color") if strategy["needs_transparency"] else "none"
        label = single_line_text(asset.get("label", ""))
        category = single_line_text(asset.get("category", ""))
        rationale = single_line_text(asset.get("rationale", ""))
        lines.append(
            f"{index}. {asset['id']} - {label} "
            f"({category}; {bounds}; transparency {transparency}, key color {key_color})"
        )
        if rationale:
            lines.append(f"   Reason: {rationale}")
    return "\n".join(lines)


def render_prompt(asset: dict[str, Any]) -> str:
    strategy = asset["background_strategy"]
    label = single_line_text(asset.get("label", ""))
    category = single_line_text(asset["category"])
    rationale = single_line_text(asset["rationale"])
    subject = single_line_text(asset.get("subject", label))
    reason = single_line_text(strategy.get("reason", ""))
    lines = [
        f"# {asset['id']}",
        "",
        "## Goal",
        "",
        "Generate a standalone production image asset that matches the referenced UI asset.",
        "",
        "## Reference",
        "",
        f"- Reference crop: {single_line_text(asset.get('reference_crop', ''))}",
        f"- Source bbox purpose: {single_line_text(asset.get('source_bbox', {}).get('purpose', 'initial layout hint'))}",
        "",
        "## Subject",
        "",
        f"- Subject: {subject}",
        f"- Label: {label}",
        f"- Category: {category}",
        f"- Rationale: {rationale}",
        "",
        "## Background",
        "",
    ]
    if strategy["needs_transparency"]:
        key_color = str(strategy["color"]).lower()
        lines.extend([
            f"- Render the asset on a perfectly flat solid {key_color} background.",
            f"- Use one uniform {key_color} color with no shadows, gradients, texture, reflections, floor plane, or lighting variation.",
            f"- Do not use {key_color} anywhere in the subject.",
            "- Keep edges clean so the background can be removed for transparency after generation.",
            "- Do not add any white sticker outline, outer white border, halo, glow, matting fringe, or cutout rim around the subject.",
            "- Keep white highlights inside the subject only.",
            "- The visible outer edge should belong to the subject itself, not a separate white outline.",
        ])
    else:
        lines.extend([
            "- Render as an opaque rectangular image with the full asset content inside the rectangle.",
            "- Do not add transparency.",
            "- Preserve the intended rectangular background and edge-to-edge composition.",
        ])
    if reason:
        lines.append(f"- Background reason: {reason}")
    lines.extend([
        "",
        "## Constraints",
        "",
        "- No surrounding dashboard UI.",
        "- No text labels unless the asset is explicitly a wordmark.",
        "- No border.",
        "- No mockup frame.",
        "- No watermark.",
        "- Leave generous padding around the subject.",
        "- Preserve original proportions and visual weight.",
        "- No crop marks, annotations, shadows from the original screen, or extra text unless the subject explicitly requires it.",
    ])
    return "\n".join(lines).rstrip() + "\n"


def summarize_command(command: Any) -> list[str]:
    if not isinstance(command, list) or not command:
        return []
    summary: list[str] = []
    index = 0
    while index < len(command):
        token = str(command[index])
        if token == "--prompt":
            summary.extend(["--prompt", "<prompt text>"])
            index += 2
            continue
        summary.append(token)
        index += 1
    return summary


def command_line(command: Any) -> str:
    return " ".join(shlex.quote(token) for token in summarize_command(command))


def postprocess_parameters(command: Any) -> dict[str, str]:
    if not isinstance(command, list):
        return {}
    parameters: dict[str, str] = {}
    option_names = {
        "--key-color": "key color",
        "--key-threshold": "key threshold",
        "--feather": "feather",
        "--padding": "padding",
    }
    for index, token in enumerate(command):
        if token == "--despill":
            parameters["despill"] = "true"
        elif token in option_names and index + 1 < len(command):
            parameters[option_names[token]] = str(command[index + 1])
    return parameters


def render_summary(plan: dict[str, Any]) -> str:
    lines = [
        "# Pixsembly Assets Summary",
        "",
        f"Project: {markdown_escape_text(plan.get('project_name', ''))}",
        f"Status: {single_line_text(plan.get('status', ''))}",
        f"Review round: {plan.get('review_round', '')}",
        "",
        "## Inputs",
        "",
    ]
    for screen in plan.get("screens", []):
        lines.extend([
            f"- Screen {screen['id']}: {markdown_escape_text(screen['source_image'])}",
            f"  Canvas: {screen['width']} x {screen['height']}",
            f"  Checksum: {single_line_text(screen['checksum'])}",
        ])
    lines.extend(["", "## Pipeline Assets", ""])
    pipeline_statuses = {"confirmed", "prompt_ready", "generating", "generated_raw", "post_processed", "generated", "failed"}
    pipeline_count = 0
    for screen in plan.get("screens", []):
        for asset in screen.get("assets", []):
            if asset["status"] not in pipeline_statuses:
                continue
            pipeline_count += 1
            strategy = asset["background_strategy"]
            storage = asset["storage"]
            lines.extend([
                f"### {asset['id']}",
                "",
                f"Screen: {screen['id']}",
                f"Status: {asset['status']}",
                f"Label: {markdown_escape_text(asset.get('label', ''))}",
                f"Category: {markdown_escape_text(asset['category'])}",
                f"Subject: {markdown_escape_text(asset.get('subject', ''))}",
                f"Asset rationale: {markdown_escape_text(asset['rationale'])}",
                f"Background mode: {single_line_text(strategy.get('mode', ''))}",
                f"Needs transparency: {strategy['needs_transparency']}",
            ])
            if strategy.get("color"):
                lines.append(f"Key color: {str(strategy['color']).lower()}")
            if strategy.get("reason"):
                lines.append(f"Reason: {markdown_escape_text(strategy['reason'])}")
            lines.extend([
                f"Prompt file: {markdown_escape_text(asset.get('prompt_file', ''))}",
                f"Reference crop: {markdown_escape_text(asset.get('reference_crop', ''))}",
                f"Final path: {markdown_escape_text(storage.get('final_path', ''))}",
                f"Raw path: {markdown_escape_text(storage.get('raw_path', ''))}",
            ])
            bbox = asset.get("source_bbox")
            if bbox:
                lines.extend([
                    f"Reconstruction notes: source bbox x={bbox['x']}, y={bbox['y']}, w={bbox['width']}, h={bbox['height']}; purpose={markdown_escape_text(bbox.get('purpose', ''))}",
                    "Reconstruction advice: Use HTML/CSS for cards, text, buttons, navigation, and common icons.",
                    "Reconstruction advice: Use generated assets as standalone image assets.",
                    "Reconstruction advice: Use source_bbox only as an initial layout hint.",
                ])
            else:
                lines.extend([
                    "Reconstruction notes: no source bbox recorded.",
                    "Reconstruction advice: Use HTML/CSS for cards, text, buttons, navigation, and common icons.",
                    "Reconstruction advice: Use generated assets as standalone image assets.",
                    "Reconstruction advice: Use source_bbox only as an initial layout hint.",
                ])
            generation = asset.get("generation")
            if isinstance(generation, dict):
                draw_command = command_line(generation.get("draw_command"))
                postprocess_command = command_line(generation.get("postprocess_command"))
                if draw_command or postprocess_command:
                    lines.extend(["", "Generation Commands:"])
                    if draw_command:
                        lines.extend(["", "Draw command:", "```bash", draw_command, "```"])
                    if postprocess_command:
                        lines.extend(["", "Postprocess command:", "```bash", postprocess_command, "```"])
                    parameters = postprocess_parameters(generation.get("postprocess_command"))
                    if parameters:
                        lines.append("Postprocess parameters:")
                        for name in ("key color", "key threshold", "feather", "despill", "padding"):
                            if name in parameters:
                                lines.append(f"- {name}: {markdown_escape_text(parameters[name])}")
            lines.append("")
    if pipeline_count == 0:
        lines.extend(["No confirmed or generated assets.", ""])
    lines.extend(["## Rejected Candidates", ""])
    rejected_count = 0
    for screen in plan.get("screens", []):
        for asset in screen.get("assets", []):
            if asset["status"] != "rejected":
                continue
            rejected_count += 1
            lines.extend([
                f"- {asset['id']} ({screen['id']}): {markdown_escape_text(asset.get('label', ''))}",
                f"  Reason: {markdown_escape_text(asset['rationale'])}",
            ])
    if rejected_count == 0:
        lines.append("No rejected candidates.")
    return "\n".join(lines).rstrip() + "\n"


def command_init(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    screens = []
    for raw in args.screen:
        screen_id, image_path = parse_screen_arg(raw)
        metadata = image_metadata(image_path)
        metadata["id"] = screen_id
        screens.append(metadata)
    plan = build_empty_plan(project_name=args.project_name, screens=screens)
    validate_plan(plan, project_root=paths.project_root)
    ensure_workspace(paths)
    project = {
        "project_name": args.project_name,
        "stage": "assets",
        "screens": [{key: screen[key] for key in ("id", "source_image", "width", "height", "checksum")} for screen in screens],
    }
    write_json(paths.project_json, project)
    write_json(paths.assets_plan, plan)
    print(f"wrote {paths.project_json}")
    print(f"wrote {paths.assets_plan}")
    return 0


def command_import_candidates(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    validate_plan(plan, project_root=paths.project_root)
    candidates = read_json(Path(args.candidates))
    if not isinstance(candidates, dict):
        raise PixsemblyError("candidates file must contain a JSON object")
    screen_id = validate_safe_slug(candidates.get("screen_id"), field_name="screen id")
    screen = screen_by_id(plan, screen_id)
    raw_assets = candidates.get("assets")
    if not isinstance(raw_assets, list):
        raise PixsemblyError("candidates.assets must be a list")
    existing_ids = {asset["id"] for existing_screen in plan.get("screens", []) for asset in existing_screen.get("assets", [])}
    imported_ids: set[str] = set()
    normalized_assets = []
    for raw_asset in raw_assets:
        asset = normalize_asset(raw_asset, screen=screen, review_round=plan["review_round"])
        asset_id = asset["id"]
        if asset_id in existing_ids:
            raise PixsemblyError(f"duplicate asset id in plan: {asset_id}")
        if asset_id in imported_ids:
            raise PixsemblyError(f"duplicate asset id in import file: {asset_id}")
        imported_ids.add(asset_id)
        normalized_assets.append(asset)
    screen["assets"].extend(normalized_assets)
    validate_plan(plan, project_root=paths.project_root)
    ensure_workspace(paths)
    write_json(paths.assets_plan, plan)
    paths.assets_review.write_text(render_review_markdown(plan), encoding="utf-8")
    print(f"wrote {paths.assets_plan}")
    print(f"wrote {paths.assets_review}")
    print(render_user_review_list(normalized_assets))
    return 0


def command_review(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    validate_plan(plan, project_root=paths.project_root)

    exports = [parse_assignment(raw) for raw in args.export]
    confirm_ids = set(args.confirm)
    reject_ids = set(args.reject)
    if not args.confirm and not args.reject and not args.export:
        raise PixsemblyError("review requires at least one --confirm, --reject, or --export action")
    conflicting_ids = sorted(confirm_ids & reject_ids)
    if conflicting_ids:
        raise PixsemblyError(f"conflicting confirm and reject actions for asset id: {conflicting_ids[0]}")
    for asset_id in args.confirm:
        validate_review_status(find_asset(plan, asset_id))
    for asset_id in args.reject:
        validate_review_status(find_asset(plan, asset_id))
    for asset_id, export_path in exports:
        validate_export_status(find_asset(plan, asset_id))
        validate_export_path(export_path, project_root=paths.project_root)

    round_number = int(plan.get("review_round", 1)) + 1
    plan["review_round"] = round_number

    for asset_id in args.confirm:
        asset = find_asset(plan, asset_id)
        asset["status"] = "confirmed"
        record_history(asset, round_number=round_number, action="confirmed", note="User confirmed asset.")
    for asset_id in args.reject:
        asset = find_asset(plan, asset_id)
        asset["status"] = "rejected"
        record_history(asset, round_number=round_number, action="rejected", note="User rejected asset.")
    for asset_id, export_path in exports:
        asset = find_asset(plan, asset_id)
        storage = asset["storage"]
        storage["user_requested_path"] = export_path
        storage["final_path"] = export_path
        storage["copied_from_pixsembly"] = False
        record_history(asset, round_number=round_number, action="export_path_set", note=f"User requested export path: {export_path}")

    validate_plan(plan, project_root=paths.project_root)
    ensure_workspace(paths)
    write_json(paths.assets_plan, plan)
    paths.assets_review.write_text(render_review_markdown(plan), encoding="utf-8")
    print(f"wrote {paths.assets_plan}")
    print(f"wrote {paths.assets_review}")
    return 0


def command_crop_refs(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    validate_plan(plan, project_root=paths.project_root)
    count = 0
    for screen in plan["screens"]:
        for asset in screen["assets"]:
            if asset["status"] in CROP_REF_STATUSES and "source_bbox" in asset:
                crop_asset_reference(paths, screen, asset)
                count += 1
    print(f"wrote {count} reference crops")
    return 0


def command_write_prompts(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    validate_plan(plan, project_root=paths.project_root)
    ensure_workspace(paths)
    round_number = int(plan.get("review_round", 1))
    count = 0
    for screen in plan["screens"]:
        for asset in screen["assets"]:
            if asset["status"] != "confirmed":
                continue
            prompt_path = abs_pixsembly_path(paths, asset["prompt_file"])
            prompt_path.parent.mkdir(parents=True, exist_ok=True)
            prompt_path.write_text(render_prompt(asset), encoding="utf-8")
            asset["status"] = "prompt_ready"
            record_history(asset, round_number=round_number, action="prompt_ready", note="Prompt file generated.")
            count += 1
    validate_plan(plan, project_root=paths.project_root)
    write_json(paths.assets_plan, plan)
    paths.summary.write_text(render_summary(plan), encoding="utf-8")
    print(f"wrote {count} asset prompts")
    print(f"wrote {paths.summary}")
    return 0


def repo_root_from_script() -> Path:
    return Path(__file__).resolve().parents[1]


def build_draw_command(paths: WorkspacePaths, asset: dict[str, Any]) -> list[str]:
    repo_root = repo_root_from_script()
    prompt_path = abs_pixsembly_path(paths, asset["prompt_file"])
    try:
        prompt = prompt_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise PixsemblyError(f"prompt file not found for asset {asset['id']}: {prompt_path}") from exc
    except OSError as exc:
        raise PixsemblyError(f"unable to read prompt file for asset {asset['id']}: {prompt_path}: {exc}") from exc
    output_path = abs_pixsembly_path(
        paths,
        asset["storage"]["raw_path"] if asset["background_strategy"].get("needs_transparency") else asset["storage"]["default_path"],
    )
    command = [str(repo_root / "scripts" / "ask_draw.sh")]
    reference_crop = asset.get("reference_crop", "")
    if reference_crop:
        command.extend(["--ref", str(abs_pixsembly_path(paths, reference_crop))])
    command.extend([
        "--type",
        "square",
        "--name",
        asset["id"],
        "-o",
        str(output_path),
        "--prompt",
        prompt,
    ])
    return command


def build_postprocess_command(paths: WorkspacePaths, asset: dict[str, Any]) -> list[str]:
    repo_root = repo_root_from_script()
    strategy = asset["background_strategy"]
    return [
        str(repo_root / "scripts" / "prepare_image_asset.py"),
        str(abs_pixsembly_path(paths, asset["storage"]["raw_path"])),
        str(abs_pixsembly_path(paths, asset["storage"]["default_path"])),
        "--key-color",
        strategy["color"],
        "--key-threshold",
        "62",
        "--feather",
        "54",
        "--despill",
        "--padding",
        "10",
    ]


def maybe_run(command: list[str], *, dry_run: bool) -> None:
    if dry_run:
        return
    try:
        subprocess.run(command, check=True)
    except subprocess.CalledProcessError as exc:
        raise PixsemblyError(f"generation command failed: {command[0]} exited with {exc.returncode}") from exc
    except OSError as exc:
        raise PixsemblyError(f"unable to run generation command: {command[0]}: {exc}") from exc


def export_if_requested(paths: WorkspacePaths, asset: dict[str, Any], *, dry_run: bool) -> None:
    storage = asset["storage"]
    requested = storage.get("user_requested_path", "")
    if not requested:
        return
    validate_export_path(requested, project_root=paths.project_root)
    source = abs_pixsembly_path(paths, storage["default_path"])
    target = resolve_export_target(requested, project_root=paths.project_root)
    if dry_run:
        storage["final_path"] = requested
        return
    if not source.is_file():
        raise PixsemblyError(f"generated asset not found for export: {source}")
    if target.exists():
        raise PixsemblyError(f"export target exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    storage["final_path"] = requested
    storage["copied_from_pixsembly"] = True


def persist_generation_state(paths: WorkspacePaths, plan: dict[str, Any]) -> None:
    validate_plan(plan, project_root=paths.project_root)
    write_json(paths.assets_plan, plan)
    paths.summary.parent.mkdir(parents=True, exist_ok=True)
    paths.summary.write_text(render_summary(plan), encoding="utf-8")


def command_generate(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    validate_plan(plan, project_root=paths.project_root)
    ensure_workspace(paths)
    count = 0
    for screen in plan["screens"]:
        for asset in screen["assets"]:
            if asset["status"] != "prompt_ready":
                continue
            generation = {"dry_run": bool(args.dry_run)}
            asset["generation"] = generation
            try:
                draw_command = build_draw_command(paths, asset)
                generation["draw_command"] = draw_command
                maybe_run(draw_command, dry_run=args.dry_run)
                if asset["background_strategy"].get("needs_transparency"):
                    if not args.dry_run:
                        asset["status"] = "generated_raw"
                        persist_generation_state(paths, plan)
                    postprocess_command = build_postprocess_command(paths, asset)
                    generation["postprocess_command"] = postprocess_command
                    maybe_run(postprocess_command, dry_run=args.dry_run)
                if not args.dry_run:
                    asset["status"] = "post_processed"
                    persist_generation_state(paths, plan)
                if not args.dry_run:
                    final_file = abs_pixsembly_path(paths, asset["storage"]["default_path"])
                    asset["generated_file"] = verify_generated_asset(final_file, asset)
                    asset["status"] = "generated"
                export_if_requested(paths, asset, dry_run=args.dry_run)
                if not args.dry_run:
                    persist_generation_state(paths, plan)
            except PixsemblyError as exc:
                asset["status"] = "failed"
                generation["error"] = str(exc)
                persist_generation_state(paths, plan)
                raise
            count += 1
    persist_generation_state(paths, plan)
    print(f"processed {count} assets")
    print(f"wrote {paths.summary}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage Pixsembly asset-stage plans.")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Create .pixsembly project metadata and an empty assets plan.")
    init.add_argument("--project-root", default=".")
    init.add_argument("--project-name", required=True)
    init.add_argument("--screen", action="append", required=True, help="screen-id=/path/to/mockup.png")
    import_candidates = sub.add_parser("import-candidates", help="Import structured asset candidates into an existing assets plan.")
    import_candidates.add_argument("--project-root", default=".")
    import_candidates.add_argument("--candidates", required=True)
    review = sub.add_parser("review", help="Apply user review decisions to asset candidates.")
    review.add_argument("--project-root", default=".")
    review.add_argument("--confirm", action="append", default=[], help="Asset id to confirm.")
    review.add_argument("--reject", action="append", default=[], help="Asset id to reject.")
    review.add_argument("--export", action="append", default=[], help="asset-id=project/relative/path.png")
    crop_refs = sub.add_parser("crop-refs", help="Crop confirmed asset reference images from source mockups.")
    crop_refs.add_argument("--project-root", default=".")
    write_prompts = sub.add_parser("write-prompts", help="Write prompts for confirmed assets and generate an assets summary.")
    write_prompts.add_argument("--project-root", default=".")
    generate = sub.add_parser("generate", help="Generate confirmed assets through ask_draw.sh and optional post-processing.")
    generate.add_argument("--project-root", default=".")
    generate.add_argument("--dry-run", action="store_true")
    return parser


def cli_main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            return command_init(args)
        if args.command == "import-candidates":
            return command_import_candidates(args)
        if args.command == "review":
            return command_review(args)
        if args.command == "crop-refs":
            return command_crop_refs(args)
        if args.command == "write-prompts":
            return command_write_prompts(args)
        if args.command == "generate":
            return command_generate(args)
        raise PixsemblyError(f"unknown command: {args.command}")
    except PixsemblyError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
