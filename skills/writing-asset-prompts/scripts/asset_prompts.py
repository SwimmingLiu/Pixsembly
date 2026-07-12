#!/usr/bin/env python3
"""Render approved asset-plan entries into deterministic prompt artifacts."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import stat
import secrets
import sys
from pathlib import Path
from typing import Any

from PIL import Image

from background_contract import select_key_color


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


class AssetPromptError(RuntimeError):
    pass


def _write_all(fd: int, content: bytes) -> None:
    view=memoryview(content)
    while view:
        written=os.write(fd,view)
        if written <= 0: raise OSError("short write made no progress")
        view=view[written:]


def _regular_bytes(path: Path) -> tuple[bytes, tuple[int, int]]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise AssetPromptError(f"not a regular file: {path}")
        chunks = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks), (info.st_dev, info.st_ino)
    finally:
        os.close(fd)


def _confined_regular_bytes(base_fd: int, parts: tuple[str, ...]) -> tuple[bytes, tuple[int, int]]:
    directory = os.dup(base_fd)
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory)
            os.close(directory); directory = next_fd
        fd = os.open(parts[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise AssetPromptError("confined input is not a regular file")
            chunks = []
            while True:
                chunk = os.read(fd, 1024 * 1024)
                if not chunk: break
                chunks.append(chunk)
            return b"".join(chunks), (info.st_dev, info.st_ino)
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def _object_from_bytes(content: bytes, path: Path) -> dict[str, Any]:
    try:
        value = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AssetPromptError(f"unable to read JSON object: {path}") from exc
    if not isinstance(value, dict):
        raise AssetPromptError(f"expected JSON object: {path}")
    return value


def read_object(path: Path) -> dict[str, Any]:
    try:
        content, _ = _regular_bytes(path)
        value = json.loads(content.decode("utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AssetPromptError(f"unable to read JSON object: {path}") from exc
    if not isinstance(value, dict):
        raise AssetPromptError(f"expected JSON object: {path}")
    return value


def atomic_write(path: Path, content: str, context: dict[str, Any]) -> None:
    parent_fd = context["dir_fds"].get(path.parent)
    if parent_fd is None:
        raise AssetPromptError("manifest parent was not securely opened")
    temporary = f".{path.name}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent_fd)
    try:
        _write_all(fd, content.encode("utf-8")); os.fsync(fd)
    finally:
        os.close(fd)
    try:
        current = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
        if context["expected_manifest_identity"] != (current.st_dev, current.st_ino):
            raise AssetPromptError("manifest changed during publication")
        os.replace(temporary, path.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        written = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
        context["manifest_written_identity"] = (written.st_dev, written.st_ino)
    except Exception:
        try: os.unlink(temporary, dir_fd=parent_fd)
        except FileNotFoundError: pass
        raise


def promote_prompt(staged_name: str, destination: Path, transaction_fd: int, context: dict[str, Any]) -> None:
    parent_fd = context["dir_fds"].get(destination.parent)
    if parent_fd is None:
        raise AssetPromptError("artifact parent was not securely opened")
    os.link(staged_name, destination.name, src_dir_fd=transaction_fd, dst_dir_fd=parent_fd, follow_symlinks=False)


def promote_artifact(staged_name: str, destination: Path, transaction_fd: int, context: dict[str, Any]) -> None:
    promote_prompt(staged_name, destination, transaction_fd, context)


def restore_bytes(path: Path, content: bytes, context: dict[str, Any]) -> None:
    parent_fd = context["dir_fds"].get(path.parent)
    if parent_fd is None or context.get("manifest_written_identity") is None:
        return
    current = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
    if (current.st_dev, current.st_ino) != context["manifest_written_identity"]:
        return
    temporary = f".{path.name}.rollback"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent_fd)
    try: _write_all(fd, content); os.fsync(fd)
    finally: os.close(fd)
    os.replace(temporary, path.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)


def sha256_text(content: str) -> str:
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    content, _ = _regular_bytes(path)
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _open_directory_chain(base_fd: int, base_path: Path, parts: tuple[str, ...], context: dict[str, Any]) -> int:
    current = os.dup(base_fd)
    current_path = base_path
    try:
        for part in parts:
            try:
                os.mkdir(part, 0o755, dir_fd=current)
            except FileExistsError:
                pass
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=current)
            os.close(current); current = next_fd; current_path /= part
        context["dir_fds"][current_path] = current
        return current
    except Exception:
        os.close(current); raise


def validate_background_contract(contract: dict[str, Any]) -> None:
    required = {"schema_version", "revision", "screen_id", "asset_id", "mode", "selected_color", "threshold_delta_e", "feather_delta_e", "edge_contract", "padding", "despill", "material_risks", "candidates", "reference_crop", "reference_checksum", "prompt_path", "prompt_checksum"}
    if set(contract) != required or contract.get("schema_version") != "1.0" or contract.get("mode") != "key_color":
        raise AssetPromptError("background contract has unsupported fields")
    if not isinstance(contract.get("revision"), int) or isinstance(contract["revision"], bool) or contract["revision"] < 1:
        raise AssetPromptError("background contract revision is invalid")
    candidates = contract.get("candidates")
    if not isinstance(candidates, list) or len(candidates) != 6:
        raise AssetPromptError("background contract requires six candidates")
    colors = [item.get("color") for item in candidates if isinstance(item, dict)]
    candidate_keys = {"color", "minimum_delta_e", "edge_minimum_delta_e", "conflict_ratio", "minimum_required_delta_e", "dominant_minimum_delta_e", "protected_minimum_delta_e", "score", "decision", "reason"}
    for item in candidates:
        if not isinstance(item, dict) or set(item) != candidate_keys:
            raise AssetPromptError("background contract candidate evidence is malformed")
        for field in candidate_keys - {"color", "decision", "reason"}:
            if not isinstance(item[field], (int, float)) or isinstance(item[field], bool) or not math.isfinite(item[field]):
                raise AssetPromptError("background contract candidate metric must be numeric")
        for field in ("minimum_delta_e", "edge_minimum_delta_e", "minimum_required_delta_e", "dominant_minimum_delta_e", "protected_minimum_delta_e"):
            if not 0 <= item[field] <= 200: raise AssetPromptError("background contract candidate metric is out of bounds")
        if not 0 <= item["conflict_ratio"] <= 1 or item.get("decision") not in {"selected", "rejected"} or not isinstance(item.get("reason"), str) or not item["reason"].strip():
            raise AssetPromptError("background contract candidate evidence is malformed")
    selected = [item for item in candidates if isinstance(item, dict) and item.get("decision") == "selected"]
    palette = {"#00ff00", "#ff00ff", "#00ffff", "#0000ff", "#ff0000", "#ffff00"}
    if contract.get("selected_color") not in palette or len(colors) != 6 or set(colors) != palette or len(selected) != 1 or selected[0].get("color") != contract.get("selected_color"):
        raise AssetPromptError("background contract candidate semantics are invalid")
    for field in ("threshold_delta_e", "feather_delta_e"):
        if not isinstance(contract.get(field), (int, float)) or isinstance(contract[field], bool) or not math.isfinite(contract[field]) or not 0 <= contract[field] <= 200:
            raise AssetPromptError("background contract delta is invalid")
    if contract["threshold_delta_e"] <= 0 or not isinstance(contract.get("edge_contract"), int) or isinstance(contract["edge_contract"], bool) or not 0 <= contract["edge_contract"] <= 8:
        raise AssetPromptError("background contract edge is invalid")
    if not isinstance(contract.get("padding"), int) or isinstance(contract["padding"], bool) or not 0 <= contract["padding"] <= 4096 or not isinstance(contract.get("despill"), bool):
        raise AssetPromptError("background contract processing fields are invalid")
    risks=contract.get("material_risks")
    if not isinstance(risks,list) or any(not isinstance(risk,str) or not risk.strip() for risk in risks) or len(set(risks))!=len(risks):
        raise AssetPromptError("background contract material risks are invalid")
    screen_id,asset_id=contract.get("screen_id"),contract.get("asset_id")
    if not isinstance(screen_id,str) or not SAFE_SLUG.fullmatch(screen_id) or not isinstance(asset_id,str) or not SAFE_SLUG.fullmatch(asset_id):
        raise AssetPromptError("background contract identity is invalid")
    if contract.get("reference_crop") != f"assets/refs/{screen_id}/{asset_id}-crop.png" or contract.get("prompt_path") != f"assets/prompts/{screen_id}/{asset_id}.r{contract['revision']}.md":
        raise AssetPromptError("background contract paths are invalid")
    if any(not isinstance(contract.get(field),str) or not CHECKSUM.fullmatch(contract[field]) for field in ("reference_checksum","prompt_checksum")):
        raise AssetPromptError("background contract checksums are invalid")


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
            risks = asset.get("material_risks", [])
            if not isinstance(risks, list) or any(not isinstance(risk, str) or not risk.strip() for risk in risks):
                raise AssetPromptError("asset.material_risks must be a list of non-empty strings")
            if "needs_transparency" in asset and not isinstance(asset["needs_transparency"], bool):
                raise AssetPromptError("asset.needs_transparency must be boolean")
            storage = asset.get("storage")
            if not isinstance(storage, dict) or set(storage) != {"final_path"}:
                raise AssetPromptError("asset.storage must contain only final_path")
            validate_relative_path(storage["final_path"], prefix=("assets", "generated", screen_id), field="asset.storage.final_path")
            validate_history(asset.get("history"), "asset.history")
            if "source_bbox" in asset:
                validate_bbox(asset["source_bbox"], width=screen["width"], height=screen["height"])
            reference = validate_relative_path(asset.get("reference_crop"), prefix=("assets", "refs", screen_id), field="asset.reference_crop")
            if asset["status"] == "confirmed":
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


def apply_key_color_choice(selection: dict[str, Any], color: str) -> dict[str, Any]:
    """Apply an explicit approval only when measured evidence says the color is safe."""
    color = color.lower()
    candidates = selection.get("candidates", [])
    chosen = next((item for item in candidates if item.get("color") == color), None)
    if (chosen is None or chosen.get("minimum_delta_e", -1) < chosen.get("minimum_required_delta_e", 0)
            or chosen.get("edge_minimum_delta_e", -1) < 12.0 or chosen.get("conflict_ratio", 1) > 0.01):
        raise AssetPromptError(f"requested key color is not measured safe: {color}")
    result = json.loads(json.dumps(selection))
    for item in result["candidates"]:
        item["decision"] = "selected" if item["color"] == color else "rejected"
        item["reason"] = ("explicitly approved measured-safe candidate" if item["color"] == color
                          else "measured-safe candidate not explicitly approved")
    result.update(status="selected", selected_color=color)
    return result


def _write_prompts_open(root: Path, assets_dir: Path, assets_fd: int, context: dict[str, Any], key_color_choice: str = "") -> list[dict[str, Any]]:
    context["dir_fds"][assets_dir] = os.dup(assets_fd)
    plan_path = assets_dir / "assets-plan.json"
    plan_bytes, _ = _confined_regular_bytes(assets_fd, ("assets-plan.json",))
    plan = _object_from_bytes(plan_bytes, plan_path)
    manifest_path = assets_dir / "manifest.json"
    manifest_before, manifest_identity = _confined_regular_bytes(assets_fd, ("manifest.json",))
    context.update(expected_manifest_identity=manifest_identity, manifest_written_identity=None)
    manifest = _object_from_bytes(manifest_before, manifest_path)
    confirmed = validate_plan(plan, root)
    validate_manifest(manifest)
    template_dir = Path(__file__).resolve().parents[1] / "templates"
    rendered: list[tuple[Path, str, dict[str, Any], Path | None, str | None]] = []
    for screen_id, asset in confirmed:
        opaque = not asset.get("needs_transparency", str(asset["category"]).lower() not in OPAQUE_CATEGORIES)
        contract_destination: Path | None = None
        contract_content: str | None = None
        key_color = ""
        reference = assets_dir / Path(asset["reference_crop"]).relative_to("assets")
        if not opaque:
            try:
                reference_bytes, _ = _confined_regular_bytes(assets_fd, tuple(reference.relative_to(assets_dir).parts))
                with Image.open(io.BytesIO(reference_bytes)) as crop:
                    selection = select_key_color(crop, list(asset.get("material_risks", [])))
                    if key_color_choice:
                        selection = apply_key_color_choice(selection, key_color_choice)
            except OSError as exc:
                raise AssetPromptError(f"unable to analyze reference crop: {asset['reference_crop']}") from exc
            if selection["status"] != "selected":
                raise AssetPromptError(f"no_safe_key_color: {screen_id}/{asset['id']}")
            key_color = selection["selected_color"]
        content = render_prompt(asset, screen_id, template_dir, key_color)
        revision = 1
        relative = Path("assets/prompts") / screen_id / f"{asset['id']}.r{revision}.md"
        destination = assets_dir / "prompts" / screen_id / f"{asset['id']}.r{revision}.md"
        record = {"kind": "asset_prompt", "status": "completed", "screen_id": screen_id, "asset_id": asset["id"], "path": relative.as_posix(), "checksum": sha256_text(content)}
        if not opaque:
            contract_destination = assets_dir / "background-contracts" / screen_id / f"{asset['id']}.r{revision}.json"
            contract = {
                "schema_version": "1.0", "revision": revision, "screen_id": screen_id, "asset_id": asset["id"], "mode": "key_color",
                "selected_color": key_color, "threshold_delta_e": 18.0, "feather_delta_e": 8.0,
                "edge_contract": 1, "padding": 8, "despill": True,
                "material_risks": list(asset.get("material_risks", [])), "candidates": selection["candidates"],
                "reference_crop": asset["reference_crop"], "reference_checksum": "sha256:" + hashlib.sha256(reference_bytes).hexdigest(),
                "prompt_path": relative.as_posix(), "prompt_checksum": sha256_text(content),
            }
            contract_content = json.dumps(contract, ensure_ascii=False, indent=2) + "\n"
            validate_background_contract(contract)
        rendered.append((destination, content, record, contract_destination, contract_content))
    for destination, content, _, contract_destination, contract_content in rendered:
        for artifact, expected in ((destination, content), (contract_destination, contract_content)):
            if artifact is not None and artifact.exists():
                existing, _ = _confined_regular_bytes(assets_fd, tuple(artifact.relative_to(assets_dir).parts))
                if existing.decode("utf-8") != expected:
                    raise AssetPromptError(f"refusing to overwrite immutable artifact: {artifact}")
    records = [record for _, _, record, _, _ in rendered]
    contract_records = []
    for _, _, _, destination, content in rendered:
        if destination is not None and content is not None:
            contract_records.append({"kind": "background_contract", "status": "completed", "screen_id": destination.parent.name,
                                     "asset_id": destination.name.split(".r", 1)[0], "revision": int(destination.stem.rsplit(".r", 1)[1]), "path": f"assets/background-contracts/{destination.parent.name}/{destination.name}",
                                     "checksum": sha256_text(content)})
    retained = [item for item in manifest["outputs"] if item["kind"] not in {"asset_prompt", "background_contract"}]
    updated = dict(manifest)
    updated["outputs"] = retained + records + contract_records
    artifact_roots = (assets_dir / "prompts", assets_dir / "background-contracts")
    preexisting_directories = set()
    for artifact_root in artifact_roots:
        if artifact_root.exists():
            preexisting_directories.update({artifact_root.resolve(), *(path.resolve() for path in artifact_root.rglob("*") if path.is_dir())})
    transaction_name = f".asset-prompts-txn-{secrets.token_hex(8)}"
    transaction_created = False
    transaction_fd: int | None = None
    staged: list[tuple[str, Path]] = []
    promoted: list[Path] = []
    try:
        os.mkdir(transaction_name, 0o700, dir_fd=assets_fd); transaction_created = True
        transaction_fd = os.open(transaction_name, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=assets_fd)
        for destination, _, _, contract_destination, _ in rendered:
            for parent in (destination.parent, contract_destination.parent if contract_destination else None):
                if parent is not None and parent not in context["dir_fds"]:
                    relative_parts = parent.relative_to(assets_dir).parts
                    _open_directory_chain(assets_fd, assets_dir, relative_parts, context)
        stage_index = 0
        for destination, content, _, contract_destination, contract_content in rendered:
            for artifact, expected, suffix in ((destination, content, ".md"), (contract_destination, contract_content, ".json")):
                if artifact is None or artifact.exists():
                    continue
                staged_name = f"{stage_index}{suffix}"
                stage_index += 1
                fd = os.open(staged_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=transaction_fd)
                try: _write_all(fd, expected.encode("utf-8")); os.fsync(fd)
                finally: os.close(fd)
                staged.append((staged_name, artifact))
        for staged_name, destination in staged:
            promoted.append(destination)
            promote_artifact(staged_name, destination, transaction_fd, context)
        atomic_write(manifest_path, json.dumps(updated, ensure_ascii=False, indent=2) + "\n", context)
    except Exception:
        for staged_name, destination in reversed(staged):
            parent_fd = context["dir_fds"].get(destination.parent)
            if parent_fd is None:
                continue
            try:
                source = os.stat(staged_name, dir_fd=transaction_fd, follow_symlinks=False); current = os.stat(destination.name, dir_fd=parent_fd, follow_symlinks=False)
                if (source.st_dev, source.st_ino) == (current.st_dev, current.st_ino):
                    os.unlink(destination.name, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
        restore_bytes(manifest_path, manifest_before, context)
        raise
    finally:
        if transaction_fd is not None:
            for staged_name, _ in staged:
                try: os.unlink(staged_name, dir_fd=transaction_fd)
                except FileNotFoundError: pass
            os.close(transaction_fd)
        if transaction_created:
            try: os.rmdir(transaction_name, dir_fd=assets_fd)
            except FileNotFoundError: pass
        for artifact_root in artifact_roots:
            if not artifact_root.exists():
                continue
            if artifact_root.is_symlink():
                continue
            owned_directories = [path for path in artifact_root.rglob("*") if path.is_dir() and path.resolve() not in preexisting_directories]
            for directory in sorted(owned_directories, key=lambda path: len(path.parts), reverse=True):
                if not any(directory.iterdir()):
                    directory.rmdir()
            if artifact_root.resolve() not in preexisting_directories and not any(artifact_root.iterdir()):
                artifact_root.rmdir()
        for fd in set(context["dir_fds"].values()):
            try: os.close(fd)
            except OSError: pass
        context["dir_fds"].clear()
    return records


def write_prompts(project_root: Path, key_color_choice: str = "") -> list[dict[str, Any]]:
    root = Path(os.path.abspath(project_root.expanduser()))
    opened: list[int] = []
    context: dict[str, Any] = {"dir_fds": {}}
    try:
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)); opened.append(root_fd)
        pixsembly_fd = os.open(".pixsembly", os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=root_fd); opened.append(pixsembly_fd)
        assets_fd = os.open("assets", os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=pixsembly_fd); opened.append(assets_fd)
        return _write_prompts_open(root, root / ".pixsembly/assets", assets_fd, context, key_color_choice)
    finally:
        for fd in reversed(opened):
            try: os.close(fd)
            except OSError: pass
        for fd in set(context["dir_fds"].values()):
            try: os.close(fd)
            except OSError: pass
        context["dir_fds"].clear()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Render approved asset prompts")
    commands = parser.add_subparsers(dest="command", required=True)
    write = commands.add_parser("write-prompts", help="write confirmed asset prompts")
    write.add_argument("--project-root", type=Path, required=True)
    write.add_argument("--key-color", default="", help="explicit measured-safe palette color approval")
    return parser


def cli_main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        records = write_prompts(args.project_root, args.key_color)
        print(json.dumps({"written": len(records)}, sort_keys=True))
        return 0
    except (AssetPromptError, OSError, KeyError, ValueError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
