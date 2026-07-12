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
import secrets
import contextvars
import fcntl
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
FAILURE_CODES = {"provider_exhausted", "background_not_uniform", "key_color_absent", "subject_color_conflict", "ambiguous_boundary"}
FAILURE_KEYS = {"schema_version","screen_id","asset_id","contract_path","contract_checksum","contract_revision","candidate","raw_attempt_count","failure_code","raw_checksum","details"}
_ASSETS_FD: contextvars.ContextVar[int | None] = contextvars.ContextVar("generation_assets_fd", default=None)


class GenerationError(RuntimeError):
    pass


def write_all(fd: int, content: bytes) -> None:
    view=memoryview(content)
    while view:
        written=os.write(fd,view)
        if written <= 0: raise OSError("short write made no progress")
        view=view[written:]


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


def open_assets_fd(root: Path) -> int:
    current = os.open(root, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    try:
        for component in (".pixsembly", "assets"):
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=current)
            os.close(current); current = next_fd
        return current
    except Exception:
        os.close(current); raise


def read_at(directory_fd: int, name: str) -> bytes:
    fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode): raise GenerationError("required input is not regular")
        chunks=[]
        while True:
            chunk=os.read(fd,1024*1024)
            if not chunk: return b"".join(chunks)
            chunks.append(chunk)
    finally: os.close(fd)


def publish_failure(assets_fd: int, manifest: dict[str, Any], job: dict[str, Any]) -> None:
    current=os.dup(assets_fd)
    try:
        for component in ("raw-failures",job["screen_id"]):
            try: os.mkdir(component,0o700,dir_fd=current)
            except FileExistsError: pass
            next_fd=os.open(component,os.O_RDONLY|os.O_DIRECTORY|getattr(os,"O_NOFOLLOW",0),dir_fd=current); os.close(current); current=next_fd
        attempt=job.get("attempts",0); attempt_id=job.get("attempt_id",secrets.token_hex(16)); name=f"{job['asset_id']}.a{attempt}.{attempt_id}.json"
        relative=f"assets/raw-failures/{job['screen_id']}/{name}"
        if job.get("failure_candidate_path") not in (None,relative): raise GenerationError("failure candidate path mismatch")
        value={"schema_version":"1.0","screen_id":job["screen_id"],"asset_id":job["asset_id"],"contract_path":job["contract_path"].relative_to(job["root"] / ".pixsembly").as_posix(),"contract_checksum":job["contract_checksum"],"contract_revision":job["contract"]["revision"],"candidate":job["contract"]["selected_color"],"raw_attempt_count":attempt,"failure_code":job.get("failure_code","provider_exhausted"),"raw_checksum":job.get("raw_checksum"),"details":"details redacted"}
        content=(json.dumps(value,sort_keys=True,separators=(",",":"))+"\n").encode(); fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o400,dir_fd=current)
        try:
            write_all(fd,content); os.fsync(fd)
        finally: os.close(fd)
        manifest["outputs"].append({"kind":"raw_generation_failure","status":"completed","screen_id":job["screen_id"],"asset_id":job["asset_id"],"path":relative,"checksum":checksum_bytes(content)})
    finally: os.close(current)


def read_object_bytes(content: bytes, name: str) -> dict[str, Any]:
    try: value = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc: raise GenerationError(f"unable to read required JSON: {name}") from exc
    if not isinstance(value, dict): raise GenerationError(f"expected JSON object: {name}")
    return value


