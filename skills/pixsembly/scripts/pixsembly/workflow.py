"""Public workflow helpers for generation, verification, reporting, and delivery."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlsplit

from .browser_runner import BrowserEvidenceError, BrowserRunner, BrowserUnavailable, _performance_observation
from .contracts import ContractError, atomic_write_json, canonical_json, read_json, sha256_file, validate_document
from .delivery import DeliveryError, _required_delivery_files, build_manifest, derive_report_page_delivery, evaluate_delivery
from .frontend import _has_confirmation, load_authoritative_inputs, probe_capabilities, scene_data_sha256
from .renderer_bridge import RendererBridgeError, consume_renderer_response, persist_renderer_request
from .runbook import render_runbook
from .receipt_crypto import ReceiptError, verify_browser_evidence_binding, verify_browser_session_receipt
from .scene_renderer import validate_external_renderer_response
from .stage_gates import StageGateError, build_stage_gates, stage_gate_reference, verify_stage_gates
from .scope import load_authorization
from .state import _execution_layout, _executor_runtime_receipt, _project_copy_manifest, _validate_execution_claim
from .verification import VerificationError, latest_case_results


class WorkflowError(RuntimeError):
    """Raised when a public workflow command cannot continue safely."""


def _root(project_root: Path) -> Path:
    root = Path(project_root).resolve()
    if root == Path("/") or not root.is_dir():
        raise WorkflowError("project root must be an existing directory")
    return root


def _browser_content_manifest(project_copy: Path) -> dict[str, str]:
    """Hash page files while excluding evidence written by the browser run."""

    return {
        relative: checksum
        for relative, checksum in _project_copy_manifest(project_copy).items()
        if not relative.startswith(".pixsembly/verification/")
    }


def _load_browser_service_receipt(
    root: Path,
    *,
    execution_id: str,
    action_spec_sha256: str,
    run_id: str,
) -> dict[str, Any]:
    """Read a browser-service receipt from a protected service handoff."""

    file_value = os.environ.get("PIXSEMBLY_BROWSER_SESSION_RECEIPT_FILE")
    directory_value = os.environ.get("PIXSEMBLY_BROWSER_SESSION_RECEIPT_DIR")
    if file_value and directory_value:
        raise WorkflowError("browser service receipt configuration is ambiguous")
    if directory_value:
        directory = Path(directory_value)
        if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
            raise WorkflowError("browser service receipt directory is unavailable")
        path = directory / f"{run_id}.json"
    elif file_value:
        path = Path(file_value)
    else:
        raise WorkflowError("browser service receipt is unavailable")
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise WorkflowError("browser service receipt is unavailable")
    try:
        path.relative_to(root)
    except ValueError:
        pass
    else:
        raise WorkflowError("browser service receipt must be outside the project")
    if path.parent.stat().st_mode & 0o022 or path.stat().st_mode & 0o022:
        raise WorkflowError("browser service receipt is writable by another user")
    try:
        receipt = read_json(path)
        verify_browser_session_receipt(receipt)
    except (OSError, ContractError, ReceiptError) as exc:
        raise WorkflowError("browser service receipt is invalid") from exc
    if (
        not isinstance(receipt, Mapping)
        or receipt.get("execution_id") != execution_id
        or receipt.get("action_spec_sha256") != action_spec_sha256
        or receipt.get("run_id") != run_id
    ):
        raise WorkflowError("browser service receipt is not bound to this run")
    return dict(receipt)


def _load_browser_evidence_binding(
    root: Path,
    *,
    execution_id: str,
    action_spec_sha256: str,
    run_id: str,
    case_id: str,
    binding_path: str,
) -> dict[str, Any]:
    """Read the per-case final browser receipt from a protected handoff."""

    directory_value = os.environ.get("PIXSEMBLY_BROWSER_EVIDENCE_BINDING_DIR")
    if not directory_value:
        raise WorkflowError("browser evidence binding directory is unavailable")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", case_id):
        raise WorkflowError("browser evidence binding case id is unsafe")
    directory = Path(directory_value)
    if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
        raise WorkflowError("browser evidence binding directory is unavailable")
    path = directory / f"{run_id}-{case_id}.json"
    deadline = time.monotonic() + 30.0
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    if path.is_symlink() or not path.is_file():
        raise WorkflowError("browser evidence binding is unavailable")
    try:
        path.relative_to(root)
    except ValueError:
        pass
    else:
        raise WorkflowError("browser evidence binding must be outside the project")
    if path.parent.stat().st_mode & 0o022 or path.stat().st_mode & 0o022:
        raise WorkflowError("browser evidence binding is writable by another user")
    try:
        receipt = read_json(path)
        verify_browser_session_receipt(receipt)
        verify_browser_evidence_binding(receipt)
    except (OSError, ContractError, ReceiptError) as exc:
        raise WorkflowError("browser evidence binding is invalid") from exc
    binding = receipt.get("evidence_binding") if isinstance(receipt, Mapping) else None
    if (
        not isinstance(receipt, Mapping)
        or receipt.get("execution_id") != execution_id
        or receipt.get("action_spec_sha256") != action_spec_sha256
        or receipt.get("run_id") != run_id
        or not isinstance(binding, Mapping)
        or binding.get("case_id") != case_id
        or not isinstance(binding.get("evidence"), list)
        or not any(isinstance(item, Mapping) and item.get("path") == binding_path for item in binding["evidence"])
    ):
        raise WorkflowError("browser evidence binding is not bound to this case")
    return dict(receipt)


def _browser_execution_context(
    root: Path,
    execution_id: str | None,
    action_spec_sha256: str | None,
) -> tuple[Path, str | None]:
    """Resolve a browser run to the claimed project copy when supplied."""

    if execution_id is None:
        if action_spec_sha256 is not None:
            raise WorkflowError("action_spec_sha256 requires execution_id")
        return root, None
    if not isinstance(execution_id, str) or not execution_id:
        raise WorkflowError("execution_id is invalid")
    try:
        execution_dir, expected_scratch, expected_project_copy = _execution_layout(root, execution_id)
    except Exception as exc:
        raise WorkflowError("execution_id is invalid") from exc
    execution_path = execution_dir / "execution.json"
    if execution_path.is_symlink() or not execution_path.is_file():
        raise WorkflowError("browser execution record is missing")
    try:
        execution = read_json(execution_path)
    except Exception as exc:
        raise WorkflowError("browser execution record is invalid") from exc
    if not isinstance(execution, Mapping) or execution.get("status") not in {"running", "completed"}:
        raise WorkflowError("browser execution is not active")
    real_execution = "claimed_at" in execution or "inputs" in execution
    if real_execution and execution.get("status") != "completed":
        raise WorkflowError("browser execution must finish before browser checks")
    if real_execution:
        try:
            _validate_execution_claim(root, execution, execution_id)
        except Exception as exc:
            raise WorkflowError("browser execution record is not trusted") from exc
    action_id = execution.get("action_id")
    if not isinstance(action_id, str) or not action_id:
        raise WorkflowError("browser execution has no action")
    queue_path = root / ".pixsembly/actions/queue.json"
    if queue_path.is_symlink() or not queue_path.is_file():
        raise WorkflowError("browser execution queue is missing")
    try:
        queue = read_json(queue_path)
    except Exception as exc:
        raise WorkflowError("browser execution queue is invalid") from exc
    if not isinstance(queue, list):
        raise WorkflowError("browser execution queue is invalid")
    action = next((item for item in queue if isinstance(item, Mapping) and item.get("action_id") == action_id), None)
    if (
        not isinstance(action, Mapping)
        or action.get("kind") != "execute"
        or action.get("action_spec_sha256") != execution.get("action_spec_sha256")
    ):
        raise WorkflowError("browser execution is not bound to an execute action")
    expected_spec = execution.get("action_spec_sha256")
    if not isinstance(expected_spec, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", expected_spec) is None:
        raise WorkflowError("browser execution action specification is invalid")
    if action_spec_sha256 is not None and action_spec_sha256 != expected_spec:
        raise WorkflowError("browser execution action specification does not match")
    relative = execution.get("project_copy")
    # Temporary directories on macOS commonly have a `/var` spelling while
    # the project root has already been resolved to `/private/var`.  Compare
    # canonical paths for the binding, but keep the original path for the
    # symlink and file checks below.
    try:
        expected_relative = Path(os.path.realpath(expected_project_copy)).relative_to(
            Path(os.path.realpath(root))
        ).as_posix()
    except ValueError as exc:
        raise WorkflowError("browser project copy does not belong to the execution") from exc
    if relative != expected_relative:
        raise WorkflowError("browser project copy does not belong to the execution")
    project_copy = expected_project_copy
    if project_copy.is_symlink() or not project_copy.is_dir():
        raise WorkflowError("browser project copy is missing")
    project_copy_files = execution.get("project_copy_files")
    claim_manifest_path = execution_dir / "project-copy-manifest.json"
    if claim_manifest_path.is_file() and not claim_manifest_path.is_symlink():
        try:
            claim_manifest = read_json(claim_manifest_path)
        except Exception as exc:
            raise WorkflowError("browser execution project copy manifest is invalid") from exc
        if not isinstance(claim_manifest, Mapping) or claim_manifest.get("execution_id") != execution_id:
            raise WorkflowError("browser execution project copy manifest is not bound")
        project_copy_files = claim_manifest.get("files")
    if not isinstance(project_copy_files, Mapping) or not project_copy_files:
        raise WorkflowError("browser execution has no project copy manifest")
    # An execute command may legitimately add or update files.  Once its
    # executor receipt exists, the browser uses the post-execution manifest.
    scratch = expected_scratch
    try:
        runtime = _executor_runtime_receipt(execution, scratch, execution_id, require_signed=real_execution)
    except Exception as exc:
        if real_execution:
            raise WorkflowError("browser execution has no signed executor receipt") from exc
        runtime = None
    final_files = runtime.get("project_copy_files_after") if isinstance(runtime, Mapping) else None
    manifest_to_check = final_files if isinstance(final_files, Mapping) else project_copy_files
    if not manifest_to_check:
        raise WorkflowError("browser execution has no project copy manifest")
    for file_relative, expected_sha256 in manifest_to_check.items():
        if (
            not isinstance(file_relative, str)
            or not file_relative
            or "\\" in file_relative
            or not isinstance(expected_sha256, str)
        ):
            raise WorkflowError("browser project copy manifest is invalid")
        file_path = Path(file_relative)
        if file_path.is_absolute() or "." in file_path.parts or ".." in file_path.parts:
            raise WorkflowError("browser project copy manifest is invalid")
        candidate = project_copy / file_path
        if candidate.is_symlink() or not candidate.is_file() or sha256_file(candidate) != expected_sha256:
            raise WorkflowError("browser project copy changed")
    if isinstance(final_files, Mapping):
        if runtime.get("project_copy") != expected_relative:
            raise WorkflowError("browser runtime receipt points to another project copy")
        if not final_files:
            raise WorkflowError("browser runtime receipt has no final project copy manifest")
        try:
            actual_files = _project_copy_manifest(project_copy)
        except Exception as exc:
            raise WorkflowError("browser project copy is invalid") from exc
        if actual_files != dict(final_files):
            raise WorkflowError("browser project copy changed after execution")
    return project_copy, expected_spec


def _copy_browser_evidence(root: Path, project_copy: Path, results: list[dict[str, Any]]) -> None:
    """Copy browser evidence out of the private project copy after a run."""

    for result in results:
        evidence = result.get("evidence") if isinstance(result, Mapping) else None
        if not isinstance(evidence, list):
            continue
        for item in evidence:
            if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
                continue
            relative = Path(item["path"])
            if (
                relative.is_absolute()
                or relative.parts[:2] != (".pixsembly", "verification")
                or "." in relative.parts
                or ".." in relative.parts
                or "\\" in item["path"]
            ):
                raise WorkflowError("browser evidence path is invalid")
            source = project_copy / relative
            target = root / relative
            if source.is_symlink() or not source.is_file():
                raise WorkflowError("browser evidence source is missing")
            if target.is_symlink() or (target.exists() and not target.is_file()):
                raise WorkflowError("browser evidence target is unsafe")
            if target.is_file():
                if sha256_file(target) != sha256_file(source):
                    raise WorkflowError("browser evidence target already contains different bytes")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            shutil.copystat(source, target, follow_symlinks=False)
            if sha256_file(target) != item.get("sha256"):
                raise WorkflowError("browser evidence checksum does not match")


def _safe_internal_file(root: Path, relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or "." in path.parts or "\\" in relative:
        raise WorkflowError("internal path is unsafe")
    if path.parts[:2] != (".pixsembly", "frontend"):
        raise WorkflowError("workflow file must stay under .pixsembly/frontend")
    target = root / path
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise WorkflowError("workflow path contains a symbolic link")
    return target


def _json_safe(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def save_generation_snapshot(root: Path, result: Mapping[str, Any]) -> dict[str, Any]:
    """Persist only generation metadata; candidate source remains scratch data."""

    project = read_json(root / ".pixsembly/project.json")
    if not isinstance(project, Mapping) or not isinstance(project.get("project_id"), str):
        raise WorkflowError("initialized project record is missing")
    write_plan_files = result.get("write_plan_files", {})
    if not isinstance(write_plan_files, Mapping) or not write_plan_files:
        raise WorkflowError("generation did not produce a write plan")
    files = sorted(str(path) for path in write_plan_files)
    snapshot = {
        "schema_version": "2.0",
        "project_id": project["project_id"],
        "status": "candidate",
        "files": files,
        "requirement_map": _json_safe(result.get("requirement_map", {})),
        "route_map": _json_safe(result.get("route_map", {})),
        "entrypoint_map": _json_safe(result.get("entrypoint_map", {})),
        "design_version": result.get("design_version"),
        "data_access": _json_safe(result.get("data_access", {})),
        "authorization_sha256": sha256_file(root / ".pixsembly/scope/authorization.json"),
        "scene_data_sha256": result.get("scene_data_sha256"),
    }
    # The current design and asset checksums are the binding inputs for a later
    # publish.  A snapshot without them cannot be promoted to a manifest.
    for relative, key in (
        (".pixsembly/design/version.json", "design_sha256"),
        (".pixsembly/assets/registry.json", "assets_sha256"),
        (".pixsembly/scope/pages.json", "pages_sha256"),
    ):
        path = root / relative
        if not path.is_file() or path.is_symlink():
            raise WorkflowError(f"generation input is missing: {relative}")
        snapshot[key] = sha256_file(path)
    validate_document(snapshot, "frontend-generation.schema.json")
    target = _safe_internal_file(root, ".pixsembly/frontend/generation.json")
    atomic_write_json(target, snapshot)
    return snapshot


def _load_generation_snapshot(root: Path) -> dict[str, Any]:
    path = _safe_internal_file(root, ".pixsembly/frontend/generation.json")
    if path.is_symlink() or not path.is_file():
        raise WorkflowError("frontend generation snapshot is missing; run generate first")
    value = read_json(path)
    validate_document(value, "frontend-generation.schema.json")
    return dict(value)


def _load_current_inputs(root: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    pages = read_json(root / ".pixsembly/scope/pages.json")
    design = read_json(root / ".pixsembly/design/version.json")
    assets = read_json(root / ".pixsembly/assets/registry.json")
    if not all(isinstance(value, Mapping) for value in (pages, design, assets)):
        raise WorkflowError("current scope, design, or asset record is invalid")
    return dict(pages), dict(design), dict(assets)


def publish_frontend(project_root: Path) -> dict[str, Any]:
    """Apply the stored write plan and publish a manifest bound to its inputs."""

    root = _root(project_root)
    from .write_plan import apply_write_plan

    snapshot = _load_generation_snapshot(root)
    pages, design, assets = _load_current_inputs(root)
    current_hashes = {
        "pages_sha256": sha256_file(root / ".pixsembly/scope/pages.json"),
        "design_sha256": sha256_file(root / ".pixsembly/design/version.json"),
        "assets_sha256": sha256_file(root / ".pixsembly/assets/registry.json"),
        "authorization_sha256": sha256_file(root / ".pixsembly/scope/authorization.json"),
    }
    for key, expected in current_hashes.items():
        if snapshot.get(key) != expected:
            raise WorkflowError(f"generation input changed: {key}")
    expected_scene_hash = snapshot.get("scene_data_sha256")
    if expected_scene_hash is not None:
        authoritative = load_authoritative_inputs(root)
        current_scene_hash = scene_data_sha256(authoritative.get("scene_data", {}))
        if current_scene_hash != expected_scene_hash:
            raise WorkflowError("generation input changed: scene_data_sha256")
    if snapshot.get("project_id") != pages.get("project_id") or snapshot.get("project_id") != design.get("project_id"):
        raise WorkflowError("generation snapshot project_id does not match current records")
    plan_path = root / ".pixsembly/frontend/write-plan.json"
    if plan_path.is_symlink() or not plan_path.is_file():
        raise WorkflowError("frontend write plan is missing")
    plan = read_json(plan_path)
    result = apply_write_plan(root, plan)
    planned_paths = set(snapshot.get("files", []))
    if set(result.get("paths", [])) != planned_paths:
        raise WorkflowError("published files do not match the generation snapshot")

    requirement_map = snapshot.get("requirement_map", {})
    route_map = snapshot.get("route_map", {})
    entrypoint_map = snapshot.get("entrypoint_map", {})
    if not isinstance(requirement_map, Mapping) or not isinstance(route_map, Mapping) or not isinstance(entrypoint_map, Mapping):
        raise WorkflowError("generation mappings are invalid")
    inverse: dict[str, set[str]] = {path: set() for path in planned_paths}
    for requirement_id, mapped in requirement_map.items():
        if not isinstance(requirement_id, str) or not isinstance(mapped, list) or not mapped:
            raise WorkflowError("generation requirement mapping is invalid")
        for relative in mapped:
            if relative not in inverse:
                raise WorkflowError(f"generation mapping names an unknown source file: {relative}")
            inverse[relative].add(requirement_id)
    files = []
    for relative in sorted(planned_paths):
        target = root / relative
        if target.is_symlink() or not target.is_file():
            raise WorkflowError(f"published frontend file is missing: {relative}")
        files.append({
            "path": relative,
            "sha256": sha256_file(target),
            "requirement_ids": sorted(inverse.get(relative, set())),
        })
    authorization = load_authorization(root)
    artifact_closures: dict[str, list[str]] = {}
    entrypoint_map_values = entrypoint_map if isinstance(entrypoint_map, Mapping) else {}
    for page in pages.get("pages", []) if isinstance(pages.get("pages"), list) else []:
        if not isinstance(page, Mapping) or not isinstance(page.get("id"), str):
            continue
        page_id = str(page["id"])
        requirement_ids = {
            str(item.get("requirement_id"))
            for item in (
                page,
                *(page.get("states", []) if isinstance(page.get("states"), list) else []),
                *(page.get("interactions", []) if isinstance(page.get("interactions"), list) else []),
                *(page.get("motion", []) if isinstance(page.get("motion"), list) else []),
            )
            if isinstance(item, Mapping) and isinstance(item.get("requirement_id"), str)
        }
        paths = {
            str(item.get("path"))
            for item in files
            if isinstance(item, Mapping)
            and isinstance(item.get("path"), str)
            and bool(requirement_ids & set(item.get("requirement_ids", [])))
        }
        for key in {page_id, *requirement_ids}:
            value = entrypoint_map_values.get(key) if isinstance(entrypoint_map_values, Mapping) else None
            if isinstance(value, str) and value and not value.startswith("route:"):
                paths.add(value)
        # The browser does not load only the file named by a requirement.  It
        # also requests the document, bootstrap module, shared style, scene
        # runtime and any other files in the published build graph.  Until a
        # bundler emits a traced per-route graph, the immutable published file
        # list is the only honest upper bound; leaving these files out would
        # make the later browser-resource comparison reject a valid run.
        paths.update(
            str(item.get("path"))
            for item in files
            if isinstance(item, Mapping) and isinstance(item.get("path"), str)
        )
        artifact_closures[page_id] = sorted(paths)
    manifest = {
        "schema_version": "2.0",
        "project_id": pages["project_id"],
        "status": "passed",
        "files": files,
        "requirement_map": _json_safe(requirement_map),
        "route_map": _json_safe(route_map),
        "entrypoint_map": _json_safe(entrypoint_map),
        "artifact_closures": artifact_closures,
        "authorization_sha256": sha256_file(root / ".pixsembly/scope/authorization.json"),
    }
    validate_document(manifest, "frontend.schema.json")
    atomic_write_json(root / ".pixsembly/frontend/manifest.json", manifest)
    from .build_artifact_manifest import build_artifact_manifest

    artifact_directory = root / ".pixsembly/frontend/build-artifacts"
    artifact_directory.mkdir(parents=True, exist_ok=True)
    artifact_paths: list[str] = []
    for page in pages.get("pages", []) if isinstance(pages.get("pages"), list) else []:
        if not isinstance(page, Mapping) or not isinstance(page.get("id"), str):
            continue
        page_id = str(page["id"])
        artifact = build_artifact_manifest(root, manifest, page_id=page_id, revision=pages.get("revision"))
        artifact_path = artifact_directory / f"{page_id}.json"
        atomic_write_json(artifact_path, artifact)
        artifact_paths.append(artifact_path.relative_to(root).as_posix())
    return {
        "status": "passed",
        "paths": sorted(planned_paths),
        "manifest_path": ".pixsembly/frontend/manifest.json",
        "build_artifact_manifests": sorted(artifact_paths),
    }


def _base_url(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise WorkflowError("base URL is required")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise WorkflowError("base URL must be an absolute HTTP URL")
    return value.rstrip("/") + "/"


def _authorized_page_server(authorization: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return a page server whose authorized fields the browser can honor."""

    page_server = authorization.get("page_server")
    if page_server is None:
        return None
    if not isinstance(page_server, Mapping):
        raise WorkflowError("authorized page server command is invalid")
    network = authorization.get("network")
    if not isinstance(network, Mapping) or page_server.get("network") != network.get("mode"):
        raise WorkflowError("page server network does not match the authorized browser network")
    # The browser driver starts this process as a child and cannot forward
    # authorized environment values or secret files.
    for field in ("env_names", "secret_names"):
        values = page_server.get(field, [])
        if not isinstance(values, list) or values:
            raise WorkflowError(f"page server {field} cannot be passed to the browser service")
    return dict(page_server)


