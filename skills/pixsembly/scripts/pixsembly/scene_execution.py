"""Shared input and evidence bindings for an external scene run.

This module keeps the coordinator's public seam small.  It does not execute a
renderer; it derives an immutable binding from the current project files and
lets the workflow hand that binding to the renderer bridge and browser record.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import time
import uuid
from contextlib import contextmanager
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .contracts import atomic_write_json, canonical_json, read_json, sha256_file, validate_document
from .frontend import frontend_artifact_binding
from .build_artifact_manifest import build_artifact_manifest


class SceneExecutionError(RuntimeError):
    """Raised when a scene run cannot be bound to current authoritative input."""


class SceneRunAttemptLedger:
    """Append-only project record for cancellation, late responses and publish state."""

    _ALLOWED_TRANSITIONS: dict[str | None, set[str]] = {
        None: {"prepared", "queued", "waiting"},
        "prepared": {"queued", "waiting", "cancel_requested", "failed"},
        "queued": {"waiting", "cancel_requested", "failed"},
        "waiting": {"received", "cancel_requested", "failed"},
        "received": {"verified", "failed"},
        "verified": {"published", "failed"},
        "cancel_requested": {"cancelled", "late_response"},
        "cancelled": {"late_response"},
        "late_response": set(),
        "published": set(),
        "failed": set(),
    }

    def __init__(self, root: Path) -> None:
        root = Path(root)
        if root.is_symlink() or not root.is_dir():
            raise SceneExecutionError("scene attempt ledger project root is unavailable")
        self.directory = root / ".pixsembly/scene-renders/attempts"
        if self.directory.exists() and self.directory.is_symlink():
            raise SceneExecutionError("scene attempt ledger directory is symbolic")
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.directory.stat().st_mode & 0o022:
            raise SceneExecutionError("scene attempt ledger directory is writable by another user")

    @contextmanager
    def _write_lock(self):
        """Serialize writers without making the ledger depend on a database."""

        lock_path = self.directory / ".ledger.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
            except ImportError:
                pass
            yield
        finally:
            try:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
            except ImportError:
                pass
            os.close(fd)

    def _prefix(self, request_id: str, attempt: int) -> str:
        if not re.fullmatch(r"scene-request-[A-Za-z0-9-]+", request_id):
            raise SceneExecutionError("scene attempt ledger request ID is invalid")
        if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
            raise SceneExecutionError("scene attempt ledger attempt is invalid")
        return f"{request_id}.{attempt}."

    def events(self, request_id: str, attempt: int) -> list[dict[str, Any]]:
        prefix = self._prefix(request_id, attempt)
        result: list[dict[str, Any]] = []
        expected_sequence = 0
        previous: dict[str, Any] | None = None
        for path in sorted(self.directory.glob(prefix + "*.json")):
            if path.is_symlink() or not path.is_file():
                raise SceneExecutionError("scene attempt ledger contains an unsafe event")
            try:
                value = read_json(path)
                validate_document(value, "scene-run-attempt.schema.json")
            except Exception as exc:
                raise SceneExecutionError("scene attempt ledger event is invalid") from exc
            if not isinstance(value, Mapping) or value.get("request_id") != request_id or value.get("attempt") != attempt:
                raise SceneExecutionError("scene attempt ledger event is not bound")
            if value.get("sequence") != expected_sequence:
                raise SceneExecutionError("scene attempt ledger sequence is not contiguous")
            if value.get("previous_phase") != (previous.get("phase") if previous else None):
                raise SceneExecutionError("scene attempt ledger previous phase does not match")
            if value.get("phase") not in self._ALLOWED_TRANSITIONS.get(previous.get("phase") if previous else None, set()):
                raise SceneExecutionError("scene attempt ledger contains an invalid phase transition")
            if value.get("previous_event_sha256") != (previous.get("event_sha256") if previous else None):
                raise SceneExecutionError("scene attempt ledger digest chain is broken")
            event_payload = dict(value)
            event_digest = event_payload.pop("event_sha256", None)
            expected_digest = "sha256:" + hashlib.sha256(canonical_json(event_payload)).hexdigest()
            if event_digest != expected_digest:
                raise SceneExecutionError("scene attempt ledger event digest is invalid")
            result.append(dict(value))
            previous = dict(value)
            expected_sequence += 1
        return result

    def has_cancellation(self, request_id: str, attempt: int) -> bool:
        """Return whether this attempt has entered the cancellation boundary.

        The check deliberately scans the whole append-only stream.  Looking at
        only the last file is unsafe after a restart: a late response or a
        stale worker can append another event without making the cancelled
        attempt publishable again.
        """

        return any(
            item.get("phase") in {"cancel_requested", "cancelled", "late_response"}
            for item in self.events(request_id, attempt)
        )

    def append(
        self,
        *,
        request_id: str,
        request_sha256: str,
        execution_id: str,
        run_id: str,
        attempt: int,
        phase: str,
        outcome: str | None = None,
        cancellation_id: str | None = None,
        response_path: str | None = None,
        diagnostic_path: str | None = None,
        error: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._write_lock():
            events = self.events(request_id, attempt)
            if events:
                latest = events[-1]
                if latest.get("request_sha256") != request_sha256 or latest.get("execution_id") != execution_id or latest.get("run_id") != run_id:
                    raise SceneExecutionError("scene attempt ledger is bound to another run")
            previous_phase = events[-1].get("phase") if events else None
            allowed = self._ALLOWED_TRANSITIONS.get(previous_phase, set())
            if phase not in allowed:
                raise SceneExecutionError(f"scene attempt phase transition is invalid: {previous_phase} -> {phase}")
            if phase == "published" and (outcome != "passed" or not isinstance(response_path, str) or not response_path):
                raise SceneExecutionError("published scene attempt must have a passed outcome and response")
            if phase == "late_response" and (outcome != "not_run" or not isinstance(response_path, str) or not isinstance(diagnostic_path, str)):
                raise SceneExecutionError("late scene response is missing diagnostic binding")
            payload: dict[str, Any] = {
            "schema_version": "1.0",
            "event_id": "attempt-event-" + uuid.uuid4().hex,
            "request_id": request_id,
            "request_sha256": request_sha256,
            "execution_id": execution_id,
            "run_id": run_id,
            "attempt": attempt,
            "sequence": len(events),
            "phase": phase,
            "previous_phase": previous_phase,
            "previous_event_sha256": events[-1].get("event_sha256") if events else None,
            "event_at": datetime.now(timezone.utc).isoformat(),
            }
            if outcome is not None:
                payload["outcome"] = outcome
            if cancellation_id is not None:
                payload["cancellation_id"] = cancellation_id
            if response_path is not None:
                payload["response_path"] = response_path
            if diagnostic_path is not None:
                payload["diagnostic_path"] = diagnostic_path
            if isinstance(error, Mapping):
                payload["error"] = {
                "code": str(error.get("code", "scene_attempt_error")),
                "message": str(error.get("message", "scene attempt failed")),
                }
            payload["event_sha256"] = "sha256:" + hashlib.sha256(canonical_json(payload)).hexdigest()
            try:
                validate_document(payload, "scene-run-attempt.schema.json")
            except Exception as exc:
                raise SceneExecutionError("scene attempt ledger event is invalid") from exc
            path = self.directory / f"{request_id}.{attempt}.{len(events):06d}.json"
            if path.exists() or path.is_symlink():
                raise SceneExecutionError("scene attempt ledger event already exists")
            atomic_write_json(path, payload)
            return payload


class ProtectedDirectoryHandoff:
    """File handoff adapter with explicit cancellation capability."""

    def __init__(self, directory: Path) -> None:
        directory = Path(directory)
        if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
            raise SceneExecutionError("scene renderer handoff directory is unavailable")
        current = Path(directory.anchor)
        for part in directory.parts[1:]:
            current = current / part
            metadata = os.lstat(current)
            if stat.S_ISLNK(metadata.st_mode):
                if current == directory or metadata.st_uid != 0:
                    raise SceneExecutionError("scene renderer handoff directory contains a symbolic component")
                target = os.stat(current)
                if not stat.S_ISDIR(target.st_mode) or target.st_mode & 0o022:
                    raise SceneExecutionError("scene renderer handoff directory is writable by another user")
            elif not stat.S_ISDIR(metadata.st_mode) or metadata.st_mode & 0o022:
                raise SceneExecutionError("scene renderer handoff directory is writable by another user")
        self.directory = directory

    def wait(self, request_id: str, timeout_ms: int) -> Path | None:
        if not re.fullmatch(r"scene-request-[A-Za-z0-9-]+", request_id):
            raise SceneExecutionError("scene renderer request ID is invalid")
        if not isinstance(timeout_ms, int) or timeout_ms < 0:
            raise SceneExecutionError("scene renderer wait time is invalid")
        path = self.directory / f"{request_id}.json"
        deadline = time.monotonic() + timeout_ms / 1000.0
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SceneExecutionError("scene renderer response file is unsafe")
        return path if path.is_file() else None

    def cancel(
        self,
        request_id: str,
        mode: str,
        grace_ms: int,
        *,
        request_sha256: str | None = None,
        execution_id: str | None = None,
        run_id: str | None = None,
        attempt: int = 1,
    ) -> str:
        if mode != "request_cancel":
            return "cancel_unsupported"
        if not re.fullmatch(r"scene-request-[A-Za-z0-9-]+", request_id):
            raise SceneExecutionError("scene renderer request ID is invalid")
        if not isinstance(grace_ms, int) or grace_ms < 0:
            raise SceneExecutionError("scene renderer cancellation grace is invalid")
        if (
            not isinstance(request_sha256, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", request_sha256)
            or not isinstance(execution_id, str)
            or not re.fullmatch(r"exec-[A-Za-z0-9-]+", execution_id)
            or not isinstance(run_id, str)
            or not re.fullmatch(r"run-[A-Za-z0-9-]+", run_id)
            or not isinstance(attempt, int)
            or isinstance(attempt, bool)
            or attempt < 1
        ):
            raise SceneExecutionError("scene renderer cancellation binding is incomplete")
        path = self.directory / f"{request_id}.cancel.json"
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file():
                raise SceneExecutionError("scene renderer cancel file is unsafe")
            existing = self.cancellation(request_id)
            if isinstance(existing, Mapping):
                for field, expected in (
                    ("request_sha256", request_sha256),
                    ("execution_id", execution_id),
                    ("run_id", run_id),
                    ("attempt", attempt),
                ):
                    if expected is not None and existing.get(field) != expected:
                        raise SceneExecutionError("scene renderer cancel record is bound to another attempt")
            return "cancel_requested"
        payload = {
            "schema_version": "1.0",
            "request_id": request_id,
            "mode": mode,
            "grace_ms": grace_ms,
            "cancellation_id": "cancel-" + uuid.uuid4().hex,
            "issued_at": datetime.now(timezone.utc).isoformat(),
            "attempt": attempt,
        }
        if request_sha256 is not None:
            payload["request_sha256"] = request_sha256
        if execution_id is not None:
            payload["execution_id"] = execution_id
        if run_id is not None:
            payload["run_id"] = run_id
        try:
            validate_document(payload, "scene-render-cancel.schema.json")
        except Exception as exc:
            raise SceneExecutionError("scene renderer cancel record is invalid") from exc
        atomic_write_json(path, payload)
        return "cancel_requested"

    def cancellation(self, request_id: str) -> dict[str, Any] | None:
        """Read the immutable cancellation request, if one was written."""

        if not re.fullmatch(r"scene-request-[A-Za-z0-9-]+", request_id):
            raise SceneExecutionError("scene renderer request ID is invalid")
        path = self.directory / f"{request_id}.cancel.json"
        if not path.is_file() or path.is_symlink():
            return None
        try:
            value = read_json(path)
            validate_document(value, "scene-render-cancel.schema.json")
        except Exception as exc:
            raise SceneExecutionError("scene renderer cancel record is invalid") from exc
        return dict(value) if isinstance(value, Mapping) else None

    def wait_cancel_ack(
        self,
        request_id: str,
        cancellation_id: str,
        timeout_ms: int,
        *,
        request_sha256: str,
        execution_id: str,
        run_id: str,
        attempt: int,
    ) -> dict[str, Any] | None:
        if not re.fullmatch(r"scene-request-[A-Za-z0-9-]+", request_id) or not re.fullmatch(r"cancel-[A-Za-z0-9-]+", cancellation_id):
            raise SceneExecutionError("scene renderer cancellation identity is invalid")
        if not isinstance(timeout_ms, int) or timeout_ms < 0:
            raise SceneExecutionError("scene renderer cancellation wait time is invalid")
        if (
            not isinstance(request_sha256, str)
            or not isinstance(execution_id, str)
            or not isinstance(run_id, str)
            or not isinstance(attempt, int)
            or isinstance(attempt, bool)
            or attempt < 1
        ):
            raise SceneExecutionError("scene renderer cancellation binding is incomplete")
        path = self.directory / f"{request_id}.cancel-ack.json"
        deadline = time.monotonic() + timeout_ms / 1000.0
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SceneExecutionError("scene renderer cancel acknowledgement is unsafe")
        if not path.is_file():
            return None
        try:
            value = read_json(path)
            validate_document(value, "scene-render-cancel-ack.schema.json")
        except Exception as exc:
            raise SceneExecutionError("scene renderer cancel acknowledgement is invalid") from exc
        if not isinstance(value, Mapping) or any(
            value.get(field) != expected
            for field, expected in (
                ("request_id", request_id),
                ("cancellation_id", cancellation_id),
                ("request_sha256", request_sha256),
                ("execution_id", execution_id),
                ("run_id", run_id),
                ("attempt", attempt),
            )
        ):
            raise SceneExecutionError("scene renderer cancel acknowledgement is not bound")
        return dict(value)


def load_renderer_registration(
    root: Path,
    renderer: Mapping[str, Any],
    *,
    require_signed: bool = False,
) -> dict[str, Any] | None:
    """Load and, for production, verify a protected renderer registration."""

    if not (Path(root) / ".pixsembly/project.json").is_file():
        return None
    registration_id = renderer.get("registration_id") if isinstance(renderer, Mapping) else None
    registration_sha256 = renderer.get("registration_sha256") if isinstance(renderer, Mapping) else None
    directory_value = os.environ.get("PIXSEMBLY_SCENE_RENDERER_REGISTRY_DIR")
    if not isinstance(registration_id, str) or not registration_id:
        raise SceneExecutionError("scene renderer registration_id is missing")
    if not isinstance(registration_sha256, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", registration_sha256):
        raise SceneExecutionError("scene renderer registration_sha256 is missing")
    if not directory_value:
        raise SceneExecutionError("scene renderer registration directory is unavailable")
    directory = Path(directory_value)
    if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir() or directory.stat().st_mode & 0o022:
        raise SceneExecutionError("scene renderer registration directory is unsafe")
    path = directory / f"{registration_id}.json"
    if path.is_symlink() or not path.is_file():
        raise SceneExecutionError("scene renderer registration is missing")
    if path.stat().st_mode & 0o022:
        raise SceneExecutionError("scene renderer registration file is writable by another user")
    try:
        path.resolve(strict=True).relative_to(Path(root).resolve(strict=True))
    except ValueError:
        pass
    else:
        raise SceneExecutionError("scene renderer registration must be outside the project")
    if sha256_file(path) != registration_sha256:
        raise SceneExecutionError("scene renderer registration checksum does not match")
    record = read_json(path)
    try:
        validate_document(record, "scene-renderer-registration.schema.json")
    except Exception as exc:
        raise SceneExecutionError("scene renderer registration is invalid") from exc
    if not isinstance(record, Mapping) or record.get("registration_id") != registration_id:
        raise SceneExecutionError("scene renderer registration identity does not match")
    if require_signed:
        required_signed_fields = (
            "source",
            "key_id",
            "signature",
            "registration_payload_sha256",
            "service_instance_id",
            "network_mode",
            "browser_entrypoint",
            "browser_runtime_sha256",
            "image_digest",
        )
        if any(field not in record for field in required_signed_fields):
            raise SceneExecutionError("scene renderer production registration signature fields are incomplete")
    for field in ("renderer_id", "version", "entrypoint", "runtime_sha256", "browser_entrypoint", "browser_runtime_sha256", "image_digest"):
        if record.get(field) != renderer.get(field):
            raise SceneExecutionError(f"scene renderer registration does not match {field}")
    if "service_instance_id" in renderer and record.get("service_instance_id") != renderer.get("service_instance_id"):
        raise SceneExecutionError("scene renderer registration does not match service_instance_id")
    declared_dependencies = renderer.get("runtime_dependencies", [])
    registered_dependencies = record.get("dependencies", [])
    if isinstance(declared_dependencies, list) and isinstance(registered_dependencies, list):
        declared_projection = list(declared_dependencies)
        browser_entrypoint = renderer.get("browser_entrypoint")
        browser_runtime_sha256 = renderer.get("browser_runtime_sha256")
        if isinstance(browser_entrypoint, str) and isinstance(browser_runtime_sha256, str) and not any(
            isinstance(item, Mapping) and item.get("path") == browser_entrypoint for item in declared_projection
        ):
            declared_projection.append({"path": browser_entrypoint, "sha256": browser_runtime_sha256, "role": "module"})
        if canonical_json(declared_projection) != canonical_json(registered_dependencies):
            raise SceneExecutionError("scene renderer registration dependencies do not match")
    if require_signed:
        try:
            from .receipt_crypto import ReceiptError, verify_scene_renderer_registration

            verify_scene_renderer_registration(record)
        except (ReceiptError, TypeError, ValueError) as exc:
            raise SceneExecutionError("scene renderer registration signature is not trusted") from exc
    return {"sha256": registration_sha256, "record": dict(record), "signed": bool(require_signed)}


@dataclass(frozen=True)
class RunInputBinding:
    """Immutable identity shared by browser and scene evidence."""

    values: Mapping[str, Any]

    @property
    def request_fields(self) -> dict[str, Any]:
        return dict(self.values)

    @property
    def sha256(self) -> str:
        return "sha256:" + hashlib.sha256(canonical_json(self.values)).hexdigest()


@dataclass(frozen=True)
class SceneRunHandle:
    """Persistable handle returned after a scene request is fixed."""

    spec: Mapping[str, Any]
    request: Mapping[str, Any]
    request_meta: Mapping[str, Any]


def _criteria_sha256(criteria: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(criteria)).hexdigest()


def _scene_payload_projection(payload: Mapping[str, Any], page_id: str) -> dict[str, Any]:
    assets = payload.get("assets")
    return {
        "page_id": page_id,
        "scene_input_sha256": payload.get("scene_input_sha256"),
        "scene_payload_sha256": payload.get("scene_payload_sha256"),
        "renderer_payload_sha256": payload.get("renderer_payload_sha256"),
        "asset_keys": sorted(str(key) for key in assets) if isinstance(assets, Mapping) else [],
    }


def build_run_input_binding(
    root: Path,
    *,
    pages: Mapping[str, Any],
    design: Mapping[str, Any],
    assets: Mapping[str, Any],
    case: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> RunInputBinding:
    """Recompute the current page binding from authoritative project files.

    The caller may provide a case only to select a requirement and page.  Case
    digests are never trusted as input; they are compared by delivery after
    this function has rebuilt the values.
    """

    root = Path(root)
    criteria_path = root / ".pixsembly/verification/criteria.json"
    frontend_path = root / ".pixsembly/frontend/manifest.json"
    if criteria_path.is_symlink() or not criteria_path.is_file():
        raise SceneExecutionError("authoritative criteria record is missing")
    if frontend_path.is_symlink() or not frontend_path.is_file():
        raise SceneExecutionError("frontend manifest is missing")
    criteria = read_json(criteria_path)
    manifest = read_json(frontend_path)
    if not isinstance(criteria, Mapping) or not isinstance(manifest, Mapping):
        raise SceneExecutionError("authoritative criteria or frontend manifest is invalid")
    page_id = payload.get("page_id", case.get("page_id"))
    if not isinstance(page_id, str) or not page_id:
        raise SceneExecutionError("scene run has no page_id")
    project_id = pages.get("project_id")
    revision = pages.get("revision")
    scene_id = payload.get("scene", {}).get("scene_id") if isinstance(payload.get("scene"), Mapping) else None
    case_id = case.get("case_id")
    if not isinstance(project_id, str) or not project_id or not isinstance(revision, int) or isinstance(revision, bool):
        raise SceneExecutionError("scene run has invalid project binding")
    if not all(isinstance(value, str) and value for value in (scene_id, case_id)):
        raise SceneExecutionError("scene run has incomplete identity")
    authoritative_payload = dict(payload)
    if (root / ".pixsembly/project.json").is_file():
        try:
            from .scene_renderer import build_scene_payload

            current_scene_data = build_scene_payload(root, pages, design, assets)
            current_payload = current_scene_data.get("pages", {}).get(page_id) if isinstance(current_scene_data, Mapping) else None
            if not isinstance(current_payload, Mapping):
                raise SceneExecutionError("current scene payload is missing for the page")
            for field in ("scene_input_sha256", "scene_payload_sha256", "renderer_payload_sha256"):
                if payload.get(field) != current_payload.get(field):
                    raise SceneExecutionError(f"scene run {field} does not match current scene payload")
            authoritative_payload = dict(current_payload)
        except SceneExecutionError:
            raise
        except Exception as exc:
            raise SceneExecutionError("cannot rebuild current scene payload") from exc
    scene_payloads = {page_id: _scene_payload_projection(authoritative_payload, page_id)}
    try:
        from .cases import _page_scoped_digest
        from .scene_renderer import load_scene_records

        records = load_scene_records(root, design)
        complex_digest = _page_scoped_digest(
            root=root,
            pages=pages,
            criteria=criteria,
            design=design,
            assets=assets,
            records=records,
            scene_payloads=scene_payloads,
            page_id=page_id,
        )
    except Exception as exc:
        raise SceneExecutionError("cannot recompute authoritative complex input") from exc
    requirement_ids: tuple[str, ...] = tuple(
        value for value in (case.get("requirement_id"),)
        if isinstance(value, str) and value
    )
    try:
        artifact = frontend_artifact_binding(
            root,
            manifest,
            page_id=page_id,
            requirement_ids=requirement_ids,
            revision=revision,
        )
    except Exception as exc:
        raise SceneExecutionError("cannot compute frontend artifact binding") from exc
    try:
        build_artifact = build_artifact_manifest(
            root,
            manifest,
            page_id=page_id,
            revision=revision,
        )
    except Exception as exc:
        raise SceneExecutionError("cannot compute build artifact manifest") from exc
    values: dict[str, Any] = {
        "project_id": project_id,
        "revision": revision,
        "page_id": page_id,
        "scene_id": scene_id,
        "case_id": case_id,
        "criteria_sha256": _criteria_sha256(criteria),
        "complex_input_sha256": complex_digest,
        "scene_input_sha256": authoritative_payload.get("scene_input_sha256"),
        "scene_payload_sha256": authoritative_payload.get("scene_payload_sha256"),
        "renderer_payload_sha256": authoritative_payload.get("renderer_payload_sha256"),
        "frontend_artifact_sha256": artifact["sha256"],
        "frontend_artifact_manifest_sha256": build_artifact["manifest_sha256"],
        "frontend_artifact": artifact["files"],
        "frontend_artifact_manifest": build_artifact,
        "environment": {
            "browser_id": case.get("browser_id"),
            "browser_version": case.get("browser_version"),
            "viewport": case.get("viewport"),
            "dpr": case.get("dpr"),
            "fixture_id": case.get("fixture_id"),
            "reduced_motion": case.get("check_kind") == "reduced_motion",
        },
    }
    renderer = authoritative_payload.get("scene", {}).get("renderer") if isinstance(authoritative_payload.get("scene"), Mapping) else None
    registration = None
    if isinstance(renderer, Mapping) and renderer.get("implementation") == "external":
        registration = load_renderer_registration(root, renderer, require_signed=True)
    if isinstance(registration, Mapping):
        values["renderer_registration_sha256"] = registration["sha256"]
    required_hashes = (
        "scene_input_sha256",
        "scene_payload_sha256",
        "renderer_payload_sha256",
    )
    for field in required_hashes:
        value = values.get(field)
        if not isinstance(value, str) or not value.startswith("sha256:") or len(value) != 71:
            raise SceneExecutionError(f"scene run binding has invalid {field}")
    return RunInputBinding(values=values)


def validate_scene_run_binding(value: Mapping[str, Any], *, production: bool = True) -> Mapping[str, Any]:
    """Validate the project-local scene binding and its conditional fields."""

    if not isinstance(value, Mapping):
        raise SceneExecutionError("scene run binding must be an object")
    try:
        validate_document(dict(value), "scene-run-binding.schema.json")
    except Exception as exc:
        raise SceneExecutionError("scene run binding is invalid") from exc
    input_binding = value.get("input_binding")
    if production and value.get("status") == "passed" and not isinstance(input_binding, Mapping):
        raise SceneExecutionError("production scene run binding has no input binding")
    if isinstance(input_binding, Mapping):
        for field in ("case_id", "scene_id"):
            if value.get(field) != input_binding.get(field):
                raise SceneExecutionError(f"scene run binding does not match input {field}")
    if value.get("status") != "passed" and value.get("published_status") == "published":
        raise SceneExecutionError("non-passed scene run cannot be published")
    if value.get("status") == "passed" and value.get("published_status") != "published":
        raise SceneExecutionError("passed scene run must be published")
    return value


def validate_scene_request_input(request: Mapping[str, Any]) -> bool:
    """Validate the optional current-generation input binding in a request.

    Protocol `1.0` remains readable for migration fixtures.  Once a request
    contains any current-generation binding field, all fields must be present
    and mutually consistent; a partially upgraded request is never accepted.
    """

    if not isinstance(request, Mapping):
        raise SceneExecutionError("scene request must be an object")
    raw = request.get("input")
    if not isinstance(raw, Mapping):
        raise SceneExecutionError("scene request input is missing")
    marker_fields = {
        "criteria_sha256",
        "complex_input_sha256",
        "frontend_artifact_sha256",
        "frontend_artifact_manifest_sha256",
        "renderer_registration_sha256",
        "run_input_binding_sha256",
    }
    if not any(field in raw for field in marker_fields):
        return False
    required = {
        "criteria_sha256",
        "complex_input_sha256",
        "scene_input_sha256",
        "scene_payload_sha256",
        "renderer_payload_sha256",
        "frontend_artifact_sha256",
        "run_input_binding_sha256",
    }
    if isinstance(request.get("renderer"), Mapping) and request["renderer"].get("registration_sha256"):
        required.add("renderer_registration_sha256")
    if "frontend_artifact_manifest" in raw:
        required.add("frontend_artifact_manifest_sha256")
    missing = sorted(field for field in required if field not in raw)
    if missing:
        raise SceneExecutionError("scene request input binding is incomplete: " + ", ".join(missing))
    for field in required:
        value = raw.get(field)
        if not isinstance(value, str) or not value.startswith("sha256:") or len(value) != 71:
            raise SceneExecutionError(f"scene request input binding has invalid {field}")
    binding_fields = {
        "criteria_sha256",
        "complex_input_sha256",
        "scene_input_sha256",
        "scene_payload_sha256",
        "renderer_payload_sha256",
        "frontend_artifact_sha256",
        "frontend_artifact_manifest_sha256",
        "renderer_registration_sha256",
        "frontend_artifact",
        "frontend_artifact_manifest",
        "environment",
    }
    binding = {field: raw[field] for field in binding_fields if field in raw}
    if "frontend_artifact_manifest" in binding:
        try:
            validate_document(binding["frontend_artifact_manifest"], "build-artifact-manifest.schema.json")
        except Exception as exc:
            raise SceneExecutionError("scene request build artifact manifest is invalid") from exc
    expected = "sha256:" + hashlib.sha256(canonical_json(binding)).hexdigest()
    if raw.get("run_input_binding_sha256") != expected:
        raise SceneExecutionError("scene request input binding checksum is invalid")
    return True


def execute_or_resume_scene_run(
    spec: Mapping[str, Any],
    handoff: ProtectedDirectoryHandoff | None,
) -> dict[str, Any]:
    """Persist, wait for and consume one scene run through one seam."""

    if not isinstance(spec, Mapping) or not isinstance(spec.get("request"), Mapping):
        raise SceneExecutionError("scene run specification is incomplete")
    root = Path(spec.get("project_root")) if isinstance(spec.get("project_root"), (str, Path)) else None
    if root is None:
        raise SceneExecutionError("scene run specification has no project root")
    request = dict(spec["request"])
    from .renderer_bridge import RendererBridgeError, consume_renderer_response
    from .scene_coordinator import SceneCoordinator

    try:
        coordinator = SceneCoordinator.prepare(root, request)
    except SceneExecutionError:
        raise
    request_meta = coordinator.request_meta
    request_id = coordinator.request_id
    attempt = coordinator.attempt
    ledger = coordinator.ledger
    existing_events = coordinator.events()
    reused = coordinator.terminal_reuse(handoff)
    if reused is not None:
        return reused
    if handoff is None:
        coordinator.append(
            phase="queued",
            outcome="not_run",
            error={"code": "handoff_unavailable", "message": "renderer response handoff is unavailable"},
        )
        return {
            "phase": "queued",
            "outcome": "not_run",
            "request": request_meta,
            "error": {"code": "handoff_unavailable", "message": "renderer response handoff is unavailable"},
        }
    timeout_ms = request.get("timeout_ms") if isinstance(request.get("timeout_ms"), int) else 0
    if not existing_events:
        coordinator.queue_if_needed()
    response_path = handoff.wait(request_id, timeout_ms)
    cancellation_record: dict[str, Any] | None = None
    cancellation_ack: dict[str, Any] | None = None
    if response_path is None:
        cancellation = request.get("cancellation") if isinstance(request.get("cancellation"), Mapping) else {}
        mode = cancellation.get("mode") if isinstance(cancellation.get("mode"), str) else ""
        grace_ms = cancellation.get("grace_ms") if isinstance(cancellation.get("grace_ms"), int) else 0
        cancel_status = handoff.cancel(
            request_id,
            mode,
            grace_ms,
            request_sha256=request_meta.get("request_sha256"),
            execution_id=request.get("execution_id"),
            run_id=request.get("run_id"),
            attempt=request.get("attempt", 1) if isinstance(request.get("attempt", 1), int) else 1,
        )
        cancellation_record = handoff.cancellation(request_id)
        ledger.append(
            request_id=request_id,
            request_sha256=str(request_meta["request_sha256"]),
            execution_id=str(request["execution_id"]),
            run_id=str(request["run_id"]),
            attempt=attempt,
            phase="cancel_requested",
            cancellation_id=(str(cancellation_record["cancellation_id"]) if isinstance(cancellation_record, Mapping) else None),
        )
        if cancel_status == "cancel_requested":
            if isinstance(cancellation_record, Mapping):
                cancellation_ack = handoff.wait_cancel_ack(
                    request_id,
                    str(cancellation_record["cancellation_id"]),
                    grace_ms,
                    request_sha256=str(request_meta["request_sha256"]),
                    execution_id=str(request["execution_id"]),
                    run_id=str(request["run_id"]),
                    attempt=attempt,
                )
            response_path = handoff.wait(request_id, grace_ms)
            if response_path is not None:
                # A response arriving after cancellation belongs to the old
                # attempt.  It is retained for diagnosis but can never be
                # published as a successful scene result.
                try:
                    late_response = read_json(response_path)
                except Exception:
                    late_response = None
                ledger.append(
                    request_id=request_id,
                    request_sha256=str(request_meta["request_sha256"]),
                    execution_id=str(request["execution_id"]),
                    run_id=str(request["run_id"]),
                    attempt=attempt,
                    phase="late_response",
                    outcome="not_run",
                    response_path=str(response_path),
                    diagnostic_path=str(response_path),
                    error={"code": "late_renderer_response", "message": "renderer response arrived after cancellation"},
                )
                return {
                    "phase": "late_response",
                    "outcome": "not_run",
                    "request": request_meta,
                    "late_response_path": str(response_path),
                    "error": {"code": "late_renderer_response", "message": "renderer response arrived after cancellation"},
                }
        if response_path is None:
            terminal_phase = "cancelled" if cancellation_ack and cancellation_ack.get("status") == "completed" else "cancel_requested"
            if terminal_phase != "cancel_requested":
                ledger.append(
                    request_id=request_id,
                    request_sha256=str(request_meta["request_sha256"]),
                    execution_id=str(request["execution_id"]),
                    run_id=str(request["run_id"]),
                    attempt=attempt,
                    phase=terminal_phase,
                    outcome="runtime_unavailable" if cancel_status == "cancel_unsupported" else "not_run",
                    error={
                        "code": "renderer_cancelled" if cancellation_ack else "renderer_timeout",
                        "message": "renderer response did not arrive before cancellation completed" if cancellation_ack else "renderer response did not arrive",
                    },
                )
            return {
                "phase": "cancelled" if cancellation_ack and cancellation_ack.get("status") == "completed" else "cancel_requested" if cancel_status == "cancel_requested" else "waiting",
                "outcome": "runtime_unavailable" if cancel_status == "cancel_unsupported" else "not_run",
                "request": request_meta,
                "error": {
                    "code": "renderer_cancelled" if cancellation_ack else "renderer_timeout",
                    "message": "renderer response did not arrive before cancellation completed" if cancellation_ack else "renderer response did not arrive",
                },
            }
    ledger.append(
        request_id=request_id,
        request_sha256=str(request_meta["request_sha256"]),
        execution_id=str(request["execution_id"]),
        run_id=str(request["run_id"]),
        attempt=attempt,
        phase="received",
        response_path=str(response_path),
    )
    try:
        consumed = consume_renderer_response(root, request, response_path, production=True)
    except RendererBridgeError as exc:
        ledger.append(
            request_id=request_id,
            request_sha256=str(request_meta["request_sha256"]),
            execution_id=str(request["execution_id"]),
            run_id=str(request["run_id"]),
            attempt=attempt,
            phase="failed",
            outcome="failed",
            response_path=str(response_path),
            error={"code": "renderer_response_invalid", "message": str(exc)},
        )
        return {
            "phase": "received",
            "outcome": "failed",
            "request": request_meta,
            "error": {"code": "renderer_response_invalid", "message": str(exc)},
        }
    final_phase = "published" if consumed.get("status") == "passed" else "verified"
    ledger.append(
        request_id=request_id,
        request_sha256=str(request_meta["request_sha256"]),
        execution_id=str(request["execution_id"]),
        run_id=str(request["run_id"]),
        attempt=attempt,
        phase="verified",
        outcome=str(consumed.get("status")),
        response_path=str(response_path),
    )
    if final_phase == "published":
        ledger.append(
            request_id=request_id,
            request_sha256=str(request_meta["request_sha256"]),
            execution_id=str(request["execution_id"]),
            run_id=str(request["run_id"]),
            attempt=attempt,
            phase="published",
            outcome="passed",
            response_path=str(response_path),
        )
    return {
        "phase": "published" if consumed.get("status") == "passed" else "verified",
        "outcome": consumed.get("status"),
        "request": request_meta,
        "response": dict(consumed),
    }


def prepare_scene_run(spec: Mapping[str, Any]) -> SceneRunHandle:
    """Fix and persist one scene request without waiting for a response."""

    if not isinstance(spec, Mapping) or not isinstance(spec.get("request"), Mapping):
        raise SceneExecutionError("scene run specification is incomplete")
    project_root = spec.get("project_root")
    if not isinstance(project_root, (str, Path)):
        raise SceneExecutionError("scene run specification has no project root")
    from .scene_coordinator import SceneCoordinator

    coordinator = SceneCoordinator.prepare(Path(project_root), spec["request"])
    return SceneRunHandle(
        spec=dict(spec),
        request=dict(spec["request"]),
        request_meta=dict(coordinator.request_meta),
    )


def resume_scene_run(
    handle: SceneRunHandle, handoff: ProtectedDirectoryHandoff | None
) -> dict[str, Any]:
    """Resume one prepared scene request through the unified state machine."""

    if not isinstance(handle, SceneRunHandle):
        raise SceneExecutionError("scene run handle is invalid")
    return execute_or_resume_scene_run(handle.spec, handoff)


def verify_scene_evidence(
    root: Path,
    expected_binding: Mapping[str, Any],
    evidence: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Verify a project-local scene binding and every referenced file."""

    validate_scene_run_binding(evidence, production=True)
    if isinstance(expected_binding, Mapping):
        actual_input = evidence.get("input_binding")
        for field, expected in expected_binding.items():
            if field in {"request_sha256", "frontend_artifact"}:
                continue
            if isinstance(actual_input, Mapping) and actual_input.get(field) != expected:
                raise SceneExecutionError(f"scene evidence does not match {field}")
    root = Path(root)

    def safe_reference(value: str) -> Path:
        candidate = Path(value)
        if candidate.is_absolute() or not value or "\\" in value or "." in candidate.parts or ".." in candidate.parts:
            raise SceneExecutionError("scene evidence path is unsafe")
        current = root
        for part in candidate.parts:
            current = current / part
            if current.is_symlink():
                raise SceneExecutionError("scene evidence path contains a symbolic link")
        return root / candidate

    for section in ("request", "response"):
        reference = evidence.get(section)
        if not isinstance(reference, Mapping) or not isinstance(reference.get("path"), str):
            raise SceneExecutionError(f"scene evidence {section} reference is missing")
        path = safe_reference(reference["path"])
        if path.is_symlink() or not path.is_file() or sha256_file(path) != reference.get("sha256"):
            raise SceneExecutionError(f"scene evidence {section} file changed")
    for item in evidence.get("outputs", []):
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
            raise SceneExecutionError("scene evidence output reference is invalid")
        path = safe_reference(item["path"])
        if path.is_symlink() or not path.is_file() or sha256_file(path) != item.get("sha256"):
            raise SceneExecutionError("scene evidence output file changed")
    return evidence


__all__ = [
    "RunInputBinding",
    "SceneRunHandle",
    "SceneRunAttemptLedger",
    "ProtectedDirectoryHandoff",
    "SceneExecutionError",
    "build_run_input_binding",
    "execute_or_resume_scene_run",
    "prepare_scene_run",
    "resume_scene_run",
    "load_renderer_registration",
    "validate_scene_request_input",
    "validate_scene_run_binding",
    "verify_scene_evidence",
]
