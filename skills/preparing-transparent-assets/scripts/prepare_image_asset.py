#!/usr/bin/env python3
"""Deterministically prepare immutable Pixsembly image assets."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from collections import deque
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter


SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
PLAN_KEYS = {"schema_version", "stage", "status", "review_round", "project_name", "screens"}
SCREEN_KEYS = {"id", "source_image", "width", "height", "checksum", "assets", "candidate_decisions"}
UPSTREAM_ASSET_KEYS = {"id", "label", "category", "status", "directive", "rationale", "storage",
                       "reference_crop", "history", "source_bbox"}
HISTORY_KEYS = {"round", "action", "note"}
DECISION_KEYS = {"id", "decision", "directive", "history"}
BBOX_KEYS = {"x", "y", "width", "height", "purpose"}
MANIFEST_KEYS = {"schema_version", "stage", "status", "mode", "revision", "inputs", "outputs",
                 "approval", "errors", "created_by"}
LIFECYCLE_STATES = {"not_started", "running", "awaiting_approval", "completed", "failed", "stale"}


class PreparationError(RuntimeError):
    pass


def checksum_bytes(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def checksum(path: Path) -> str:
    return checksum_bytes(path.read_bytes())


def read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreparationError(f"unable to read required JSON: {path.name}") from exc
    if not isinstance(value, dict):
        raise PreparationError(f"expected JSON object: {path.name}")
    return value


def confined(root: Path, relative: Any, prefix: tuple[str, ...]) -> Path:
    if not isinstance(relative, str):
        raise PreparationError("artifact path must be relative text")
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or rel.parts[:len(prefix)] != prefix:
        raise PreparationError("artifact path escapes its required directory")
    boundary = (root / ".pixsembly").resolve()
    candidate = root / ".pixsembly" / rel
    try:
        candidate.resolve().relative_to(boundary)
    except ValueError as exc:
        raise PreparationError("artifact path escapes through a link") from exc
    return candidate


def require_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PreparationError(f"{field} must be non-empty text")
    return value


def require_slug(value: Any, field: str) -> str:
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise PreparationError(f"{field} must be a safe ASCII slug")
    return value


def validate_relative_path(value: Any, prefix: tuple[str, ...], field: str) -> str:
    if not isinstance(value, str):
        raise PreparationError(f"{field} must be a relative path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path.parts[:len(prefix)] != prefix or len(path.parts) != len(prefix) + 1:
        raise PreparationError(f"{field} must stay under {'/'.join(prefix)}")
    return value


def validate_history(value: Any, field: str) -> None:
    if not isinstance(value, list):
        raise PreparationError(f"{field} must be a list")
    for event in value:
        if not isinstance(event, dict) or set(event) != HISTORY_KEYS:
            raise PreparationError(f"{field} event has unsupported fields")
        round_number = event["round"]
        if not isinstance(round_number, int) or isinstance(round_number, bool) or round_number < 1:
            raise PreparationError(f"{field}.round must be positive integer")
        require_text(event["action"], f"{field}.action")
        require_text(event["note"], f"{field}.note")


def validate_bbox(value: Any, width: int, height: int) -> None:
    if not isinstance(value, dict) or not set(value).issubset(BBOX_KEYS):
        raise PreparationError("asset.source_bbox has unsupported fields")
    for field in ("x", "y", "width", "height"):
        if not isinstance(value.get(field), int) or isinstance(value.get(field), bool):
            raise PreparationError(f"asset.source_bbox.{field} must be integer")
    if value["x"] < 0 or value["y"] < 0 or value["width"] < 2 or value["height"] < 2:
        raise PreparationError("asset.source_bbox has invalid bounds")
    if value["x"] + value["width"] > width or value["y"] + value["height"] > height:
        raise PreparationError("asset.source_bbox exceeds screen")


def validate_plan(plan: dict[str, Any], root: Path) -> None:
    if not isinstance(plan, dict) or set(plan) != PLAN_KEYS:
        raise PreparationError("assets plan must contain exactly the published top-level fields")
    if plan.get("schema_version") != "1.0" or plan.get("stage") != "assets":
        raise PreparationError("asset plan has unsupported envelope")
    require_text(plan.get("status"), "plan.status")
    require_text(plan.get("project_name"), "plan.project_name")
    review_round = plan.get("review_round")
    if not isinstance(review_round, int) or isinstance(review_round, bool) or review_round < 1:
        raise PreparationError("plan.review_round must be positive integer")
    screens = plan.get("screens")
    if not isinstance(screens, list) or not screens:
        raise PreparationError("plan.screens must be non-empty")
    screen_ids: set[str] = set()
    asset_ids: set[str] = set()
    for screen in screens:
        if not isinstance(screen, dict) or not set(screen).issubset(SCREEN_KEYS):
            raise PreparationError("screen contains unsupported fields")
        for field in ("id", "source_image", "width", "height", "checksum", "assets"):
            if field not in screen:
                raise PreparationError(f"screen missing field: {field}")
        screen_id = require_slug(screen["id"], "screen.id")
        if screen_id in screen_ids:
            raise PreparationError("duplicate screen id")
        screen_ids.add(screen_id)
        source_image = require_text(screen["source_image"], "screen.source_image")
        if not Path(source_image).is_absolute():
            raise PreparationError("screen.source_image must be absolute")
        for dimension in ("width", "height"):
            value = screen[dimension]
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise PreparationError(f"screen.{dimension} must be positive integer")
        if not isinstance(screen["checksum"], str) or not SHA256.fullmatch(screen["checksum"]):
            raise PreparationError("screen.checksum must be sha256")
        if not isinstance(screen["assets"], list):
            raise PreparationError("screen.assets must be a list")
        decisions = screen.get("candidate_decisions", [])
        if not isinstance(decisions, list):
            raise PreparationError("screen.candidate_decisions must be a list")
        decision_ids: set[str] = set()
        for decision in decisions:
            if not isinstance(decision, dict) or set(decision) != DECISION_KEYS:
                raise PreparationError("candidate decision has unsupported fields")
            decision_id = require_slug(decision["id"], "candidate_decision.id")
            if decision_id in decision_ids:
                raise PreparationError("duplicate candidate decision id")
            decision_ids.add(decision_id)
            require_text(decision["decision"], "candidate_decision.decision")
            require_text(decision["directive"], "candidate_decision.directive")
            validate_history(decision["history"], "candidate_decision.history")
        for asset in screen["assets"]:
            allowed = UPSTREAM_ASSET_KEYS | {"background_strategy"}
            required = (UPSTREAM_ASSET_KEYS - {"source_bbox"}) | {"background_strategy"}
            if not isinstance(asset, dict) or not required.issubset(asset) or not set(asset).issubset(allowed):
                raise PreparationError("asset has unsupported or missing fields")
            asset_id = require_slug(asset["id"], "asset.id")
            if asset_id in asset_ids:
                raise PreparationError("duplicate asset id")
            asset_ids.add(asset_id)
            if asset["status"] not in {"proposed", "confirmed", "rejected"}:
                raise PreparationError("asset has unsupported review status")
            for field in ("label", "category", "directive", "rationale"):
                require_text(asset[field], f"asset.{field}")
            if not isinstance(asset["storage"], dict) or set(asset["storage"]) != {"final_path"}:
                raise PreparationError("asset.storage must contain only final_path")
            validate_relative_path(asset["storage"]["final_path"], ("assets", "generated", screen_id), "asset.storage.final_path")
            validate_relative_path(asset["reference_crop"], ("assets", "refs", screen_id), "asset.reference_crop")
            validate_history(asset["history"], "asset.history")
            if "source_bbox" in asset:
                validate_bbox(asset["source_bbox"], screen["width"], screen["height"])
            validate_strategy(asset["background_strategy"])


def require_approval(manifest: dict[str, Any]) -> None:
    if set(manifest) != MANIFEST_KEYS or manifest.get("schema_version") != "1.0" or manifest.get("stage") != "assets":
        raise PreparationError("asset manifest has unsupported envelope")
    if manifest.get("mode") not in {"interactive", "automatic"}:
        raise PreparationError("asset manifest mode is unsupported")
    if manifest.get("status") not in LIFECYCLE_STATES:
        raise PreparationError("asset manifest status is unsupported")
    revision = manifest.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise PreparationError("asset manifest revision must be non-negative integer")
    require_text(manifest.get("created_by"), "manifest.created_by")
    for field in ("inputs", "outputs", "errors"):
        if not isinstance(manifest.get(field), list):
            raise PreparationError(f"asset manifest {field} must be a list")
    expected = "user" if manifest["mode"] == "interactive" else "automation"
    approval = manifest.get("approval")
    if (not isinstance(approval, dict) or set(approval) != {"required", "status", "approved_by"}
            or approval != {"required": True, "status": "approved", "approved_by": expected}):
        raise PreparationError("asset manifest approval is required")
    for item in manifest["outputs"]:
        if not isinstance(item, dict):
            raise PreparationError("manifest output must be an object")
        require_text(item.get("kind"), "manifest.outputs.kind")
        require_text(item.get("status"), "manifest.outputs.status")
        if "path" in item:
            path = item["path"]
            if not isinstance(path, str) or not path or Path(path).is_absolute() or ".." in Path(path).parts:
                raise PreparationError("manifest.outputs.path must be a safe relative path")
        if "checksum" in item and (not isinstance(item["checksum"], str) or not SHA256.fullmatch(item["checksum"])):
            raise PreparationError("manifest.outputs.checksum must be sha256")


def integer(strategy: dict[str, Any], name: str, default: int, low: int, high: int) -> int:
    value = strategy.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise PreparationError(f"background_strategy.{name} must be an integer from {low} to {high}")
    return value


def parse_color(value: Any) -> tuple[int, int, int]:
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise PreparationError("key_color strategy requires a six-digit hex color")
    return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))  # type: ignore[return-value]


def validate_strategy(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PreparationError("an explicit background_strategy is required")
    strategy = json.loads(json.dumps(value))
    mode = strategy.get("mode")
    needs_transparency = strategy.get("needs_transparency")
    if mode == "opaque":
        if set(strategy) != {"needs_transparency", "mode"} or needs_transparency is not False:
            raise PreparationError("opaque strategy must disable transparency")
        return strategy
    if mode not in {"key_color", "white_to_alpha"} or needs_transparency is not True:
        raise PreparationError("background_strategy mode must explicitly be opaque, key_color, or white_to_alpha")
    if mode == "key_color":
        if set(strategy) != {"needs_transparency", "mode", "color", "threshold", "feather", "despill", "edge_contract", "padding"}:
            raise PreparationError("key_color strategy has unsupported or missing fields")
        parse_color(strategy.get("color"))
        integer(strategy, "threshold", 0, 0, 441)
        integer(strategy, "feather", 0, 0, 441)
        if not isinstance(strategy["despill"], bool):
            raise PreparationError("background_strategy.despill must be boolean")
    else:
        if set(strategy) != {"needs_transparency", "mode", "threshold", "feather", "edge_contract", "padding"}:
            raise PreparationError("white_to_alpha strategy has unsupported or missing fields")
        integer(strategy, "threshold", 0, 0, 255)
        integer(strategy, "feather", 0, 0, 255)
    integer(strategy, "edge_contract", 0, 0, 8)
    integer(strategy, "padding", 0, 0, 4096)
    return strategy


def read_raw_no_follow(root: Path, screen_id: str, asset_id: str) -> bytes:
    raw_root = root / ".pixsembly/assets/raw"
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    root_fd = screen_fd = file_fd = None
    try:
        root_fd = os.open(raw_root, directory_flags)
        screen_fd = os.open(screen_id, directory_flags, dir_fd=root_fd)
        file_fd = os.open(f"{asset_id}.png", file_flags, dir_fd=screen_fd)
        metadata = os.fstat(file_fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise PreparationError("raw artifact must be a regular no-follow file")
        chunks = []
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
    except OSError as exc:
        raise PreparationError("raw artifact path contains an unsafe link or missing component") from exc
    finally:
        for descriptor in (file_fd, screen_fd, root_fd):
            if descriptor is not None:
                os.close(descriptor)


def jobs_for(root: Path, plan: dict[str, Any], manifest: dict[str, Any]) -> list[dict[str, Any]]:
    validate_plan(plan, root)
    raw_records: dict[tuple[str, str], dict[str, Any]] = {}
    for record in manifest["outputs"]:
        if not isinstance(record, dict):
            raise PreparationError("manifest output is malformed")
        if record.get("kind") == "asset_raw" and record.get("status") == "completed" and record.get("state") == "generated_raw":
            key = (record.get("screen_id"), record.get("asset_id"))
            if not all(isinstance(item, str) for item in key) or key in raw_records:
                raise PreparationError("raw artifact identity is malformed or duplicated")
            raw_records[key] = record
    jobs: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for screen in plan["screens"]:
        if not isinstance(screen, dict) or not SAFE_ID.fullmatch(str(screen.get("id", ""))) or not isinstance(screen.get("assets"), list):
            raise PreparationError("asset plan screen is malformed")
        screen_id = screen["id"]
        for asset in screen["assets"]:
            if not isinstance(asset, dict) or not SAFE_ID.fullmatch(str(asset.get("id", ""))):
                raise PreparationError("asset plan entry is malformed")
            if asset.get("status") != "confirmed":
                continue
            asset_id = asset["id"]
            key = (screen_id, asset_id)
            if key in seen:
                raise PreparationError("confirmed asset is duplicated")
            seen.add(key)
            strategy = validate_strategy(asset.get("background_strategy"))
            record = raw_records.get(key)
            if record is None:
                raise PreparationError(f"completed raw artifact missing for {asset_id}")
            expected_raw = f"assets/raw/{screen_id}/{asset_id}.png"
            if record.get("path") != expected_raw or not SHA256.fullmatch(str(record.get("checksum", ""))):
                raise PreparationError("raw artifact record is malformed")
            source = confined(root, record["path"], ("assets", "raw", screen_id))
            source_bytes = read_raw_no_follow(root, screen_id, asset_id)
            if checksum_bytes(source_bytes) != record["checksum"]:
                raise PreparationError(f"raw artifact checksum mismatch for {asset_id}")
            output_rel = f"assets/prepared/{screen_id}/{asset_id}.png"
            output = confined(root, output_rel, ("assets", "prepared", screen_id))
            metadata = output.with_suffix(".png.json")
            if output.exists() or metadata.exists():
                raise PreparationError(f"prepared artifact already exists for {asset_id}")
            jobs.append({"screen_id": screen_id, "asset_id": asset_id, "strategy": strategy,
                         "source": source, "source_bytes": source_bytes,
                         "source_rel": record["path"], "source_checksum": record["checksum"],
                         "output": output, "output_rel": output_rel})
    return jobs


def key_color_to_alpha(image: Image.Image, strategy: dict[str, Any]) -> Image.Image:
    rgba = image.convert("RGBA")
    pixels = rgba.load()
    key = parse_color(strategy["color"])
    threshold = integer(strategy, "threshold", 28, 0, 441)
    feather = integer(strategy, "feather", 12, 0, 441)
    for y in range(rgba.height):
        for x in range(rgba.width):
            red, green, blue, alpha = pixels[x, y]
            distance = sum((channel - target) ** 2 for channel, target in zip((red, green, blue), key)) ** 0.5
            if distance <= threshold:
                pixels[x, y] = (red, green, blue, 0)
            elif feather and distance < threshold + feather:
                pixels[x, y] = (red, green, blue, round(alpha * (distance - threshold) / feather))
    return rgba


def despill_semitransparent_edges(rgba: Image.Image, key: tuple[int, int, int]) -> None:
    dominant = max(range(3), key=lambda index: key[index])
    if key[dominant] <= max(key[index] for index in range(3) if index != dominant):
        return
    pixels = rgba.load()
    for y in range(rgba.height):
        for x in range(rgba.width):
            values = list(pixels[x, y])
            if 0 < values[3] < 255:
                others = [values[index] for index in range(3) if index != dominant]
                values[dominant] = min(values[dominant], max(others))
                pixels[x, y] = tuple(values)


def connected_white_to_alpha(image: Image.Image, strategy: dict[str, Any]) -> Image.Image:
    rgba = image.convert("RGBA")
    pixels = rgba.load()
    threshold = integer(strategy, "threshold", 248, 0, 255)
    feather = integer(strategy, "feather", 8, 0, 255)
    candidate = lambda x, y: min(pixels[x, y][:3]) >= threshold - feather
    queue: deque[tuple[int, int]] = deque()
    visited: set[tuple[int, int]] = set()
    for x in range(rgba.width):
        queue.extend(((x, 0), (x, rgba.height - 1)))
    for y in range(rgba.height):
        queue.extend(((0, y), (rgba.width - 1, y)))
    while queue:
        point = queue.popleft()
        x, y = point
        if point in visited or not candidate(x, y):
            continue
        visited.add(point)
        for neighbor in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= neighbor[0] < rgba.width and 0 <= neighbor[1] < rgba.height:
                queue.append(neighbor)
    for x, y in visited:
        red, green, blue, alpha = pixels[x, y]
        brightness = min(red, green, blue)
        new_alpha = 0 if brightness >= threshold else round(alpha * (threshold - brightness) / max(1, feather))
        pixels[x, y] = (red, green, blue, max(0, min(alpha, new_alpha)))
    return rgba


def contract_and_pad(image: Image.Image, strategy: dict[str, Any]) -> Image.Image:
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    for _ in range(integer(strategy, "edge_contract", 0, 0, 8)):
        alpha = alpha.filter(ImageFilter.MinFilter(3))
    rgba.putalpha(alpha)
    if strategy["mode"] == "key_color" and strategy["despill"]:
        despill_semitransparent_edges(rgba, parse_color(strategy["color"]))
    bbox = alpha.getbbox()
    if bbox is None:
        raise PreparationError("transparency strategy removed the complete image")
    cropped = rgba.crop(bbox)
    padding = integer(strategy, "padding", 0, 0, 4096)
    result = Image.new("RGBA", (cropped.width + padding * 2, cropped.height + padding * 2), (0, 0, 0, 0))
    result.paste(cropped, (padding, padding))
    return result


def prepare_bytes(source: bytes, destination: Path, strategy: dict[str, Any]) -> None:
    if strategy["mode"] == "opaque":
        destination.write_bytes(source)
        return
    with Image.open(io.BytesIO(source)) as image:
        converted = (key_color_to_alpha(image, strategy) if strategy["mode"] == "key_color"
                     else connected_white_to_alpha(image, strategy))
        contract_and_pad(converted, strategy).save(destination, format="PNG", optimize=False)


def prepare(source: Path, destination: Path, strategy: dict[str, Any]) -> None:
    prepare_bytes(source.read_bytes(), destination, strategy)


def atomic_manifest(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_name("." + path.name + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def preopen_destinations(jobs: list[dict[str, Any]]) -> list[int]:
    descriptors: list[int] = []
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        for job in jobs:
            job["output"].parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(job["output"].parent, flags)
            for name in (job["output"].name, job["output"].name + ".json"):
                try:
                    os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise PreparationError(f"prepared artifact already exists for {job['asset_id']}")
            job["destination_fd"] = descriptor
            descriptors.append(descriptor)
        return descriptors
    except Exception:
        for descriptor in descriptors:
            os.close(descriptor)
        raise


def run(args: argparse.Namespace) -> int:
    root = Path(args.project_root).expanduser().resolve()
    assets_root = root / ".pixsembly/assets"
    manifest_path = assets_root / "manifest.json"
    descriptors: list[int] = []
    transaction: Path | None = None
    staged: list[tuple[dict[str, Any], Path, Path, dict[str, Any]]] = []
    promoted: list[tuple[int, str]] = []
    old_manifest: bytes | None = None
    try:
        manifest = read_object(manifest_path)
        require_approval(manifest)
        old_manifest = manifest_path.read_bytes()
        jobs = jobs_for(root, read_object(assets_root / "assets-plan.json"), manifest)
        if args.dry_run:
            print(json.dumps({"dry_run": True, "assets": [{"screen_id": job["screen_id"],
                  "asset_id": job["asset_id"], "mode": job["strategy"]["mode"],
                  "output": str(job["output"])} for job in jobs]}, indent=2))
            return 0
        descriptors = preopen_destinations(jobs)
        transaction = Path(tempfile.mkdtemp(prefix=".prepared-assets-txn-", dir=assets_root))
        for job in jobs:
            staged_image = transaction / f"{job['screen_id']}--{job['asset_id']}.png"
            prepare_bytes(job["source_bytes"], staged_image, job["strategy"])
            metadata = {"schema_version": "1.0", "state": "post_processed",
                        "screen_id": job["screen_id"], "asset_id": job["asset_id"],
                        "input_path": job["source_rel"], "input_checksum": job["source_checksum"],
                        "output_path": job["output_rel"], "output_checksum": checksum(staged_image),
                        "background_strategy": job["strategy"]}
            staged_metadata = staged_image.with_suffix(".png.json")
            staged_metadata.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
            staged.append((job, staged_image, staged_metadata, metadata))
        for job, image, metadata_file, metadata in staged:
            descriptor = job["destination_fd"]
            os.link(image, job["output"].name, dst_dir_fd=descriptor)
            promoted.append((descriptor, job["output"].name))
            metadata_name = job["output"].name + ".json"
            os.link(metadata_file, metadata_name, dst_dir_fd=descriptor)
            promoted.append((descriptor, metadata_name))
            manifest["outputs"].append({"kind": "prepared_asset", "status": "completed",
                "state": "post_processed", "screen_id": job["screen_id"], "asset_id": job["asset_id"],
                "path": job["output_rel"], "checksum": metadata["output_checksum"],
                "source_checksum": job["source_checksum"], "background_strategy": job["strategy"]})
        atomic_manifest(manifest_path, manifest)
        return 0
    except Exception:
        for descriptor, name in reversed(promoted):
            try:
                os.unlink(name, dir_fd=descriptor)
            except FileNotFoundError:
                pass
        if old_manifest is not None:
            manifest_path.write_bytes(old_manifest)
        raise PreparationError("asset preparation failed; transaction rolled back") from None
    finally:
        if transaction is not None:
            shutil.rmtree(transaction, ignore_errors=True)
        for descriptor in descriptors:
            try:
                os.close(descriptor)
            except OSError:
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare approved raw image assets deterministically.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    command = subparsers.add_parser("prepare-assets")
    command.add_argument("--project-root", required=True)
    command.add_argument("--dry-run", action="store_true")
    return parser


def cli_main(argv: list[str] | None = None) -> int:
    try:
        return run(build_parser().parse_args(argv))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
