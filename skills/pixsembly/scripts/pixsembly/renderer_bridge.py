"""Protected handoff for external scene-renderer requests and receipts.

The coordinator can prepare and validate renderer data, but it must not run an
untrusted renderer in the project process. This module persists an idempotent
request, reads a response from a protected handoff directory, verifies the
response binding and (for production) the renderer signature, then copies only
the validated response into the project evidence directory.
"""

from __future__ import annotations

import os
import stat
import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import ContractError, atomic_write_json, canonical_json, read_json, sha256_file, validate_document
from .receipt_crypto import (
    ReceiptError,
    scene_renderer_response_binding,
    verify_scene_execution_receipt,
    verify_scene_renderer_receipt,
)
from .scene_renderer import SceneRendererError, validate_external_renderer_response


class RendererBridgeError(RuntimeError):
    """Raised when a renderer request or response cannot be trusted."""


_REQUEST_DIR = Path(".pixsembly/scene-renders/requests")
_RECEIPT_DIR = Path(".pixsembly/scene-renders/receipts")


def _safe_identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or "/" in value or "\\" in value or value in {".", ".."}:
        raise RendererBridgeError(f"{label} is invalid")
    return value


def _assert_no_symlink_path(root: Path, relative: Path) -> Path:
    """Resolve a project-relative path while rejecting symlinked ancestors."""

    if relative.is_absolute() or ".." in relative.parts or "\\" in relative.as_posix():
        raise RendererBridgeError("renderer handoff path is unsafe")
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise RendererBridgeError("project root is missing or symbolic")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise RendererBridgeError("renderer handoff path contains a symbolic link")
    return current


def _assert_regular_file(path: Path) -> None:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise RendererBridgeError("renderer handoff file is missing") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise RendererBridgeError("renderer handoff file is not a regular file")
    if metadata.st_mode & 0o022:
        raise RendererBridgeError("renderer handoff file is writable by another user")


def _same_json(path: Path, value: Mapping[str, Any]) -> bool:
    try:
        _assert_regular_file(path)
        return canonical_json(read_json(path)) == canonical_json(dict(value))
    except (ContractError, RendererBridgeError):
        return False


def _request_path(project_root: Path, request_id: str) -> Path:
    identifier = _safe_identifier(request_id, "request_id")
    return _assert_no_symlink_path(project_root, _REQUEST_DIR / f"{identifier}.json")


def _receipt_path(project_root: Path, request_id: str) -> Path:
    identifier = _safe_identifier(request_id, "request_id")
    return _assert_no_symlink_path(project_root, _RECEIPT_DIR / f"{identifier}.json")


