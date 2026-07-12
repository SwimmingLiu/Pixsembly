#!/usr/bin/env python3
"""Render approved asset-plan entries into deterministic prompt artifacts."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from background_contract import select_key_color


SAFE_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
PLAN_KEYS = {"schema_version", "stage", "status", "review_round", "project_name", "screens"}
SCREEN_KEYS = {"id", "source_image", "width", "height", "checksum", "assets", "candidate_decisions"}
ASSET_KEYS = {"id", "label", "category", "status", "directive", "rationale", "storage", "reference_crop", "history", "source_bbox", "material_risks"}
MANIFEST_KEYS = {"schema_version", "stage", "status", "mode", "revision", "inputs", "outputs", "approval", "errors", "created_by"}
OPAQUE_CATEGORIES = {"full_bleed", "full-bleed", "background_image", "full_bleed_background"}
CHECKSUM = re.compile(r"^sha256:[0-9a-f]{64}$")
HISTORY_KEYS = {"round", "action", "note"}
DECISION_KEYS = {"id", "decision", "directive", "history"}
BBOX_KEYS = {"x", "y", "width", "height", "purpose"}


class AssetPromptError(RuntimeError):
    pass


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


def promote_artifact(staged: Path, destination: Path) -> None:
    promote_prompt(staged, destination)


def restore_bytes(path: Path, content: bytes) -> None:
    temporary = path.with_name(f".{path.name}.rollback")
    temporary.write_bytes(content)
    temporary.replace(path)


def sha256_text(content: str) -> str:
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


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
            required_asset = ASSET_KEYS - {"source_bbox", "material_risks"}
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
            risks = asset.get("material_risks", [])
            if not isinstance(risks, list) or any(not isinstance(risk, str) or not risk.strip() for risk in risks):
                raise AssetPromptError("asset.material_risks must be a list of non-empty strings")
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


def render_prompt(asset: dict[str, Any], screen_id: str, template_dir: Path, key_color: str = "") -> str:
    category = str(asset["category"]).lower()
    opaque = category in OPAQUE_CATEGORIES
    template = (template_dir / ("opaque.md" if opaque else "transparent.md")).read_text(encoding="utf-8")
    values = {
        "asset_id": require_slug(asset["id"], "asset.id"),
        "label": " ".join(require_text(asset["label"], "asset.label").split()),
        "reference_crop": validate_relative_path(asset["reference_crop"], prefix=("assets", "refs", screen_id), field="asset.reference_crop"),
        "key_color": key_color,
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
    rendered: list[tuple[Path, str, dict[str, Any], Path | None, str | None]] = []
    for screen_id, asset in confirmed:
        opaque = str(asset["category"]).lower() in OPAQUE_CATEGORIES
        contract_destination: Path | None = None
        contract_content: str | None = None
        key_color = ""
        reference = assets_dir / Path(asset["reference_crop"]).relative_to("assets")
        if not opaque:
            try:
                with Image.open(reference) as crop:
                    selection = select_key_color(crop, list(asset.get("material_risks", [])))
            except OSError as exc:
                raise AssetPromptError(f"unable to analyze reference crop: {asset['reference_crop']}") from exc
            if selection["status"] != "selected":
                raise AssetPromptError(f"no_safe_key_color: {screen_id}/{asset['id']}")
            key_color = selection["selected_color"]
        content = render_prompt(asset, screen_id, template_dir, key_color)
        relative = Path("assets/prompts") / screen_id / f"{asset['id']}.md"
        destination = assets_dir / "prompts" / screen_id / f"{asset['id']}.md"
        record = {"kind": "asset_prompt", "status": "completed", "screen_id": screen_id, "asset_id": asset["id"], "path": relative.as_posix(), "checksum": sha256_text(content)}
        if not opaque:
            contract_destination = assets_dir / "background-contracts" / screen_id / f"{asset['id']}.json"
            contract = {
                "schema_version": "1.0", "screen_id": screen_id, "asset_id": asset["id"], "mode": "key_color",
                "selected_color": key_color, "threshold_delta_e": 18.0, "feather_delta_e": 8.0,
                "edge_contract": 1, "padding": 8, "despill": True,
                "material_risks": list(asset.get("material_risks", [])), "candidates": selection["candidates"],
                "reference_crop": asset["reference_crop"], "reference_checksum": sha256_file(reference),
                "prompt_path": relative.as_posix(), "prompt_checksum": sha256_text(content),
            }
            contract_content = json.dumps(contract, ensure_ascii=False, indent=2) + "\n"
        rendered.append((destination, content, record, contract_destination, contract_content))
    for destination, content, _, contract_destination, contract_content in rendered:
        for artifact, expected in ((destination, content), (contract_destination, contract_content)):
            if artifact is not None and artifact.exists() and artifact.read_text(encoding="utf-8") != expected:
                raise AssetPromptError(f"refusing to overwrite immutable artifact: {artifact}")
    records = [record for _, _, record, _, _ in rendered]
    retained = [item for item in manifest["outputs"] if item["kind"] != "asset_prompt"]
    updated = dict(manifest)
    updated["outputs"] = retained + records
    manifest_before = manifest_path.read_bytes()
    artifact_roots = (assets_dir / "prompts", assets_dir / "background-contracts")
    preexisting_directories = set()
    for artifact_root in artifact_roots:
        if artifact_root.exists():
            preexisting_directories.update({artifact_root.resolve(), *(path.resolve() for path in artifact_root.rglob("*") if path.is_dir())})
    transaction = Path(tempfile.mkdtemp(prefix=".asset-prompts-txn-", dir=assets_dir))
    staged: list[tuple[Path, Path]] = []
    promoted: list[Path] = []
    try:
        stage_index = 0
        for destination, content, _, contract_destination, contract_content in rendered:
            for artifact, expected, suffix in ((destination, content, ".md"), (contract_destination, contract_content, ".json")):
                if artifact is None or artifact.exists():
                    continue
                staged_path = transaction / f"{stage_index}{suffix}"
                stage_index += 1
                staged_path.write_text(expected, encoding="utf-8")
                staged.append((staged_path, artifact))
        for staged_path, destination in staged:
            promoted.append(destination)
            promote_artifact(staged_path, destination)
        atomic_write(manifest_path, json.dumps(updated, ensure_ascii=False, indent=2) + "\n")
    except Exception:
        for destination in reversed(promoted):
            destination.unlink(missing_ok=True)
        restore_bytes(manifest_path, manifest_before)
        raise
    finally:
        shutil.rmtree(transaction, ignore_errors=True)
        for artifact_root in artifact_roots:
            if not artifact_root.exists():
                continue
            owned_directories = [path for path in artifact_root.rglob("*") if path.is_dir() and path.resolve() not in preexisting_directories]
            for directory in sorted(owned_directories, key=lambda path: len(path.parts), reverse=True):
                if not any(directory.iterdir()):
                    directory.rmdir()
            if artifact_root.resolve() not in preexisting_directories and not any(artifact_root.iterdir()):
                artifact_root.rmdir()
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
