#!/usr/bin/env python3
"""Render approved asset-plan entries into deterministic prompt artifacts."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any


SAFE_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
PLAN_KEYS = {"schema_version", "stage", "status", "review_round", "project_name", "screens"}
SCREEN_KEYS = {"id", "source_image", "width", "height", "checksum", "assets", "candidate_decisions"}
ASSET_KEYS = {"id", "label", "category", "status", "directive", "rationale", "storage", "reference_crop", "history", "source_bbox", "material_risks", "needs_transparency"}
MANIFEST_KEYS = {"schema_version", "stage", "status", "mode", "revision", "inputs", "outputs", "approval", "errors", "created_by"}
OPAQUE_CATEGORIES = {"full_bleed", "full-bleed", "background_image", "full_bleed_background"}
CHECKSUM = re.compile(r"^sha256:[0-9a-f]{64}$")
HISTORY_KEYS = {"round", "action", "note"}
DECISION_KEYS = {"id", "decision", "directive", "history"}
BBOX_KEYS = {"x", "y", "width", "height", "purpose"}
BACKGROUND_CONTRACT_KEYS = {"schema_version", "revision", "screen_id", "asset_id", "mode", "selected_color",
    "threshold_delta_e", "feather_delta_e", "edge_contract", "padding", "despill", "material_risks",
    "candidates", "reference_crop", "reference_checksum", "prompt_path", "prompt_checksum"}
PALETTE = {"#00ff00", "#ff00ff", "#00ffff", "#0000ff", "#ff0000", "#ffff00"}
CANDIDATE_KEYS = {"color", "minimum_delta_e", "edge_minimum_delta_e", "conflict_ratio",
    "minimum_required_delta_e", "dominant_minimum_delta_e", "protected_minimum_delta_e",
    "score", "decision", "reason"}
RETRY_AUTHORIZATION_KEYS = {"kind", "status", "schema_version", "screen_id", "asset_id", "mode", "actor",
    "prior_attempt_count", "prior_contract_checksum", "prior_contract_revision", "next_candidate",
    "failure_path", "failure_checksum",
    "next_contract_path", "next_contract_checksum", "next_contract_revision",
    "additional_attempt_budget", "consumed_count"}


class AssetPromptError(RuntimeError):
    pass


def validate_retry_authorization_history(value: Any, *, screen_id: str, asset_id: str, mode: str,
                                         prior_attempt_count: int, contract_checksum: str,
                                         contract_revision: int, selected_color: str) -> dict[str, Any]:
    actor = "user" if mode == "interactive" else "automation"
    integers = ("prior_attempt_count", "prior_contract_revision", "next_contract_revision", "additional_attempt_budget", "consumed_count")
    if (not isinstance(value, dict) or set(value) != RETRY_AUTHORIZATION_KEYS
            or value.get("kind") != "background_retry_authorization" or value.get("status") != "approved"
            or value.get("schema_version") != "1.0" or value.get("screen_id") != screen_id
            or value.get("asset_id") != asset_id or value.get("mode") != mode or value.get("actor") != actor
            or value.get("prior_contract_checksum") != contract_checksum
            or value.get("prior_contract_revision") != contract_revision
            or not isinstance(value.get("failure_path"),str)
            or not re.fullmatch(rf"assets/raw-failures/{re.escape(screen_id)}/{re.escape(asset_id)}\.a{value.get('prior_attempt_count')}\.[0-9a-f]{{32}}\.json",value["failure_path"])
            or not isinstance(value.get("failure_checksum"), str) or not CHECKSUM.fullmatch(value["failure_checksum"])
            or any(not isinstance(value.get(field), int) or isinstance(value[field], bool) for field in integers)
            or value["prior_attempt_count"] + value["consumed_count"] != prior_attempt_count
            or value.get("next_candidate") not in PALETTE or value.get("next_candidate") == selected_color
            or value["next_contract_revision"] <= contract_revision
            or value.get("next_contract_path") != f"assets/background-contracts/{screen_id}/{asset_id}.r{value['next_contract_revision']}.json"
            or not isinstance(value.get("next_contract_checksum"), str) or not CHECKSUM.fullmatch(value["next_contract_checksum"])
            or value["additional_attempt_budget"] < 1
            or not 0 <= value["consumed_count"] <= value["additional_attempt_budget"]):
        raise AssetPromptError("retry authorization is stale, malformed, or exhausted")
    return value


def validate_retry_authorization(value: Any, **bindings: Any) -> dict[str, Any]:
    value=validate_retry_authorization_history(value,**bindings)
    if value["consumed_count"] >= value["additional_attempt_budget"]:
        raise AssetPromptError("retry authorization is stale, malformed, or exhausted")
    return value


def validate_background_contract(value: Any, *, screen_id: str, asset_id: str) -> dict[str, Any]:
    """Validate the Task 1 public key-color contract without importing its producer."""
    if not isinstance(value, dict) or set(value) != BACKGROUND_CONTRACT_KEYS:
        raise AssetPromptError("background contract has unsupported fields")
    if value.get("schema_version") != "1.0" or value.get("mode") != "key_color":
        raise AssetPromptError("background contract has unsupported version or mode")
    if not isinstance(value.get("revision"), int) or isinstance(value["revision"], bool) or value["revision"] < 1:
        raise AssetPromptError("background contract revision is malformed")
    if value.get("screen_id") != screen_id or value.get("asset_id") != asset_id:
        raise AssetPromptError("background contract identity mismatch")
    if value.get("selected_color") not in PALETTE:
        raise AssetPromptError("background contract selected_color is malformed")
    for field in ("threshold_delta_e", "feather_delta_e"):
        if not isinstance(value.get(field), (int, float)) or isinstance(value[field], bool) or not math.isfinite(value[field]) or not 0 <= value[field] <= 200:
            raise AssetPromptError(f"background contract {field} is malformed")
    if value["threshold_delta_e"] <= 0:
        raise AssetPromptError("background contract threshold_delta_e is malformed")
    if not isinstance(value.get("edge_contract"), int) or isinstance(value["edge_contract"], bool) or not 0 <= value["edge_contract"] <= 8:
        raise AssetPromptError("background contract edge_contract is malformed")
    if not isinstance(value.get("padding"), int) or isinstance(value["padding"], bool) or not 0 <= value["padding"] <= 4096:
        raise AssetPromptError("background contract padding is malformed")
    if not isinstance(value.get("despill"), bool) or not isinstance(value.get("material_risks"), list) or not isinstance(value.get("candidates"), list):
        raise AssetPromptError("background contract collections are malformed")
    risks = value["material_risks"]
    if any(not isinstance(risk, str) or not risk.strip() for risk in risks) or len(set(risks)) != len(risks):
        raise AssetPromptError("background contract material_risks are malformed")
    candidates = value["candidates"]
    if len(candidates) != 6 or any(not isinstance(item, dict) or set(item) != CANDIDATE_KEYS for item in candidates):
        raise AssetPromptError("background contract candidates are malformed")
    if {item.get("color") for item in candidates} != PALETTE:
        raise AssetPromptError("background contract candidates must contain the exact palette")
    selected = []
    for item in candidates:
        for field in ("minimum_delta_e", "edge_minimum_delta_e", "minimum_required_delta_e",
                      "dominant_minimum_delta_e", "protected_minimum_delta_e"):
            number = item.get(field)
            if not isinstance(number, (int, float)) or isinstance(number, bool) or not math.isfinite(number) or not 0 <= number <= 200:
                raise AssetPromptError("background contract candidate evidence is malformed")
        ratio, score = item.get("conflict_ratio"), item.get("score")
        if (not isinstance(ratio, (int, float)) or isinstance(ratio, bool) or not 0 <= ratio <= 1
                or not isinstance(score, (int, float)) or isinstance(score, bool) or not math.isfinite(score)):
            raise AssetPromptError("background contract candidate evidence is malformed")
        if item.get("decision") not in {"selected", "rejected"} or not isinstance(item.get("reason"), str) or not item["reason"].strip():
            raise AssetPromptError("background contract candidate decision is malformed")
        if item["decision"] == "selected": selected.append(item["color"])
    if selected != [value["selected_color"]]:
        raise AssetPromptError("background contract selected candidate mismatch")
    expected_reference = f"assets/refs/{screen_id}/{asset_id}-crop.png"
    expected_prompt = f"assets/prompts/{screen_id}/{asset_id}.r{value['revision']}.md"
    if value.get("reference_crop") != expected_reference or value.get("prompt_path") != expected_prompt:
        raise AssetPromptError("background contract paths are malformed")
    for field in ("reference_checksum", "prompt_checksum"):
        if not isinstance(value.get(field), str) or not CHECKSUM.fullmatch(value[field]):
            raise AssetPromptError(f"background contract {field} is malformed")
    return value


def read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AssetPromptError(f"unable to read JSON object: {path}") from exc
    if not isinstance(value, dict):
        raise AssetPromptError(f"expected JSON object: {path}")
    return value


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def promote_prompt(staged: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    staged.replace(destination)


def restore_bytes(path: Path, content: bytes) -> None:
    temporary = path.with_name(f".{path.name}.rollback")
    temporary.write_bytes(content)
    temporary.replace(path)


def sha256_text(content: str) -> str:
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


def require_slug(value: Any, field: str) -> str:
    if not isinstance(value, str) or not SAFE_SLUG.fullmatch(value):
        raise AssetPromptError(f"{field} must be a safe ASCII slug")
    return value


def require_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AssetPromptError(f"{field} must be non-empty text")
    return value.strip()


def validate_relative_path(value: Any, *, prefix: tuple[str, ...], field: str) -> str:
    if not isinstance(value, str):
        raise AssetPromptError(f"{field} must be a relative path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path.parts[:len(prefix)] != prefix or len(path.parts) != len(prefix) + 1:
        raise AssetPromptError(f"{field} must stay under {'/'.join(prefix)}")
    return value


def validate_history(value: Any, field: str) -> None:
    if not isinstance(value, list):
        raise AssetPromptError(f"{field} must be a list")
    for event in value:
        if not isinstance(event, dict) or set(event) != HISTORY_KEYS:
            raise AssetPromptError(f"{field} event has unsupported fields")
        round_number = event["round"]
        if not isinstance(round_number, int) or isinstance(round_number, bool) or round_number < 1:
            raise AssetPromptError(f"{field}.round must be positive integer")
        require_text(event["action"], f"{field}.action")
        require_text(event["note"], f"{field}.note")


def validate_bbox(value: Any, *, width: int, height: int) -> None:
    if not isinstance(value, dict) or not set(value).issubset(BBOX_KEYS):
        raise AssetPromptError("asset.source_bbox has unsupported fields")
    for field in ("x", "y", "width", "height"):
        number = value.get(field)
        if not isinstance(number, int) or isinstance(number, bool):
            raise AssetPromptError(f"asset.source_bbox.{field} must be integer")
    if value["x"] < 0 or value["y"] < 0 or value["width"] < 2 or value["height"] < 2:
        raise AssetPromptError("asset.source_bbox has invalid bounds")
    if value["x"] + value["width"] > width or value["y"] + value["height"] > height:
        raise AssetPromptError("asset.source_bbox exceeds screen")


def validate_output_record(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise AssetPromptError("assets manifest output must be an object")
    require_text(item.get("kind"), "manifest.outputs.kind")
    require_text(item.get("status"), "manifest.outputs.status")
    if "path" in item:
        path = item["path"]
        if not isinstance(path, str) or not path or Path(path).is_absolute() or ".." in Path(path).parts:
            raise AssetPromptError("manifest.outputs.path must be a safe relative path")
    if "checksum" in item and (not isinstance(item["checksum"], str) or not CHECKSUM.fullmatch(item["checksum"])):
        raise AssetPromptError("manifest.outputs.checksum must be sha256")
    return item


def validate_plan(plan: dict[str, Any], project_root: Path) -> list[tuple[str, dict[str, Any]]]:
    if set(plan) != PLAN_KEYS or plan.get("schema_version") != "1.0" or plan.get("stage") != "assets":
        raise AssetPromptError("assets-plan has an unsupported top-level schema")
    require_text(plan.get("status"), "assets-plan.status")
    if not isinstance(plan.get("review_round"), int) or isinstance(plan["review_round"], bool) or plan["review_round"] < 1:
        raise AssetPromptError("assets-plan review_round must be positive")
    require_text(plan.get("project_name"), "project_name")
    screens = plan.get("screens")
    if not isinstance(screens, list) or not screens:
        raise AssetPromptError("assets-plan screens must be non-empty")
    confirmed: list[tuple[str, dict[str, Any]]] = []
    seen_screens: set[str] = set()
    seen_assets: set[str] = set()
    for screen in screens:
        if not isinstance(screen, dict) or not set(screen).issubset(SCREEN_KEYS):
            raise AssetPromptError("screen has unsupported fields")
        for field in ("id", "source_image", "width", "height", "checksum", "assets"):
            if field not in screen:
                raise AssetPromptError(f"screen missing field: {field}")
        screen_id = require_slug(screen.get("id"), "screen.id")
        if screen_id in seen_screens:
            raise AssetPromptError("duplicate screen id")
        seen_screens.add(screen_id)
        require_text(screen.get("source_image"), "screen.source_image")
        if not Path(screen["source_image"]).is_absolute():
            raise AssetPromptError("screen.source_image must be absolute")
        for dimension in ("width", "height"):
            number = screen.get(dimension)
            if not isinstance(number, int) or isinstance(number, bool) or number < 1:
                raise AssetPromptError(f"screen.{dimension} must be positive integer")
        if not isinstance(screen.get("checksum"), str) or not CHECKSUM.fullmatch(screen["checksum"]):
            raise AssetPromptError("screen.checksum must be sha256")
        if not isinstance(screen.get("assets"), list):
            raise AssetPromptError("screen.assets must be a list")
        decisions = screen.get("candidate_decisions", [])
        if not isinstance(decisions, list):
            raise AssetPromptError("screen.candidate_decisions must be a list")
        decision_ids: set[str] = set()
        for decision in decisions:
            if not isinstance(decision, dict) or set(decision) != DECISION_KEYS:
                raise AssetPromptError("candidate decision has unsupported fields")
            decision_id = require_slug(decision["id"], "candidate_decision.id")
            if decision_id in decision_ids:
                raise AssetPromptError("duplicate candidate decision id")
            decision_ids.add(decision_id)
            require_text(decision["decision"], "candidate_decision.decision")
            require_text(decision["directive"], "candidate_decision.directive")
            validate_history(decision["history"], "candidate_decision.history")
        for asset in screen["assets"]:
            required_asset = ASSET_KEYS - {"source_bbox", "material_risks", "needs_transparency"}
            if not isinstance(asset, dict) or not required_asset.issubset(asset) or not set(asset).issubset(ASSET_KEYS):
                raise AssetPromptError("asset has unsupported fields")
            asset_id = require_slug(asset.get("id"), "asset.id")
            if asset_id in seen_assets:
                raise AssetPromptError("duplicate asset id")
            seen_assets.add(asset_id)
            if asset.get("status") not in {"proposed", "confirmed", "rejected"}:
                raise AssetPromptError("asset has unsupported review status")
            require_text(asset.get("label"), "asset.label")
            require_text(asset.get("category"), "asset.category")
            require_text(asset.get("rationale"), "asset.rationale")
            require_text(asset.get("directive"), "asset.directive")
            storage = asset.get("storage")
            if not isinstance(storage, dict) or set(storage) != {"final_path"}:
                raise AssetPromptError("asset.storage must contain only final_path")
            validate_relative_path(storage["final_path"], prefix=("assets", "generated", screen_id), field="asset.storage.final_path")
            validate_history(asset.get("history"), "asset.history")
            if "source_bbox" in asset:
                validate_bbox(asset["source_bbox"], width=screen["width"], height=screen["height"])
            reference = validate_relative_path(asset.get("reference_crop"), prefix=("assets", "refs", screen_id), field="asset.reference_crop")
            if asset["status"] == "confirmed":
                crop_path = (project_root / ".pixsembly" / reference).resolve()
                expected_root = (project_root / ".pixsembly/assets/refs" / screen_id).resolve()
                if not crop_path.is_file() or expected_root not in crop_path.parents:
                    raise AssetPromptError(f"reference crop not found or unsafe: {reference}")
                confirmed.append((screen_id, asset))
    return confirmed


def validate_manifest(manifest: dict[str, Any]) -> None:
    if set(manifest) != MANIFEST_KEYS or manifest.get("schema_version") != "1.0" or manifest.get("stage") != "assets":
        raise AssetPromptError("assets manifest has an unsupported schema")
    if manifest.get("mode") not in {"interactive", "automatic"}:
        raise AssetPromptError("assets manifest has an unsupported mode")
    if manifest.get("status") not in {"not_started", "running", "awaiting_approval", "completed", "failed", "stale"}:
        raise AssetPromptError("assets manifest has an unsupported status")
    if not isinstance(manifest.get("revision"), int) or isinstance(manifest["revision"], bool) or manifest["revision"] < 0:
        raise AssetPromptError("assets manifest revision must be non-negative integer")
    require_text(manifest.get("created_by"), "manifest.created_by")
    for field in ("inputs", "outputs", "errors"):
        if not isinstance(manifest.get(field), list):
            raise AssetPromptError(f"assets manifest {field} must be a list")
    for item in manifest["outputs"]:
        validate_output_record(item)
    approval = manifest.get("approval")
    expected = "automation" if manifest["mode"] == "automatic" else "user"
    if not isinstance(approval, dict) or set(approval) != {"required", "status", "approved_by"}:
        raise AssetPromptError("assets manifest approval has an unsupported schema")
    if approval != {"required": True, "status": "approved", "approved_by": expected}:
        raise AssetPromptError(f"assets manifest requires strict approved_by {expected} approval")


def choose_key_color(asset: dict[str, Any]) -> str:
    text = " ".join((str(asset.get("label", "")), str(asset.get("rationale", "")))).lower()
    return "#ff00ff" if "green" in text else "#00ff00"


def render_prompt(asset: dict[str, Any], screen_id: str, template_dir: Path) -> str:
    category = str(asset["category"]).lower()
    opaque = category in OPAQUE_CATEGORIES
    template = (template_dir / ("opaque.md" if opaque else "transparent.md")).read_text(encoding="utf-8")
    values = {
        "asset_id": require_slug(asset["id"], "asset.id"),
        "label": " ".join(require_text(asset["label"], "asset.label").split()),
        "reference_crop": validate_relative_path(asset["reference_crop"], prefix=("assets", "refs", screen_id), field="asset.reference_crop"),
        "key_color": choose_key_color(asset),
    }
    return template.format_map(values).rstrip() + "\n"


def write_prompts(project_root: Path) -> list[dict[str, Any]]:
    root = project_root.expanduser().resolve()
    assets_dir = root / ".pixsembly/assets"
    plan = read_object(assets_dir / "assets-plan.json")
    manifest_path = assets_dir / "manifest.json"
    manifest = read_object(manifest_path)
    confirmed = validate_plan(plan, root)
    validate_manifest(manifest)
    template_dir = Path(__file__).resolve().parents[1] / "templates"
    rendered: list[tuple[Path, str, dict[str, Any]]] = []
    for screen_id, asset in confirmed:
        content = render_prompt(asset, screen_id, template_dir)
        relative = Path("assets/prompts") / screen_id / f"{asset['id']}.md"
        destination = assets_dir / "prompts" / screen_id / f"{asset['id']}.md"
        record = {"kind": "asset_prompt", "status": "completed", "screen_id": screen_id, "asset_id": asset["id"], "path": relative.as_posix(), "checksum": sha256_text(content)}
        rendered.append((destination, content, record))
    for destination, content, _ in rendered:
        if destination.exists() and destination.read_text(encoding="utf-8") != content:
            raise AssetPromptError(f"refusing to overwrite immutable prompt: {destination}")
    records = [record for _, _, record in rendered]
    retained = [item for item in manifest["outputs"] if item["kind"] != "asset_prompt"]
    updated = dict(manifest)
    updated["outputs"] = retained + records
    manifest_before = manifest_path.read_bytes()
    prompts_root = assets_dir / "prompts"
    preexisting_directories = ({prompts_root.resolve()} | {path.resolve() for path in prompts_root.rglob("*") if path.is_dir()}) if prompts_root.exists() else set()
    transaction = Path(tempfile.mkdtemp(prefix=".asset-prompts-txn-", dir=assets_dir))
    staged: list[tuple[Path, Path]] = []
    promoted: list[Path] = []
    try:
        for index, (destination, content, _) in enumerate(rendered):
            if destination.exists():
                continue
            staged_path = transaction / f"{index}.md"
            staged_path.write_text(content, encoding="utf-8")
            staged.append((staged_path, destination))
        for staged_path, destination in staged:
            promoted.append(destination)
            promote_prompt(staged_path, destination)
        atomic_write(manifest_path, json.dumps(updated, ensure_ascii=False, indent=2) + "\n")
    except Exception:
        for destination in reversed(promoted):
            destination.unlink(missing_ok=True)
        restore_bytes(manifest_path, manifest_before)
        raise
    finally:
        shutil.rmtree(transaction, ignore_errors=True)
        if prompts_root.exists():
            owned_directories = [path for path in prompts_root.rglob("*") if path.is_dir() and path.resolve() not in preexisting_directories]
            for directory in sorted(owned_directories, key=lambda path: len(path.parts), reverse=True):
                if not any(directory.iterdir()):
                    directory.rmdir()
            if prompts_root.resolve() not in preexisting_directories and not any(prompts_root.iterdir()):
                prompts_root.rmdir()
    return records


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Render approved asset prompts")
    commands = parser.add_subparsers(dest="command", required=True)
    write = commands.add_parser("write-prompts", help="write confirmed asset prompts")
    write.add_argument("--project-root", type=Path, required=True)
    return parser


def cli_main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        records = write_prompts(args.project_root)
        print(json.dumps({"written": len(records)}, sort_keys=True))
        return 0
    except (AssetPromptError, OSError, KeyError, ValueError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
