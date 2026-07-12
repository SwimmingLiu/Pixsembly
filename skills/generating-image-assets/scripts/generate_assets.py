#!/usr/bin/env python3
"""Generate immutable, unprocessed image assets from approved Pixsembly inputs."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import io
import stat
from pathlib import Path
from typing import Any
from PIL import Image

_IMAGE_PATH = Path(__file__).with_name("generate_image.py")
_SPEC = importlib.util.spec_from_file_location("pixsembly_asset_generate_image", _IMAGE_PATH)
_IMAGE = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
sys.modules[_SPEC.name] = _IMAGE
_SPEC.loader.exec_module(_IMAGE)
generate_raw = _IMAGE.generate_raw

def _local_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec); assert spec.loader is not None
    sys.modules[spec.name] = module; spec.loader.exec_module(module); return module

_PLAN_CONTRACT = _local_module("pixsembly_asset_plan_contract", "plan_contract.py")
_MANIFEST_CONTRACT = _local_module("pixsembly_asset_manifest_contract", "manifest_contract.py")
_BACKGROUND_VALIDATION = _local_module("pixsembly_asset_background_validation", "background_validation.py")

SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
SHA = re.compile(r"^sha256:[0-9a-f]{64}$")


class GenerationError(RuntimeError):
    pass


def checksum(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def checksum_bytes(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def nofollow_read(root: Path, relative: str) -> bytes:
    """Read a confined regular file without following any path component."""
    parts = Path(relative).parts
    if not parts or Path(relative).is_absolute() or ".." in parts:
        raise GenerationError("unsafe artifact path")
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptors: list[int] = []
    try:
        current = os.open(root, directory_flags); descriptors.append(current)
        for component in parts[:-1]:
            current = os.open(component, directory_flags, dir_fd=current); descriptors.append(current)
        descriptor = os.open(parts[-1], file_flags, dir_fd=current); descriptors.append(descriptor)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise GenerationError("artifact must be a regular file")
        chunks = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk: return b"".join(chunks)
            chunks.append(chunk)
    except OSError as exc:
        raise GenerationError("unable to safely read required artifact") from exc
    finally:
        for descriptor in reversed(descriptors): os.close(descriptor)


def read_object_bytes(content: bytes, name: str) -> dict[str, Any]:
    try: value = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc: raise GenerationError(f"unable to read required JSON: {name}") from exc
    if not isinstance(value, dict): raise GenerationError(f"expected JSON object: {name}")
    return value


def read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GenerationError(f"unable to read required JSON: {path.name}") from exc
    if not isinstance(value, dict):
        raise GenerationError(f"expected JSON object: {path.name}")
    return value


def confined(root: Path, relative: Any, prefix: tuple[str, ...]) -> Path:
    if not isinstance(relative, str):
        raise GenerationError("artifact path must be relative text")
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or rel.parts[:len(prefix)] != prefix:
        raise GenerationError("artifact path escapes its required directory")
    candidate = root / ".pixsembly" / rel
    boundary = (root / ".pixsembly").resolve()
    try:
        candidate.resolve().relative_to(boundary)
    except ValueError as exc:
        raise GenerationError("artifact destination escapes through a link") from exc
    return candidate


def validate_manifest(value: dict[str, Any]) -> None:
    try: _MANIFEST_CONTRACT.validate_manifest(value)
    except ValueError as exc: raise GenerationError(str(exc)) from None
    if set(value) != set(_MANIFEST_CONTRACT.REQUIRED_MANIFEST_FIELDS) or value.get("schema_version") != "1.0" or value.get("stage") != "assets":
        raise GenerationError("asset manifest has unsupported envelope")
    approval = value.get("approval")
    expected_approver = "user" if value.get("mode") == "interactive" else "automation"
    if (not isinstance(approval, dict) or approval.get("required") is not True
            or approval.get("status") != "approved" or approval.get("approved_by") != expected_approver):
        raise GenerationError("asset manifest approval is required")
    if not isinstance(value.get("outputs"), list) or not isinstance(value.get("errors"), list):
        raise GenerationError("asset manifest has malformed records")


def missing_asset_ids(root: Path, plan: dict[str, Any], manifest: dict[str, Any]) -> list[tuple[str, str]]:
    """Return confirmed/planned asset identities without a valid persisted raw output."""
    completed: set[tuple[str, str]] = set()
    for record in manifest.get("outputs", []):
        if not isinstance(record, dict) or record.get("kind") not in {"raw_asset", "asset_raw"} or record.get("status") != "completed":
            continue
        screen_id, asset_id, relative = record.get("screen_id"), record.get("asset_id"), record.get("path")
        if not all(isinstance(value, str) for value in (screen_id, asset_id, relative)):
            continue
        path = root / ".pixsembly" / relative
        expected = record.get("checksum")
        raw_root = (root / ".pixsembly/assets/raw").resolve()
        if SHA.fullmatch(str(expected)) and path.resolve().is_relative_to(raw_root) and path.is_file() and expected == checksum(path):
            completed.add((screen_id, asset_id))
    missing = []
    for screen in plan.get("screens", []):
        for asset in screen.get("assets", []):
            key = (screen.get("id"), asset.get("id"))
            if all(isinstance(value, str) for value in key) and key not in completed:
                missing.append(key)
    return missing


def requests_for(root: Path, plan: dict[str, Any], manifest: dict[str, Any]) -> list[dict[str, Any]]:
    try: _PLAN_CONTRACT.validate_plan(plan, root)
    except _PLAN_CONTRACT.AssetPromptError as exc: raise GenerationError(str(exc)) from None
    prompt_records: dict[tuple[str, str], dict[str, Any]] = {}
    contract_records: dict[tuple[str, str], dict[str, Any]] = {}
    for item in manifest["outputs"]:
        if not isinstance(item, dict):
            raise GenerationError("malformed manifest output")
        if "path" in item:
            path = item["path"]
            if not isinstance(path, str) or Path(path).is_absolute() or ".." in Path(path).parts:
                raise GenerationError("malformed manifest output path")
        if "checksum" in item and not SHA.fullmatch(str(item["checksum"])):
            raise GenerationError("malformed manifest output checksum")
        if item.get("kind") == "asset_prompt" and item.get("status") == "completed":
            key = (str(item.get("screen_id", "dashboard")), str(item.get("asset_id", "")))
            if key in prompt_records: raise GenerationError("duplicate asset prompt record")
            prompt_records[key] = item
        if item.get("kind") == "background_contract" and item.get("status") == "completed":
            key = (str(item.get("screen_id", "")), str(item.get("asset_id", "")))
            if key in contract_records: raise GenerationError("duplicate background contract record")
            contract_records[key] = item
    result = []
    missing = set(missing_asset_ids(root, plan, manifest))
    seen: set[tuple[str, str]] = set()
    for screen in plan["screens"]:
        if not isinstance(screen, dict) or not SAFE.fullmatch(str(screen.get("id", ""))) or not isinstance(screen.get("assets"), list):
            raise GenerationError("malformed screen")
        screen_id = screen["id"]
        for dimension in ("width", "height"):
            if not isinstance(screen.get(dimension), int) or isinstance(screen[dimension], bool) or screen[dimension] < 1:
                raise GenerationError(f"screen.{dimension} must be positive integer")
        for asset in screen["assets"]:
            if not isinstance(asset, dict) or not SAFE.fullmatch(str(asset.get("id", ""))):
                raise GenerationError("malformed asset")
            if asset.get("status") != "confirmed":
                continue
            required = {"id", "label", "category", "status", "directive", "rationale", "storage", "reference_crop", "history"}
            if not required.issubset(asset):
                raise GenerationError("confirmed asset is missing required fields")
            asset_id = asset["id"]; key = (screen_id, asset_id)
            if key in seen:
                raise GenerationError("duplicate confirmed asset")
            seen.add(key)
            if key not in missing:
                continue
            record = prompt_records.get(key)
            if record is None:
                # Older prompt writers omitted screen_id; asset ids are globally unique.
                matches = [v for (s, a), v in prompt_records.items() if a == asset_id]
                if len(matches) != 1:
                    raise GenerationError(f"approved prompt record missing for {asset_id}")
                record = matches[0]
            expected_prompt = f"assets/prompts/{screen_id}/{asset_id}.md"
            if record.get("path") != expected_prompt or not SHA.fullmatch(str(record.get("checksum", ""))):
                raise GenerationError("prompt contract is malformed")
            prompt_path = confined(root, record["path"], ("assets", "prompts", screen_id))
            reference_path = confined(root, asset.get("reference_crop"), ("assets", "refs", screen_id))
            prompt_bytes = nofollow_read(root, ".pixsembly/" + record["path"])
            reference_bytes = nofollow_read(root, ".pixsembly/" + asset["reference_crop"])
            if checksum_bytes(prompt_bytes) != record["checksum"]:
                raise GenerationError(f"prompt checksum mismatch for {asset_id}")
            contract_record = contract_records.get(key)
            expected_contract = f"assets/background-contracts/{screen_id}/{asset_id}.json"
            if (contract_record is None or contract_record.get("path") != expected_contract
                    or not SHA.fullmatch(str(contract_record.get("checksum", "")))):
                raise GenerationError(f"approved background contract missing for {asset_id}")
            contract_path = confined(root, expected_contract, ("assets", "background-contracts", screen_id))
            contract_bytes = nofollow_read(root, ".pixsembly/" + expected_contract)
            if checksum_bytes(contract_bytes) != contract_record["checksum"]:
                raise GenerationError(f"background contract checksum mismatch for {asset_id}")
            contract = read_object_bytes(contract_bytes, contract_path.name)
            try: _PLAN_CONTRACT.validate_background_contract(contract, screen_id=screen_id, asset_id=asset_id)
            except _PLAN_CONTRACT.AssetPromptError as exc: raise GenerationError(str(exc)) from None
            if (contract["prompt_path"] != record["path"] or contract["prompt_checksum"] != record["checksum"]
                    or contract["reference_crop"] != asset["reference_crop"]
                    or contract["reference_checksum"] != checksum_bytes(reference_bytes)):
                raise GenerationError(f"background contract checksum binding mismatch for {asset_id}")
            output_rel = f"assets/raw/{screen_id}/{asset_id}.png"
            output = confined(root, output_rel, ("assets", "raw", screen_id))
            metadata = output.with_suffix(".png.json")
            if output.exists() or metadata.exists():
                raise GenerationError(f"raw artifact already exists for {asset_id}")
            result.append({"screen_id": screen_id, "asset_id": asset_id, "prompt_path": prompt_path,
                           "prompt_checksum": record["checksum"], "reference_path": reference_path,
                           "prompt_bytes": prompt_bytes, "reference_bytes": reference_bytes,
                           "reference_checksum": checksum_bytes(reference_bytes), "contract": contract,
                           "contract_path": contract_path, "contract_checksum": contract_record["checksum"],
                           "output": output, "output_rel": output_rel})
    return result


def atomic_manifest(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_name("." + path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)

def commit_final_manifest(path: Path, value: dict[str, Any]) -> None:
    atomic_manifest(path, value)


def preopen_destinations(jobs: list[dict[str, Any]]) -> list[int]:
    fds = []
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        for job in jobs:
            job["output"].parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(job["output"].parent, flags)
            for name in (job["output"].name, job["output"].name + ".json"):
                try:
                    os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise GenerationError(f"raw artifact already exists for {job['asset_id']}")
            job["destination_fd"] = fd; fds.append(fd)
        return fds
    except Exception:
        for fd in fds:
            os.close(fd)
        raise


def run(args: argparse.Namespace) -> int:
    root = Path(args.project_root).expanduser().resolve()
    asset_root = root / ".pixsembly/assets"
    manifest_path = asset_root / "manifest.json"
    manifest = read_object_bytes(nofollow_read(root, ".pixsembly/assets/manifest.json"), "manifest.json"); validate_manifest(manifest)
    plan = read_object_bytes(nofollow_read(root, ".pixsembly/assets/assets-plan.json"), "assets-plan.json")
    jobs = requests_for(root, plan, manifest)
    if args.dry_run:
        print(json.dumps({"dry_run": True, "requests": [{"screen_id": j["screen_id"], "asset_id": j["asset_id"],
              "prompt": str(j["prompt_path"]), "reference_crop": str(j["reference_path"]), "output": str(j["output"])} for j in jobs]}, indent=2))
        return 0
    destination_fds = preopen_destinations(jobs)
    original_manifest = json.loads(json.dumps(manifest))
    txn = Path(tempfile.mkdtemp(prefix=".raw-assets-txn-", dir=asset_root))
    staged = []
    try:
        for job in jobs:
            snapshot_dir = txn / f"inputs--{job['screen_id']}--{job['asset_id']}"; snapshot_dir.mkdir()
            prompt_snapshot = snapshot_dir / job["prompt_path"].name; prompt_snapshot.write_bytes(job["prompt_bytes"])
            reference_snapshot = snapshot_dir / job["reference_path"].name; reference_snapshot.write_bytes(job["reference_bytes"])
            job["prompt_snapshot"] = prompt_snapshot; job["reference_snapshot"] = reference_snapshot
            manifest["outputs"] = [item for item in manifest["outputs"] if not (item.get("kind") == "asset_raw" and item.get("screen_id") == job["screen_id"] and item.get("asset_id") == job["asset_id"] and item.get("status") != "completed")]
            manifest["outputs"].append({"kind": "asset_raw", "status": "pending", "state": "generating",
                "screen_id": job["screen_id"], "asset_id": job["asset_id"], "path": job["output_rel"], "attempts": 0})
            atomic_manifest(manifest_path, manifest)
            last_error = None
            for attempt in range(1, args.max_attempts + 1):
                job["attempts"] = attempt
                next(item for item in manifest["outputs"] if item.get("kind") == "asset_raw" and item.get("status") == "pending" and item.get("screen_id") == job["screen_id"] and item.get("asset_id") == job["asset_id"])["attempts"] = attempt
                atomic_manifest(manifest_path, manifest)
                try:
                    image, mime, provider, model = generate_raw(prompt=job["prompt_bytes"].decode("utf-8").strip(),
                        reference_path=job["reference_snapshot"], model=args.model, provider=args.provider,
                        api_key=args.api_key, base_url=args.base_url)
                    break
                except Exception:
                    last_error = "provider request failed (details redacted)"
            else:
                raise GenerationError(f"{job['asset_id']}: {last_error}")
            staged_image = txn / f"{job['screen_id']}--{job['asset_id']}.png"; staged_image.write_bytes(image)
            try:
                with Image.open(io.BytesIO(image)) as raw_image:
                    raw_image.load()
                    validation = _BACKGROUND_VALIDATION.validate_raw_background(raw_image, job["contract"])
            except Exception:
                raise GenerationError(f"{job['asset_id']}: raw image validation failed") from None
            raw_checksum = checksum(staged_image)
            validation.update({"raw_checksum": raw_checksum, "prompt_checksum": job["prompt_checksum"],
                               "contract_checksum": job["contract_checksum"]})
            if validation["status"] != "passed":
                job["failure_code"] = validation["failure_code"]
                raise GenerationError(f"{job['asset_id']}: background validation failed")
            metadata_value = {"schema_version": "1.0", "state": "generated_raw", "attempts": attempt,
                "screen_id": job["screen_id"], "asset_id": job["asset_id"], "prompt_path": job["prompt_path"].relative_to(root / ".pixsembly").as_posix(),
                "prompt_checksum": job["prompt_checksum"], "reference_crop": job["reference_path"].relative_to(root / ".pixsembly").as_posix(),
                "reference_checksum": job["reference_checksum"], "provider": provider, "model": model, "mime_type": mime,
                "background_contract_path": job["contract_path"].relative_to(root / ".pixsembly").as_posix(),
                "background_contract_checksum": job["contract_checksum"], "background_validation": validation,
                "output_path": job["output_rel"], "output_checksum": raw_checksum}
            staged_meta = staged_image.with_suffix(".png.json"); staged_meta.write_text(json.dumps(metadata_value, indent=2) + "\n")
            staged.append((job, staged_image, staged_meta, metadata_value))
        promoted: list[tuple[int, str]] = []
        old_manifest = manifest_path.read_bytes()
        try:
            for job, image, meta, value in staged:
                os.link(image, job["output"].name, dst_dir_fd=job["destination_fd"]); promoted.append((job["destination_fd"], job["output"].name))
                destination_meta = job["output"].with_suffix(".png.json")
                try: os.link(meta, destination_meta.name, dst_dir_fd=job["destination_fd"])
                except Exception:
                    os.unlink(job["output"].name, dir_fd=job["destination_fd"]); promoted.pop(); raise
                promoted.append((job["destination_fd"], destination_meta.name))
                manifest["outputs"] = [item for item in manifest["outputs"] if not (item.get("kind") == "asset_raw" and item.get("asset_id") == job["asset_id"])]
                manifest["outputs"].append({"kind": "asset_raw", "status": "completed", "state": "generated_raw",
                    "screen_id": job["screen_id"], "asset_id": job["asset_id"], "path": job["output_rel"], "checksum": value["output_checksum"],
                    "provider": value["provider"], "model": value["model"], "attempts": value["attempts"]})
            commit_final_manifest(manifest_path, manifest)
        except Exception:
            for fd, name in reversed(promoted):
                try: os.unlink(name, dir_fd=fd)
                except FileNotFoundError: pass
            manifest_path.write_bytes(old_manifest)
            raise
        return 0
    except Exception as exc:
        text = str(exc)
        asset_id = text.split(":", 1)[0] if ":" in text else "batch"
        current_job = next((job for job in jobs if job.get("attempts") and job["asset_id"] == asset_id), None)
        actual_attempts = current_job.get("attempts", 0) if current_job else max((job.get("attempts", 0) for job in jobs), default=0)
        manifest["errors"].append({"stage": "generation", "asset_id": asset_id, "state": "failed",
                                   "attempts": actual_attempts, "failure_code": next((job.get("failure_code") for job in jobs if job.get("failure_code")), "generation_failed"),
                                   "message": "asset generation failed (details redacted)"})
        try:
            atomic_manifest(manifest_path, manifest)
        except Exception:
            pass
        raise GenerationError("asset generation failed (details redacted)") from None
    finally:
        shutil.rmtree(txn, ignore_errors=True)
        for fd in destination_fds:
            os.close(fd)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate confirmed raw image assets.")
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("generate-assets")
    command.add_argument("--project-root", required=True); command.add_argument("--model", default="gpt-image-2")
    command.add_argument("--provider", default=""); command.add_argument("--api-key", default="", help=argparse.SUPPRESS)
    command.add_argument("--base-url", default="", help=argparse.SUPPRESS); command.add_argument("--dry-run", action="store_true")
    command.add_argument("--max-attempts", type=int, choices=range(1, 4), default=1,
                         help="explicit bounded provider-error attempt budget (default: 1)")
    return parser


def cli_main(argv: list[str] | None = None) -> int:
    try:
        return run(build_parser().parse_args(argv))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr); return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