def _run_status_evidence(
    evidence_base: Path,
    case_id: str,
    status: str,
    reason: str,
    criteria_sha256: str | None,
    *,
    run_id: str = "run-test",
    execution_id: str = "exec-test",
) -> dict[str, str]:
    evidence_root = evidence_base / ".pixsembly/verification/evidence"
    evidence_root.mkdir(parents=True, exist_ok=True)
    target = evidence_root / f"{case_id}-{status}.json"
    if target.exists() or target.is_symlink():
        target = evidence_root / f"{case_id}-{status}-{uuid.uuid4().hex}.json"
    payload = {
        "schema_version": "2.0",
        "case_id": case_id,
        "run_id": run_id,
        "execution_id": execution_id,
        "status": status,
        "criteria_sha256": criteria_sha256,
        "reason": reason,
    }
    atomic_write_json(target, payload)
    return {"kind": "browser_run", "path": ".pixsembly/verification/evidence/" + target.name, "sha256": sha256_file(target)}


def _stale_previous_results(root: Path, project_id: Any, revision: Any, case_ids: set[str]) -> None:
    """Mark older results for the same cases stale before publishing a rerun."""

    runs_dir = root / ".pixsembly/verification/runs"
    if not runs_dir.is_dir() or runs_dir.is_symlink():
        return
    for path in sorted(runs_dir.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            run = read_json(path)
        except Exception:
            continue
        if not isinstance(run, Mapping) or run.get("project_id") != project_id or run.get("revision") != revision:
            continue
        results = run.get("results")
        if not isinstance(results, list):
            continue
        changed = False
        updated: list[Any] = []
        for item in results:
            if isinstance(item, Mapping) and item.get("case_id") in case_ids and item.get("current") is True:
                item = {**item, "current": False, "stale": True}
                changed = True
            updated.append(item)
        if changed:
            atomic_write_json(path, {**run, "results": updated})


def _external_scene_payloads(
    root: Path,
    pages: Mapping[str, Any],
    design: Mapping[str, Any],
    assets: Mapping[str, Any],
    cases: list[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """Build payloads only for external scenes present in the selected cases."""

    scene_ids = {
        str(case.get("scene_id"))
        for case in cases
        if isinstance(case.get("scene_id"), str) and case.get("scene_id")
    }
    if not scene_ids:
        return {}
    from .scene_renderer import build_scene_payload, load_scene_records

    records = load_scene_records(root, design)
    external_ids = {
        str(scene.get("scene_id"))
        for scene in records.get("scene_specs", [])
        if isinstance(scene, Mapping)
        and scene.get("scene_id") in scene_ids
        and isinstance(scene.get("renderer"), Mapping)
        and scene["renderer"].get("implementation") == "external"
    }
    if not external_ids:
        return {}
    built = build_scene_payload(root, pages, design, assets)
    result: dict[str, Mapping[str, Any]] = {}
    for page_payload in built.get("pages", {}).values() if isinstance(built, Mapping) else []:
        if not isinstance(page_payload, Mapping):
            continue
        scene = page_payload.get("scene")
        if isinstance(scene, Mapping) and scene.get("scene_id") in external_ids:
            result[str(scene["scene_id"])] = page_payload
    return result


def _renderer_response_file(
    response_dir: str | Path | None,
    request_id: str,
    *,
    wait_ms: int,
) -> Path | None:
    """Wait for a response in a protected, caller-supplied handoff directory."""

    configured = response_dir or os.environ.get("PIXSEMBLY_SCENE_RENDERER_RESPONSE_DIR")
    if not configured:
        return None
    try:
        from .scene_execution import ProtectedDirectoryHandoff

        return ProtectedDirectoryHandoff(Path(configured)).wait(request_id, max(0, wait_ms))
    except Exception as exc:
        if isinstance(exc, WorkflowError):
            raise
        message = str(exc)
        if "handoff directory" in message:
            message = "scene renderer response directory is unavailable"
        raise WorkflowError(message) from exc


def _attempt_event_reference(
    root: Path,
    ledger: Any,
    request_id: str,
    attempt: int,
    *,
    phase: str | None = None,
) -> dict[str, str]:
    """Return a checksum-bound reference to the selected attempt event."""

    events = ledger.events(request_id, attempt)
    if phase is not None:
        events = [item for item in events if item.get("phase") == phase]
    if not events:
        raise WorkflowError("scene renderer attempt event is missing")
    selected = events[-1]
    event_id = selected.get("event_id")
    candidates = sorted(ledger.directory.glob(f"{request_id}.{attempt}.*.json"))
    event_path = next(
        (
            path
            for path in candidates
            if path.is_file()
            and not path.is_symlink()
            and isinstance(event_id, str)
            and event_id in path.read_text(encoding="utf-8")
        ),
        None,
    )
    if event_path is None:
        raise WorkflowError("scene renderer attempt event file is missing")
    try:
        relative = Path(os.path.realpath(event_path)).relative_to(Path(os.path.realpath(root))).as_posix()
    except ValueError as exc:
        raise WorkflowError("scene renderer attempt event is outside the project") from exc
    return {"kind": "scene_attempt", "path": relative, "sha256": sha256_file(event_path)}


def _copy_renderer_evidence(
    project_copy: Path,
    response_path: Path,
    response: Mapping[str, Any],
    *,
    case_id: str,
    request: Mapping[str, Any] | None = None,
    request_binding: Mapping[str, Any] | None = None,
    result_status: str | None = None,
    criteria_sha256: str | None = None,
    complex_input_sha256: str | None = None,
    execution_id: str | None = None,
    run_id: str | None = None,
    performance_observation: Mapping[str, Any] | None = None,
    input_binding: Mapping[str, Any] | None = None,
    browser_binding: Mapping[str, Any] | None = None,
    attempt_ledger_ref: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Copy validated renderer output and response bytes into browser evidence."""

    if not isinstance(case_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", case_id):
        raise WorkflowError("scene renderer evidence case ID is unsafe")
    evidence_root = project_copy / ".pixsembly/verification/evidence"
    evidence_root.mkdir(parents=True, exist_ok=True)
    evidence: list[dict[str, Any]] = []
    copied_response: dict[str, Any] | None = None
    copied_outputs: list[dict[str, Any]] = []

    def copy_file(source: Path, name: str, expected_sha256: str) -> dict[str, Any]:
        if source.is_symlink() or not source.is_file() or sha256_file(source) != expected_sha256:
            raise WorkflowError("scene renderer evidence checksum does not match")
        target = evidence_root / name
        if target.exists() or target.is_symlink():
            if target.is_symlink() or sha256_file(target) != expected_sha256:
                raise WorkflowError("scene renderer evidence path is already bound")
        else:
            shutil.copyfile(source, target)
        item = {
            "kind": "scene_renderer",
            "path": ".pixsembly/verification/evidence/" + target.name,
            "sha256": expected_sha256,
        }
        evidence.append(item)
        return item

    copied_response = copy_file(response_path, f"{case_id}-renderer-response.json", sha256_file(response_path))
    for index, output in enumerate(response.get("outputs", [])):
        if not isinstance(output, Mapping):
            continue
        relative = output.get("path")
        expected = output.get("sha256")
        if not isinstance(relative, str) or not isinstance(expected, str):
            raise WorkflowError("scene renderer output metadata is invalid")
        source = response_path.parent / relative
        suffix = Path(relative).suffix or ".bin"
        copied = copy_file(source, f"{case_id}-renderer-output-{index}{suffix}", expected)
        source_action_sequence = output.get("source_action_sequence")
        if source_action_sequence is None and isinstance(request, Mapping):
            for action in request.get("actions", []):
                if (
                    isinstance(action, Mapping)
                    and action.get("action") == "capture"
                    and isinstance(action.get("parameters"), Mapping)
                    and action["parameters"].get("output_path") == relative
                ):
                    source_action_sequence = action.get("sequence")
                    break
        copied_outputs.append({
            **copied,
            "role": output.get("kind", "output"),
            "size": output.get("size", source.stat().st_size),
            **(
                {"source_action_sequence": source_action_sequence}
                if isinstance(source_action_sequence, int) and not isinstance(source_action_sequence, bool)
                else {}
            ),
        })

    # The raw response is signed by the renderer, but it does not contain the
    # browser case's criteria, evidence paths or project-local copy paths. Keep
    # a small project-local binding that lets delivery revalidate the response
    # without mistaking it for a browser result artifact.
    if request is not None and request_binding is not None and copied_response is not None:
        binding: dict[str, Any] = {
            "schema_version": "1.0",
            "binding_type": "scene_renderer",
            "case_id": case_id,
            "status": result_status or response.get("status"),
            "renderer_status": response.get("status"),
            "published_status": "published" if (result_status or response.get("status")) == "passed" else "diagnostic",
            "execution_id": execution_id,
            "run_id": run_id,
            "scene_id": request.get("scene_id"),
            "request": {
                "request_id": request.get("request_id"),
                "path": request_binding.get("request_path"),
                "sha256": request_binding.get("request_sha256"),
            },
            "response": copied_response,
            "outputs": copied_outputs,
            "actions": response.get("actions", []),
        }
        if isinstance(input_binding, Mapping):
            binding["input_binding"] = dict(input_binding)
        if isinstance(attempt_ledger_ref, Mapping):
            binding["attempt_ledger"] = dict(attempt_ledger_ref)
        if isinstance(browser_binding, Mapping):
            binding["browser"] = {
                key: browser_binding[key]
                for key in ("path", "sha256")
                if key in browser_binding
            }
            if isinstance(request_binding.get("request_sha256"), str):
                binding["browser"]["request_sha256"] = request_binding["request_sha256"]
            if isinstance(request_binding, Mapping) and isinstance(request_binding.get("request_sha256"), str):
                binding["browser"]["request_sha256"] = request_binding["request_sha256"]
        if isinstance(criteria_sha256, str) and criteria_sha256:
            binding["criteria_sha256"] = criteria_sha256
        if isinstance(complex_input_sha256, str) and complex_input_sha256:
            binding["complex_input_sha256"] = complex_input_sha256
        if isinstance(response.get("receipt"), Mapping):
            binding["receipt"] = dict(response["receipt"])
        if isinstance(response.get("execution_receipt"), Mapping):
            binding["execution_receipt"] = dict(response["execution_receipt"])
        if isinstance(performance_observation, Mapping):
            binding["performance_observation"] = dict(performance_observation)
        if response.get("status") != "passed":
            error = response.get("error")
            if isinstance(error, Mapping):
                binding["error"] = dict(error)
            elif isinstance(result_status, str) and result_status:
                binding["error"] = {"code": "renderer_not_passed", "message": result_status}
        if isinstance(input_binding, Mapping):
            try:
                from .scene_execution import validate_scene_run_binding

                validate_scene_run_binding(binding, production=True)
            except Exception as exc:
                raise WorkflowError("scene renderer binding does not match its production Schema") from exc
        binding_path = evidence_root / f"{case_id}-renderer.binding.json"
        if binding_path.exists() or binding_path.is_symlink():
            if binding_path.is_symlink() or not binding_path.is_file() or canonical_json(read_json(binding_path)) != canonical_json(binding):
                raise WorkflowError("scene renderer evidence binding path is already bound")
        else:
            atomic_write_json(binding_path, binding)
        evidence.append({
            "kind": "scene_binding",
            "path": ".pixsembly/verification/evidence/" + binding_path.name,
            "sha256": sha256_file(binding_path),
        })
    return evidence


def _run_external_renderer_case(
    *,
    root: Path,
    project_copy: Path,
    pages: Mapping[str, Any],
    design: Mapping[str, Any] | None = None,
    assets: Mapping[str, Any] | None = None,
    payload: Mapping[str, Any],
    case: Mapping[str, Any],
    execution_id: str,
    run_id: str,
    response_dir: str | Path | None,
    renderer_wait_ms: int | None,
    browser_runner: BrowserRunner | None = None,
    browser_url: str | None = None,
    evidence_root: Path | None = None,
    scratch_root: Path | None = None,
    attempt: int = 1,
    previous_run_id: str | None = None,
) -> dict[str, Any]:
    """Run one protected external-renderer handoff as part of one case.

    A scene renderer is an observation source for the page case, not a second
    verification route.  The request and input binding are fixed before the
    browser starts.  Page navigation, DOM, focus, keyboard and accessibility
    checks run before the renderer is contacted, and both observations are
    returned under a later project-local combination record.
    """

    from .scene_renderer import build_external_renderer_request

    browser_result: dict[str, Any] | None = None

    def merge_renderer(result: Mapping[str, Any]) -> dict[str, Any]:
        if browser_result is None:
            return {"case_id": case.get("case_id"), **dict(result)}
        merged = dict(browser_result)
        merged.update(dict(result))
        merged["case_id"] = case.get("case_id")
        combined_evidence: list[dict[str, Any]] = []
        for source in (browser_result.get("evidence"), result.get("evidence")):
            if not isinstance(source, list):
                continue
            for item in source:
                if isinstance(item, Mapping) and dict(item) not in combined_evidence:
                    combined_evidence.append(dict(item))
        if combined_evidence:
            merged["evidence"] = combined_evidence
        return merged

    project_id = str(pages.get("project_id", ""))
    revision = pages.get("revision")
    if not isinstance(revision, int):
        raise WorkflowError("pages revision is invalid for scene renderer request")
    input_binding = None
    input_binding_error: str | None = None
    try:
        from .scene_execution import build_run_input_binding

        input_binding = build_run_input_binding(
            root,
            pages=pages,
            design=design if isinstance(design, Mapping) else {},
            assets=assets if isinstance(assets, Mapping) else {},
            case=case,
            payload=payload,
        ).values
    except Exception as exc:
        # Existing test-only callers can construct a payload without an
        # initialized project.  Production delivery will reject a passed
        # scene result that has no input binding.
        input_binding_error = str(exc)
    if input_binding_error is not None and (root / ".pixsembly/project.json").is_file():
        return {
            "case_id": case.get("case_id"),
            "status": "runtime_unavailable",
            "error": "scene run input binding is unavailable: " + input_binding_error,
        }
    samples = [
        {"sample_point": step.get("sample_point"), "at_ms": step.get("at_ms", 0)}
        for step in case.get("steps", [])
        if isinstance(step, Mapping)
        and step.get("action") == "scene_seek"
        and isinstance(step.get("sample_point"), str)
    ]
    scene_steps = [
        dict(step)
        for step in case.get("steps", [])
        if isinstance(step, Mapping)
        and step.get("action") in {
            "scene_transition",
            "scene_assert_state",
            "scene_timeline_trigger",
            "scene_timeline_mode",
            "scene_assert_timeline",
            "scene_seek",
        }
    ]
    failure_contract = None
    if isinstance(case.get("failure_path"), str):
        declared = case.get("failure_contract")
        injection = declared.get("injection") if isinstance(declared, Mapping) else None
        parameters = injection.get("parameters", {}) if isinstance(injection, Mapping) else {}
        expected_state = declared.get("expected_state") if isinstance(declared, Mapping) else None
        failure_contract = {
            "kind": case["failure_path"],
            "parameters": dict(parameters) if isinstance(parameters, Mapping) else {},
            "expected_state": expected_state,
        }
    allowed_origins: list[str] = []
    if isinstance(browser_url, str):
        parsed_browser_url = urlsplit(browser_url)
        if parsed_browser_url.scheme and parsed_browser_url.netloc:
            allowed_origins = [
                f"{parsed_browser_url.scheme.lower()}://{parsed_browser_url.netloc.lower()}"
            ]
    request = build_external_renderer_request(
        payload,
        project_id=project_id,
        revision=revision,
        execution_id=execution_id,
        run_id=run_id,
        case_id=str(case["case_id"]),
        sample_points=samples,
        scene_steps=scene_steps,
        failure=failure_contract,
        allowed_origins=allowed_origins,
        performance=(
            {
                "required": True,
                "warmup_ms": 500,
                "sample_window_ms": 1000,
                "metric_sample_window_ms": 1000,
                "min_sample_count": 30,
                "frame_statistic": "p95",
                "budget": dict(case.get("performance_budget", {}))
                if isinstance(case.get("performance_budget"), Mapping)
                else {},
            }
            if case.get("check_kind") == "performance" or "performance" in case.get("assertions", [])
            else None
        ),
        input_binding=input_binding,
        attempt=attempt,
        previous_run_id=previous_run_id,
    )
    from .scene_coordinator import SceneCoordinator
    from .scene_execution import SceneExecutionError

    try:
        coordinator = SceneCoordinator.prepare(root, request, persist=persist_renderer_request)
    except SceneExecutionError as exc:
        raise WorkflowError(str(exc)) from exc
    persisted = coordinator.request_meta
    attempt_ledger = coordinator.ledger
    attempt = request.get("attempt", 1) if isinstance(request.get("attempt", 1), int) else 1
    timeout_ms_for_validation = request.get("timeout_ms") if isinstance(request.get("timeout_ms"), int) else 0
    if renderer_wait_ms is not None and (
        not isinstance(renderer_wait_ms, int) or renderer_wait_ms < 0 or renderer_wait_ms > timeout_ms_for_validation
    ):
        raise WorkflowError("scene renderer wait time cannot exceed request timeout" if isinstance(renderer_wait_ms, int) and renderer_wait_ms > timeout_ms_for_validation else "scene renderer wait time is invalid")
    existing_attempt_events = coordinator.events()
    configured_response_dir = response_dir or os.environ.get("PIXSEMBLY_SCENE_RENDERER_RESPONSE_DIR")
    reuse_handoff = None
    if configured_response_dir:
        try:
            from .scene_execution import ProtectedDirectoryHandoff

            reuse_handoff = ProtectedDirectoryHandoff(Path(configured_response_dir))
        except Exception:
            reuse_handoff = None
    reused = coordinator.terminal_reuse(reuse_handoff)
    if reused is not None:
        reused_phase = str(reused.get("phase"))
        return {
            "case_id": case.get("case_id"),
            "status": "passed" if reused_phase == "published" else "not_run" if reused_phase in {"cancel_requested", "cancelled", "late_response"} else "failed",
            "error": reused.get("error", {"code": "attempt_already_terminal", "message": "scene renderer attempt is already terminal"}),
            "renderer_request": {
                "request_id": request["request_id"],
                "request_path": persisted["request_path"],
                "request_sha256": persisted["request_sha256"],
            },
        }
    if not existing_attempt_events:
        coordinator.queue_if_needed()
    timeout_ms = request.get("timeout_ms") if isinstance(request.get("timeout_ms"), int) else 0
    if renderer_wait_ms is None:
        wait_ms = timeout_ms
    elif not isinstance(renderer_wait_ms, int) or renderer_wait_ms < 0:
        raise WorkflowError("scene renderer wait time is invalid")
    elif renderer_wait_ms > timeout_ms:
        raise WorkflowError("scene renderer wait time cannot exceed request timeout")
    else:
        wait_ms = renderer_wait_ms
    request_meta = {
        "request_id": request["request_id"],
        "request_path": persisted["request_path"],
        "request_sha256": persisted["request_sha256"],
    }
    if input_binding_error is not None:
        request_meta["input_binding_error"] = input_binding_error

    if browser_runner is not None:
        if not isinstance(browser_url, str) or not browser_url:
            raise WorkflowError("external scene case has no browser URL")
        if evidence_root is None or scratch_root is None:
            raise WorkflowError("external scene case has no browser evidence root")
        browser_case = dict(case)
        browser_case["_scene_request_sha256"] = persisted["request_sha256"]
        if isinstance(input_binding, Mapping):
            browser_case["_scene_input_binding"] = dict(input_binding)
        # The external renderer supplies the independent performance sample.
        # Keep the browser responsible for page behavior without asking it to
        # invent a renderer receipt that has not arrived yet.
        if case.get("check_kind") == "performance" or "performance" in case.get("assertions", []):
            browser_case["_defer_performance"] = True
        browser_result = browser_runner.run_case(
            browser_case,
            url=browser_url,
            evidence_root=evidence_root,
            scratch_root=scratch_root,
        )
        if browser_result.get("status") != "passed":
            # A page failure prevents the renderer observation from being
            # interpreted as a successful page result.
            return merge_renderer({
                **browser_result,
                "case_id": case.get("case_id"),
                "renderer_request": request_meta,
            })
    # Run the browser observation before waiting on the renderer.  Both
    # observations then start from the same fixed request, and a browser
    # failure cannot leave a renderer response waiting to be interpreted as a
    # successful page result.
    response_path = _renderer_response_file(response_dir, request["request_id"], wait_ms=wait_ms)
    if response_path is None:
        cancel_status = "cancel_unsupported"
        cancellation_ack = None
        configured_response_dir = response_dir or os.environ.get("PIXSEMBLY_SCENE_RENDERER_RESPONSE_DIR")
        if configured_response_dir:
            try:
                from .scene_execution import ProtectedDirectoryHandoff

                handoff = ProtectedDirectoryHandoff(Path(configured_response_dir))
                cancellation = request.get("cancellation") if isinstance(request.get("cancellation"), Mapping) else {}
                cancel_status = handoff.cancel(
                    request["request_id"],
                    str(cancellation.get("mode", "")),
                    int(cancellation.get("grace_ms", 0)) if isinstance(cancellation.get("grace_ms", 0), int) else 0,
                    request_sha256=persisted["request_sha256"],
                    execution_id=execution_id,
                    run_id=run_id,
                    attempt=attempt,
                )
                cancel_record = handoff.cancellation(request["request_id"])
                attempt_ledger.append(
                    request_id=request["request_id"],
                    request_sha256=str(persisted["request_sha256"]),
                    execution_id=execution_id,
                    run_id=run_id,
                    attempt=attempt,
                    phase="cancel_requested",
                    cancellation_id=(str(cancel_record["cancellation_id"]) if isinstance(cancel_record, Mapping) else None),
                )
                if cancel_status == "cancel_requested":
                    if isinstance(cancel_record, Mapping):
                        cancellation_ack = handoff.wait_cancel_ack(
                            request["request_id"],
                            str(cancel_record["cancellation_id"]),
                            int(cancellation.get("grace_ms", 0)) if isinstance(cancellation.get("grace_ms", 0), int) else 0,
                            request_sha256=str(persisted["request_sha256"]),
                            execution_id=execution_id,
                            run_id=run_id,
                            attempt=attempt,
                        )
                    response_path = handoff.wait(
                        request["request_id"],
                        int(cancellation.get("grace_ms", 0)) if isinstance(cancellation.get("grace_ms", 0), int) else 0,
                    )
                    if response_path is not None:
                        attempt_ledger.append(
                            request_id=request["request_id"],
                            request_sha256=str(persisted["request_sha256"]),
                            execution_id=execution_id,
                            run_id=run_id,
                            attempt=attempt,
                            phase="late_response",
                            outcome="not_run",
                            response_path=str(response_path),
                            diagnostic_path=str(response_path),
                            error={"code": "late_renderer_response", "message": "renderer response arrived after cancellation"},
                        )
                        return merge_renderer({
                            "status": "not_run",
                            "error": "renderer response arrived after cancellation",
                            "renderer_request": request_meta,
                            "late_renderer_response": str(response_path),
                        })
            except Exception as exc:
                return merge_renderer({
                    "status": "failed",
                    "error": str(exc),
                    "renderer_request": request_meta,
                })
        if response_path is None:
            terminal_phase = "cancelled" if cancellation_ack and cancellation_ack.get("status") == "completed" else "cancel_requested"
            if terminal_phase != "cancel_requested":
                attempt_ledger.append(
                    request_id=request["request_id"],
                    request_sha256=str(persisted["request_sha256"]),
                    execution_id=execution_id,
                    run_id=run_id,
                    attempt=attempt,
                    phase=terminal_phase,
                    outcome="runtime_unavailable" if cancel_status == "cancel_unsupported" else "not_run",
                    error={"code": "renderer_cancelled" if cancellation_ack else "renderer_timeout", "message": "external scene renderer response is unavailable"},
                )
            return merge_renderer({
                "status": "runtime_unavailable" if cancel_status == "cancel_unsupported" and configured_response_dir else "not_run",
                "error": "external scene renderer response is unavailable; request was persisted" if cancellation_ack is None else "external scene renderer cancellation completed without a publishable response",
                "renderer_request": request_meta,
            })
    attempt_ledger.append(
        request_id=request["request_id"],
        request_sha256=str(persisted["request_sha256"]),
        execution_id=execution_id,
        run_id=run_id,
        attempt=attempt,
        phase="received",
        response_path=str(response_path),
    )
    try:
        consumed = consume_renderer_response(root, request, response_path, production=True)
        response = read_json(response_path)
        if not isinstance(response, Mapping):
            raise RendererBridgeError("renderer response is invalid")
        performance_observation = None
        if consumed.get("status") == "passed" and (
            case.get("check_kind") == "performance" or "performance" in case.get("assertions", [])
        ):
            receipt = response.get("receipt")
            performance = receipt.get("performance") if isinstance(receipt, Mapping) else None
            if not isinstance(receipt, Mapping) or not isinstance(performance, Mapping):
                raise RendererBridgeError("external renderer performance observation is missing")
            snapshot = {
                **dict(performance),
                **{
                    name: receipt.get("metrics", {}).get(name)
                    for name in ("fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms")
                },
                "renderer_receipt": dict(receipt),
            }
            performance_observation = _performance_observation(
                snapshot,
                case.get("performance_budget"),
                capture_points=case.get("capture_points") if isinstance(case.get("capture_points"), list) else None,
                require_browser_measurement=False,
                expected_renderer_binding={
                    "execution_id": execution_id,
                    "run_id": run_id,
                    "scene_id": request.get("scene_id"),
                    "scene_input_sha256": request.get("input", {}).get("scene_input_sha256"),
                    "scene_payload_sha256": request.get("input", {}).get("scene_payload_sha256"),
                    "renderer_payload_sha256": request.get("input", {}).get("renderer_payload_sha256"),
                },
            )
            performance_observation["measurement_source"] = performance["measurement_source"]
        final_phase = "published" if consumed.get("status") == "passed" else "verified"
        # Write the terminal event before creating the project-local binding so
        # the binding names the event that actually authorizes publication.  If
        # evidence copying fails, the later failed event makes the stream
        # invalid for delivery instead of leaving a binding that points at
        # ``received`` or ``verified`` by accident.
        attempt_ledger.append(
            request_id=request["request_id"],
            request_sha256=str(persisted["request_sha256"]),
            execution_id=execution_id,
            run_id=run_id,
            attempt=attempt,
            phase="verified",
            outcome=str(consumed.get("status")),
            response_path=str(response_path),
        )
        if final_phase == "published":
            attempt_ledger.append(
                request_id=request["request_id"],
                request_sha256=str(persisted["request_sha256"]),
                execution_id=execution_id,
                run_id=run_id,
                attempt=attempt,
                phase="published",
                outcome="passed",
                response_path=str(response_path),
            )
        attempt_ledger_ref = _attempt_event_reference(
            root,
            attempt_ledger,
            request["request_id"],
            attempt,
            phase=final_phase,
        )
        evidence = _copy_renderer_evidence(
            project_copy,
            response_path,
            response,
            case_id=str(case["case_id"]),
            request=request,
            request_binding=request_meta,
            result_status=(
                "passed"
                if consumed.get("status") == "passed"
                else "not_run"
                if consumed.get("status") == "runtime_unavailable"
                else str(consumed.get("status", "failed"))
            ),
            criteria_sha256=(
                str(case["criteria_sha256"])
                if isinstance(case.get("criteria_sha256"), str)
                else None
            ),
            complex_input_sha256=(
                str(case["complex_input_sha256"])
                if isinstance(case.get("complex_input_sha256"), str)
                else None
            ),
            execution_id=execution_id,
            run_id=run_id,
            performance_observation=performance_observation,
            input_binding=input_binding,
            browser_binding=(
                next(
                    (
                        item
                        for item in (browser_result.get("evidence", []) if isinstance(browser_result, Mapping) else [])
                        if isinstance(item, Mapping) and item.get("kind") == "browser_binding"
                    ),
                    None,
                )
            ),
            attempt_ledger_ref=attempt_ledger_ref,
        )
    except (RendererBridgeError, BrowserEvidenceError, ContractError, OSError, ValueError) as exc:
        attempt_ledger.append(
            request_id=request["request_id"],
            request_sha256=str(persisted["request_sha256"]),
            execution_id=execution_id,
            run_id=run_id,
            attempt=attempt,
            phase="failed",
            outcome="failed",
            response_path=str(response_path),
            error={"code": "renderer_response_invalid", "message": str(exc)},
        )
        return merge_renderer({
            "status": "failed",
            "error": str(exc),
            "renderer_request": request_meta,
        })
    response_meta = {
        **request_meta,
        "status": consumed.get("status"),
        "response_path": consumed.get("response_path"),
        "response_sha256": consumed.get("response_sha256"),
        "production_verified": consumed.get("production_verified") is True,
    }
    if consumed.get("status") == "passed":
        return merge_renderer({
            "status": "passed",
            "renderer_response": response_meta,
            "evidence": evidence,
            **({"performance_observation": performance_observation} if performance_observation is not None else {}),
        })
    status = "not_run" if consumed.get("status") == "runtime_unavailable" else str(consumed.get("status", "failed"))
    return merge_renderer({
        "status": status if status in {"failed", "not_run"} else "failed",
        "error": f"external scene renderer returned {consumed.get('status')}",
        "renderer_response": response_meta,
        "evidence": evidence,
    })


def run_verification_cases(
    project_root: Path,
    *,
    base_url: str = "http://127.0.0.1:4173",
    case_id: str | None = None,
    execution_id: str | None = None,
    action_spec_sha256: str | None = None,
    renderer_response_dir: str | Path | None = None,
    renderer_wait_ms: int | None = None,
) -> dict[str, Any]:
    """Run cases through BrowserRunner and store an immutable verification run."""

    root = _root(project_root)
    if execution_id is None:
        raise WorkflowError("run-cases requires execution_id")
    base = _base_url(base_url)
    cases_record = read_json(root / ".pixsembly/verification/cases.json")
    if not isinstance(cases_record, Mapping) or not isinstance(cases_record.get("cases"), list):
        raise WorkflowError("verification cases are missing or invalid")
    cases = [item for item in cases_record["cases"] if isinstance(item, Mapping) and (case_id is None or item.get("case_id") == case_id)]
    if case_id is not None and not cases:
        raise WorkflowError(f"verification case does not exist: {case_id}")
    run_id = "run-" + uuid.uuid4().hex
    pages, design, assets = _load_current_inputs(root)
    external_payloads: dict[str, Mapping[str, Any]] = {}
    if any(isinstance(item.get("scene_id"), str) for item in cases):
        try:
            external_payloads = _external_scene_payloads(root, pages, design, assets, cases)
        except Exception as exc:
            # Keep the runtime boundary explicit. Cases with an incomplete
            # external scene are recorded as unavailable below.
            external_payloads = {
                str(item.get("scene_id")): {"error": str(exc)}
                for item in cases
                if isinstance(item.get("scene_id"), str) and item.get("scene_id")
            }
    browser_project_copy, bound_action_spec_sha256 = _browser_execution_context(
        root,
        execution_id,
        action_spec_sha256,
    )
    authorization = load_authorization(root)
    browser_runtime = _executor_runtime_receipt(
        read_json(_execution_layout(root, execution_id)[0] / "execution.json"),
        _execution_layout(root, execution_id)[1],
        execution_id,
        require_signed=True,
    )
    isolation = authorization.get("isolation", {})
    network = authorization.get("network", {})
    page_server = _authorized_page_server(authorization)
    try:
        project_copy_relative = Path(os.path.realpath(browser_project_copy)).relative_to(
            Path(os.path.realpath(root))
        ).as_posix()
    except ValueError as exc:
        raise WorkflowError("browser project copy does not belong to the project") from exc
    project_copy_manifest = _project_copy_manifest(browser_project_copy)
    browser_content_manifest = _browser_content_manifest(browser_project_copy)
    evidence_root = browser_project_copy / ".pixsembly/verification/evidence"
    evidence_root.mkdir(parents=True, exist_ok=True)
    evidence_binding_loader = None
    if execution_id is not None:
        evidence_binding_loader = lambda current_case_id, binding_path: _load_browser_evidence_binding(
            root,
            execution_id=execution_id,
            action_spec_sha256=bound_action_spec_sha256,
            run_id=run_id,
            case_id=current_case_id,
            binding_path=binding_path,
        )
    try:
        browser_service_receipt = _load_browser_service_receipt(
            root,
            execution_id=execution_id,
            action_spec_sha256=bound_action_spec_sha256,
            run_id=run_id,
        )
    except WorkflowError:
        # The browser driver treats a missing or invalid service handoff as a
        # runtime-unavailable condition.  It must never be replaced with a
        # caller-created receipt.
        browser_service_receipt = None
    runner = BrowserRunner(
        container_runtime=isolation.get("runtime"),
        container_image=isolation.get("image"),
        project_copy=browser_project_copy,
        network=network.get("mode", "none"),
        network_name=network.get("name"),
        network_destinations=tuple(network.get("destinations", [])),
        page_server_command=dict(page_server) if isinstance(page_server, Mapping) else None,
        page_server_url=base,
        execution_id=execution_id,
        action_spec_sha256=bound_action_spec_sha256,
        run_id=run_id,
        network_policy_receipt=(
            dict(browser_runtime.get("network_policy_receipt"))
            if isinstance(browser_runtime.get("network_policy_receipt"), Mapping)
            else None
        ),
        session_receipt=browser_service_receipt,
        project_copy_files_sha256="sha256:" + hashlib.sha256(canonical_json(project_copy_manifest)).hexdigest(),
        writable_evidence_root=evidence_root,
        evidence_binding_loader=evidence_binding_loader,
    )
    results: list[dict[str, Any]] = []
    for raw_case in cases:
        case = dict(raw_case)
        route = str(case.get("route", "/"))
        url = urljoin(base, route.lstrip("/"))
        external_payload = (
            external_payloads.get(str(case.get("scene_id")))
            if isinstance(case.get("scene_id"), str)
            else None
        )
        try:
            if isinstance(external_payload, Mapping):
                if "error" in external_payload:
                    # The browser still observes the page even when the
                    # scene payload cannot be rebuilt.  The combined case is
                    # explicitly unavailable rather than silently becoming a
                    # renderer-only result.
                    browser_result = runner.run_case(
                        case,
                        url=url,
                        evidence_root=evidence_root,
                        scratch_root=browser_project_copy if execution_id is not None else root,
                    )
                    result = {
                        **browser_result,
                        "case_id": case["case_id"],
                        "status": "not_run" if browser_result.get("status") == "passed" else browser_result.get("status", "failed"),
                        "error": str(external_payload["error"]),
                    }
                else:
                    result = _run_external_renderer_case(
                        root=root,
                        project_copy=browser_project_copy,
                        pages=pages,
                        design=design,
                        assets=assets,
                        payload=external_payload,
                        case=case,
                        execution_id=execution_id,
                        run_id=run_id,
                        response_dir=renderer_response_dir,
                        renderer_wait_ms=renderer_wait_ms,
                        browser_runner=runner,
                        browser_url=url,
                        evidence_root=evidence_root,
                        scratch_root=browser_project_copy if execution_id is not None else root,
                    )
            else:
                result = runner.run_case(
                    case,
                    url=url,
                    evidence_root=evidence_root,
                    scratch_root=browser_project_copy if execution_id is not None else root,
                )
        except BrowserUnavailable as exc:
            result = {"case_id": case["case_id"], "status": "not_run", "error": str(exc)}
        except BrowserEvidenceError as exc:
            result = {"case_id": case["case_id"], "status": "failed", "error": str(exc)}
        except Exception as exc:
            result = {"case_id": case["case_id"], "status": "failed", "error": str(exc)}
        if result.get("status") == "passed":
            normalized = dict(result)
            execution_evidence = normalized.get("execution")
            if isinstance(execution_evidence, Mapping) and isinstance(execution_evidence.get("session_receipt"), Mapping):
                normalized["session_receipt"] = dict(execution_evidence["session_receipt"])
            normalized.update(
                {
                    "current": True,
                    "stale": False,
                    "run_id": run_id,
                    "execution_id": execution_id,
                    "project_copy": project_copy_relative,
                    "criteria_sha256": case.get("criteria_sha256"),
                    "steps": case.get("steps", []),
                }
            )
            for field in ("complex_input_sha256", "experience_records_sha256", "scene_request_sha256", "scene_input_binding"):
                if isinstance(case.get(field), str):
                    normalized[field] = case[field]
                elif field in result:
                    normalized[field] = result[field]
            if isinstance(result.get("renderer_response"), Mapping):
                normalized["renderer_response"] = dict(result["renderer_response"])
        else:
            reason = str(result.get("error", "browser runtime unavailable"))
            status = result.get("status") if result.get("status") in {"failed", "not_run"} else "failed"
            result_evidence = result.get("evidence")
            if not isinstance(result_evidence, list):
                result_evidence = []
            status_evidence = _run_status_evidence(
                browser_project_copy if execution_id is not None else root,
                str(case["case_id"]),
                status,
                reason,
                case.get("criteria_sha256"),
                run_id=run_id,
                execution_id=execution_id,
            )
            if not any(
                isinstance(item, Mapping) and item.get("path") == status_evidence.get("path")
                for item in result_evidence
            ):
                result_evidence.append(status_evidence)
            normalized = {
                "case_id": case["case_id"],
                "run_id": run_id,
                "execution_id": execution_id,
                "project_copy": project_copy_relative,
                "status": status,
                "current": True,
                "stale": False,
                "criteria_sha256": case.get("criteria_sha256"),
                **(
                    {"experience_records_sha256": case["experience_records_sha256"]}
                    if isinstance(case.get("experience_records_sha256"), str)
                    else {}
                ),
                "steps": case.get("steps", []),
                "evidence": result_evidence,
            }
            for field in ("scene_id", "scene_input_sha256", "scene_payload_sha256"):
                if isinstance(case.get(field), str) and case[field]:
                    normalized[field] = case[field]
            for field in ("scene_request_sha256", "scene_input_binding"):
                if field in result:
                    normalized[field] = result[field]
            if isinstance(result.get("performance_observation"), Mapping):
                normalized["performance_observation"] = dict(result["performance_observation"])
            if isinstance(result.get("renderer_request"), Mapping):
                normalized["renderer_request"] = dict(result["renderer_request"])
            if isinstance(result.get("renderer_response"), Mapping):
                normalized["renderer_response"] = dict(result["renderer_response"])
            if isinstance(result.get("evidence"), list):
                for item in result["evidence"]:
                    if isinstance(item, Mapping) and item not in normalized["evidence"]:
                        normalized["evidence"].append(dict(item))
        results.append(normalized)
    if _browser_content_manifest(browser_project_copy) != browser_content_manifest:
        raise WorkflowError("browser changed the read-only project content")
    if execution_id is not None:
        _copy_browser_evidence(root, browser_project_copy, results)
    _stale_previous_results(root, cases_record.get("project_id"), cases_record.get("revision"), {str(item.get("case_id")) for item in cases})
    run = {
        "schema_version": "2.0",
        "project_id": cases_record.get("project_id"),
        "revision": cases_record.get("revision"),
        "results": results,
        "kind": "verification_run",
        "run_id": run_id,
        "execution_id": execution_id,
        "action_spec_sha256": bound_action_spec_sha256,
        "project_copy": project_copy_relative,
        "project_copy_files_sha256": "sha256:" + hashlib.sha256(canonical_json(project_copy_manifest)).hexdigest(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    validate_document(run, "verification.schema.json")
    runs_dir = root / ".pixsembly/verification/runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    filename = f"run-{uuid.uuid4().hex}.json"
    atomic_write_json(runs_dir / filename, run)
    return {"status": "written", "path": f".pixsembly/verification/runs/{filename}", "result_count": len(results)}


def _history_results(root: Path) -> list[dict[str, Any]]:
    history = root / ".pixsembly/actions/history"
    records: list[dict[str, Any]] = []
    if not history.is_dir() or history.is_symlink():
        return records
    for path in sorted(history.glob("*.result.json")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            value = read_json(path)
        except Exception:
            continue
        if isinstance(value, Mapping):
            records.append(dict(value))
    return records


def _quality_statuses(root: Path, criteria: Mapping[str, Any]) -> tuple[str, str, str]:
    """Keep the historical three-value API for callers outside the report."""

    statuses = _command_quality_statuses(root)
    return statuses["install"], statuses["security"], statuses["isolation"]


def _command_quality_statuses(root: Path) -> dict[str, str]:
    """Derive command and isolation statuses from verified runtime records."""

    executions = [item for item in _history_results(root) if item.get("kind") == "execute" and item.get("status") == "completed"]
    if any(not isinstance(item.get("runtime"), Mapping) for item in executions):
        return {"install": "failed", "test": "failed", "build": "failed", "security": "failed", "isolation": "failed"}
    runtimes = [item.get("runtime") for item in executions if isinstance(item.get("runtime"), Mapping)]
    try:
        is_static = probe_capabilities(root).get("stack") == "static-html" and (root / "index.html").is_file()
    except Exception:
        is_static = False
    empty = {
        "install": "not_applicable" if is_static else "not_run",
        "test": "not_applicable" if is_static else "not_run",
        "build": "not_applicable" if is_static else "not_run",
        "security": "not_run",
        "isolation": "not_run",
    }
    if not runtimes:
        return empty
    # A result JSON can be written by the caller, so the report must not infer
    # isolation success from its fields alone.  Re-read every execution
    # record, require a signed executor receipt, and compare the signed
    # payload with the result that the report is about to summarize.
    for result, runtime in zip(executions, runtimes):
        execution_id = runtime.get("execution_id")
        if not isinstance(execution_id, str):
            return {key: "failed" for key in empty}
        try:
            execution_dir, scratch, _project_copy = _execution_layout(root, execution_id)
            execution_path = execution_dir / "execution.json"
        except Exception:
            return {key: "failed" for key in empty}
        if execution_path.is_symlink() or not execution_path.is_file() or scratch.is_symlink() or not scratch.is_dir():
            return {key: "failed" for key in empty}
        try:
            execution = read_json(execution_path)
            _validate_execution_claim(root, execution, execution_id)
            receipt_runtime = _executor_runtime_receipt(execution, scratch, execution_id, require_signed=True)
        except Exception:
            # Injected executors are useful in unit tests, but their results
            # are deliberately reported as not run for production quality.
            try:
                receipt = read_json(scratch / "runtime-receipt.json")
            except Exception:
                return {key: "failed" for key in empty}
            if isinstance(receipt, Mapping) and receipt.get("source") == "injected-executor":
                return empty
            return {key: "failed" for key in empty}
        if canonical_json(dict(runtime)) != canonical_json(dict(receipt_runtime)):
            return {key: "failed" for key in empty}
        if not isinstance(result.get("runtime"), Mapping):
            return {key: "failed" for key in empty}
    valid_runtime = all(
        isinstance(runtime.get("exit_code"), int)
        and runtime.get("exit_code") == 0
        and runtime.get("runtime")
        and runtime.get("image")
        and runtime.get("project_copy")
        and runtime.get("project_copy_files")
        for runtime in runtimes
    )
    isolation = "passed" if valid_runtime else "failed"
    security = "passed" if valid_runtime and all("--no-sandbox" not in str(arg) for runtime in runtimes for arg in runtime.get("argv", [])) else "failed"
    command_statuses: dict[str, str] = {}
    for purpose in ("install", "test", "build"):
        matching = [runtime for runtime in runtimes if runtime.get("purpose") == purpose]
        if not matching:
            command_statuses[purpose] = empty[purpose]
        elif any(runtime.get("exit_code") != 0 for runtime in matching):
            command_statuses[purpose] = "failed"
        else:
            command_statuses[purpose] = "passed"
    return {
        **command_statuses,
        "security": security,
        "isolation": isolation,
    }


def _static_install_replacement_status(root: Path) -> str | None:
    """Record the file check that replaces package installation for static HTML."""

    try:
        capabilities = probe_capabilities(root)
    except Exception:
        return None
    if capabilities.get("stack") != "static-html":
        return None
    entry = root / "index.html"
    return "passed" if entry.is_file() and not entry.is_symlink() else "failed"


def _recorded_package_manager(commands: list[dict[str, Any]], stack: str | None) -> str | None:
    """Return a package manager only when an execution record used it."""

    if stack == "static-html":
        return "不适用"
    for command in commands:
        argv = command.get("argv")
        if not isinstance(argv, list) or not argv or not isinstance(argv[0], str):
            continue
        executable = Path(argv[0]).name
        if executable in {"npm", "npx"}:
            return "npm"
        if executable in {"pnpm", "pnpx"}:
            return "pnpm"
        if executable in {"yarn", "yarnpkg"}:
            return "yarn"
        if executable in {"bun", "bunx"}:
            return "bun"
    return None


def build_final_report(project_root: Path) -> dict[str, Any]:
    """Build a conservative report from current project files and run records."""

    root = _root(project_root)
    try:
        pages, design, assets = _load_current_inputs(root)
        criteria = read_json(root / ".pixsembly/verification/criteria.json")
        cases_record = read_json(root / ".pixsembly/verification/cases.json")
        frontend = read_json(root / ".pixsembly/frontend/manifest.json")
    except Exception as exc:
        raise WorkflowError("cannot build report from incomplete project records") from exc
    required_cases = [item for item in cases_record.get("cases", []) if isinstance(item, Mapping)]
    try:
        case_results = list(
            latest_case_results(
                root,
                project_id=str(pages.get("project_id")),
                revision=int(pages.get("revision", 0)),
            ).values()
        )
    except VerificationError as exc:
        raise WorkflowError(str(exc)) from exc
    required_requirements = [
        str(item.get("requirement_id"))
        for page in pages.get("pages", []) if isinstance(page, Mapping)
        for item in [page, *(page.get("states", []) if isinstance(page.get("states", []), list) else []), *(page.get("interactions", []) if isinstance(page.get("interactions", []), list) else []), *(page.get("motion", []) if isinstance(page.get("motion", []), list) else [])]
        if isinstance(item, Mapping) and item.get("required") is True and isinstance(item.get("requirement_id"), str)
    ]
    try:
        load_authorization(root)
        scope_confirmed = True
    except Exception:
        scope_confirmed = False
    page_sha = sha256_file(root / ".pixsembly/scope/pages.json")
    design_sha = sha256_file(root / ".pixsembly/design/version.json")
    design_confirmed = design.get("confirmed") is True and _has_confirmation(root, "design", {".pixsembly/design/version.json": design_sha, ".pixsembly/scope/pages.json": page_sha})
    frontend_requirements = list(frontend.get("requirement_map", {}).keys()) if isinstance(frontend, Mapping) else []
    result_by_case: dict[str, list[Mapping[str, Any]]] = {}
    for result in case_results:
        result_by_case.setdefault(str(result.get("case_id")), []).append(result)
    verification_complete = bool(required_cases) and all(
        len(result_by_case.get(str(case.get("case_id")), [])) == 1
        and result_by_case[str(case.get("case_id"))][0].get("status") in {"passed", "waived"}
        for case in required_cases
    )
    page_delivery = derive_report_page_delivery(pages, required_cases, case_results)
    quality = _command_quality_statuses(root)
    install_status = quality["install"]
    test_status = quality["test"]
    build_status = quality["build"]
    security_status = quality["security"]
    isolation_status = quality["isolation"]
    install_replacement_status = _static_install_replacement_status(root)
    report = evaluate_delivery(
        project_id=str(pages.get("project_id")),
        required_requirements=required_requirements,
        design_requirements=design.get("requirement_ids", required_requirements),
        required_cases=required_cases,
        case_results=case_results,
        design_assets=[item.get("id", item.get("element_id", item.get("asset_id"))) for item in assets.get("assets", []) if isinstance(item, Mapping)],
        registered_assets=[item.get("id", item.get("element_id", item.get("asset_id"))) for item in assets.get("assets", []) if isinstance(item, Mapping)],
        frontend_requirements=frontend_requirements,
        conflicts=(design.get("reconciliation", {}).get("conflicts", []) if isinstance(design.get("reconciliation"), Mapping) else []),
        install_status=install_status,
        install_replacement_status=install_replacement_status,
        security_status=security_status,
        isolation_status=isolation_status,
        test_status=test_status,
        build_status=build_status,
        exceptions=criteria.get("exceptions", []) if isinstance(criteria, Mapping) and isinstance(criteria.get("exceptions", []), list) else [],
        criteria=criteria,
        scope_confirmed=scope_confirmed,
        design_confirmed=design_confirmed,
        frontend_complete=frontend.get("status") == "passed" if isinstance(frontend, Mapping) else False,
        verification_complete=verification_complete,
        page_delivery=page_delivery,
        revision=int(pages.get("revision", 0)),
    )
    report["required_requirements"] = sorted(set(required_requirements))
    report["required_cases"] = [str(case.get("case_id")) for case in required_cases]
    report["install_replacement_status"] = install_replacement_status
    report["evidence"] = {
        "pages_sha256": page_sha,
        "design_sha256": design_sha,
        "assets_sha256": sha256_file(root / ".pixsembly/assets/registry.json"),
        "frontend_sha256": sha256_file(root / ".pixsembly/frontend/manifest.json"),
        "criteria_sha256": sha256_file(root / ".pixsembly/verification/criteria.json"),
        "result_count": len(case_results),
    }
    validate_document(report, "final-report.schema.json")
    report_path = root / ".pixsembly/verification/final-report.json"
    atomic_write_json(report_path, report)
    build_stage_gates(root, report)
    report["stage_gates"] = stage_gate_reference(root)
    validate_document(report, "final-report.schema.json")
    atomic_write_json(report_path, report)
    return report


def build_delivery_manifest(project_root: Path) -> dict[str, Any]:
    root = _root(project_root)
    report = read_json(root / ".pixsembly/verification/final-report.json")
    project = read_json(root / ".pixsembly/project.json")
    if not isinstance(project, Mapping) or not isinstance(report, Mapping):
        raise WorkflowError("project or final report is invalid")
    stage_reference = report.get("stage_gates")
    if not isinstance(stage_reference, Mapping):
        raise WorkflowError("final report has no stage-gate reference")
    try:
        verify_stage_gates(
            root,
            project_id=str(project.get("project_id")),
            revision=int(project.get("revision", 0)),
            report=report,
            expected=stage_reference,
        )
    except (StageGateError, ValueError) as exc:
        raise WorkflowError("stage-gate evidence is missing or stale") from exc
    commands: list[dict[str, Any]] = []
    history = root / ".pixsembly/actions/history"
    if history.is_dir() and not history.is_symlink():
        for result_path in sorted(history.glob("*.result.json")):
            if result_path.is_symlink() or not result_path.is_file():
                continue
            try:
                result = read_json(result_path)
            except Exception:
                continue
            runtime = result.get("runtime") if isinstance(result, Mapping) else None
            if not isinstance(runtime, Mapping) or not isinstance(runtime.get("argv"), list):
                continue
            commands.append(
                {
                    "action_id": result.get("action_id"),
                    "argv": list(runtime["argv"]),
                    "cwd": runtime.get("cwd", "."),
                    "purpose": runtime.get("purpose"),
                    "status": result.get("status"),
                    "exit_code": runtime.get("exit_code"),
                }
            )
    try:
        capabilities = probe_capabilities(root)
    except Exception:
        capabilities = {"supported": False, "stack": None}
    stack = capabilities.get("stack") if capabilities.get("supported") is True else None
    # A package file describes what the project declares, not what was
    # actually used.  Use the first executable recorded by an isolated run;
    # the static adapter is the one case whose lack of a package manager is
    # known without running a command.
    package_manager = _recorded_package_manager(commands, stack)
    data_access: Any = None
    generation_path = root / ".pixsembly/frontend/generation.json"
    if generation_path.is_file() and not generation_path.is_symlink():
        try:
            generation = read_json(generation_path)
            data_access = generation.get("data_access")
        except Exception:
            data_access = None
    runbook = render_runbook({
        "stack": stack,
        "package_manager": package_manager,
        "commands": commands,
        "data_access": data_access,
    })
    runbook_path = root / ".pixsembly/delivery/runbook.md"
    runbook_path.parent.mkdir(parents=True, exist_ok=True)
    runbook_path.write_text(runbook, encoding="utf-8")
    files = sorted(_required_delivery_files(root))
    manifest = build_manifest(root, project_id=str(project.get("project_id")), files=files, report=report, revision=int(project.get("revision", 0)), design_version=report.get("design_version"))
    atomic_write_json(root / ".pixsembly/delivery/manifest.json", manifest)
    return manifest


__all__ = ["WorkflowError", "build_delivery_manifest", "build_final_report", "publish_frontend", "run_verification_cases", "save_generation_snapshot"]
