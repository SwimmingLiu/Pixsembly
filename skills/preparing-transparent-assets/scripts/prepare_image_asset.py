#!/usr/bin/env python3
"""Deterministically prepare immutable Pixsembly image assets."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections import deque
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter


SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")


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


def require_approval(manifest: dict[str, Any]) -> None:
    required = {"schema_version", "stage", "status", "mode", "revision", "inputs",
                "outputs", "approval", "errors", "created_by"}
    if set(manifest) != required or manifest.get("schema_version") != "1.0" or manifest.get("stage") != "assets":
        raise PreparationError("asset manifest has unsupported envelope")
    if manifest.get("mode") not in {"interactive", "automatic"}:
        raise PreparationError("asset manifest mode is unsupported")
    expected = "user" if manifest["mode"] == "interactive" else "automation"
    approval = manifest.get("approval")
    if (not isinstance(approval, dict) or approval.get("required") is not True
            or approval.get("status") != "approved" or approval.get("approved_by") != expected):
        raise PreparationError("asset manifest approval is required")
    if not isinstance(manifest.get("outputs"), list) or not isinstance(manifest.get("errors"), list):
        raise PreparationError("asset manifest records are malformed")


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
        if needs_transparency is not False:
            raise PreparationError("opaque strategy must disable transparency")
        return strategy
    if mode not in {"key_color", "white_to_alpha"} or needs_transparency is not True:
        raise PreparationError("background_strategy mode must explicitly be opaque, key_color, or white_to_alpha")
    if mode == "key_color":
        parse_color(strategy.get("color"))
        integer(strategy, "threshold", 28, 0, 441)
        integer(strategy, "feather", 12, 0, 441)
        if not isinstance(strategy.get("despill", True), bool):
            raise PreparationError("background_strategy.despill must be boolean")
    else:
        integer(strategy, "threshold", 248, 0, 255)
        integer(strategy, "feather", 8, 0, 255)
    integer(strategy, "edge_contract", 0, 0, 8)
    integer(strategy, "padding", 0, 0, 4096)
    return strategy


def jobs_for(root: Path, plan: dict[str, Any], manifest: dict[str, Any]) -> list[dict[str, Any]]:
    if plan.get("schema_version") != "1.0" or plan.get("stage") != "assets" or not isinstance(plan.get("screens"), list):
        raise PreparationError("asset plan has unsupported envelope")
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
            if not source.is_file() or checksum(source) != record["checksum"]:
                raise PreparationError(f"raw artifact checksum mismatch for {asset_id}")
            output_rel = f"assets/prepared/{screen_id}/{asset_id}.png"
            output = confined(root, output_rel, ("assets", "prepared", screen_id))
            metadata = output.with_suffix(".png.json")
            if output.exists() or metadata.exists():
                raise PreparationError(f"prepared artifact already exists for {asset_id}")
            jobs.append({"screen_id": screen_id, "asset_id": asset_id, "strategy": strategy,
                         "source": source, "source_rel": record["path"], "source_checksum": record["checksum"],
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
    if strategy.get("despill", True):
        dominant = max(range(3), key=lambda index: key[index])
        if key[dominant] > max(key[(dominant + 1) % 3], key[(dominant + 2) % 3]):
            for y in range(rgba.height):
                for x in range(rgba.width):
                    values = list(pixels[x, y])
                    if 0 < values[3] < 255:
                        others = [values[index] for index in range(3) if index != dominant]
                        values[dominant] = min(values[dominant], max(others))
                        pixels[x, y] = tuple(values)
    return rgba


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
    bbox = alpha.getbbox()
    if bbox is None:
        raise PreparationError("transparency strategy removed the complete image")
    cropped = rgba.crop(bbox)
    padding = integer(strategy, "padding", 0, 0, 4096)
    result = Image.new("RGBA", (cropped.width + padding * 2, cropped.height + padding * 2), (0, 0, 0, 0))
    result.paste(cropped, (padding, padding))
    return result


def prepare(source: Path, destination: Path, strategy: dict[str, Any]) -> None:
    if strategy["mode"] == "opaque":
        destination.write_bytes(source.read_bytes())
        return
    with Image.open(source) as image:
        converted = (key_color_to_alpha(image, strategy) if strategy["mode"] == "key_color"
                     else connected_white_to_alpha(image, strategy))
        contract_and_pad(converted, strategy).save(destination, format="PNG", optimize=False)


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
    manifest = read_object(manifest_path)
    require_approval(manifest)
    jobs = jobs_for(root, read_object(assets_root / "assets-plan.json"), manifest)
    if args.dry_run:
        print(json.dumps({"dry_run": True, "assets": [{"screen_id": job["screen_id"],
              "asset_id": job["asset_id"], "mode": job["strategy"]["mode"],
              "output": str(job["output"])} for job in jobs]}, indent=2))
        return 0
    descriptors = preopen_destinations(jobs)
    transaction = Path(tempfile.mkdtemp(prefix=".prepared-assets-txn-", dir=assets_root))
    staged: list[tuple[dict[str, Any], Path, Path, dict[str, Any]]] = []
    promoted: list[tuple[int, str]] = []
    old_manifest = manifest_path.read_bytes()
    try:
        for job in jobs:
            staged_image = transaction / f"{job['screen_id']}--{job['asset_id']}.png"
            prepare(job["source"], staged_image, job["strategy"])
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
        manifest_path.write_bytes(old_manifest)
        raise PreparationError("asset preparation failed; transaction rolled back") from None
    finally:
        shutil.rmtree(transaction, ignore_errors=True)
        for descriptor in descriptors:
            os.close(descriptor)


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