def persist_renderer_request(project_root: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    """Persist one request and return its checksum-bound handoff metadata.

    Repeating the same request is idempotent. Reusing a request ID with
    different bytes is rejected instead of overwriting the original input.
    """

    try:
        validate_document(dict(request), "scene-render-request.schema.json")
    except Exception as exc:
        raise RendererBridgeError("external renderer request is invalid") from exc
    try:
        from .scene_execution import SceneExecutionError, validate_scene_request_input

        validate_scene_request_input(request)
    except SceneExecutionError as exc:
        raise RendererBridgeError(str(exc)) from exc
    request_id = _safe_identifier(request.get("request_id"), "request_id")
    path = _request_path(project_root, request_id)
    if path.exists() or path.is_symlink():
        if not _same_json(path, request):
            raise RendererBridgeError("renderer request ID is already bound to different input")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.is_symlink():
            raise RendererBridgeError("renderer request directory is symbolic")
        atomic_write_json(path, dict(request))
    _assert_regular_file(path)
    return {
        "status": "queued",
        "request_id": request_id,
        "request_path": path.relative_to(project_root).as_posix(),
        "request_sha256": sha256_file(path),
    }


def attach_execution_receipt(response_path: Path, execution_receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Atomically attach an executor receipt after the renderer wrote its response.

    The renderer must finish first. The executor then signs the response and
    output summaries and calls this function to publish one immutable response
    containing both records. This keeps the response digest independent from
    the embedded receipt while making the handoff executable rather than a
    test-only mutation.
    """

    response_path = Path(response_path)
    _assert_regular_file(response_path)
    if not isinstance(execution_receipt, Mapping):
        raise RendererBridgeError("execution receipt must be an object")
    try:
        validate_document(dict(execution_receipt), "scene-execution-receipt.schema.json")
        verify_scene_execution_receipt(execution_receipt)
    except Exception as exc:
        raise RendererBridgeError("execution receipt is invalid or untrusted") from exc
    try:
        response = read_json(response_path)
    except ContractError as exc:
        raise RendererBridgeError("renderer response is not valid JSON") from exc
    if not isinstance(response, Mapping):
        raise RendererBridgeError("renderer response must be an object")
    existing = response.get("execution_receipt")
    if existing is not None:
        if not isinstance(existing, Mapping) or canonical_json(dict(existing)) != canonical_json(dict(execution_receipt)):
            raise RendererBridgeError("renderer response already has a different execution receipt")
        return {"status": "unchanged", "response_sha256": sha256_file(response_path)}
    try:
        binding = scene_renderer_response_binding(response)
    except ReceiptError as exc:
        raise RendererBridgeError("renderer response cannot be bound to an execution receipt") from exc
    runtime = execution_receipt.get("runtime")
    if not isinstance(runtime, Mapping):
        raise RendererBridgeError("execution receipt has no runtime payload")
    for runtime_field, binding_field in {
        "renderer_response_sha256": "response_payload_sha256",
        "renderer_action_observation_sha256s": "action_observation_sha256s",
        "renderer_output_manifest_sha256": "output_manifest_sha256",
    }.items():
        if runtime.get(runtime_field) != binding[binding_field]:
            raise RendererBridgeError(f"execution receipt is not bound to the renderer {runtime_field.removeprefix('renderer_')}")
    merged = {**dict(response), "execution_receipt": dict(execution_receipt)}
    try:
        validate_document(merged, "scene-render-response.schema.json")
        atomic_write_json(response_path, merged)
    except Exception as exc:
        raise RendererBridgeError("renderer response with execution receipt cannot be published") from exc
    _assert_regular_file(response_path)
    return {"status": "attached", "response_sha256": sha256_file(response_path)}


def _response_root(response_path: Path, project_root: Path) -> Path:
    """Require production responses to arrive outside the caller workspace."""

    response_path = Path(response_path)
    if not response_path.is_absolute():
        raise RendererBridgeError("renderer response path must be absolute")
    try:
        response_path.resolve(strict=True).relative_to(Path(project_root).resolve(strict=True))
    except ValueError:
        pass
    else:
        raise RendererBridgeError("production renderer response must be outside the project")
    parent = response_path.parent
    if parent.is_symlink() or not parent.is_dir():
        raise RendererBridgeError("renderer response directory is symbolic or unavailable")
    current = Path(parent.anchor)
    for part in parent.parts[1:]:
        current = current / part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            if metadata.st_uid != 0:
                raise RendererBridgeError("renderer response directory contains a symbolic component")
            target = current.stat()
            if not stat.S_ISDIR(target.st_mode) or target.st_mode & 0o022:
                raise RendererBridgeError("renderer response directory is writable by another user")
        elif not stat.S_ISDIR(metadata.st_mode) or metadata.st_mode & 0o022:
            raise RendererBridgeError("renderer response directory is writable by another user")
    return parent


def _verify_outputs(request: Mapping[str, Any], response: Mapping[str, Any], root: Path) -> None:
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise RendererBridgeError("renderer response directory is missing or symbolic")
    allowed_by_path = {
        item.get("path"): item
        for item in request.get("output_contract", {}).get("allowed_files", [])
        if isinstance(item, Mapping) and isinstance(item.get("path"), str)
    }
    capture_paths = {
        item.get("parameters", {}).get("output_path")
        for item in request.get("actions", [])
        if isinstance(item, Mapping)
        and item.get("action") == "capture"
        and isinstance(item.get("parameters"), Mapping)
        and isinstance(item.get("parameters", {}).get("output_path"), str)
    }
    capture_sequences = {
        item.get("parameters", {}).get("output_path"): item.get("sequence")
        for item in request.get("actions", [])
        if isinstance(item, Mapping)
        and item.get("action") == "capture"
        and isinstance(item.get("parameters"), Mapping)
        and isinstance(item.get("parameters", {}).get("output_path"), str)
    }
    outputs = response.get("outputs", [])
    if not isinstance(outputs, list):
        raise RendererBridgeError("renderer response outputs are invalid")
    observed_paths: set[str] = set()
    for output in outputs:
        if not isinstance(output, Mapping):
            raise RendererBridgeError("renderer response output is invalid")
        relative = output.get("path")
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute() or ".." in Path(relative).parts or "\\" in relative:
            raise RendererBridgeError("renderer response output path is unsafe")
        allowed = allowed_by_path.get(relative)
        if allowed is None:
            raise RendererBridgeError("renderer response contains an unauthorized output")
        mode = allowed.get("sha256_mode")
        if mode not in {"declared", "generated"}:
            raise RendererBridgeError("renderer request output checksum mode is invalid")
        if mode == "generated" and (
            allowed.get("role") != "capture" or relative not in capture_paths
        ):
            raise RendererBridgeError("generated renderer output is not bound to a capture action")
        if output.get("source_action_sequence") is not None and output.get("source_action_sequence") != capture_sequences.get(relative):
            raise RendererBridgeError("renderer response output source action does not match")
        observed_paths.add(relative)
        expected = output.get("sha256")
        if not isinstance(expected, str) or not expected.startswith("sha256:"):
            raise RendererBridgeError("renderer response output checksum is invalid")
        declared = allowed.get("sha256")
        if mode == "declared" and declared != expected:
            raise RendererBridgeError("renderer response output checksum does not match the request")
        candidate = _assert_no_symlink_path(root, Path(relative))
        _assert_regular_file(candidate)
        if output.get("size") is not None:
            if not isinstance(output.get("size"), int) or isinstance(output.get("size"), bool) or output["size"] != candidate.stat().st_size:
                raise RendererBridgeError("renderer response output size does not match")
        if sha256_file(candidate) != expected:
            raise RendererBridgeError("renderer response output checksum does not match")
    if response.get("status") == "passed":
        required_captures = {
            item.get("path")
            for item in allowed_by_path.values()
            if item.get("role") == "capture"
        }
        missing = sorted(path for path in required_captures if path not in observed_paths)
        if missing:
            raise RendererBridgeError("renderer response is missing capture output")


def consume_renderer_response(
    project_root: Path,
    request: Mapping[str, Any],
    response_path: Path,
    *,
    production: bool = True,
) -> dict[str, Any]:
    """Validate a response and publish a project-local evidence copy.

    The response itself must be outside the project in production. Test-only
    callers may opt out of the signature check, but the request binding and
    output checks remain mandatory.
    """

    try:
        validate_document(dict(request), "scene-render-request.schema.json")
    except Exception as exc:
        raise RendererBridgeError("external renderer request is invalid") from exc
    try:
        from .scene_execution import SceneExecutionError, validate_scene_request_input

        validate_scene_request_input(request)
    except SceneExecutionError as exc:
        raise RendererBridgeError(str(exc)) from exc
    request_id = _safe_identifier(request.get("request_id"), "request_id")
    response_path = Path(response_path)
    if production:
        response_root = _response_root(response_path, project_root)
    else:
        if not response_path.is_absolute():
            raise RendererBridgeError("renderer response path must be absolute")
        response_root = response_path.parent
    _assert_regular_file(response_path)
    try:
        response = read_json(response_path)
    except ContractError as exc:
        raise RendererBridgeError("renderer response is not valid JSON") from exc
    if not isinstance(response, Mapping):
        raise RendererBridgeError("renderer response must be an object")
    strict_input_binding = False
    try:
        from .scene_execution import validate_scene_request_input

        strict_input_binding = validate_scene_request_input(request)
    except Exception as exc:
        raise RendererBridgeError(str(exc)) from exc
    try:
        validate_external_renderer_response(
            response,
            request,
            require_signed_receipt=production,
            require_output_metadata=bool(production and strict_input_binding),
        )
    except SceneRendererError as exc:
        raise RendererBridgeError(str(exc)) from exc
    if production and strict_input_binding:
        registration_sha256 = request.get("renderer", {}).get("registration_sha256")
        if not isinstance(registration_sha256, str) or not registration_sha256.startswith("sha256:"):
            raise RendererBridgeError("production renderer registration is missing")
        if request.get("input", {}).get("renderer_registration_sha256") != registration_sha256:
            raise RendererBridgeError("production renderer registration is not bound to input")
        execution_receipt = response.get("execution_receipt")
        if not isinstance(execution_receipt, Mapping):
            raise RendererBridgeError("production renderer execution receipt is missing")
        renderer_receipt = response.get("receipt")
        renderer_contract = request.get("renderer") if isinstance(request.get("renderer"), Mapping) else {}
        if not isinstance(renderer_receipt, Mapping):
            raise RendererBridgeError("production renderer response receipt is missing")
        if renderer_receipt.get("image_digest") != renderer_contract.get("image_digest"):
            raise RendererBridgeError("production renderer image identity is not bound to the request")
        browser_runtime = renderer_receipt.get("browser_runtime")
        if not isinstance(browser_runtime, Mapping) or any(
            not isinstance(browser_runtime.get(field), str) or not browser_runtime.get(field)
            for field in ("browser_version", "driver_sha256", "image_digest", "context_id")
        ):
            raise RendererBridgeError("production renderer browser identity is incomplete")
        try:
            from .receipt_crypto import verify_scene_execution_receipt

            execution_runtime = verify_scene_execution_receipt(
                execution_receipt,
                expected={
                    "execution_id": request.get("execution_id"),
                    "request_id": request.get("request_id"),
                    "run_id": request.get("run_id"),
                    "case_id": request.get("case_id"),
                    "request_sha256": "sha256:" + hashlib.sha256(canonical_json(dict(request)) + b"\n").hexdigest(),
                    "renderer_registration_sha256": registration_sha256,
                    "runtime_sha256": request.get("renderer", {}).get("runtime_sha256"),
                    "entrypoint": request.get("renderer", {}).get("entrypoint"),
                },
            )
            actual_dependencies = execution_runtime.get("actual_dependencies") if isinstance(execution_runtime, Mapping) else None
            declared_dependencies = [
                {
                    "path": request.get("renderer", {}).get("entrypoint"),
                    "sha256": request.get("renderer", {}).get("runtime_sha256"),
                    "role": "entrypoint",
                },
                *list(request.get("renderer", {}).get("runtime_dependencies", [])),
            ]
            actual_dependency_projection = [
                {key: item.get(key) for key in ("path", "sha256", "role")}
                for item in actual_dependencies
                if isinstance(item, Mapping)
            ] if isinstance(actual_dependencies, list) else None
            declared_dependency_projection = [
                {key: item.get(key) for key in ("path", "sha256", "role")}
                for item in declared_dependencies
                if isinstance(item, Mapping)
            ]
            if actual_dependency_projection is None or canonical_json(sorted(actual_dependency_projection, key=lambda item: (item.get("path"), item.get("role")))) != canonical_json(sorted(declared_dependency_projection, key=lambda item: (item.get("path"), item.get("role")))):
                raise RendererBridgeError("production renderer execution did not report the declared dependencies")
        except Exception as exc:
            raise RendererBridgeError("production renderer execution receipt is not trusted") from exc
    if response.get("status") == "passed":
        receipt = response.get("receipt")
        if production:
            if not isinstance(receipt, Mapping):
                raise RendererBridgeError("production renderer response has no receipt")
            if receipt.get("receipt_payload_version") != "1.0":
                raise RendererBridgeError("production renderer response uses a legacy receipt")
            expected = {
                "project_id": request.get("project_id"),
                "revision": request.get("revision"),
                "execution_id": request.get("execution_id"),
                "run_id": request.get("run_id"),
                "case_id": request.get("case_id"),
                "scene_id": request.get("scene_id"),
                "renderer_id": request.get("renderer", {}).get("renderer_id"),
                "renderer_version": request.get("renderer", {}).get("version"),
                "service_instance_id": request.get("renderer", {}).get("service_instance_id"),
                "image_digest": request.get("renderer", {}).get("image_digest"),
                "scene_input_sha256": request.get("input", {}).get("scene_input_sha256"),
                "scene_payload_sha256": request.get("input", {}).get("scene_payload_sha256"),
                "renderer_payload_sha256": request.get("input", {}).get("renderer_payload_sha256"),
            }
            for field in ("criteria_sha256", "complex_input_sha256", "frontend_artifact_sha256"):
                if isinstance(request.get("input"), Mapping) and field in request["input"]:
                    expected[field] = request["input"][field]
            try:
                verify_scene_renderer_receipt(receipt, expected=expected, response=response)
            except ReceiptError as exc:
                raise RendererBridgeError("production renderer receipt is not trusted or bound") from exc
            if strict_input_binding:
                request_sha256 = "sha256:" + hashlib.sha256(canonical_json(dict(request)) + b"\n").hexdigest()
                if receipt.get("request_id") != request.get("request_id") or receipt.get("request_sha256") != request_sha256:
                    raise RendererBridgeError("production renderer receipt is not bound to the request bytes")
                declared_dependencies = request.get("renderer", {}).get("runtime_dependencies", [])
                observed_dependencies = receipt.get("runtime_dependencies")
                if not isinstance(observed_dependencies, list) or canonical_json(observed_dependencies) != canonical_json(declared_dependencies):
                    raise RendererBridgeError("production renderer receipt dependencies do not match the request")
        _verify_outputs(request, response, response_root)
    evidence_path = _receipt_path(project_root, request_id)
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    if evidence_path.exists() or evidence_path.is_symlink():
        if not _same_json(evidence_path, response):
            raise RendererBridgeError("renderer response ID is already bound to different output")
    else:
        atomic_write_json(evidence_path, dict(response))
    _assert_regular_file(evidence_path)
    return {
        "status": response.get("status"),
        "request_id": request_id,
        "response_path": evidence_path.relative_to(project_root).as_posix(),
        "response_sha256": sha256_file(evidence_path),
        "production_verified": bool(
            production
            and response.get("status") == "passed"
            and strict_input_binding
            and isinstance(response.get("execution_receipt"), Mapping)
        ),
    }


__all__ = ["RendererBridgeError", "attach_execution_receipt", "consume_renderer_response", "persist_renderer_request"]