def validate_failure_artifact(failure: dict[str, Any], job: dict[str, Any], record: dict[str, Any]) -> None:
    failed_contract_path=job["contract_path"].relative_to(job["root"] / ".pixsembly").as_posix()
    raw_checksum=failure.get("raw_checksum")
    attempt=failure.get("raw_attempt_count"); revision=failure.get("contract_revision")
    if (set(failure)!=FAILURE_KEYS or failure.get("schema_version")!="1.0"
            or failure.get("screen_id")!=job["screen_id"] or failure.get("asset_id")!=job["asset_id"]
            or failure.get("contract_path")!=failed_contract_path or failure.get("contract_checksum")!=job["contract_checksum"]
            or not isinstance(revision,int) or isinstance(revision,bool) or revision < 1 or revision!=job["contract"]["revision"]
            or failure.get("candidate")!=job["contract"]["selected_color"]
            or not isinstance(attempt,int) or isinstance(attempt,bool) or attempt < 1 or attempt!=record["prior_attempt_count"]
            or failure.get("failure_code") not in FAILURE_CODES
            or (raw_checksum is not None and (not isinstance(raw_checksum,str) or not SHA.fullmatch(raw_checksum)))
            or failure.get("details")!="details redacted"):
        raise GenerationError(f"{job['asset_id']}: failure artifact binding mismatch")


def reconcile_failure_candidates(root: Path, assets_fd: int, manifest_path: Path, manifest: dict[str, Any], jobs: list[dict[str, Any]]) -> bool:
    reconciled=False
    for job in jobs:
        pending=[item for item in manifest["outputs"] if isinstance(item,dict) and item.get("kind")=="asset_raw" and item.get("status")=="pending" and item.get("screen_id")==job["screen_id"] and item.get("asset_id")==job["asset_id"]]
        if not pending: continue
        if len(pending)!=1: raise GenerationError(f"{job['asset_id']}: failure reconciliation mismatch")
        record=pending[0]; attempt=record.get("attempts"); attempt_id=record.get("attempt_id"); candidate=record.get("failure_candidate_path")
        expected_keys={"kind","status","state","screen_id","asset_id","path","attempts","attempt_id","failure_candidate_path"}
        if "retry_authorization_checksum" in record: expected_keys.add("retry_authorization_checksum")
        if (set(record)!=expected_keys or record.get("state")!="generating" or not isinstance(attempt,int) or isinstance(attempt,bool) or attempt<1
                or record.get("path")!=job["output_rel"]
                or not isinstance(attempt_id,str) or not re.fullmatch(r"[0-9a-f]{32}",attempt_id)
                or ("retry_authorization_checksum" in record and (not isinstance(record["retry_authorization_checksum"],str) or not SHA.fullmatch(record["retry_authorization_checksum"])))
                or candidate!=f"assets/raw-failures/{job['screen_id']}/{job['asset_id']}.a{attempt}.{attempt_id}.json"):
            raise GenerationError(f"{job['asset_id']}: failure reconciliation mismatch")
        authority=[item for item in manifest["outputs"] if isinstance(item,dict) and item.get("kind")=="raw_generation_failure" and item.get("status")=="completed" and item.get("path")==candidate]
        if authority: continue
        if any(item.get("kind")=="background_retry_authorization" and item.get("asset_id")==job["asset_id"] for item in manifest["outputs"]): retry_state(manifest,job,require_spend=False)
        try: content=nofollow_read(root,".pixsembly/"+candidate)
        except Exception as exc: raise GenerationError(f"{job['asset_id']}: failure reconciliation mismatch") from exc
        failure=read_object_bytes(content,"raw generation failure"); validate_failure_artifact(failure,job,{"prior_attempt_count":attempt})
        manifest["outputs"].append({"kind":"raw_generation_failure","status":"completed","screen_id":job["screen_id"],"asset_id":job["asset_id"],"path":candidate,"checksum":checksum_bytes(content)})
        atomic_manifest(manifest_path,manifest); reconciled=True
    return reconciled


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


