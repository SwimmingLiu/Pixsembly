"""Shared persistence and lifecycle contracts for Pixsembly stages."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
from pathlib import Path


LIFECYCLE_STATES = frozenset(
    {"not_started", "running", "awaiting_approval", "completed", "failed", "stale"}
)
MODES = frozenset({"interactive", "automatic"})
APPROVAL_STATES = frozenset({"not_required", "pending", "approved", "rejected"})
APPROVAL_FIELDS = frozenset({"required", "status", "approved_by"})
REQUIRED_MANIFEST_FIELDS = frozenset(
    {
        "schema_version",
        "stage",
        "status",
        "mode",
        "revision",
        "inputs",
        "outputs",
        "approval",
        "errors",
        "created_by",
    }
)
STAGE_ORDER = ("design", "assets", "ui-ir", "frontend", "verification")


def read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object in {path}")
    return value


def atomic_write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_manifest(value: dict) -> None:
    if not isinstance(value, dict):
        raise ValueError("manifest must be an object")
    missing = REQUIRED_MANIFEST_FIELDS.difference(value)
    if missing:
        raise ValueError(f"manifest missing required fields: {', '.join(sorted(missing))}")
    extra = set(value).difference(REQUIRED_MANIFEST_FIELDS)
    if extra:
        raise ValueError(f"manifest has unsupported fields: {', '.join(sorted(extra))}")
    for field in ("schema_version", "stage", "created_by"):
        if not isinstance(value[field], str):
            raise ValueError(f"manifest {field} must be a string")
    if value["status"] not in LIFECYCLE_STATES:
        raise ValueError(f"unsupported manifest status: {value['status']!r}")
    if value["mode"] not in MODES:
        raise ValueError(f"unsupported manifest mode: {value['mode']!r}")
    if not isinstance(value["revision"], int) or isinstance(value["revision"], bool) or value["revision"] < 0:
        raise ValueError("manifest revision must be a non-negative integer")
    for field in ("inputs", "outputs", "errors"):
        if not isinstance(value[field], list):
            raise ValueError(f"manifest {field} must be an array")

    approval = value["approval"]
    if not isinstance(approval, dict):
        raise ValueError("manifest approval must be an object")
    if set(approval) != APPROVAL_FIELDS:
        raise ValueError("manifest approval must contain only required, status, and approved_by")
    if not isinstance(approval["required"], bool):
        raise ValueError("manifest approval.required must be a boolean")
    if approval["status"] not in APPROVAL_STATES:
        raise ValueError(f"unsupported approval status: {approval['status']!r}")
    if approval["approved_by"] is not None and not isinstance(approval["approved_by"], str):
        raise ValueError("manifest approval.approved_by must be a string or null")
    if not approval["required"]:
        if approval["status"] != "not_required":
            raise ValueError("non-required approval must have not_required status")
    elif approval["status"] == "not_required":
        raise ValueError("required approval cannot have not_required status")
    elif approval["status"] == "approved" and not approval["approved_by"]:
        raise ValueError("approved approval must name an approver")
    if value["mode"] == "automatic":
        if approval["approved_by"] != "automation":
            raise ValueError("automatic manifests must be approved_by automation")
    elif approval["status"] in {"not_required", "pending"} and approval["approved_by"] is not None:
        raise ValueError("interactive pending or non-required approval cannot have an approver")


def transition_manifest(value: dict, status: str, *, error: dict | None = None) -> dict:
    validate_manifest(value)
    if status not in LIFECYCLE_STATES:
        raise ValueError(f"unsupported manifest status: {status!r}")
    transitioned = copy.deepcopy(value)
    transitioned["status"] = status
    transitioned["revision"] += 1
    if error is not None:
        transitioned["errors"].append(copy.deepcopy(error))
    validate_manifest(transitioned)
    return transitioned


def invalidate_downstream(project_root: Path, changed_stage: str) -> list[Path]:
    try:
        start = STAGE_ORDER.index(changed_stage)
    except ValueError as exc:
        raise ValueError(f"unknown Pixsembly stage: {changed_stage!r}") from exc

    changed_paths = []
    for stage in STAGE_ORDER[start + 1 :]:
        path = project_root / ".pixsembly" / stage / "manifest.json"
        if not path.exists():
            continue
        manifest = transition_manifest(read_json(path), "stale")
        atomic_write_json(path, manifest)
        changed_paths.append(path)
    return changed_paths
