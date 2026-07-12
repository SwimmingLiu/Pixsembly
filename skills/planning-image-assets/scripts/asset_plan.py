#!/usr/bin/env python3
"""Deterministic planning, review, and reference-crop operations for image assets."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image


SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
COMPLEX_CATEGORIES = {"complex_visual", "complex_illustration", "illustration", "photo", "logo", "texture", "decorative_object"}
ORDINARY_CATEGORIES = {"ordinary_ui", "ui", "card", "button", "background", "chart"}
REVIEW_STATUSES = {"proposed", "confirmed", "rejected"}
PLAN_KEYS = {"schema_version", "stage", "status", "review_round", "project_name", "screens"}
SCREEN_KEYS = {"id", "source_image", "width", "height", "checksum", "assets", "candidate_decisions"}
ASSET_KEYS = {"id", "label", "category", "status", "directive", "rationale", "storage", "reference_crop", "history", "source_bbox", "material_risks", "needs_transparency"}
DECISION_KEYS = {"id", "decision", "directive", "history"}
HISTORY_KEYS = {"round", "action", "note"}
BBOX_KEYS = {"x", "y", "width", "height", "purpose"}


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


def default_paths(project_root: Path) -> WorkspacePaths:
    root = project_root.expanduser().resolve()
    pixsembly = root / ".pixsembly"
    assets = pixsembly / "assets"
    return WorkspacePaths(root, pixsembly, pixsembly / "project.json", assets, assets / "assets-plan.json", assets / "assets-review.md", assets / "refs")


def ensure_workspace(paths: WorkspacePaths) -> None:
    paths.refs_dir.mkdir(parents=True, exist_ok=True)


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise PixsemblyError(f"expected JSON object: {path}")
    return value


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def validate_safe_slug(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str) or not SAFE_SLUG_RE.fullmatch(value):
        raise PixsemblyError(f"{field_name} must be a safe ASCII slug")
    return value


def validate_text(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PixsemblyError(f"{field_name} must be a non-empty string")
    return value


def parse_screen_arg(raw: str) -> tuple[str, Path]:
    if "=" not in raw:
        raise PixsemblyError("--screen must look like screen-id=/path/to/image.png")
    screen_id, raw_path = raw.split("=", 1)
    return validate_safe_slug(screen_id.strip(), field_name="screen id"), Path(raw_path)


def image_metadata(path: Path) -> dict[str, Any]:
    source = path.expanduser().resolve()
    if not source.is_file():
        raise PixsemblyError(f"source image not found: {path}")
    try:
        with Image.open(source) as image:
            width, height = image.size
    except Exception as exc:
        raise PixsemblyError(f"unable to read source image: {path}") from exc
    return {"source_image": str(source), "width": width, "height": height, "checksum": sha256_file(source)}


def validate_source_bbox(bbox: Any, *, canvas_width: int, canvas_height: int) -> None:
    if not isinstance(bbox, dict) or not set(bbox).issubset(BBOX_KEYS):
        raise PixsemblyError("source_bbox must be an object")
    fields = ("x", "y", "width", "height")
    if any(not isinstance(bbox.get(field), int) or isinstance(bbox.get(field), bool) for field in fields):
        raise PixsemblyError("source_bbox fields must be integers")
    x, y, width, height = (bbox[field] for field in fields)
    if width < 2 or height < 2:
        raise PixsemblyError("source_bbox is too small")
    if x < 0 or y < 0 or x + width > canvas_width or y + height > canvas_height:
        raise PixsemblyError("source_bbox is outside canvas")


def validate_internal_asset_path(value: Any, *, field_name: str, expected_prefix: tuple[str, ...]) -> str:
    if not isinstance(value, str) or not value:
        raise PixsemblyError(f"asset.{field_name} must be a non-empty string")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path.parts[:len(expected_prefix)] != expected_prefix:
        raise PixsemblyError(f"asset.{field_name} must be a safe .pixsembly-relative path")
    if len(path.parts) != len(expected_prefix) + 1:
        raise PixsemblyError(f"asset.{field_name} has an invalid depth")
    return value


def validate_export_path(value: str, *, project_root: Path | None = None) -> str:
    path = Path(value)
    if ".." in path.parts or any(part in {".git", ".pixsembly"} for part in path.parts):
        raise PixsemblyError("export path cannot traverse or target protected directories")
    if path.is_absolute():
        if project_root is None:
            raise PixsemblyError("absolute export path requires project root validation")
        try:
            path.resolve().relative_to(project_root.resolve())
        except ValueError as exc:
            raise PixsemblyError("absolute export path must stay under project root") from exc
    return value


def screen_by_id(plan: dict[str, Any], screen_id: str) -> dict[str, Any]:
    for screen in plan.get("screens", []):
        if screen.get("id") == screen_id:
            return screen
    raise PixsemblyError(f"unknown screen id: {screen_id}")


def find_asset(plan: dict[str, Any], asset_id: str) -> dict[str, Any]:
    found = [asset for screen in plan.get("screens", []) for asset in screen.get("assets", []) if asset.get("id") == asset_id]
    if len(found) != 1:
        raise PixsemblyError(f"unknown or ambiguous asset id: {asset_id}")
    return found[0]


def normalize_asset(raw: Any, *, screen: dict[str, Any], review_round: int, directive: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PixsemblyError("candidate asset must be an object")
    asset_id = validate_safe_slug(raw.get("id"), field_name="asset id")
    screen_id = validate_safe_slug(screen.get("id"), field_name="screen id")
    asset: dict[str, Any] = {
        "id": asset_id,
        "label": validate_text(raw.get("label"), field_name="asset.label"),
        "category": validate_text(raw.get("category"), field_name="asset.category"),
        "status": "proposed",
        "directive": directive,
        "rationale": validate_text(raw.get("rationale"), field_name="asset.rationale"),
        "storage": {"final_path": f"assets/generated/{screen_id}/{asset_id}.png"},
        "reference_crop": f"assets/refs/{screen_id}/{asset_id}-crop.png",
        "history": [{"round": review_round, "action": "proposed", "note": directive}],
        "material_risks": list(raw.get("material_risks", [])),
        "needs_transparency": raw.get("needs_transparency", True),
    }
    if raw.get("source_bbox") is not None:
        bbox = dict(raw["source_bbox"])
        bbox.setdefault("purpose", "reference_only_not_final_asset")
        validate_source_bbox(bbox, canvas_width=screen["width"], canvas_height=screen["height"])
        asset["source_bbox"] = bbox
    validate_asset(asset, screen=screen)
    return asset


def validate_asset(asset: dict[str, Any], *, screen: dict[str, Any]) -> None:
    if not isinstance(asset, dict) or not set(asset).issubset(ASSET_KEYS):
        raise PixsemblyError("asset contains unsupported fields")
    for field in ("id", "label", "category", "status", "directive", "rationale", "storage", "reference_crop", "history"):
        if field not in asset:
            raise PixsemblyError(f"asset missing field: {field}")
    screen_id = validate_safe_slug(screen["id"], field_name="screen id")
    asset_id = validate_safe_slug(asset["id"], field_name="asset id")
    if asset["status"] not in REVIEW_STATUSES:
        raise PixsemblyError(f"invalid planning status: {asset['status']}")
    for field in ("label", "category", "directive", "rationale"):
        validate_text(asset[field], field_name=f"asset.{field}")
    if "needs_transparency" in asset and not isinstance(asset["needs_transparency"], bool):
        raise PixsemblyError("asset.needs_transparency must be boolean")
    if "material_risks" in asset and (not isinstance(asset["material_risks"], list) or any(not isinstance(item, str) or not item for item in asset["material_risks"])):
        raise PixsemblyError("asset.material_risks must be non-empty strings")
    if not isinstance(asset["storage"], dict) or set(asset["storage"]) != {"final_path"}:
        raise PixsemblyError("asset.storage must contain only final_path")
    validate_history(asset["history"], field_name="asset.history")
    final_path = asset["storage"].get("final_path")
    validate_internal_asset_path(final_path, field_name="storage.final_path", expected_prefix=("assets", "generated", screen_id))
    validate_internal_asset_path(asset["reference_crop"], field_name="reference_crop", expected_prefix=("assets", "refs", screen_id))
    if final_path == asset["reference_crop"]:
        raise PixsemblyError("reference crop cannot be used as the final asset")
    if "source_bbox" in asset:
        validate_source_bbox(asset["source_bbox"], canvas_width=screen["width"], canvas_height=screen["height"])
    if not asset_id:
        raise PixsemblyError("invalid asset id")


def validate_history(value: Any, *, field_name: str) -> None:
    if not isinstance(value, list):
        raise PixsemblyError(f"{field_name} must be a list")
    for event in value:
        if not isinstance(event, dict) or set(event) != HISTORY_KEYS:
            raise PixsemblyError(f"{field_name} event has invalid fields")
        if not isinstance(event["round"], int) or isinstance(event["round"], bool) or event["round"] < 1:
            raise PixsemblyError(f"{field_name}.round must be a positive integer")
        validate_text(event["action"], field_name=f"{field_name}.action")
        validate_text(event["note"], field_name=f"{field_name}.note")


def validate_candidate_decision(value: Any) -> None:
    if not isinstance(value, dict) or set(value) != DECISION_KEYS:
        raise PixsemblyError("candidate decision has invalid fields")
    validate_safe_slug(value["id"], field_name="candidate decision id")
    validate_text(value["decision"], field_name="candidate decision.decision")
    validate_text(value["directive"], field_name="candidate decision.directive")
    validate_history(value["history"], field_name="candidate decision.history")


def validate_plan(plan: dict[str, Any]) -> None:
    if not isinstance(plan, dict) or set(plan) != PLAN_KEYS:
        raise PixsemblyError("assets plan must contain exactly the published top-level fields")
    if plan.get("schema_version") != "1.0" or plan.get("stage") != "assets":
        raise PixsemblyError("invalid assets-plan envelope")
    validate_text(plan.get("status"), field_name="plan.status")
    validate_text(plan.get("project_name"), field_name="plan.project_name")
    if not isinstance(plan.get("review_round"), int) or isinstance(plan.get("review_round"), bool) or plan["review_round"] < 1:
        raise PixsemblyError("plan.review_round must be a positive integer")
    if not isinstance(plan.get("screens"), list) or not plan["screens"]:
        raise PixsemblyError("plan.screens must be non-empty")
    ids: set[str] = set()
    screen_ids: set[str] = set()
    for screen in plan["screens"]:
        if not isinstance(screen, dict) or not set(screen).issubset(SCREEN_KEYS):
            raise PixsemblyError("screen contains unsupported fields")
        for field in ("id", "source_image", "width", "height", "checksum", "assets"):
            if field not in screen:
                raise PixsemblyError(f"screen missing field: {field}")
        screen_id = validate_safe_slug(screen["id"], field_name="screen id")
        if screen_id in screen_ids:
            raise PixsemblyError(f"duplicate screen id: {screen_id}")
        screen_ids.add(screen_id)
        if not isinstance(screen["width"], int) or isinstance(screen["width"], bool) or screen["width"] < 1:
            raise PixsemblyError("screen.width must be a positive integer")
        if not isinstance(screen["height"], int) or isinstance(screen["height"], bool) or screen["height"] < 1:
            raise PixsemblyError("screen.height must be a positive integer")
        validate_text(screen["source_image"], field_name="screen.source_image")
        if not Path(screen["source_image"]).is_absolute():
            raise PixsemblyError("screen.source_image must be an absolute source reference")
        if not isinstance(screen["checksum"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", screen["checksum"]):
            raise PixsemblyError("screen.checksum must be a sha256 digest")
        if not isinstance(screen["assets"], list):
            raise PixsemblyError("screen.assets must be a list")
        decisions = screen.get("candidate_decisions", [])
        if not isinstance(decisions, list):
            raise PixsemblyError("screen.candidate_decisions must be a list")
        decision_ids: set[str] = set()
        for decision in decisions:
            validate_candidate_decision(decision)
            if decision["id"] in decision_ids:
                raise PixsemblyError(f"duplicate candidate decision id: {decision['id']}")
            decision_ids.add(decision["id"])
        for asset in screen["assets"]:
            validate_asset(asset, screen=screen)
            if asset["id"] in ids:
                raise PixsemblyError(f"duplicate asset id: {asset['id']}")
            ids.add(asset["id"])


def render_review(plan: dict[str, Any]) -> str:
    lines = ["# Image asset review", "", "Reference crops are evidence only; they are never final assets.", ""]
    for screen in plan["screens"]:
        lines.append(f"## {screen['id']}")
        for asset in screen["assets"]:
            lines.append(f"- `{asset['id']}` [{asset['status']}; {asset['directive']}]: {' '.join(asset['rationale'].split())}")
    decisions = [decision for screen in plan["screens"] for decision in screen.get("candidate_decisions", [])]
    if decisions:
        lines.extend(["", "## Excluded candidates"])
        for decision in decisions:
            if decision["decision"].startswith("excluded"):
                lines.append(f"- `{decision['id']}`: {decision['decision']}")
    return "\n".join(lines) + "\n"


def verify_screen_source_image(screen: dict[str, Any]) -> Path:
    source = Path(screen["source_image"])
    if not source.is_file():
        raise PixsemblyError(f"source image not found: {source}")
    if sha256_file(source) != screen["checksum"]:
        raise PixsemblyError(f"source image checksum changed: {source}")
    with Image.open(source) as image:
        if image.size != (screen["width"], screen["height"]):
            raise PixsemblyError(f"source image dimensions changed: {source}")
    return source


def command_init(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    screens = []
    for raw in args.screen:
        screen_id, source = parse_screen_arg(raw)
        screens.append({"id": screen_id, **image_metadata(source), "assets": []})
    plan = {"schema_version": "1.0", "stage": "assets", "status": "draft", "review_round": 1, "project_name": args.project_name, "screens": screens}
    validate_plan(plan)
    ensure_workspace(paths)
    write_json(paths.project_json, {"project_name": args.project_name, "stage": "assets", "screens": [{key: screen[key] for key in ("id", "source_image", "width", "height", "checksum")} for screen in screens]})
    write_json(paths.assets_plan, plan)
    return 0


def _directives(args: argparse.Namespace) -> tuple[set[str], set[str]]:
    includes = {validate_safe_slug(value, field_name="included asset id") for value in args.include}
    excludes = {validate_safe_slug(value, field_name="excluded asset id") for value in args.exclude}
    conflict = includes & excludes
    if conflict:
        raise PixsemblyError(f"asset cannot be both included and excluded: {sorted(conflict)[0]}")
    return includes, excludes


def command_propose(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    validate_plan(plan)
    payload = read_json(Path(args.candidates))
    screen = screen_by_id(plan, validate_safe_slug(payload.get("screen_id"), field_name="screen id"))
    raw_assets = payload.get("assets")
    if not isinstance(raw_assets, list):
        raise PixsemblyError("candidates.assets must be a list")
    includes, excludes = _directives(args)
    by_id: dict[str, dict[str, Any]] = {}
    for raw in raw_assets:
        if not isinstance(raw, dict):
            raise PixsemblyError("candidate asset must be an object")
        asset_id = validate_safe_slug(raw.get("id"), field_name="asset id")
        if asset_id in by_id:
            raise PixsemblyError(f"duplicate candidate id: {asset_id}")
        by_id[asset_id] = raw
    missing = includes - by_id.keys()
    if missing:
        raise PixsemblyError(f"required candidate details missing: {sorted(missing)[0]}")
    decisions = []
    selected = []
    for asset_id, raw in by_id.items():
        category = str(raw.get("category", ""))
        if asset_id in excludes:
            decision, directive = "excluded_by_user", "user_forbidden"
        elif asset_id in includes:
            decision, directive = "proposed", "user_required"
        elif category in ORDINARY_CATEGORIES or category not in COMPLEX_CATEGORIES:
            decision, directive = "excluded_ordinary_ui", "ai_candidate"
        else:
            decision, directive = "proposed", "ai_candidate"
        decisions.append({
            "id": asset_id,
            "decision": decision,
            "directive": directive,
            "history": [{"round": plan["review_round"], "action": decision, "note": directive}],
        })
        if decision == "proposed":
            selected.append(normalize_asset(raw, screen=screen, review_round=plan["review_round"], directive=directive))
    for asset_id in sorted(excludes - by_id.keys()):
        decisions.append({
            "id": asset_id,
            "decision": "excluded_by_user",
            "directive": "user_forbidden",
            "history": [{"round": plan["review_round"], "action": "excluded_by_user", "note": "Directive recorded without an AI candidate."}],
        })
    screen["assets"] = selected
    screen["candidate_decisions"] = decisions
    plan["status"] = "awaiting_approval"
    validate_plan(plan)
    ensure_workspace(paths)
    write_json(paths.assets_plan, plan)
    paths.assets_review.write_text(render_review(plan), encoding="utf-8")
    return 0


def command_review(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    validate_plan(plan)
    if not args.confirm and not args.reject:
        raise PixsemblyError("review requires --confirm or --reject")
    if set(args.confirm) & set(args.reject):
        raise PixsemblyError("an asset cannot be confirmed and rejected together")
    for asset_id in args.confirm + args.reject:
        if find_asset(plan, asset_id)["status"] not in REVIEW_STATUSES:
            raise PixsemblyError(f"asset is not reviewable: {asset_id}")
    plan["review_round"] += 1
    for status, ids in (("confirmed", args.confirm), ("rejected", args.reject)):
        for asset_id in ids:
            asset = find_asset(plan, asset_id)
            asset["status"] = status
            asset["history"].append({"round": plan["review_round"], "action": status, "note": "Explicit human review."})
    validate_plan(plan)
    write_json(paths.assets_plan, plan)
    paths.assets_review.write_text(render_review(plan), encoding="utf-8")
    manifest = {
        "schema_version": "1.0", "stage": "assets", "status": "awaiting_approval",
        "mode": "interactive", "revision": plan["review_round"], "inputs": [],
        "outputs": [{"kind": "asset_plan", "status": "completed", "path": "assets/assets-plan.json",
                     "checksum": sha256_file(paths.assets_plan)}],
        "approval": {"required": True, "status": "pending", "approved_by": None},
        "errors": [], "created_by": "planning-image-assets",
    }
    write_json(paths.assets_dir / "manifest.json", manifest)
    return 0


def command_crop_refs(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    validate_plan(plan)
    work = [(screen, asset) for screen in plan["screens"] for asset in screen["assets"] if asset["status"] == "confirmed" and "source_bbox" in asset]
    resolved_root = paths.pixsembly_dir.resolve()
    sources: dict[str, Path] = {}
    prepared: list[tuple[Path, dict[str, Any], Path, Path]] = []

    # Complete batch preflight: no mkdir or crop write is permitted in this pass.
    for screen, asset in work:
        if screen["id"] not in sources:
            sources[screen["id"]] = verify_screen_source_image(screen)
        bbox = asset["source_bbox"]
        validate_source_bbox(bbox, canvas_width=screen["width"], canvas_height=screen["height"])
        target = paths.pixsembly_dir / asset["reference_crop"]
        resolved_target = target.resolve(strict=False)
        try:
            resolved_target.relative_to(resolved_root)
        except ValueError as exc:
            raise PixsemblyError(f"reference crop destination escapes .pixsembly: {target}") from exc
        prepared.append((sources[screen["id"]], bbox, target, resolved_target))

    # Separate write pass, reached only when every batch item passed preflight.
    for source, bbox, target, resolved_target in prepared:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.resolve(strict=False) != resolved_target:
            raise PixsemblyError(f"reference crop destination changed during validation: {target}")
        with Image.open(source) as image:
            image.crop((bbox["x"], bbox["y"], bbox["x"] + bbox["width"], bbox["y"] + bbox["height"])).save(target)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Plan and review Pixsembly image assets.")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--project-root", default=".")
    init.add_argument("--project-name", required=True)
    init.add_argument("--screen", action="append", required=True)
    for name in ("propose", "import"):
        proposal = commands.add_parser(name)
        proposal.add_argument("--project-root", default=".")
        proposal.add_argument("--candidates", required=True)
        proposal.add_argument("--include", action="append", default=[])
        proposal.add_argument("--exclude", action="append", default=[])
    review = commands.add_parser("review")
    review.add_argument("--project-root", default=".")
    review.add_argument("--confirm", action="append", default=[])
    review.add_argument("--reject", action="append", default=[])
    crop = commands.add_parser("crop-refs")
    crop.add_argument("--project-root", default=".")
    return parser


def cli_main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init":
            return command_init(args)
        if args.command in {"propose", "import"}:
            return command_propose(args)
        if args.command == "review":
            return command_review(args)
        if args.command == "crop-refs":
            return command_crop_refs(args)
        raise PixsemblyError(f"unknown command: {args.command}")
    except PixsemblyError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