def retry_state(manifest: dict[str, Any], job: dict[str, Any], *, require_spend: bool=True) -> tuple[int, dict[str, Any] | None]:
    raw = [item for item in manifest["outputs"] if isinstance(item, dict) and item.get("kind") == "asset_raw"
           and item.get("screen_id") == job["screen_id"] and item.get("asset_id") == job["asset_id"]]
    prior = max((item.get("attempts", 0) for item in raw if isinstance(item.get("attempts"), int) and not isinstance(item.get("attempts"), bool)), default=0)
    records = [item for item in manifest["outputs"] if isinstance(item, dict) and item.get("kind") == "background_retry_authorization"
               and item.get("screen_id") == job["screen_id"] and item.get("asset_id") == job["asset_id"]]
    if len(records) > 1: raise GenerationError("duplicate retry authorization")
    if prior == 0: return 0, None
    if not records: raise GenerationError(f"{job['asset_id']}: fresh retry authorization required")
    record = records[0]
    validator=_PLAN_CONTRACT.validate_retry_authorization if require_spend else _PLAN_CONTRACT.validate_retry_authorization_history
    try: validator(record,screen_id=job["screen_id"],asset_id=job["asset_id"],mode=manifest["mode"],prior_attempt_count=prior,contract_checksum=job["contract_checksum"],contract_revision=job["contract"]["revision"],selected_color=job["contract"]["selected_color"])
    except _PLAN_CONTRACT.AssetPromptError as exc: raise GenerationError(f"{job['asset_id']}: {exc}") from None
    evidence=[item for item in manifest["outputs"] if isinstance(item,dict) and item.get("kind")=="raw_generation_failure" and item.get("screen_id")==job["screen_id"] and item.get("asset_id")==job["asset_id"] and (item.get("path")==record["failure_path"] or item.get("checksum")==record["failure_checksum"])]
    if len(evidence)!=1 or evidence[0].get("status")!="completed" or evidence[0].get("path")!=record["failure_path"] or evidence[0].get("checksum")!=record["failure_checksum"]:
        raise GenerationError(f"{job['asset_id']}: retry failure evidence mismatch")
    failure_bytes=nofollow_read(job["root"],".pixsembly/"+record["failure_path"])
    if checksum_bytes(failure_bytes) != record["failure_checksum"]: raise GenerationError(f"{job['asset_id']}: failure artifact checksum mismatch")
    failure=read_object_bytes(failure_bytes,"raw generation failure"); validate_failure_artifact(failure,job,record)
    immutable_auth=dict(record); immutable_auth["consumed_count"]=0
    authorization_checksum="sha256:"+hashlib.sha256(json.dumps(immutable_auth,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    if record["consumed_count"] and not any(item.get("retry_authorization_checksum")==authorization_checksum and item.get("attempts")==prior for item in raw):
        raise GenerationError(f"{job['asset_id']}: pending retry state does not bind authorization")
    contract_bytes=nofollow_read(job["root"],".pixsembly/"+record["next_contract_path"])
    if checksum_bytes(contract_bytes) != record["next_contract_checksum"]: raise GenerationError(f"{job['asset_id']}: next contract checksum mismatch")
    next_contract=read_object_bytes(contract_bytes,"next background contract")
    try: _PLAN_CONTRACT.validate_background_contract(next_contract,screen_id=job["screen_id"],asset_id=job["asset_id"])
    except _PLAN_CONTRACT.AssetPromptError as exc: raise GenerationError(f"{job['asset_id']}: {exc}") from None
    if next_contract["revision"] != record["next_contract_revision"] or next_contract["selected_color"] != record["next_candidate"] or next_contract["reference_crop"] != job["contract"]["reference_crop"] or next_contract["reference_checksum"] != job["reference_checksum"]:
        raise GenerationError(f"{job['asset_id']}: next contract binding mismatch")
    prompt_bytes=nofollow_read(job["root"],".pixsembly/"+next_contract["prompt_path"])
    if checksum_bytes(prompt_bytes) != next_contract["prompt_checksum"]: raise GenerationError(f"{job['asset_id']}: next prompt checksum mismatch")
    job.update(contract=next_contract,authorization_checksum=authorization_checksum,contract_checksum=record["next_contract_checksum"],contract_path=job["root"] / ".pixsembly" / record["next_contract_path"],prompt_bytes=prompt_bytes,prompt_checksum=next_contract["prompt_checksum"],prompt_path=job["root"] / ".pixsembly" / next_contract["prompt_path"])
    return prior, record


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
            contract_record = contract_records.get(key)
            if contract_record is None or not isinstance(contract_record.get("revision"), int) or isinstance(contract_record["revision"], bool) or contract_record["revision"] < 1:
                raise GenerationError(f"approved background contract missing for {asset_id}")
            revision = contract_record["revision"]
            expected_prompt = f"assets/prompts/{screen_id}/{asset_id}.r{revision}.md"
            if record.get("path") != expected_prompt or not SHA.fullmatch(str(record.get("checksum", ""))):
                raise GenerationError("prompt contract is malformed")
            prompt_path = confined(root, record["path"], ("assets", "prompts", screen_id))
            reference_path = confined(root, asset.get("reference_crop"), ("assets", "refs", screen_id))
            prompt_bytes = nofollow_read(root, ".pixsembly/" + record["path"])
            reference_bytes = nofollow_read(root, ".pixsembly/" + asset["reference_crop"])
            if checksum_bytes(prompt_bytes) != record["checksum"]:
                raise GenerationError(f"prompt checksum mismatch for {asset_id}")
            expected_contract = f"assets/background-contracts/{screen_id}/{asset_id}.r{revision}.json"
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
            if (contract["revision"] != revision or contract["prompt_path"] != record["path"] or contract["prompt_checksum"] != record["checksum"]
                    or contract["reference_crop"] != asset["reference_crop"]
                    or contract["reference_checksum"] != checksum_bytes(reference_bytes)):
                raise GenerationError(f"background contract checksum binding mismatch for {asset_id}")
            output_rel = f"assets/raw/{screen_id}/{asset_id}.png"
            output = confined(root, output_rel, ("assets", "raw", screen_id))
            metadata = output.with_suffix(".png.json")
            if output.exists() or metadata.exists():
                raise GenerationError(f"raw artifact already exists for {asset_id}")
            result.append({"root": root, "screen_id": screen_id, "asset_id": asset_id, "prompt_path": prompt_path,
                           "prompt_checksum": record["checksum"], "reference_path": reference_path,
                           "prompt_bytes": prompt_bytes, "reference_bytes": reference_bytes,
                           "reference_checksum": checksum_bytes(reference_bytes), "contract": contract,
                           "contract_path": contract_path, "contract_checksum": contract_record["checksum"],
                           "output": output, "output_rel": output_rel})
    return result


def atomic_manifest(path: Path, value: dict[str, Any]) -> None:
    assets_fd = _ASSETS_FD.get()
    content=(json.dumps(value, ensure_ascii=False, indent=2)+"\n").encode("utf-8")
    if assets_fd is None:
        temporary = path.with_name("." + path.name + ".tmp"); temporary.write_bytes(content); temporary.replace(path); return
    temporary=f".manifest.{secrets.token_hex(8)}.tmp"
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=assets_fd)
    try: write_all(fd,content); os.fsync(fd)
    finally: os.close(fd)
    try: os.replace(temporary,"manifest.json",src_dir_fd=assets_fd,dst_dir_fd=assets_fd)
    except Exception:
        try: os.unlink(temporary,dir_fd=assets_fd)
        except FileNotFoundError: pass
        raise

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


def _run_open(args: argparse.Namespace, root: Path, assets_fd: int) -> int:
    asset_root = root / ".pixsembly/assets"
    manifest_path = asset_root / "manifest.json"
    manifest = read_object_bytes(read_at(assets_fd,"manifest.json"), "manifest.json"); validate_manifest(manifest)
    plan = read_object_bytes(read_at(assets_fd,"assets-plan.json"), "assets-plan.json")
    jobs = requests_for(root, plan, manifest)
    if reconcile_failure_candidates(root,assets_fd,manifest_path,manifest,jobs): return 1
    if args.dry_run:
        print(json.dumps({"dry_run": True, "requests": [{"screen_id": j["screen_id"], "asset_id": j["asset_id"],
              "prompt": str(j["prompt_path"]), "reference_crop": str(j["reference_path"]), "output": str(j["output"])} for j in jobs]}, indent=2))
        return 0
    destination_fds = preopen_destinations(jobs)
    original_manifest = json.loads(json.dumps(manifest))
    txn_name=f".raw-assets-txn-{secrets.token_hex(8)}"
    try: os.mkdir(txn_name,0o700,dir_fd=assets_fd)
    except Exception:
        for fd in destination_fds: os.close(fd)
        raise
    try: txn_fd=os.open(txn_name,os.O_RDONLY|os.O_DIRECTORY|getattr(os,"O_NOFOLLOW",0),dir_fd=assets_fd)
    except Exception:
        os.rmdir(txn_name,dir_fd=assets_fd)
        for fd in destination_fds: os.close(fd)
        raise
    cleanup_names=[]; held_input_fds=[]
    staged = []
    try:
        for job in jobs:
            prior_attempts, authorization = retry_state(manifest, job)
            reference_name=f"{job['screen_id']}--{job['asset_id']}--reference.png"; cleanup_names.append(reference_name)
            fd=os.open(reference_name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o400,dir_fd=txn_fd)
            try: write_all(fd,job["reference_bytes"])
            finally: os.close(fd)
            reference_fd=os.open(reference_name,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0),dir_fd=txn_fd); held_input_fds.append(reference_fd)
            job["reference_snapshot"] = Path(f"/dev/fd/{reference_fd}")
            manifest["outputs"] = [item for item in manifest["outputs"] if not (item.get("kind") == "asset_raw" and item.get("screen_id") == job["screen_id"] and item.get("asset_id") == job["asset_id"] and item.get("status") != "completed")]
            manifest["outputs"].append({"kind": "asset_raw", "status": "pending", "state": "generating",
                "screen_id": job["screen_id"], "asset_id": job["asset_id"], "path": job["output_rel"], "attempts": prior_attempts,
                **({"retry_authorization_checksum": job["authorization_checksum"]} if authorization is not None else {})})
            last_error = None
            allowed_attempts = 1 if authorization is None else min(args.max_attempts, authorization["additional_attempt_budget"] - authorization["consumed_count"])
            for local_attempt in range(1, allowed_attempts + 1):
                attempt = prior_attempts + local_attempt
                job["attempts"] = attempt
                attempt_id=secrets.token_hex(16); failure_candidate_path=f"assets/raw-failures/{job['screen_id']}/{job['asset_id']}.a{attempt}.{attempt_id}.json"; job.update(attempt_id=attempt_id,failure_candidate_path=failure_candidate_path)
                pending=next(item for item in manifest["outputs"] if item.get("kind") == "asset_raw" and item.get("status") == "pending" and item.get("screen_id") == job["screen_id"] and item.get("asset_id") == job["asset_id"]); pending.update(attempts=attempt,attempt_id=attempt_id,failure_candidate_path=failure_candidate_path)
                if authorization is not None: authorization["consumed_count"] += 1
                atomic_manifest(manifest_path, manifest)
                try:
                    image, mime, provider, model = generate_raw(prompt=job["prompt_bytes"].decode("utf-8").strip(),
                        reference_path=job["reference_snapshot"], model=args.model, provider=args.provider,
                        api_key=args.api_key, base_url=args.base_url)
                    break
                except Exception:
                    last_error = "provider request failed (details redacted)"
            else:
                job["failure_code"]="provider_exhausted"
                raise GenerationError(f"{job['asset_id']}: {last_error}")
            image_name=f"{job['screen_id']}--{job['asset_id']}.png"; cleanup_names.append(image_name)
            fd=os.open(image_name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=txn_fd)
            try: write_all(fd,image)
            finally: os.close(fd)
            try:
                with Image.open(io.BytesIO(image)) as raw_image:
                    raw_image.load()
                    validation = _BACKGROUND_VALIDATION.validate_raw_background(raw_image, job["contract"])
            except Exception:
                raise GenerationError(f"{job['asset_id']}: raw image validation failed") from None
            raw_checksum = checksum_bytes(image)
            job["raw_checksum"]=raw_checksum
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
            meta_name=image_name+".json"; cleanup_names.append(meta_name); meta_bytes=(json.dumps(metadata_value,indent=2)+"\n").encode()
            fd=os.open(meta_name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=txn_fd)
            try: write_all(fd,meta_bytes)
            finally: os.close(fd)
            staged.append((job, image_name, meta_name, metadata_value))
        promoted: list[tuple[int, str]] = []
        old_manifest = read_at(assets_fd,"manifest.json")
        try:
            for job, image, meta, value in staged:
                os.link(image, job["output"].name, src_dir_fd=txn_fd,dst_dir_fd=job["destination_fd"],follow_symlinks=False); promoted.append((job["destination_fd"], job["output"].name))
                destination_meta = job["output"].with_suffix(".png.json")
                try: os.link(meta, destination_meta.name, src_dir_fd=txn_fd,dst_dir_fd=job["destination_fd"],follow_symlinks=False)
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
            old_value=read_object_bytes(old_manifest,"manifest.json"); atomic_manifest(manifest_path,old_value)
            raise
        return 0
    except Exception as exc:
        text = str(exc)
        asset_id = text.split(":", 1)[0] if ":" in text else "batch"
        current_job = next((job for job in jobs if job.get("attempts") and job["asset_id"] == asset_id), None)
        actual_attempts = current_job.get("attempts", 0) if current_job else max((job.get("attempts", 0) for job in jobs), default=0)
        if current_job is not None and current_job.get("failure_code") in {"provider_exhausted","background_not_uniform","key_color_absent","subject_color_conflict","ambiguous_boundary"}:
            publish_failure(assets_fd,manifest,current_job)
        manifest["errors"].append({"stage": "generation", "asset_id": asset_id, "state": "failed",
                                   "attempts": actual_attempts, "failure_code": next((job.get("failure_code") for job in jobs if job.get("failure_code")), "generation_failed"),
                                   "message": "asset generation failed (details redacted)"})
        atomic_manifest(manifest_path, manifest)
        raise GenerationError("asset generation failed (details redacted)") from None
    finally:
        for fd in held_input_fds:
            try: os.close(fd)
            except OSError: pass
        for name in reversed(cleanup_names):
            try: os.unlink(name,dir_fd=txn_fd)
            except FileNotFoundError: pass
        os.close(txn_fd)
        try: os.rmdir(txn_name,dir_fd=assets_fd)
        except FileNotFoundError: pass
        for fd in destination_fds:
            os.close(fd)


def run(args: argparse.Namespace) -> int:
    root=Path(args.project_root).expanduser().resolve()
    assets_fd=open_assets_fd(root); token=_ASSETS_FD.set(assets_fd)
    lock_fd=None
    try:
        lock_fd=os.open(".generation.lock",os.O_RDWR|os.O_CREAT|getattr(os,"O_NOFOLLOW",0),0o600,dir_fd=assets_fd)
        if not stat.S_ISREG(os.fstat(lock_fd).st_mode): raise GenerationError("generation lock is not regular")
        fcntl.flock(lock_fd,fcntl.LOCK_EX)
        return _run_open(args,root,assets_fd)
    finally:
        if lock_fd is not None: os.close(lock_fd)
        _ASSETS_FD.reset(token); os.close(assets_fd)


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
