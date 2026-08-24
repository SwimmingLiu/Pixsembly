"""Recompute a renderer admission decision from independent records."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .build_artifact_manifest import compare_build_to_browser, verify_artifact_manifest
from .contracts import canonical_json, validate_document
from .evidence_package import load_evidence_package
from .receipt_crypto import (
    verify_browser_evidence_binding,
    verify_browser_gpu_capabilities,
    verify_browser_session_receipt,
    verify_scene_execution_receipt,
    verify_scene_renderer_registration,
)
from .scene_renderer import validate_external_renderer_response


class RendererAdmissionError(RuntimeError):
    """Raised when an admission input is malformed or inconsistent."""


def _reject_symlink_components(value: Path, message: str) -> None:
    absolute = Path(os.path.abspath(value))
    if absolute.is_symlink():
        raise RendererAdmissionError(message)


def _digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(value)).hexdigest()


def _dependency_projection(items: Any, *, include_metadata: bool = False) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        raise RendererAdmissionError("renderer dependency list is missing")
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise RendererAdmissionError("renderer dependency entry is invalid")
        fields = ("path", "sha256", "role", "size", "mode") if include_metadata else ("path", "sha256", "role")
        result.append({key: item.get(key) for key in fields})
    return sorted(result, key=lambda item: (str(item.get("path")), str(item.get("role"))))


def _read_dependency_bytes(root: Path, items: Any) -> list[dict[str, Any]]:
    """Recompute dependency metadata from the protected project copy."""

    if not isinstance(items, list):
        raise RendererAdmissionError("renderer dependency list is missing")
    result: list[dict[str, Any]] = []
    raw_root = Path(root)
    _reject_symlink_components(raw_root, "renderer runtime root contains a symbolic component")
    if raw_root.is_symlink():
        raise RendererAdmissionError("renderer runtime root is symbolic")
    root = raw_root.resolve()
    if not root.is_dir():
        raise RendererAdmissionError("renderer runtime root is unavailable")
    for item in items:
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
            raise RendererAdmissionError("renderer dependency entry is invalid")
        relative = Path(item["path"])
        if relative.is_absolute() or ".." in relative.parts or "\\" in item["path"]:
            raise RendererAdmissionError("renderer dependency path is unsafe")
        path = root
        for part in relative.parts:
            path = path / part
            if path.is_symlink():
                raise RendererAdmissionError("renderer dependency path contains a symbolic component")
        if path.is_symlink() or not path.is_file():
            raise RendererAdmissionError(f"renderer dependency is missing: {item['path']}")
        mode = path.stat().st_mode & 0o7777
        result.append({
            "path": relative.as_posix(),
            "sha256": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
            "role": item.get("role"),
            "size": path.stat().st_size,
            "mode": mode,
        })
    return _dependency_projection(result, include_metadata=True)


def _package_json(root: Path, relative: str) -> Any:
    path = Path(root) / relative
    if path.is_symlink() or not path.is_file():
        raise RendererAdmissionError(f"evidence package file is missing: {relative}")
    try:
        import json

        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RendererAdmissionError(f"evidence package JSON is invalid: {relative}") from exc


def _compare_package_record(root: Path, relative: str, expected: Any) -> None:
    if canonical_json(_package_json(root, relative)) != canonical_json(expected):
        raise RendererAdmissionError(f"evidence package record does not match {relative}")


def evaluate_renderer_admission(
    *,
    request: Mapping[str, Any],
    registration: Mapping[str, Any],
    response: Mapping[str, Any],
    execution_receipt: Mapping[str, Any],
    build_manifest: Mapping[str, Any],
    build_root: Path | None,
    browser_resources: Sequence[Mapping[str, Any]],
    allowed_origins: Sequence[str],
    browser_session_receipt: Mapping[str, Any] | None,
    gpu_capabilities: Mapping[str, Any] | None,
    test_only: bool = False,
    evidence_root: Path | None = None,
    runtime_root: Path | None = None,
) -> dict[str, Any]:
    """Return a conservative admission report without trusting a summary field."""

    if not all(isinstance(value, Mapping) for value in (request, response, execution_receipt, build_manifest)):
        raise RendererAdmissionError("renderer admission inputs must be objects")
    checks: dict[str, str] = {}
    evidence_package: dict[str, Any] | None = None
    if evidence_root is None:
        checks["evidence_package"] = "failed: evidence root is required for renderer admission"
    else:
        try:
            evidence_package = load_evidence_package(
                Path(evidence_root),
                execution_id=str(request.get("execution_id")),
                run_id=str(request.get("run_id")),
            )
            package_root = Path(evidence_root).resolve()
            package_paths = {item.get("path") for item in evidence_package.get("files", []) if isinstance(item, Mapping)}
            package_files = {
                str(item.get("path")): item
                for item in evidence_package.get("files", [])
                if isinstance(item, Mapping)
            }
            required_package_paths = {
                "request.json",
                "registration.json",
                "renderer-response.json",
                "execution-receipt.json",
                "build-artifact-manifest.json",
                "browser-resources.json",
                "browser-session-receipt.json",
                "gpu-capabilities.json",
                "renderer-resources.json",
            }
            if not required_package_paths.issubset(package_paths):
                missing = ", ".join(sorted(required_package_paths - package_paths))
                raise RendererAdmissionError(f"evidence package is incomplete: {missing}")
            _compare_package_record(package_root, "request.json", request)
            _compare_package_record(package_root, "registration.json", registration)
            renderer_for_registration = request.get("renderer")
            registration_file = package_files.get("registration.json")
            if isinstance(renderer_for_registration, Mapping) and isinstance(renderer_for_registration.get("registration_sha256"), str):
                if not isinstance(registration_file, Mapping) or registration_file.get("sha256") != renderer_for_registration.get("registration_sha256"):
                    raise RendererAdmissionError("registration file bytes do not match the request")
            _compare_package_record(package_root, "renderer-response.json", response)
            _compare_package_record(package_root, "execution-receipt.json", execution_receipt)
            _compare_package_record(package_root, "build-artifact-manifest.json", build_manifest)
            _compare_package_record(package_root, "browser-resources.json", list(browser_resources))
            if not isinstance(browser_session_receipt, Mapping):
                raise RendererAdmissionError("browser session receipt is missing")
            _compare_package_record(package_root, "browser-session-receipt.json", browser_session_receipt)
            binding = browser_session_receipt.get("evidence_binding")
            binding_files = binding.get("evidence") if isinstance(binding, Mapping) else None
            if not isinstance(binding_files, list) or not binding_files:
                raise RendererAdmissionError("browser session evidence binding has no files")
            binding_paths: list[str] = []
            for item in binding_files:
                if not isinstance(item, Mapping) or not isinstance(item.get("path"), str) or not isinstance(item.get("sha256"), str):
                    raise RendererAdmissionError("browser session evidence binding file is invalid")
                evidence_path = Path(item["path"])
                if evidence_path.is_absolute() or ".." in evidence_path.parts or "." in evidence_path.parts or "\\" in item["path"]:
                    raise RendererAdmissionError("browser session evidence binding path is unsafe")
                if item["path"] in binding_paths:
                    raise RendererAdmissionError("browser session evidence binding contains duplicate files")
                binding_paths.append(item["path"])
                if not isinstance(package_files.get(item["path"]), Mapping) or package_files[item["path"]].get("sha256") != item["sha256"]:
                    raise RendererAdmissionError(f"browser session evidence is outside or changed in the package: {item['path']}")
            outer_evidence = browser_session_receipt.get("evidence")
            if isinstance(outer_evidence, list):
                outer_paths = {item.get("path") for item in outer_evidence if isinstance(item, Mapping)}
                if not outer_paths.issubset(set(binding_paths)):
                    raise RendererAdmissionError("browser session evidence binding does not cover the session evidence")
            expected_browser_resources = _digest(list(browser_resources))
            if browser_session_receipt.get("browser_resources_sha256") != expected_browser_resources:
                raise RendererAdmissionError("browser session is not bound to browser resource bytes")
            if gpu_capabilities is not None:
                _compare_package_record(package_root, "gpu-capabilities.json", gpu_capabilities)
            response_receipt = response.get("receipt")
            renderer_resources = response_receipt.get("resource_log") if isinstance(response_receipt, Mapping) else None
            _compare_package_record(package_root, "renderer-resources.json", renderer_resources if isinstance(renderer_resources, list) else [])
            if not isinstance(renderer_resources, list) or not renderer_resources:
                raise RendererAdmissionError("renderer resource log is missing")
            for output in response.get("outputs", []):
                if not isinstance(output, Mapping) or not isinstance(output.get("path"), str):
                    raise RendererAdmissionError("renderer output path is invalid")
                output_path = output["path"]
                package_output_path = output_path if output_path in package_files else f"outputs/{output_path}"
                output_file = package_files.get(package_output_path)
                if not isinstance(output_file, Mapping):
                    raise RendererAdmissionError(f"renderer output is outside evidence package: {output_path}")
                if output_file.get("sha256") != output.get("sha256") or output_file.get("size") != output.get("size"):
                    raise RendererAdmissionError(f"renderer output bytes differ in evidence package: {output_path}")
            checks["evidence_package"] = "passed"
        except Exception as exc:
            checks["evidence_package"] = f"failed: {exc}"
    try:
        validate_external_renderer_response(
            response,
            request,
            require_signed_receipt=True,
            require_output_metadata=True,
        )
        if response.get("status") != "passed":
            raise RendererAdmissionError("renderer admission requires a passed scene response")
        action_names = [item.get("action") for item in request.get("actions", []) if isinstance(item, Mapping)]
        required_actions = {"prepare", "load", "ready", "state", "teardown"}
        renderer_input = request.get("input") if isinstance(request.get("input"), Mapping) else {}
        renderer_type = renderer_input.get("scene", {}).get("render_mode") if isinstance(renderer_input.get("scene"), Mapping) else None
        requested_capture = any(
            isinstance(item, Mapping) and item.get("action") == "capture"
            for item in request.get("actions", [])
        )
        if renderer_type in {"webgl_3d", "mixed"} and requested_capture:
            required_actions.update({"seek", "capture"})
        if not required_actions.issubset(set(action_names)):
            raise RendererAdmissionError("renderer request is missing required lifecycle actions")
        scene_steps = renderer_input.get("scene_steps")
        if isinstance(scene_steps, list):
            expected_scene_actions = {
                "scene_transition" if item.get("action") == "scene_transition" else
                "scene_assert_state" if item.get("action") == "scene_assert_state" else
                "scene_timeline_trigger" if item.get("action") == "scene_timeline_trigger" else
                "scene_timeline_mode" if item.get("action") == "scene_timeline_mode" else
                "scene_assert_timeline" if item.get("action") == "scene_assert_timeline" else
                "seek" if item.get("action") == "scene_seek" else None
                for item in scene_steps
                if isinstance(item, Mapping)
            }
            expected_scene_actions.discard(None)
            if not expected_scene_actions.issubset(set(action_names)):
                raise RendererAdmissionError("renderer request is missing a declared state or timeline action")
        response_receipt = response.get("receipt")
        if not isinstance(response_receipt, Mapping):
            raise RendererAdmissionError("renderer response receipt is missing")
        browser_runtime = response_receipt.get("browser_runtime")
        if not isinstance(browser_runtime, Mapping):
            browser_runtime = {}
        if not test_only and not browser_runtime:
            raise RendererAdmissionError("renderer response browser identity is missing")
        if not test_only:
            for field in ("browser_version", "driver_sha256", "image_digest", "context_id"):
                if not isinstance(browser_runtime.get(field), str) or not browser_runtime.get(field):
                    raise RendererAdmissionError(f"renderer response browser identity has no {field}")
            renderer_request = request.get("renderer")
            if not isinstance(renderer_request, Mapping) or response_receipt.get("image_digest") != renderer_request.get("image_digest"):
                raise RendererAdmissionError("renderer response image identity does not match request")
        for field in ("response_payload_sha256", "action_observation_sha256s", "output_manifest_sha256"):
            if field not in response_receipt:
                raise RendererAdmissionError(f"renderer response receipt is missing {field}")
        if not isinstance(response_receipt.get("action_observation_sha256s"), list) or not response_receipt.get("action_observation_sha256s"):
            raise RendererAdmissionError("renderer response receipt has no action observation digest")
        resource_log = response_receipt.get("resource_log")
        if not isinstance(resource_log, list) or not resource_log:
            raise RendererAdmissionError("renderer response receipt has no resource log")
        for resource in resource_log:
            if (
                not isinstance(resource, Mapping)
                or not isinstance(resource.get("url"), str)
                or not isinstance(resource.get("status"), int)
                or not isinstance(resource.get("content_type"), str)
                or not isinstance(resource.get("size"), int)
                or not isinstance(resource.get("sha256"), str)
                or not resource.get("sha256", "").startswith("sha256:")
            ):
                raise RendererAdmissionError("renderer response resource log is invalid")
        renderer = request.get("renderer")
        if isinstance(renderer, Mapping):
            declared_response_dependencies = [
                {"path": renderer.get("entrypoint"), "sha256": renderer.get("runtime_sha256"), "role": "entrypoint"},
                *list(renderer.get("runtime_dependencies", [])),
            ]
            if _dependency_projection(response_receipt.get("actual_dependencies")) != _dependency_projection(declared_response_dependencies):
                raise RendererAdmissionError("renderer response actual dependencies differ from the request")
        allowed_captures = {
            item.get("path")
            for item in request.get("output_contract", {}).get("allowed_files", [])
            if isinstance(item, Mapping) and item.get("role") == "capture" and isinstance(item.get("path"), str)
        }
        observed_outputs = {
            item.get("path")
            for item in response.get("outputs", [])
            if isinstance(item, Mapping) and isinstance(item.get("path"), str)
        }
        if allowed_captures - observed_outputs:
            raise RendererAdmissionError("renderer response is missing capture outputs")
        checks["response"] = "passed"
    except Exception as exc:
        checks["response"] = f"failed: {exc}"
    try:
        verify_scene_renderer_registration(registration)
        renderer = request.get("renderer", {})
        if not isinstance(renderer, Mapping) or any(
            registration.get(recorded) != renderer.get(requested)
            for recorded, requested in (
                ("registration_id", "registration_id"),
                ("renderer_id", "renderer_id"),
                ("version", "version"),
                ("entrypoint", "entrypoint"),
                ("runtime_sha256", "runtime_sha256"),
                ("browser_entrypoint", "browser_entrypoint"),
                ("browser_runtime_sha256", "browser_runtime_sha256"),
                ("image_digest", "image_digest"),
                ("service_instance_id", "service_instance_id"),
            )
        ):
            raise RendererAdmissionError("renderer registration does not match the request")
        registration_dependencies = [
            {"path": registration.get("entrypoint"), "sha256": registration.get("runtime_sha256"), "role": "entrypoint"},
            *list(registration.get("dependencies", [])),
        ]
        request_dependencies = [
            {"path": renderer.get("entrypoint"), "sha256": renderer.get("runtime_sha256"), "role": "entrypoint"},
            *list(renderer.get("runtime_dependencies", [])),
        ]
        if _dependency_projection(registration_dependencies) != _dependency_projection(request_dependencies):
            raise RendererAdmissionError("renderer registration dependencies do not match the request")
        checks["registration"] = "passed"
    except Exception as exc:
        checks["registration"] = f"failed: {exc}"
    try:
        renderer = request.get("renderer", {})
        registration_sha = renderer.get("registration_sha256") if isinstance(renderer, Mapping) else None
        request_network = request.get("network_policy") if isinstance(request.get("network_policy"), Mapping) else {}
        runtime = verify_scene_execution_receipt(
            execution_receipt,
            expected={
                "execution_id": request.get("execution_id"),
                "request_id": request.get("request_id"),
                "run_id": request.get("run_id"),
                "case_id": request.get("case_id"),
                "request_sha256": "sha256:" + hashlib.sha256(canonical_json(dict(request)) + b"\n").hexdigest(),
                "renderer_registration_sha256": registration_sha,
                "runtime_sha256": renderer.get("runtime_sha256") if isinstance(renderer, Mapping) else None,
                "entrypoint": renderer.get("entrypoint") if isinstance(renderer, Mapping) else None,
                "network_mode": request_network.get("mode"),
                **({"network_instance_id": request_network.get("network_instance_id")} if request_network.get("network_instance_id") is not None else {}),
            },
        )
        declared_runtime = renderer.get("runtime_dependencies", []) if isinstance(renderer, Mapping) else []
        declared = [
            {
                "path": renderer.get("entrypoint"),
                "sha256": renderer.get("runtime_sha256"),
                "role": "entrypoint",
            },
            *(declared_runtime if isinstance(declared_runtime, list) else []),
        ]
        if _dependency_projection(runtime.get("actual_dependencies")) != _dependency_projection(declared):
            raise RendererAdmissionError("actual renderer dependencies differ from the request")
        if runtime_root is None:
            raise RendererAdmissionError("protected renderer runtime root is required")
        runtime_root_value = runtime_root
        actual_bytes = _read_dependency_bytes(runtime_root_value, declared)
        reported = _dependency_projection(runtime.get("actual_dependencies"), include_metadata=True)
        if any(item.get("size") is None or item.get("mode") is None for item in reported):
            raise RendererAdmissionError("actual renderer dependencies have no size or mode")
        if reported != actual_bytes:
            raise RendererAdmissionError("actual renderer dependency bytes differ from the protected project copy")
        execution_outputs = runtime.get("outputs")
        response_outputs = response.get("outputs")
        if not isinstance(execution_outputs, list) or not isinstance(response_outputs, list):
            raise RendererAdmissionError("renderer outputs are missing from the execution binding")
        output_projection = lambda values: sorted(
            [
                {"path": item.get("path"), "size": item.get("size"), "sha256": item.get("sha256")}
                for item in values
                if isinstance(item, Mapping)
            ],
            key=lambda item: str(item.get("path")),
        )
        if output_projection(execution_outputs) != output_projection(response_outputs):
            raise RendererAdmissionError("execution receipt outputs differ from renderer response outputs")
        from .receipt_crypto import scene_renderer_response_binding

        response_binding = scene_renderer_response_binding(response)
        if runtime.get("renderer_response_sha256") != response_binding.get("response_payload_sha256"):
            raise RendererAdmissionError("execution receipt is not bound to the renderer response")
        if runtime.get("renderer_action_observation_sha256s") != response_binding.get("action_observation_sha256s"):
            raise RendererAdmissionError("execution receipt is not bound to renderer action observations")
        if runtime.get("renderer_output_manifest_sha256") != response_binding.get("output_manifest_sha256"):
            raise RendererAdmissionError("execution receipt is not bound to renderer outputs")
        checks["execution"] = "passed"
    except Exception as exc:
        checks["execution"] = f"failed: {exc}"
    try:
        network_policy = request.get("network_policy")
        declared_origins = network_policy.get("allowed_origins") if isinstance(network_policy, Mapping) else None
        if test_only and declared_origins is None:
            # Legacy test fixtures predate the request-level origin contract.
            # They remain explicitly non-production and cannot affect a
            # production admission decision.
            checks["network_origins"] = "passed"
        elif not isinstance(declared_origins, list):
            raise RendererAdmissionError("scene request has no declared allowed origins")
        elif canonical_json(sorted(str(value) for value in declared_origins)) != canonical_json(sorted(str(value) for value in allowed_origins)):
            raise RendererAdmissionError("admission allowed origins do not match the scene request")
        else:
            checks["network_origins"] = "passed"
    except Exception as exc:
        checks["network_origins"] = f"failed: {exc}"
    try:
        if build_root is None:
            raise RendererAdmissionError("renderer admission has no build artifact root")
        verify_artifact_manifest(build_root, build_manifest)
        compare_build_to_browser(
            build_manifest,
            list(browser_resources),
            allowed_origins=list(allowed_origins),
            require_allowed_origin=True,
        )
        checks["resources"] = "passed"
    except Exception as exc:
        checks["resources"] = f"failed: {exc}"
    try:
        receipt = response.get("receipt")
        renderer_resources = receipt.get("resource_log") if isinstance(receipt, Mapping) else None
        if not isinstance(renderer_resources, list) or not renderer_resources:
            raise RendererAdmissionError("renderer resource log is missing")
        if any(
            not isinstance(item, Mapping)
            or item.get("failed") is True
            or not isinstance(item.get("status"), int)
            or item.get("status", 0) >= 400
            or not isinstance(item.get("content_type"), str)
            or not isinstance(item.get("size"), int)
            or not isinstance(item.get("sha256"), str)
            for item in renderer_resources
        ):
            raise RendererAdmissionError("renderer resource log contains failed responses")
        compare_build_to_browser(
            build_manifest,
            renderer_resources,
            allowed_origins=list(allowed_origins),
            require_allowed_origin=True,
        )
        checks["renderer_resources"] = "passed"
    except Exception as exc:
        checks["renderer_resources"] = f"failed: {exc}"
    try:
        if not isinstance(browser_session_receipt, Mapping):
            raise RendererAdmissionError("browser session receipt is missing")
        required_session_fields = ("source", "session_id", "execution_id", "run_id", "case_id", "driver_sha256", "image_digest")
        if any(not isinstance(browser_session_receipt.get(field), str) or not browser_session_receipt.get(field) for field in required_session_fields):
            raise RendererAdmissionError("browser session identity is incomplete")
        for field in ("execution_id", "run_id", "case_id"):
            if browser_session_receipt.get(field) != request.get(field):
                raise RendererAdmissionError(f"browser session does not match request {field}")
        response_receipt = response.get("receipt")
        if test_only:
            if registration.get("test_only") is not True:
                raise RendererAdmissionError("test-only admission requires test_only on renderer registration")
            if browser_session_receipt.get("test_only") is not True or not isinstance(response_receipt, Mapping) or response_receipt.get("test_only") is not True:
                raise RendererAdmissionError("test-only admission requires test_only on browser and renderer receipts")
            if execution_receipt.get("test_only") is not True:
                raise RendererAdmissionError("test-only admission requires test_only on execution receipt")
        elif any(
            isinstance(value, Mapping) and value.get("test_only") is True
            for value in (registration, browser_session_receipt, response_receipt, execution_receipt)
        ):
            raise RendererAdmissionError("production admission rejects test-only receipts")
        verify_browser_session_receipt(browser_session_receipt)
        if not isinstance(browser_session_receipt.get("evidence_binding"), Mapping):
            raise RendererAdmissionError("browser session evidence binding is missing")
        verify_browser_evidence_binding(browser_session_receipt)
        expected_copy = execution_receipt.get("runtime", {}).get("project_copy_files_sha256") if isinstance(execution_receipt.get("runtime"), Mapping) else None
        if not isinstance(expected_copy, str) or not expected_copy.startswith("sha256:"):
            raise RendererAdmissionError("execution receipt has no project copy digest")
        if browser_session_receipt.get("project_copy_files_sha256") != expected_copy:
            raise RendererAdmissionError("browser session project copy does not match execution")
        execution_runtime = execution_receipt.get("runtime")
        if isinstance(execution_runtime, Mapping) and execution_runtime.get("network_instance_id") is not None and browser_session_receipt.get("network_instance_id") != execution_runtime.get("network_instance_id"):
            raise RendererAdmissionError("browser session network instance does not match execution")
        checks["browser_identity"] = "passed"
    except Exception as exc:
        checks["browser_identity"] = f"failed: {exc}"
    try:
        if not isinstance(gpu_capabilities, Mapping) or not gpu_capabilities:
            raise RendererAdmissionError("GPU/WebGL capability record is missing")
        verify_browser_gpu_capabilities(gpu_capabilities)
        if gpu_capabilities.get("webgl") not in {"webgl1", "webgl2"}:
            raise RendererAdmissionError("GPU/WebGL capability is invalid")
        for field in ("browser_version", "driver_sha256", "image_digest"):
            if not isinstance(gpu_capabilities.get(field), str) or not gpu_capabilities.get(field):
                raise RendererAdmissionError(f"GPU/WebGL capability record has no {field}")
        for field in ("request_id", "execution_id", "run_id", "case_id"):
            if gpu_capabilities.get(field) != request.get(field):
                raise RendererAdmissionError(f"GPU/WebGL capability does not match request {field}")
        if gpu_capabilities.get("driver_sha256", "").startswith("sha256:") is False:
            raise RendererAdmissionError("GPU/WebGL driver digest is invalid")
        if "@sha256:" not in gpu_capabilities.get("image_digest", ""):
            raise RendererAdmissionError("GPU/WebGL image digest is invalid")
        if isinstance(browser_session_receipt, Mapping):
            if gpu_capabilities.get("session_id") != browser_session_receipt.get("session_id"):
                raise RendererAdmissionError("GPU/WebGL session does not match browser session")
            if gpu_capabilities.get("driver_sha256") != browser_session_receipt.get("driver_sha256"):
                raise RendererAdmissionError("GPU/WebGL driver does not match browser session")
            if gpu_capabilities.get("image_digest") != browser_session_receipt.get("image_digest"):
                raise RendererAdmissionError("GPU/WebGL image does not match browser session")
            if isinstance(browser_session_receipt.get("browser_version"), str) and gpu_capabilities.get("browser_version") != browser_session_receipt.get("browser_version"):
                raise RendererAdmissionError("GPU/WebGL browser version does not match browser session")
            if not test_only and (browser_runtime.get("driver_sha256") != browser_session_receipt.get("driver_sha256") or browser_runtime.get("image_digest") != browser_session_receipt.get("image_digest") or browser_runtime.get("browser_version") != browser_session_receipt.get("browser_version")):
                raise RendererAdmissionError("renderer browser identity does not match browser session")
        if isinstance(gpu_capabilities, Mapping):
            if not test_only and (browser_runtime.get("driver_sha256") != gpu_capabilities.get("driver_sha256") or browser_runtime.get("image_digest") != gpu_capabilities.get("image_digest") or browser_runtime.get("browser_version") != gpu_capabilities.get("browser_version")):
                raise RendererAdmissionError("renderer browser identity does not match GPU observation")
        checks["gpu"] = "passed"
    except Exception as exc:
        checks["gpu"] = f"failed: {exc}"
    status = "passed" if all(value == "passed" for value in checks.values()) else "failed"
    if test_only and status == "passed":
        status = "runtime_unavailable"
    report = {
        "schema_version": "1.0",
        "kind": "renderer_admission",
        "admission_status": status,
        "production_eligible": status == "passed" and not test_only,
        "test_only": bool(test_only),
        "request_id": request.get("request_id"),
        "execution_id": request.get("execution_id"),
        "run_id": request.get("run_id"),
        "case_id": request.get("case_id"),
        "scene_id": request.get("scene_id"),
        "checks": checks,
        "input_sha256": _digest({
            "request": request,
            "registration": registration,
            "response": response,
            "execution_receipt": execution_receipt,
            "build_manifest": build_manifest,
            "browser_resources": list(browser_resources),
            "allowed_origins": list(allowed_origins),
            "browser_session_receipt": browser_session_receipt,
            "gpu_capabilities": gpu_capabilities,
            "evidence_package": evidence_package,
        }),
    }
    if evidence_package is not None:
        report["evidence_package_sha256"] = evidence_package["manifest_sha256"]
    try:
        validate_document(report, "renderer-admission.schema.json")
    except Exception as exc:
        raise RendererAdmissionError("renderer admission report is invalid") from exc
    return report


__all__ = ["RendererAdmissionError", "evaluate_renderer_admission"]
