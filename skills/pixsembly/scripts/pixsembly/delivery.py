"""Evaluate delivery prerequisites and bind the final files to their hashes."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .contracts import atomic_write_json, canonical_json, read_json, sha256_file, validate_document
from .actions import action_spec_sha256
from .browser_runner import BUNDLED_BROWSER_DRIVER_SHA256, BrowserEvidenceError, _parse_step, _url_matches, _validate_screenshot
from .cases import expand_cases
from .design_records import criteria_covers_requirements, is_verification_current, validate_design_version
from .entrypoints import validate_case_entrypoint_bindings, validate_entrypoints
from .requirements import required_requirement_ids, validate_pages
from .assets import validate_registry
from .frontend import element_ids, visible_element_ids
from .scope import load_authorization
from .state import StateError, _execution_layout, _executor_runtime_receipt, _read_executor_receipt, _verify_executor_output_bindings, _validate_execution_claim, is_safe_execution_id
from .verification import VerificationError, latest_case_results, validate_acceptance_records
from .visual_compare import compare_images
from .receipt_crypto import (
    ReceiptError,
    verify_browser_evidence_binding,
    verify_browser_session_receipt,
    verify_scene_execution_receipt,
    verify_scene_renderer_receipt,
)
from .experience_records import ExperienceRecordError, validate_design_artifacts
from .scene_renderer import SceneRendererError, build_scene_payload, target_action_summary_sha256, validate_external_renderer_response
from .scene_execution import SceneExecutionError, build_run_input_binding, validate_scene_run_binding
from .resource_manifest import ResourceManifestError, compare_resource_manifests
from .build_artifact_manifest import BuildArtifactError, build_artifact_manifest, compare_build_to_browser, verify_artifact_manifest
from .evidence_package import EvidencePackageError, load_evidence_package
from .stage_gates import STAGE_GATE_PATH, StageGateError, verify_stage_gates


class DeliveryError(RuntimeError):
    """Raised when a delivery manifest or prerequisite is invalid."""


_VERIFIED_CASE_TOKEN = object()


@dataclass(frozen=True, init=False)
class VerifiedCaseEvidence:
    """A case result whose referenced files and cross-record bindings were revalidated."""

    result: Mapping[str, Any]
    case: Mapping[str, Any]
    source: str = "disk_revalidated"
    _token: object = field(repr=False, compare=False, default=None)

    def __init__(
        self,
        result: Mapping[str, Any],
        case: Mapping[str, Any],
        source: str = "disk_revalidated",
        *,
        _token: object | None = None,
    ) -> None:
        if _token is not _VERIFIED_CASE_TOKEN:
            raise TypeError("verified case evidence must be created by disk revalidation")
        object.__setattr__(self, "result", result)
        object.__setattr__(self, "case", case)
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "_token", _token)


_REQUIRED_ACTION_PHASES = {"scope", "design", "assets", "frontend", "verification", "delivery"}
_RESULT_PHASES_REQUIRING_ARTIFACT = {"assets", "frontend", "verification", "delivery"}
_PHASE_REQUIRED_KINDS = {
    "scope": {"author_file"},
    "design": {"author_file"},
    "assets": {"author_file"},
    "frontend": {"author_file"},
    "verification": {"execute"},
    "delivery": {"author_file"},
}
_PHASE_REQUIRED_OUTPUTS = {
    "scope": {".pixsembly/scope/authorization.json"},
    "design": {".pixsembly/design/version.json"},
    "assets": {".pixsembly/assets/registry.json"},
    "frontend": {
        ".pixsembly/frontend/manifest.json",
        ".pixsembly/frontend/write-plan.json",
    },
    "verification": {
        ".pixsembly/verification/criteria.json",
        ".pixsembly/verification/entrypoints.json",
        ".pixsembly/verification/acceptance.json",
        ".pixsembly/verification/cases.json",
        ".pixsembly/verification/final-report.json",
    },
    "delivery": {
        ".pixsembly/delivery/manifest.json",
        ".pixsembly/delivery/runbook.md",
    },
}


def _verify_action_history(root: Path, project_id: str, revision: int) -> set[str]:
    """Verify that required stages have recorded results, not just queue flags."""

    queue_path = root / ".pixsembly/actions/queue.json"
    if queue_path.is_symlink() or not queue_path.is_file():
        raise DeliveryError("action queue is missing")
    try:
        queue = read_json(queue_path)
        validate_document(queue, "queue.schema.json")
    except Exception as exc:
        raise DeliveryError("action queue is invalid") from exc
    if not isinstance(queue, list):
        raise DeliveryError("action queue must be an array")
    completed_phases = {
        str(item.get("phase"))
        for item in queue
        if isinstance(item, Mapping)
        and item.get("status") == "completed"
        and item.get("phase") in _REQUIRED_ACTION_PHASES
    }
    missing = sorted(_REQUIRED_ACTION_PHASES - completed_phases)
    if missing:
        raise DeliveryError("required action phases are missing or incomplete: " + ", ".join(missing))

    history_root = root / ".pixsembly/actions/history"
    if history_root.is_symlink() or not history_root.is_dir():
        raise DeliveryError("action history is missing")
    recorded_phases: set[str] = set()
    phase_kinds: dict[str, set[str]] = {}
    phase_outputs: dict[str, set[str]] = {}
    for action in queue:
        if not isinstance(action, Mapping) or action.get("status") != "completed":
            continue
        phase = action.get("phase")
        if phase not in _REQUIRED_ACTION_PHASES:
            continue
        phase_name = str(phase)
        expected_action_spec_sha256 = action_spec_sha256(action)
        if action.get("action_spec_sha256") != expected_action_spec_sha256:
            raise DeliveryError(f"completed action specification changed: {action.get('action_id')}")
        completed_at = action.get("completed_at")
        if not isinstance(completed_at, str) or not completed_at:
            raise DeliveryError(f"completed action has no state-machine completion time: {action.get('action_id')}")
        try:
            completed_time = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise DeliveryError(f"completed action has an invalid completion time: {action.get('action_id')}") from exc
        for dependency_id in action.get("depends_on", []):
            dependency = next((item for item in queue if item.get("action_id") == dependency_id), None)
            if not isinstance(dependency, Mapping) or dependency.get("status") != "completed":
                raise DeliveryError(f"completed action dependency is incomplete: {action.get('action_id')}")
            dependency_time = dependency.get("completed_at")
            if not isinstance(dependency_time, str):
                raise DeliveryError(f"completed action dependency has no completion time: {dependency_id}")
            try:
                parsed_dependency_time = datetime.fromisoformat(dependency_time.replace("Z", "+00:00"))
            except ValueError as exc:
                raise DeliveryError(f"completed action dependency has an invalid completion time: {dependency_id}") from exc
            if parsed_dependency_time > completed_time:
                raise DeliveryError(f"completed action dependency completed after its consumer: {action.get('action_id')}")
        phase_kinds.setdefault(phase_name, set()).add(str(action.get("kind")))
        if phase not in _RESULT_PHASES_REQUIRING_ARTIFACT:
            recorded_phases.add(phase_name)
            continue
        action_id = action.get("action_id")
        if not isinstance(action_id, str):
            raise DeliveryError("completed action has no action_id")
        result_path = history_root / f"{action_id}.result.json"
        if result_path.is_symlink() or not result_path.is_file():
            raise DeliveryError(f"completed action has no result: {action_id}")
        result_sha256 = action.get("result_sha256")
        if not isinstance(result_sha256, str) or sha256_file(result_path) != result_sha256:
            raise DeliveryError(f"completed action result checksum does not match the queue: {action_id}")
        try:
            result = read_json(result_path)
            validate_document(result, "result.schema.json")
        except Exception as exc:
            raise DeliveryError(f"action result is invalid: {action_id}") from exc
        if not isinstance(result, Mapping):
            raise DeliveryError(f"action result is not an object: {action_id}")
        if (
            result.get("project_id") != project_id
            or result.get("action_id") != action_id
            or result.get("kind") != action.get("kind")
            or result.get("status") != "completed"
            or result.get("action_spec_sha256") != expected_action_spec_sha256
        ):
            raise DeliveryError(f"action result does not match action: {action_id}")
        if result.get("revision") != revision:
            raise DeliveryError(f"action result belongs to another revision: {action_id}")
        outputs = result.get("outputs")
        if not isinstance(outputs, list) or not outputs:
            raise DeliveryError(f"action result has no outputs: {action_id}")
        output_contract = action.get("output_contract")
        allowed_roots = output_contract.get("allowed_output_roots") if isinstance(output_contract, Mapping) else None
        if not isinstance(allowed_roots, list) or not allowed_roots:
            raise DeliveryError(f"action output contract is missing: {action_id}")
        for output in outputs:
            if not isinstance(output, Mapping) or not isinstance(output.get("path"), str) or not isinstance(output.get("source_path"), str):
                raise DeliveryError(f"action result output is invalid: {action_id}")
            relative = output["path"]
            if Path(relative).is_absolute() or ".." in Path(relative).parts or "\\" in relative:
                raise DeliveryError(f"action result output path is unsafe: {relative}")
            source_relative = Path(output["source_path"])
            if source_relative.is_absolute() or "." in source_relative.parts or ".." in source_relative.parts or "\\" in output["source_path"]:
                raise DeliveryError(f"action result source path is unsafe: {action_id}")
            if not any(relative.startswith(str(root_name).rstrip("/") + "/") for root_name in allowed_roots if isinstance(root_name, str)):
                raise DeliveryError(f"action result output is outside its contract: {relative}")
            _check_real_components(root, relative)
            target = root / relative
            if target.is_symlink() or not target.is_file() or sha256_file(target) != output.get("sha256"):
                raise DeliveryError(f"action result output changed: {relative}")
            phase_outputs.setdefault(str(phase), set()).add(relative)
        if action.get("kind") == "execute":
            runtime = result.get("runtime")
            if not isinstance(runtime, Mapping):
                raise DeliveryError(f"execute result has no runtime record: {action_id}")
            for field in (
                "execution_id",
                "action_spec_sha256",
                "argv",
                "runtime",
                "image",
                "project_copy",
                "project_copy_files",
                "output_files",
                "output_file_details",
                "cwd",
                "network",
                "network_destinations",
                "env_names",
                "env_value_digests",
                "secret_names",
                "network_policy_receipt",
                "exit_code",
                "started_at",
                "finished_at",
            ):
                if field not in runtime:
                    raise DeliveryError(f"execute result runtime is incomplete: {action_id}")
            if not isinstance(runtime.get("argv"), list) or not runtime.get("argv"):
                raise DeliveryError(f"execute result argv is invalid: {action_id}")
            if any(not isinstance(item, str) or not item for item in runtime.get("argv", [])):
                raise DeliveryError(f"execute result argv is invalid: {action_id}")
            if not isinstance(runtime.get("exit_code"), int) or isinstance(runtime.get("exit_code"), bool) or runtime.get("exit_code") != 0:
                raise DeliveryError(f"execute result did not exit successfully: {action_id}")
            execution_id = runtime.get("execution_id")
            if not is_safe_execution_id(execution_id):
                raise DeliveryError(f"execute result execution_id is invalid: {action_id}")
            execution_path = root / ".pixsembly" / "actions" / "executions" / execution_id / "execution.json"
            if execution_path.is_symlink() or not execution_path.is_file():
                raise DeliveryError(f"execute result execution record is missing: {action_id}")
            try:
                execution = read_json(execution_path)
            except Exception as exc:
                raise DeliveryError(f"execute result execution record is invalid: {action_id}") from exc
            if not isinstance(execution, Mapping) or execution.get("project_id") != project_id or execution.get("action_id") != action_id or execution.get("status") != "completed":
                raise DeliveryError(f"execute result execution record does not match action: {action_id}")
            if runtime.get("action_spec_sha256") != expected_action_spec_sha256 or execution.get("action_spec_sha256") != expected_action_spec_sha256:
                raise DeliveryError(f"execute result action specification changed: {action_id}")
            try:
                scratch, canonical_project_copy, claim_files = _validate_execution_claim(
                    root, execution, execution_id
                )
            except (StateError, OSError, ValueError) as exc:
                raise DeliveryError(f"execute result execution claim is invalid: {action_id}") from exc
            try:
                expected_project_copy = Path(os.path.realpath(canonical_project_copy)).relative_to(
                    Path(os.path.realpath(root))
                ).as_posix()
            except ValueError as exc:
                raise DeliveryError(f"execute result project copy is outside the project: {action_id}") from exc
            if (
                runtime.get("project_copy") != expected_project_copy
                or execution.get("project_copy") != expected_project_copy
                or runtime.get("project_copy_files") != claim_files
                or execution.get("project_copy_files") != claim_files
            ):
                raise DeliveryError(f"execute result project copy does not match execution: {action_id}")
            try:
                receipt_record, receipt_runtime = _read_executor_receipt(
                    execution,
                    scratch,
                    execution_id,
                    require_signed=True,
                )
            except (StateError, OSError, ValueError) as exc:
                raise DeliveryError(f"execute result has no valid executor receipt: {action_id}") from exc
            if canonical_json(dict(runtime)) != canonical_json(receipt_runtime):
                raise DeliveryError(f"execute result runtime does not match executor receipt: {action_id}")
            if receipt_record.get("source") == "pixsembly-executor":
                try:
                    _verify_executor_output_bindings(
                        scratch,
                        outputs,
                        receipt_runtime,
                        result.get("evidence"),
                    )
                except (StateError, OSError, ValueError) as exc:
                    raise DeliveryError(f"execute result outputs are not bound to executor receipt: {action_id}") from exc
                details_by_path = {
                    item["path"]: item
                    for item in receipt_runtime.get("output_file_details", [])
                    if isinstance(item, Mapping) and isinstance(item.get("path"), str)
                }
                for output in outputs:
                    if not isinstance(output, Mapping) or output.get("project_copy_path") is None:
                        continue
                    detail = details_by_path.get(output.get("project_copy_path"))
                    target = root / str(output.get("path", ""))
                    if (
                        not isinstance(detail, Mapping)
                        or target.is_symlink()
                        or not target.is_file()
                    ):
                        raise DeliveryError(f"execute result published output details are missing: {action_id}")
                    metadata = target.stat()
                    if (
                        metadata.st_size != detail.get("size")
                        or stat.S_IMODE(metadata.st_mode) != detail.get("mode")
                        or sha256_file(target) != detail.get("sha256")
                    ):
                        raise DeliveryError(f"execute result published output details changed: {action_id}")
            command = action.get("command")
            if not isinstance(command, Mapping):
                raise DeliveryError(f"execute action has no command: {action_id}")
            if runtime.get("argv") != command.get("argv") or runtime.get("cwd") != command.get("cwd") or runtime.get("network") != command.get("network"):
                raise DeliveryError(f"execute result command does not match action: {action_id}")
            if runtime.get("env_names") != command.get("env_names") or runtime.get("secret_names", []) != command.get("secret_names", []):
                raise DeliveryError(f"execute result environment does not match action: {action_id}")
            try:
                authorization = load_authorization(root)
            except Exception as exc:
                raise DeliveryError(f"execute result has no current scope authorization: {action_id}") from exc
            isolation = authorization.get("isolation", {})
            if runtime.get("runtime") != isolation.get("runtime") or runtime.get("image") != isolation.get("image"):
                raise DeliveryError(f"execute result isolation does not match authorization: {action_id}")
            authorized_destinations = authorization.get("network", {}).get("destinations", [])
            expected_destinations = authorized_destinations if runtime.get("network") != "none" else []
            if runtime.get("network_destinations") != expected_destinations:
                raise DeliveryError(f"execute result network destinations do not match authorization: {action_id}")
        recorded_phases.add(phase_name)
    missing_records = sorted(_RESULT_PHASES_REQUIRING_ARTIFACT - recorded_phases)
    if missing_records:
        raise DeliveryError("required action results are missing: " + ", ".join(missing_records))
    for phase, expected_kinds in _PHASE_REQUIRED_KINDS.items():
        actual_kinds = phase_kinds.get(phase, set())
        if not actual_kinds.intersection(expected_kinds):
            raise DeliveryError(
                f"required action kind is missing for {phase}: " + ", ".join(sorted(expected_kinds))
            )
        if phase in _RESULT_PHASES_REQUIRING_ARTIFACT:
            missing_outputs = sorted(_PHASE_REQUIRED_OUTPUTS[phase] - phase_outputs.get(phase, set()))
        else:
            missing_outputs = []
            for relative in sorted(_PHASE_REQUIRED_OUTPUTS[phase]):
                _check_real_components(root, relative)
                path = root / relative
                if path.is_symlink() or not path.is_file():
                    missing_outputs.append(relative)
        if missing_outputs:
            raise DeliveryError(
                f"required action outputs are missing for {phase}: " + ", ".join(missing_outputs)
            )
    return recorded_phases


def _read_record(root: Path, relative: str, schema: str) -> tuple[dict[str, Any], str]:
    """Read one current project record and return it with its file checksum."""

    path = root / relative
    _check_real_components(root, relative)
    if path.is_symlink() or not path.is_file():
        raise DeliveryError(f"required project record is missing: {relative}")
    try:
        value = read_json(path)
        validate_document(value, schema)
    except Exception as exc:
        raise DeliveryError(f"required project record is invalid: {relative}") from exc
    if not isinstance(value, dict):
        raise DeliveryError(f"required project record must be an object: {relative}")
    return value, sha256_file(path)


def _confirmation_binds_files(root: Path, files: Mapping[str, str], confirmation_type: str) -> bool:
    """Return whether a current confirmation names every exact input file."""

    confirmations = root / ".pixsembly" / "confirmations"
    if confirmations.is_symlink() or not confirmations.is_dir():
        return False
    for path in confirmations.glob("*.confirmation.json"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            record = read_json(path)
            validate_document(record, "confirmation-record.schema.json")
        except Exception:
            continue
        bound = record.get("files") if isinstance(record, Mapping) else None
        if (
            isinstance(record, Mapping)
            and record.get("status") == "confirmed"
            and record.get("confirmation_type") == confirmation_type
            and isinstance(bound, Mapping)
            and all(bound.get(relative) == checksum for relative, checksum in files.items())
        ):
            return True
    return False


def _confirmation_binds(root: Path, relative: str, checksum: str, confirmation_type: str) -> bool:
    """Backward-compatible single-file confirmation check."""

    return _confirmation_binds_files(root, {relative: checksum}, confirmation_type)


def _safe_verification_path(value: Any) -> str:
    """Return a project-relative path for stored verification evidence."""

    if not isinstance(value, str) or not value or "\\" in value:
        raise DeliveryError("verification evidence path is invalid")
    path = Path(value)
    if path.is_absolute() or "." in path.parts or ".." in path.parts:
        raise DeliveryError("verification evidence path is unsafe")
    normalized = path.as_posix()
    if not normalized.startswith(".pixsembly/verification/"):
        raise DeliveryError("verification evidence must stay under .pixsembly/verification")
    return normalized


def _verify_browser_execution(root: Path, execution: Mapping[str, Any], case: Mapping[str, Any], case_id: str) -> None:
    """Require observations produced by a real browser session."""

    required = {
        "actual_url",
        "visible",
        "focus",
        "console_errors",
        "browser_version",
        "viewport",
        "dpr",
        "runtime",
        "browser_id",
        "locator",
        "session_receipt",
    }
    if not required.issubset(execution):
        raise DeliveryError(f"browser evidence is missing execution observations: {case_id}")
    actual_url = execution.get("actual_url")
    expected_url = case.get("expected_url")
    if not isinstance(actual_url, str) or not actual_url or not isinstance(expected_url, str) or not _url_matches(actual_url, expected_url):
        raise DeliveryError(f"browser evidence URL does not match its case: {case_id}")
    visible = execution.get("visible")
    if not isinstance(visible, Mapping) or visible.get("checked") is not True:
        if case.get("expected_visible"):
            raise DeliveryError(f"browser evidence has no visible-content assertion: {case_id}")
    elif visible.get("value") is False:
        raise DeliveryError(f"browser evidence visible-content assertion failed: {case_id}")
    focus = execution.get("focus")
    if not isinstance(focus, str) or focus != case.get("expected_focus"):
        raise DeliveryError(f"browser evidence focus does not match its case: {case_id}")
    console_errors = execution.get("console_errors")
    if not isinstance(console_errors, list) or console_errors:
        raise DeliveryError(f"browser evidence contains console errors: {case_id}")
    browser_version = execution.get("browser_version")
    if not isinstance(browser_version, str) or not browser_version or browser_version == "unspecified":
        raise DeliveryError(f"browser evidence has no browser version: {case_id}")
    if execution.get("browser_id") != case.get("browser_id"):
        raise DeliveryError(f"browser evidence browser does not match its case: {case_id}")
    if execution.get("locator") != case.get("locator"):
        raise DeliveryError(f"browser evidence locator does not match its case: {case_id}")
    if "viewport_id" in case and execution.get("viewport_id") != case.get("viewport_id"):
        raise DeliveryError(f"browser evidence viewport does not match its case: {case_id}")
    if "fixture_id" in case and execution.get("fixture_id") != case.get("fixture_id"):
        raise DeliveryError(f"browser evidence fixture does not match its case: {case_id}")
    if execution.get("dpr") != case.get("dpr", 1):
        raise DeliveryError(f"browser evidence DPR does not match its case: {case_id}")
    if not isinstance(execution.get("runtime"), str) or not execution["runtime"]:
        raise DeliveryError(f"browser evidence has no isolated runtime record: {case_id}")
    session_receipt = execution.get("session_receipt")
    if (
        not isinstance(session_receipt, Mapping)
        or session_receipt.get("source") == "injected-runner"
        or session_receipt.get("test_only") is True
        or session_receipt.get("source") != "playwright-container"
        or not isinstance(session_receipt.get("session_id"), str)
        or not session_receipt.get("session_id")
        or not isinstance(session_receipt.get("receipt_sha256"), str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", session_receipt["receipt_sha256"])
        or not isinstance(session_receipt.get("driver_sha256"), str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", session_receipt["driver_sha256"])
        or not isinstance(session_receipt.get("image_digest"), str)
        or re.fullmatch(r"[^@\s]+@sha256:[0-9a-f]{64}", session_receipt["image_digest"]) is None
        or not isinstance(session_receipt.get("execution_id"), str)
        or not session_receipt.get("execution_id")
        or "/" in session_receipt["execution_id"]
        or "\\" in session_receipt["execution_id"]
        or not isinstance(session_receipt.get("action_spec_sha256"), str)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", session_receipt["action_spec_sha256"]) is None
        or not isinstance(session_receipt.get("run_id"), str)
        or re.fullmatch(r"run-[A-Za-z0-9-]+", session_receipt["run_id"]) is None
    ):
        raise DeliveryError(f"browser evidence has no isolated driver receipt: {case_id}")
    execution_id = session_receipt["execution_id"]
    try:
        execution_dir, _scratch, _project_copy = _execution_layout(root, execution_id)
    except Exception as exc:
        raise DeliveryError(f"browser evidence execution id is invalid: {case_id}") from exc
    execution_path = execution_dir / "execution.json"
    if execution_path.is_symlink() or not execution_path.is_file():
        raise DeliveryError(f"browser evidence execution record is missing: {case_id}")
    try:
        execution_record = read_json(execution_path)
        _validate_execution_claim(root, execution_record, execution_id)
        queue = read_json(root / ".pixsembly/actions/queue.json")
        _execution_dir, scratch, _project_copy = _execution_layout(root, execution_id)
        runtime = _executor_runtime_receipt(execution_record, scratch, execution_id, require_signed=True)
    except Exception as exc:
        raise DeliveryError(f"browser evidence execution context is invalid: {case_id}") from exc
    if (
        not isinstance(execution_record, Mapping)
        or execution_record.get("status") != "completed"
        or execution_record.get("action_spec_sha256") != session_receipt["action_spec_sha256"]
        or not isinstance(queue, list)
        or not any(
            isinstance(action, Mapping)
            and action.get("action_id") == execution_record.get("action_id")
            and action.get("kind") == "execute"
            and action.get("action_spec_sha256") == session_receipt["action_spec_sha256"]
            for action in queue
        )
    ):
        raise DeliveryError(f"browser evidence is not bound to a completed execute action: {case_id}")
    receipt_payload = dict(session_receipt)
    receipt_checksum = receipt_payload.pop("receipt_sha256", None)
    expected_receipt_checksum = "sha256:" + hashlib.sha256(canonical_json(receipt_payload)).hexdigest()
    if receipt_checksum != expected_receipt_checksum:
        raise DeliveryError(f"browser evidence driver receipt checksum is invalid: {case_id}")
    try:
        verify_browser_session_receipt(session_receipt)
    except ReceiptError as exc:
        raise DeliveryError(f"browser evidence driver receipt signature is invalid: {case_id}") from exc
    if session_receipt.get("case_id") != case_id:
        raise DeliveryError(f"browser evidence driver receipt is not bound to its case: {case_id}")
    if session_receipt.get("driver_sha256") != BUNDLED_BROWSER_DRIVER_SHA256:
        raise DeliveryError(f"browser evidence driver identity is not trusted: {case_id}")
    final_files = runtime.get("project_copy_files_after") if isinstance(runtime, Mapping) else None
    if not isinstance(final_files, Mapping) or not final_files:
        raise DeliveryError(f"browser evidence has no signed final project copy: {case_id}")
    expected_copy_sha = "sha256:" + hashlib.sha256(canonical_json(dict(final_files))).hexdigest()
    if session_receipt.get("project_copy_files_sha256") != expected_copy_sha:
        raise DeliveryError(f"browser evidence project copy is not bound to the executor receipt: {case_id}")
    policy = runtime.get("network_policy_receipt")
    if isinstance(policy, Mapping):
        for field in ("network_name", "network_instance_id"):
            if session_receipt.get(field) != policy.get(field):
                raise DeliveryError(f"browser evidence network binding is invalid: {case_id}")
    try:
        evidence_binding = verify_browser_evidence_binding(session_receipt)
    except ReceiptError as exc:
        raise DeliveryError(f"browser evidence driver receipt has no valid evidence binding: {case_id}") from exc
    if evidence_binding.get("case_id") != case_id:
        raise DeliveryError(f"browser evidence binding is not bound to its case: {case_id}")
    if evidence_binding.get("project_copy_files_sha256") != expected_copy_sha:
        raise DeliveryError(f"browser evidence binding is not bound to the final project copy: {case_id}")
    evidence_bindings = evidence_binding.get("evidence")
    if not isinstance(evidence_bindings, list) or not evidence_bindings:
        raise DeliveryError(f"browser evidence driver receipt has no evidence bindings: {case_id}")
    for item in evidence_bindings:
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str) or not isinstance(item.get("sha256"), str):
            raise DeliveryError(f"browser evidence driver receipt contains an invalid evidence binding: {case_id}")
        evidence_path = root / _safe_verification_path(item["path"])
        if evidence_path.is_symlink() or not evidence_path.is_file() or sha256_file(evidence_path) != item["sha256"]:
            raise DeliveryError(f"browser evidence driver receipt does not match its evidence file: {case_id}")
        if item["path"].endswith(".binding.json"):
            try:
                binding_record = read_json(evidence_path)
            except Exception as exc:
                raise DeliveryError(f"browser evidence binding record is not valid JSON: {case_id}") from exc
            if (
                not isinstance(binding_record, Mapping)
                or binding_record.get("binding_type") != "browser_evidence"
                or binding_record.get("case_id") != case_id
            ):
                raise DeliveryError(f"browser evidence binding record is not bound to its case: {case_id}")


def _design_reference_path(root: Path, design: Mapping[str, Any], case: Mapping[str, Any], screenshot: Mapping[str, Any]) -> tuple[str, str]:
    """Resolve a visual case's design reference and verify its checksum."""

    reference_id = screenshot.get("design_reference") or case.get("design_reference")
    design_path = screenshot.get("design_path") or case.get("design_path")
    prototypes = design.get("prototypes", [])
    if not isinstance(prototypes, list):
        raise DeliveryError("design prototypes are invalid")
    selected: Mapping[str, Any] | None = None
    for reference in prototypes:
        if not isinstance(reference, Mapping):
            continue
        identifiers = {reference.get("id"), reference.get("prototype_id"), reference.get("page_id"), reference.get("path")}
        if reference_id in identifiers or design_path == reference.get("path"):
            selected = reference
            break
    if selected is None:
        raise DeliveryError(f"visual case has no design prototype: {reference_id}")
    expected_path = selected.get("path")
    expected_sha = selected.get("sha256")
    if not isinstance(expected_path, str) or not isinstance(expected_sha, str):
        raise DeliveryError("design prototype reference is incomplete")
    if design_path != expected_path or screenshot.get("design_sha256") != expected_sha:
        raise DeliveryError("visual evidence is not bound to the current design prototype")
    _check_real_components(root, expected_path)
    path = root / expected_path
    if path.is_symlink() or not path.is_file() or sha256_file(path) != expected_sha:
        raise DeliveryError(f"design prototype changed: {expected_path}")
    return expected_path, expected_sha


def _verify_visual_evidence(
    root: Path,
    design: Mapping[str, Any],
    case: Mapping[str, Any],
    screenshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare a browser screenshot with the confirmed design prototype."""

    case_id = str(case.get("case_id"))
    screenshot_path_value = screenshot.get("path")
    screenshot_path = root / _safe_verification_path(screenshot_path_value)
    design_path_value, design_sha = _design_reference_path(root, design, case, screenshot)
    dimensions = screenshot.get("dimensions")
    if not isinstance(dimensions, Mapping) or not isinstance(dimensions.get("width"), int) or not isinstance(dimensions.get("height"), int):
        raise DeliveryError(f"visual evidence has no screenshot dimensions: {case_id}")
    if screenshot.get("dpr") != case.get("dpr", 1):
        raise DeliveryError(f"visual evidence DPR does not match its case: {case_id}")
    compare = screenshot.get("compare")
    expected_compare = case.get("visual_compare", {})
    if not isinstance(compare, Mapping) or not isinstance(expected_compare, Mapping):
        raise DeliveryError(f"visual evidence has no comparison parameters: {case_id}")
    # The screenshot is untrusted evidence.  Its thresholds and ignored
    # regions must be exactly the values regenerated from the current
    # criteria file, otherwise a submitter could widen the tolerance in the
    # evidence itself and still keep criteria_sha256 unchanged.
    if canonical_json(dict(compare)) != canonical_json(dict(expected_compare)):
        raise DeliveryError(f"visual evidence comparison parameters do not match current criteria: {case_id}")
    threshold = expected_compare.get("threshold", 3)
    allowed_ratio = expected_compare.get("allowed_ratio", 0.0)
    ignore_regions = expected_compare.get("ignore_regions", [])
    hard_regions = expected_compare.get("hard_regions", [])
    diff_path_value = screenshot.get("diff_path")
    if not isinstance(diff_path_value, str):
        raise DeliveryError(f"visual evidence has no difference image path: {case_id}")
    diff_relative = _safe_verification_path(diff_path_value)
    diff_path = root / diff_relative
    _check_real_components(root, diff_relative)
    try:
        result = compare_images(
            root / design_path_value,
            screenshot_path,
            threshold=threshold,
            allowed_ratio=allowed_ratio,
            ignore_regions=ignore_regions if isinstance(ignore_regions, list) else [],
            hard_regions=hard_regions if isinstance(hard_regions, list) else [],
            diff_path=diff_path,
            environment={"dpr": screenshot.get("dpr")},
            expected_environment={"dpr": case.get("dpr", 1)},
            design_version=str(design.get("design_version")),
        )
    except (OSError, TypeError, ValueError) as exc:
        raise DeliveryError(f"visual comparison could not run: {case_id}") from exc
    if result.get("status") != "passed":
        raise DeliveryError(f"visual comparison did not pass: {case_id}")
    if dimensions.get("width") != result.get("width") or dimensions.get("height") != result.get("height"):
        raise DeliveryError(f"visual screenshot dimensions are incorrect: {case_id}")
    if diff_path.is_symlink() or not diff_path.is_file():
        raise DeliveryError(f"visual comparison did not produce a difference image: {case_id}")
    return {
        "design_path": design_path_value,
        "design_sha256": design_sha,
        "screenshot_path": screenshot_path_value,
        "diff_path": diff_relative,
        "comparison": result,
    }


def _verify_scene_renderer_performance(
    result: Mapping[str, Any],
    case: Mapping[str, Any],
) -> None:
    """Recheck complex-page performance against the current signed receipt."""

    if case.get("check_kind") != "performance" or not isinstance(case.get("scene_id"), str):
        return
    case_id = str(result.get("case_id"))
    observation = result.get("performance_observation")
    if not isinstance(observation, Mapping):
        raise DeliveryError(f"performance result has no scene observation: {case_id}")
    for field in ("scene_id", "scene_input_sha256"):
        if result.get(field) != case.get(field) or observation.get(field) != case.get(field):
            raise DeliveryError(f"performance scene binding does not match its case: {case_id}")
    for field in ("execution_id", "run_id"):
        if observation.get(field) != result.get(field):
            raise DeliveryError(f"performance scene {field} is not bound to its run: {case_id}")
    expected_payload = case.get("scene_payload_sha256")
    if expected_payload is not None and observation.get("scene_payload_sha256") != expected_payload:
        raise DeliveryError(f"performance scene payload does not match its case: {case_id}")
    expected_renderer_payload = case.get("renderer_payload_sha256")
    if expected_renderer_payload is not None and observation.get("renderer_payload_sha256") != expected_renderer_payload:
        raise DeliveryError(f"performance renderer payload does not match its case: {case_id}")
    expected_receipt_payload = case.get("receipt_payload_sha256")
    if expected_receipt_payload is not None and observation.get("receipt_payload_sha256") != expected_receipt_payload:
        raise DeliveryError(f"performance receipt payload does not match its case: {case_id}")
    receipt = observation.get("renderer_receipt")
    if not isinstance(receipt, Mapping):
        raise DeliveryError(f"performance result has no renderer receipt: {case_id}")
    expected = {
        "scene_id": case.get("scene_id"),
        "scene_input_sha256": case.get("scene_input_sha256"),
        "execution_id": result.get("execution_id"),
        "run_id": result.get("run_id"),
    }
    if expected_payload is not None:
        if receipt.get("scene_payload_sha256") is not None:
            expected["scene_payload_sha256"] = expected_payload
        else:
            expected["payload_sha256"] = expected_payload
    if expected_renderer_payload is not None:
        expected["renderer_payload_sha256"] = expected_renderer_payload
    if expected_receipt_payload is not None:
        expected["receipt_payload_sha256"] = expected_receipt_payload
    session_receipt = result.get("session_receipt")
    if not isinstance(session_receipt, Mapping):
        execution = result.get("execution")
        session_receipt = execution.get("session_receipt") if isinstance(execution, Mapping) else None
    production_browser = isinstance(session_receipt, Mapping) and session_receipt.get("source") == "playwright-container"
    if receipt.get("source") == "pixsembly-scene-renderer":
        try:
            verify_scene_renderer_receipt(receipt, expected=expected, response=response)
        except ReceiptError as exc:
            raise DeliveryError(f"performance scene renderer receipt is not trusted: {case_id}") from exc
    elif not (receipt.get("source") == "injected-scene-renderer" and receipt.get("test_only") is True and not production_browser):
        raise DeliveryError(f"performance scene renderer receipt is not production-bound: {case_id}")
    metrics = receipt.get("metrics")
    actual = observation.get("actual")
    if not isinstance(metrics, Mapping) or not isinstance(actual, Mapping):
        raise DeliveryError(f"performance scene metrics are incomplete: {case_id}")
    for field in ("fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"):
        if field not in metrics or field not in actual:
            raise DeliveryError(f"performance scene metric is missing: {case_id}")
        if not isinstance(metrics[field], (int, float)) or isinstance(metrics[field], bool) or float(metrics[field]) != float(actual[field]):
            raise DeliveryError(f"performance scene metric does not match its receipt: {case_id}")
    for field in ("scene_payload_sha256", "renderer_payload_sha256", "receipt_payload_sha256"):
        if field in receipt and field in observation and receipt.get(field) != observation.get(field):
            raise DeliveryError(f"performance scene {field} does not match its receipt: {case_id}")


def _verify_scene_renderer_binding(
    root: Path,
    artifact: Mapping[str, Any],
    result: Mapping[str, Any],
    case: Mapping[str, Any],
    scene_items: list[Mapping[str, Any]],
) -> None:
    """Revalidate the renderer response without treating it as browser evidence."""

    case_id = str(result.get("case_id"))
    if artifact.get("schema_version") != "1.0" or artifact.get("binding_type") != "scene_renderer":
        raise DeliveryError(f"scene renderer evidence binding is invalid: {case_id}")
    if (
        artifact.get("case_id") != case_id
        or artifact.get("status") != result.get("status")
        or artifact.get("scene_id") != case.get("scene_id")
    ):
        raise DeliveryError(f"scene renderer evidence binding does not match its result: {case_id}")
    for field in ("criteria_sha256", "complex_input_sha256"):
        expected = case.get(field)
        if expected is not None and artifact.get(field) != expected:
            raise DeliveryError(f"scene renderer evidence binding does not match {field}: {case_id}")
    for field in ("execution_id", "run_id"):
        if artifact.get(field) != result.get(field):
            raise DeliveryError(f"scene renderer evidence binding does not match {field}: {case_id}")

    renderer_response = result.get("renderer_response")
    request_ref = artifact.get("request")
    response_ref = artifact.get("response")
    if not isinstance(renderer_response, Mapping) or not isinstance(request_ref, Mapping) or not isinstance(response_ref, Mapping):
        raise DeliveryError(f"scene renderer evidence binding is incomplete: {case_id}")
    if request_ref.get("request_id") != renderer_response.get("request_id"):
        raise DeliveryError(f"scene renderer request ID is not bound to its result: {case_id}")
    if request_ref.get("sha256") != renderer_response.get("request_sha256"):
        raise DeliveryError(f"scene renderer request checksum is not bound to its result: {case_id}")
    if response_ref.get("sha256") != renderer_response.get("response_sha256"):
        raise DeliveryError(f"scene renderer response checksum is not bound to its result: {case_id}")
    request_path = request_ref.get("path")
    if (
        not isinstance(request_path, str)
        or Path(request_path).is_absolute()
        or ".." in Path(request_path).parts
        or "." in Path(request_path).parts
        or "\\" in request_path
        or not request_path.startswith(".pixsembly/scene-renders/requests/")
    ):
        raise DeliveryError(f"scene renderer request path is unsafe: {case_id}")
    request_file = root / request_path
    _check_real_components(root, request_path)
    if request_file.is_symlink() or not request_file.is_file() or sha256_file(request_file) != request_ref.get("sha256"):
        raise DeliveryError(f"scene renderer request file is missing or changed: {case_id}")
    try:
        request = read_json(request_file)
        validate_document(request, "scene-render-request.schema.json")
    except Exception as exc:
        raise DeliveryError(f"scene renderer request is invalid: {case_id}") from exc
    if not isinstance(request, Mapping) or request.get("request_id") != request_ref.get("request_id"):
        raise DeliveryError(f"scene renderer request does not match its binding: {case_id}")
    if request.get("case_id") != case_id or request.get("execution_id") != result.get("execution_id") or request.get("run_id") != result.get("run_id"):
        raise DeliveryError(f"scene renderer request identity does not match its case: {case_id}")
    if request.get("scene_id") != case.get("scene_id"):
        raise DeliveryError(f"scene renderer request scene does not match its case: {case_id}")
    request_input = request.get("input")
    current_scene_steps = [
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
    current_samples = [
        {"sample_point": step.get("sample_point"), "at_ms": step.get("at_ms", 0)}
        for step in current_scene_steps
        if step.get("action") == "scene_seek" and isinstance(step.get("sample_point"), str)
    ]
    current_failure = None
    if isinstance(case.get("failure_path"), str):
        declared_failure = case.get("failure_contract")
        injection = declared_failure.get("injection") if isinstance(declared_failure, Mapping) else None
        parameters = injection.get("parameters", {}) if isinstance(injection, Mapping) else {}
        current_failure = {
            "kind": case["failure_path"],
            "parameters": dict(parameters) if isinstance(parameters, Mapping) else {},
            "expected_state": declared_failure.get("expected_state") if isinstance(declared_failure, Mapping) else None,
        }
    requires_target_binding = isinstance(request_input, Mapping) and any(
        isinstance(request_input.get(field), str)
        for field in (
            "complex_input_sha256",
            "frontend_artifact_sha256",
            "frontend_artifact_manifest_sha256",
            "criteria_sha256",
        )
    )
    if requires_target_binding and (
        not isinstance(request_input, Mapping)
        or request_input.get("target_summary_sha256") != target_action_summary_sha256(
            current_scene_steps,
            current_samples,
            current_failure,
        )
    ):
        raise DeliveryError(f"scene renderer target actions are not bound to the current case: {case_id}")
    has_new_input_binding = isinstance(request_input, Mapping) and any(
        isinstance(request_input.get(field), str)
        for field in ("complex_input_sha256", "frontend_artifact_sha256", "frontend_artifact_manifest_sha256", "criteria_sha256")
    )
    if has_new_input_binding or isinstance(artifact.get("input_binding"), Mapping):
        try:
            validate_scene_run_binding(
                artifact,
                production=renderer_response.get("production_verified") is True,
            )
            from .scene_execution import verify_scene_evidence

            verify_scene_evidence(root, artifact.get("input_binding", {}), artifact)
        except SceneExecutionError as exc:
            raise DeliveryError(f"scene renderer evidence binding schema is invalid: {case_id}") from exc
        if not isinstance(artifact.get("input_binding"), Mapping) or not isinstance(request_input, Mapping):
            raise DeliveryError(f"scene renderer input binding is incomplete: {case_id}")
        for field in (
            "criteria_sha256",
            "complex_input_sha256",
            "scene_input_sha256",
            "scene_payload_sha256",
            "renderer_payload_sha256",
            "frontend_artifact_sha256",
            "frontend_artifact_manifest_sha256",
            "renderer_registration_sha256",
        ):
            if artifact["input_binding"].get(field) != request_input.get(field):
                raise DeliveryError(f"scene renderer input binding does not match request {field}: {case_id}")
        try:
            current_pages = read_json(root / ".pixsembly/scope/pages.json")
            current_design = read_json(root / ".pixsembly/design/version.json")
            current_assets = read_json(root / ".pixsembly/assets/registry.json")
            recomputed = build_run_input_binding(
                root,
                pages=current_pages,
                design=current_design,
                assets=current_assets,
                case=case,
                payload={
                    "page_id": request_input.get("page_id"),
                    "scene": request_input.get("scene"),
                    "assets": request_input.get("assets"),
                    "scene_input_sha256": request_input.get("scene_input_sha256"),
                    "scene_payload_sha256": request_input.get("scene_payload_sha256"),
                    "renderer_payload_sha256": request_input.get("renderer_payload_sha256"),
                },
            ).values
        except Exception as exc:
            raise DeliveryError(f"scene renderer input binding cannot be recomputed: {case_id}") from exc
        for field in (
            "criteria_sha256",
            "complex_input_sha256",
            "scene_input_sha256",
            "scene_payload_sha256",
            "renderer_payload_sha256",
            "frontend_artifact_sha256",
            "renderer_registration_sha256",
        ):
            if artifact["input_binding"].get(field) != recomputed.get(field):
                raise DeliveryError(f"scene renderer input binding is stale: {field}: {case_id}")
        declared_build_manifest = artifact["input_binding"].get("frontend_artifact_manifest")
        recomputed_build_manifest = recomputed.get("frontend_artifact_manifest")
        if declared_build_manifest is not None:
            if not isinstance(declared_build_manifest, Mapping) or not isinstance(recomputed_build_manifest, Mapping):
                raise DeliveryError(f"scene renderer build artifact manifest is incomplete: {case_id}")
            try:
                verify_artifact_manifest(root, declared_build_manifest)
                verify_artifact_manifest(root, recomputed_build_manifest)
            except BuildArtifactError as exc:
                raise DeliveryError(f"scene renderer build artifact manifest is invalid: {case_id}") from exc
            if canonical_json(dict(declared_build_manifest)) != canonical_json(dict(recomputed_build_manifest)):
                raise DeliveryError(f"scene renderer build artifact manifest is stale: {case_id}")
            if artifact["input_binding"].get("frontend_artifact_manifest_sha256") != declared_build_manifest.get("manifest_sha256"):
                raise DeliveryError(f"scene renderer build artifact manifest digest is not bound: {case_id}")
    browser_ref = artifact.get("browser")
    if isinstance(artifact.get("input_binding"), Mapping) and renderer_response.get("production_verified") is True and not isinstance(browser_ref, Mapping):
        raise DeliveryError(f"production scene renderer evidence has no browser combination reference: {case_id}")
    if isinstance(artifact.get("input_binding"), Mapping) and renderer_response.get("production_verified") is True:
        attempt_ref = artifact.get("attempt_ledger")
        if not isinstance(attempt_ref, Mapping) or not isinstance(attempt_ref.get("path"), str) or not isinstance(attempt_ref.get("sha256"), str):
            raise DeliveryError(f"production scene renderer evidence has no attempt ledger: {case_id}")
        attempt_path = Path(attempt_ref["path"])
        if attempt_path.is_absolute() or ".." in attempt_path.parts or "\\" in attempt_ref["path"] or not attempt_ref["path"].startswith(".pixsembly/scene-renders/attempts/"):
            raise DeliveryError(f"scene renderer attempt ledger path is unsafe: {case_id}")
        _check_real_components(root, attempt_ref["path"])
        attempt_file = root / attempt_path
        if attempt_file.is_symlink() or not attempt_file.is_file() or sha256_file(attempt_file) != attempt_ref["sha256"]:
            raise DeliveryError(f"scene renderer attempt ledger changed: {case_id}")
        try:
            attempt_record = read_json(attempt_file)
            validate_document(attempt_record, "scene-run-attempt.schema.json")
        except Exception as exc:
            raise DeliveryError(f"scene renderer attempt ledger is invalid: {case_id}") from exc
        if not isinstance(attempt_record, Mapping) or any(
            attempt_record.get(field) != expected
            for field, expected in (
                ("request_id", request.get("request_id")),
                ("request_sha256", request_ref.get("sha256")),
                ("execution_id", request.get("execution_id")),
                ("run_id", request.get("run_id")),
            )
        ):
            raise DeliveryError(f"scene renderer attempt ledger is not bound: {case_id}")
        attempt_events: list[Mapping[str, Any]] = []
        attempt_prefix = f"{request.get('request_id')}.{request.get('attempt', 1)}."
        for event_file in sorted((root / ".pixsembly/scene-renders/attempts").glob(attempt_prefix + "*.json")):
            if event_file.is_symlink() or not event_file.is_file():
                raise DeliveryError(f"scene renderer attempt ledger contains an unsafe event: {case_id}")
            try:
                event_value = read_json(event_file)
                validate_document(event_value, "scene-run-attempt.schema.json")
            except Exception as exc:
                raise DeliveryError(f"scene renderer attempt ledger is invalid: {case_id}") from exc
            if not isinstance(event_value, Mapping) or any(
                event_value.get(field) != expected
                for field, expected in (
                    ("request_id", request.get("request_id")),
                    ("request_sha256", request_ref.get("sha256")),
                    ("execution_id", request.get("execution_id")),
                    ("run_id", request.get("run_id")),
                )
            ):
                raise DeliveryError(f"scene renderer attempt ledger event is not bound: {case_id}")
            attempt_events.append(event_value)
        if not attempt_events or canonical_json(attempt_events[-1]) != canonical_json(attempt_record):
            raise DeliveryError(f"scene renderer attempt binding is not the final event: {case_id}")
        try:
            from .scene_execution import SceneRunAttemptLedger

            chained_events = SceneRunAttemptLedger(root).events(
                str(request.get("request_id")),
                int(request.get("attempt", 1)),
            )
        except Exception as exc:
            raise DeliveryError(f"scene renderer attempt event chain is invalid: {case_id}") from exc
        if canonical_json(chained_events) != canonical_json(attempt_events):
            raise DeliveryError(f"scene renderer attempt event chain changed: {case_id}")
        phases = [str(item.get("phase")) for item in attempt_events]
        if any(phase in {"cancel_requested", "cancelled", "late_response"} for phase in phases):
            raise DeliveryError(f"scene renderer attempt was cancelled or arrived late: {case_id}")
        expected_terminal = "published" if result.get("status") == "passed" else "verified"
        if phases[-1] != expected_terminal or phases.count(expected_terminal) != 1:
            raise DeliveryError(f"scene renderer attempt terminal event is invalid: {case_id}")
    if isinstance(browser_ref, Mapping):
        browser_path = browser_ref.get("path")
        browser_sha = browser_ref.get("sha256")
        if not isinstance(browser_path, str) or not isinstance(browser_sha, str):
            raise DeliveryError(f"scene renderer browser binding is incomplete: {case_id}")
        browser_relative = _safe_verification_path(browser_path)
        _check_real_components(root, browser_relative)
        browser_file = root / browser_relative
        if browser_file.is_symlink() or not browser_file.is_file() or sha256_file(browser_file) != browser_sha:
            raise DeliveryError(f"scene renderer browser binding is missing or changed: {case_id}")
        try:
            browser_binding = read_json(browser_file)
        except Exception as exc:
            raise DeliveryError(f"scene renderer browser binding is invalid: {case_id}") from exc
        if not isinstance(browser_binding, Mapping):
            raise DeliveryError(f"scene renderer browser binding is not an object: {case_id}")
        if browser_binding.get("scene_request_sha256") != request_ref.get("sha256"):
            raise DeliveryError(f"browser and scene request checksums differ: {case_id}")
        if isinstance(artifact.get("input_binding"), Mapping) and browser_binding.get("scene_input_binding") != artifact.get("input_binding"):
            raise DeliveryError(f"browser and scene input bindings differ: {case_id}")
        if isinstance(artifact.get("input_binding"), Mapping):
            browser_execution = browser_binding.get("execution")
            browser_source = browser_execution.get("session_receipt", {}).get("source") if isinstance(browser_execution, Mapping) and isinstance(browser_execution.get("session_receipt"), Mapping) else None
            resource_entries = [
                item for item in browser_binding.get("evidence", [])
                if isinstance(item, Mapping) and item.get("kind") == "resource_closure"
            ]
            if browser_source == "playwright-container" and len(resource_entries) != 1:
                raise DeliveryError(f"browser resource closure is missing: {case_id}")
            if resource_entries and not isinstance(resource_entries[0].get("resource_closure_sha256"), str):
                raise DeliveryError(f"browser resource closure is invalid: {case_id}")
            if browser_source == "playwright-container":
                declared_build_manifest = artifact["input_binding"].get("frontend_artifact_manifest")
                declared_files = (
                    declared_build_manifest.get("files")
                    if isinstance(declared_build_manifest, Mapping)
                    else artifact["input_binding"].get("frontend_artifact")
                )
                resources = resource_entries[0].get("resources") if resource_entries else None
                if not isinstance(declared_files, list) or not isinstance(resources, list):
                    raise DeliveryError(f"browser resource comparison inputs are incomplete: {case_id}")
                try:
                    actual_url = browser_execution.get("actual_url") if isinstance(browser_execution, Mapping) else None
                    parsed_actual_url = urlsplit(actual_url) if isinstance(actual_url, str) else None
                    allowed_origins = (
                        [f"{parsed_actual_url.scheme}://{parsed_actual_url.netloc}"]
                        if parsed_actual_url is not None and parsed_actual_url.scheme and parsed_actual_url.netloc
                        else []
                    )
                    if isinstance(declared_build_manifest, Mapping):
                        compare_build_to_browser(
                            declared_build_manifest,
                            resources,
                            allowed_origins=allowed_origins,
                            require_allowed_origin=True,
                        )
                    else:
                        compare_resource_manifests(
                            declared_files,
                            resources,
                            allowed_origins=allowed_origins,
                            require_allowed_origin=True,
                        )
                except (ResourceManifestError, BuildArtifactError) as exc:
                    raise DeliveryError(f"browser resource manifest does not match the frontend: {case_id}") from exc

    scene_evidence = {
        (item.get("path"), item.get("sha256"))
        for item in scene_items
        if isinstance(item.get("path"), str) and isinstance(item.get("sha256"), str)
    }
    expected_scene_evidence: set[tuple[Any, Any]] = set()
    response_path = response_ref.get("path")
    if not isinstance(response_path, str):
        raise DeliveryError(f"scene renderer response path is missing: {case_id}")
    response_relative = _safe_verification_path(response_path)
    _check_real_components(root, response_relative)
    response_file = root / response_relative
    if response_file.is_symlink() or not response_file.is_file() or sha256_file(response_file) != response_ref.get("sha256"):
        raise DeliveryError(f"scene renderer response file is missing or changed: {case_id}")
    expected_scene_evidence.add((response_relative, response_ref.get("sha256")))
    try:
        response = read_json(response_file)
    except Exception as exc:
        raise DeliveryError(f"scene renderer response is invalid: {case_id}") from exc
    if not isinstance(response, Mapping):
        raise DeliveryError(f"scene renderer response is not an object: {case_id}")
    if response.get("request_id") != request.get("request_id") or response.get("status") != artifact.get("renderer_status"):
        raise DeliveryError(f"scene renderer response does not match its binding: {case_id}")
    try:
        validate_external_renderer_response(
            response,
            request,
            require_signed_receipt=response.get("status") == "passed",
        )
    except Exception as exc:
        raise DeliveryError(f"scene renderer response failed revalidation: {case_id}") from exc
    if isinstance(artifact.get("input_binding"), Mapping):
        execution_receipt = response.get("execution_receipt")
        registration_sha256 = request.get("renderer", {}).get("registration_sha256")
        if not isinstance(execution_receipt, Mapping) or not isinstance(registration_sha256, str):
            raise DeliveryError(f"scene renderer independent execution receipt is missing: {case_id}")
        try:
            execution_runtime = verify_scene_execution_receipt(
                execution_receipt,
                expected={
                    "execution_id": request.get("execution_id"),
                    "request_id": request.get("request_id"),
                    "run_id": request.get("run_id"),
                    "case_id": request.get("case_id"),
                    "request_sha256": request_ref.get("sha256"),
                    "renderer_registration_sha256": registration_sha256,
                    "runtime_sha256": request.get("renderer", {}).get("runtime_sha256"),
                    "entrypoint": request.get("renderer", {}).get("entrypoint"),
                },
            )
        except ReceiptError as exc:
            raise DeliveryError(f"scene renderer independent execution receipt is not trusted: {case_id}") from exc
        declared_dependencies = [
            {
                "path": request.get("renderer", {}).get("entrypoint"),
                "sha256": request.get("renderer", {}).get("runtime_sha256"),
                "role": "entrypoint",
            },
            *(
                list(request.get("renderer", {}).get("runtime_dependencies", []))
                if isinstance(request.get("renderer", {}).get("runtime_dependencies", []), list)
                else []
            ),
        ]
        actual_dependencies = execution_runtime.get("actual_dependencies") if isinstance(execution_runtime, Mapping) else None
        if not isinstance(actual_dependencies, list):
            raise DeliveryError(f"scene renderer independent execution has no actual dependency list: {case_id}")
        project_dependency = lambda item: {
            key: item.get(key)
            for key in ("path", "sha256", "role")
        }
        actual_projection = [project_dependency(item) for item in actual_dependencies if isinstance(item, Mapping)]
        declared_projection = [project_dependency(item) for item in declared_dependencies if isinstance(item, Mapping)]
        if canonical_json(sorted(actual_projection, key=lambda item: (str(item.get("path")), str(item.get("role"))))) != canonical_json(
            sorted(declared_projection, key=lambda item: (str(item.get("path")), str(item.get("role"))))
        ):
            raise DeliveryError(f"scene renderer actual dependencies do not match its registration: {case_id}")
        for dependency in actual_dependencies:
            if not isinstance(dependency, Mapping) or not isinstance(dependency.get("path"), str):
                raise DeliveryError(f"scene renderer actual dependency is invalid: {case_id}")
            dependency_path = Path(dependency["path"])
            if dependency_path.is_absolute() or ".." in dependency_path.parts or "." in dependency_path.parts or "\\" in dependency["path"]:
                raise DeliveryError(f"scene renderer actual dependency path is unsafe: {case_id}")
            _check_real_components(root, dependency["path"])
            dependency_file = root / dependency_path
            if dependency_file.is_symlink() or not dependency_file.is_file() or sha256_file(dependency_file) != dependency.get("sha256"):
                raise DeliveryError(f"scene renderer actual dependency bytes changed: {case_id}")
            if dependency.get("size") is not None and dependency_file.stat().st_size != dependency.get("size"):
                raise DeliveryError(f"scene renderer actual dependency size changed: {case_id}")
        if artifact.get("execution_receipt") != dict(execution_receipt):
            raise DeliveryError(f"scene renderer independent execution receipt is not bound: {case_id}")
    bound_outputs = artifact.get("outputs")
    if not isinstance(bound_outputs, list) or len(bound_outputs) != len(response.get("outputs", [])):
        raise DeliveryError(f"scene renderer output binding is incomplete: {case_id}")
    used_output_refs: set[int] = set()
    for output in response.get("outputs", []):
        if not isinstance(output, Mapping):
            raise DeliveryError(f"scene renderer output metadata is invalid: {case_id}")
        output_ref = None
        output_ref_index = None
        for index, item in enumerate(bound_outputs):
            if index in used_output_refs or not isinstance(item, Mapping):
                continue
            if item.get("sha256") != output.get("sha256") or item.get("role") != output.get("kind", "output"):
                continue
            if output.get("source_action_sequence") is not None and item.get("source_action_sequence") != output.get("source_action_sequence"):
                continue
            output_ref = item
            output_ref_index = index
            break
        if not isinstance(output_ref, Mapping):
            raise DeliveryError(f"scene renderer output is not bound: {case_id}")
        if output_ref_index is not None:
            used_output_refs.add(output_ref_index)
        output_path = output_ref.get("path")
        if not isinstance(output_path, str):
            raise DeliveryError(f"scene renderer output path is missing: {case_id}")
        output_relative = _safe_verification_path(output_path)
        _check_real_components(root, output_relative)
        output_file = root / output_relative
        if output_file.is_symlink() or not output_file.is_file() or sha256_file(output_file) != output.get("sha256"):
            raise DeliveryError(f"scene renderer output file is missing or changed: {case_id}")
        expected_scene_evidence.add((output_relative, output.get("sha256")))
    if scene_evidence != expected_scene_evidence:
        raise DeliveryError(f"scene renderer evidence files do not match its binding: {case_id}")
    if artifact.get("actions") != response.get("actions"):
        raise DeliveryError(f"scene renderer actions do not match its response: {case_id}")
    result_performance = result.get("performance_observation")
    binding_performance = artifact.get("performance_observation")
    if isinstance(result_performance, Mapping):
        if not isinstance(binding_performance, Mapping) or canonical_json(binding_performance) != canonical_json(result_performance):
            raise DeliveryError(f"scene renderer performance observation is not bound: {case_id}")
    elif binding_performance is not None:
        raise DeliveryError(f"scene renderer performance observation is unexpected: {case_id}")
    if response.get("status") == "passed":
        receipt = response.get("receipt")
        if not isinstance(receipt, Mapping):
            raise DeliveryError(f"scene renderer response has no receipt: {case_id}")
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
            raise DeliveryError(f"scene renderer receipt is not trusted: {case_id}") from exc
        if isinstance(artifact.get("input_binding"), Mapping):
            request_sha256 = "sha256:" + hashlib.sha256(canonical_json(dict(request)) + b"\n").hexdigest()
            if receipt.get("request_id") != request.get("request_id") or receipt.get("request_sha256") != request_sha256:
                raise DeliveryError(f"scene renderer receipt is not bound to request bytes: {case_id}")
            declared_dependencies = request.get("renderer", {}).get("runtime_dependencies", [])
            observed_dependencies = receipt.get("runtime_dependencies")
            if not isinstance(observed_dependencies, list) or canonical_json(observed_dependencies) != canonical_json(declared_dependencies):
                raise DeliveryError(f"scene renderer dependencies are not bound to its request: {case_id}")
        if artifact.get("receipt") != dict(receipt):
            raise DeliveryError(f"scene renderer receipt does not match its binding: {case_id}")


def _verify_renderer_admission_record(
    root: Path,
    result: Mapping[str, Any],
    case: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Load the current admission report for a complex-scene case.

    The report is an additional production gate.  Renderer response metadata
    can explain a run, but it cannot replace a current admission calculation.
    """

    if (
        case.get("render_mode", case.get("scene_render_mode")) not in {"webgl_3d", "mixed"}
        and case.get("scene_id") is None
        and not isinstance(result.get("renderer_response"), Mapping)
    ):
        return None
    case_id = result.get("case_id")
    if not isinstance(case_id, str) or not case_id:
        raise DeliveryError("renderer admission case_id is missing")
    reference = result.get("renderer_admission")
    if isinstance(reference, Mapping):
        relative = reference.get("path")
        expected_sha = reference.get("sha256")
    else:
        relative = f".pixsembly/verification/admission/{case_id}.json"
        expected_sha = None
    if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts or "." in Path(relative).parts or "\\" in relative:
        raise DeliveryError(f"renderer admission report path is unsafe: {relative}")
    _check_real_components(root, relative)
    path = Path(root) / relative
    if path.is_symlink() or not path.is_file():
        return None
    if expected_sha is not None and sha256_file(path) != expected_sha:
        raise DeliveryError(f"renderer admission report changed: {relative}")
    try:
        report = read_json(path)
        validate_document(report, "renderer-admission.schema.json")
    except Exception as exc:
        raise DeliveryError(f"renderer admission report is invalid: {relative}") from exc
    if not isinstance(report, Mapping):
        raise DeliveryError("renderer admission report is not an object")
    for field in ("execution_id", "run_id", "case_id"):
        if field in result and report.get(field) != result.get(field):
            raise DeliveryError(f"renderer admission report does not match {field}: {case_id}")
        if field in case and field == "case_id" and report.get(field) != case.get(field):
            raise DeliveryError(f"renderer admission report does not match case_id: {case_id}")
    package_path = report.get("evidence_package_path")
    package_digest = report.get("evidence_package_sha256")
    if not isinstance(package_path, str) or not Path(package_path).is_absolute():
        return None
    try:
        package = load_evidence_package(
            Path(package_path),
            execution_id=str(result.get("execution_id")),
            run_id=str(result.get("run_id")),
        )
        if package_digest != package.get("manifest_sha256"):
            raise DeliveryError("renderer admission evidence package digest does not match")
        package_root = Path(package_path).resolve()
        package_files = {item.get("path"): item for item in package.get("files", []) if isinstance(item, Mapping)}
        from .renderer_admission import evaluate_renderer_admission

        def package_json(relative: str) -> Any:
            item = package_files.get(relative)
            if not isinstance(item, Mapping):
                raise DeliveryError(f"renderer admission package file is missing: {relative}")
            return read_json(package_root / relative)

        request = package_json("request.json")
        registration = package_json("registration.json")
        response = package_json("renderer-response.json")
        execution_receipt = package_json("execution-receipt.json")
        build_manifest = package_json("build-artifact-manifest.json")
        browser_resources = package_json("browser-resources.json")
        browser_session = package_json("browser-session-receipt.json")
        gpu_capabilities = package_json("gpu-capabilities.json")
        network_policy = request.get("network_policy")
        declared_allowed_origins = network_policy.get("allowed_origins") if isinstance(network_policy, Mapping) else None
        if isinstance(declared_allowed_origins, list):
            allowed_origins = list(declared_allowed_origins)
        elif report.get("test_only") is True:
            # Keep legacy test fixtures readable without allowing observed
            # origins to define a production policy.
            allowed_origins = sorted({
                f"{parsed.scheme}://{parsed.netloc}"
                for item in browser_resources
                if isinstance(item, Mapping)
                for parsed in [urlsplit(str(item.get("url", "")))]
                if parsed.scheme and parsed.netloc
            })
        else:
            allowed_origins = []
        runtime_root = root
        project_copy = result.get("project_copy")
        if isinstance(project_copy, str) and not Path(project_copy).is_absolute() and ".." not in Path(project_copy).parts and "\\" not in project_copy:
            runtime_root = root / project_copy
        recomputed = evaluate_renderer_admission(
            request=request,
            registration=registration,
            response=response,
            execution_receipt=execution_receipt,
            build_manifest=build_manifest,
            build_root=root,
            runtime_root=runtime_root,
            browser_resources=browser_resources,
            allowed_origins=allowed_origins,
            browser_session_receipt=browser_session,
            gpu_capabilities=gpu_capabilities,
            test_only=report.get("test_only") is True,
            evidence_root=package_root,
        )
        if recomputed.get("admission_status") != report.get("admission_status") or recomputed.get("production_eligible") != report.get("production_eligible") or recomputed.get("input_sha256") != report.get("input_sha256"):
            raise DeliveryError("renderer admission report does not match a fresh recomputation")
    except (EvidencePackageError, DeliveryError, OSError, ValueError) as exc:
        raise DeliveryError(f"renderer admission evidence cannot be revalidated: {case_id}") from exc
    return {
        "path": relative,
        "sha256": sha256_file(path),
        "admission_status": report.get("admission_status"),
        "production_eligible": report.get("production_eligible"),
        "test_only": report.get("test_only"),
        "input_sha256": report.get("input_sha256"),
        "evidence_package_sha256": report.get("evidence_package_sha256"),
    }


def _verify_evidence_files(
    root: Path,
    result: Mapping[str, Any],
    case: Mapping[str, Any],
    design: Mapping[str, Any] | None = None,
) -> VerifiedCaseEvidence:
    expected_records_sha = case.get("experience_records_sha256")
    if expected_records_sha is not None and result.get("experience_records_sha256") != expected_records_sha:
        raise DeliveryError(f"verification result is not bound to current experience records: {result.get('case_id')}")
    expected_input_sha = case.get("complex_input_sha256")
    if expected_input_sha is not None and result.get("complex_input_sha256") != expected_input_sha:
        raise DeliveryError(f"verification result is not bound to current complex input: {result.get('case_id')}")
    evidence = result.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        raise DeliveryError(f"verification result has no evidence: {result.get('case_id')}")
    steps = result.get("steps")
    if not isinstance(steps, list) or not steps:
        raise DeliveryError(f"verification result has no executed steps: {result.get('case_id')}")
    expected_steps = case.get("steps")
    try:
        normalized_expected_steps = [_parse_step(item, index) for index, item in enumerate(expected_steps or [])]
    except BrowserEvidenceError as exc:
        raise DeliveryError(f"verification case steps are invalid: {result.get('case_id')}") from exc
    if canonical_json(steps) not in {canonical_json(expected_steps), canonical_json(normalized_expected_steps)}:
        raise DeliveryError(f"verification result steps do not match its case: {result.get('case_id')}")
    artifact_values: list[Mapping[str, Any]] = []
    binding_records: list[tuple[str, Mapping[str, Any]]] = []
    scene_binding_records: list[Mapping[str, Any]] = []
    scene_renderer_items: list[Mapping[str, Any]] = []
    renderer_response = result.get("renderer_response")
    partial_browser_allowed = (
        result.get("status") in {"failed", "not_run"}
        and isinstance(renderer_response, Mapping)
        and renderer_response.get("status") in {"failed", "not_run", "runtime_unavailable"}
    )
    for item in evidence:
        if not isinstance(item, Mapping):
            raise DeliveryError("verification evidence entry is invalid")
        relative = _safe_verification_path(item.get("path"))
        _check_real_components(root, relative)
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise DeliveryError(f"verification evidence is missing: {relative}")
        if sha256_file(path) != item.get("sha256"):
            raise DeliveryError(f"verification evidence changed: {relative}")
        if item.get("kind") == "screenshot":
            try:
                _validate_screenshot(path)
            except BrowserEvidenceError as exc:
                raise DeliveryError(f"verification screenshot is invalid: {relative}") from exc
            continue
        if item.get("kind") == "scene_renderer":
            scene_renderer_items.append(item)
            continue
        try:
            artifact = read_json(path)
        except Exception as exc:
            raise DeliveryError(f"verification evidence is not structured JSON: {relative}") from exc
        if not isinstance(artifact, Mapping):
            raise DeliveryError(f"verification evidence is not an object: {relative}")
        if item.get("kind") == "scene_binding":
            scene_binding_records.append(artifact)
            continue
        if item.get("kind") == "browser_binding":
            if (
                artifact.get("binding_type") != "browser_evidence"
                or artifact.get("case_id") != result.get("case_id")
                or (
                    artifact.get("status") != result.get("status")
                    and not (partial_browser_allowed and artifact.get("status") == "passed")
                )
                or artifact.get("criteria_sha256") != result.get("criteria_sha256")
                or not isinstance(artifact.get("steps"), list)
                or canonical_json(artifact.get("steps"))
                not in {canonical_json(expected_steps), canonical_json(normalized_expected_steps)}
                or not isinstance(artifact.get("execution"), Mapping)
                or not isinstance(artifact.get("evidence"), list)
                or not artifact.get("evidence")
            ):
                raise DeliveryError(f"browser evidence binding record is not bound to its result: {relative}")
            if partial_browser_allowed and artifact.get("status") == "passed":
                continue
            binding_records.append((relative, artifact))
            continue
        if partial_browser_allowed and item.get("kind") == "browser_run" and artifact.get("status") == "passed":
            continue
        if artifact.get("case_id") != result.get("case_id") or artifact.get("status") != result.get("status"):
            raise DeliveryError(f"verification evidence does not match its result: {relative}")
        if artifact.get("criteria_sha256") != result.get("criteria_sha256"):
            raise DeliveryError(f"verification evidence uses a different criteria record: {relative}")
        if result.get("status") != "passed":
            if not isinstance(artifact.get("reason"), str) or not artifact.get("reason"):
                raise DeliveryError(f"verification failure evidence has no reason: {relative}")
            continue
        execution = artifact.get("execution")
        if not isinstance(execution, Mapping):
            raise DeliveryError(f"verification evidence has no browser execution record: {relative}")
        _verify_browser_execution(root, execution, case, str(result.get("case_id")))
        artifact_steps = artifact.get("steps")
        artifact_evidence = artifact.get("evidence")
        if not isinstance(artifact_steps, list) or not artifact_steps or not isinstance(artifact_evidence, list) or not artifact_evidence:
            raise DeliveryError(f"verification evidence is incomplete: {relative}")
        if canonical_json(artifact_steps) not in {canonical_json(expected_steps), canonical_json(normalized_expected_steps)}:
            raise DeliveryError(f"verification evidence steps do not match its case: {relative}")
        artifact_values.append(artifact)

    for scene_binding in scene_binding_records:
        _verify_scene_renderer_binding(root, scene_binding, result, case, scene_renderer_items)
    has_renderer_result = isinstance(result.get("renderer_response"), Mapping)
    if has_renderer_result and len(scene_binding_records) != 1:
        raise DeliveryError(f"scene renderer result has no unique evidence binding: {result.get('case_id')}")
    if not has_renderer_result and (scene_binding_records or scene_renderer_items):
        raise DeliveryError(f"scene renderer evidence is not bound to a renderer result: {result.get('case_id')}")

    if result.get("status") == "passed":
        if len(artifact_values) != 1:
            raise DeliveryError(f"verification must have exactly one browser result artifact: {result.get('case_id')}")
        browser_artifact = artifact_values[0]
        session_receipt = browser_artifact.get("execution", {}).get("session_receipt")
        if isinstance(session_receipt, Mapping) and session_receipt.get("source") == "playwright-container":
            if len(binding_records) != 1:
                raise DeliveryError(f"production browser evidence has no binding record: {result.get('case_id')}")
            binding_path, binding_record = binding_records[0]
            for field in (
                "case_id",
                "status",
                "criteria_sha256",
                "steps",
                "assertions",
                "environment",
                "evidence",
                "performance_observation",
                "scene_request_sha256",
                "scene_input_binding",
            ):
                if field in binding_record or field in browser_artifact:
                    if canonical_json(binding_record.get(field)) != canonical_json(browser_artifact.get(field)):
                        raise DeliveryError(f"browser evidence binding record does not match its result: {result.get('case_id')}")
            binding_execution = binding_record.get("execution")
            browser_execution = browser_artifact.get("execution")
            if not isinstance(binding_execution, Mapping) or not isinstance(browser_execution, Mapping):
                raise DeliveryError(f"browser evidence binding execution is incomplete: {result.get('case_id')}")
            binding_execution_without_receipt = {
                key: value for key, value in binding_execution.items() if key != "session_receipt"
            }
            browser_execution_without_receipt = {
                key: value for key, value in browser_execution.items() if key != "session_receipt"
            }
            if canonical_json(binding_execution_without_receipt) != canonical_json(browser_execution_without_receipt):
                raise DeliveryError(f"browser evidence binding execution does not match its result: {result.get('case_id')}")
            signed_binding = session_receipt.get("evidence_binding")
            signed_files = signed_binding.get("evidence") if isinstance(signed_binding, Mapping) else None
            expected_files = [{"path": binding_path, "sha256": item.get("sha256")}]
            for nested_item in binding_record.get("evidence", []):
                if not isinstance(nested_item, Mapping):
                    continue
                nested_path = nested_item.get("path")
                nested_sha256 = nested_item.get("sha256")
                if isinstance(nested_path, str) and isinstance(nested_sha256, str):
                    expected_files.append({"path": nested_path, "sha256": nested_sha256})
            normalize = lambda values: sorted(
                (str(item.get("path")), str(item.get("sha256")))
                for item in values
                if isinstance(item, Mapping)
            ) if isinstance(values, list) else []
            if normalize(signed_files) != normalize(expected_files):
                raise DeliveryError(f"browser evidence binding files do not match its result: {result.get('case_id')}")

    check_kind = case.get("check_kind")
    nested = [item for artifact in artifact_values for item in artifact.get("evidence", []) if isinstance(item, Mapping)]
    if check_kind == "visual" or (
        case.get("requires_screenshot") is True
        and isinstance(case.get("design_path"), str)
        and isinstance(case.get("visual_compare"), Mapping)
    ):
        screenshots = [item for item in nested if item.get("kind") == "screenshot"]
        if not screenshots:
            raise DeliveryError(f"visual verification has no screenshot: {result.get('case_id')}")
        for screenshot in screenshots:
            screenshot_path = screenshot.get("path")
            if not isinstance(screenshot_path, str) or screenshot_path.startswith("/"):
                raise DeliveryError(f"visual screenshot path is unsafe: {screenshot_path}")
            safe_path = _safe_verification_path(screenshot_path)
            _check_real_components(root, safe_path)
            image = root / safe_path
            if image.is_symlink() or not image.is_file() or sha256_file(image) != screenshot.get("sha256"):
                raise DeliveryError(f"visual screenshot is missing or changed: {safe_path}")
            _verify_visual_evidence(root, design or {}, case, screenshot)
    elif case.get("requires_screenshot") is True and check_kind == "state":
        raise DeliveryError(f"state verification has no reference image comparison: {result.get('case_id')}")
    if check_kind in {"motion", "reduced_motion"}:
        expected_kind = check_kind
        if not any(item.get("kind") == expected_kind for item in nested):
            raise DeliveryError(f"{check_kind} verification has no animation result: {result.get('case_id')}")
        traces = [item.get("value") for item in nested if item.get("kind") == expected_kind]
        capture_points = case.get("capture_points")
        required_points = (
            {item for item in capture_points if isinstance(item, str) and item.strip()}
            if isinstance(capture_points, list) and capture_points
            else {"reduced_motion"} if check_kind == "reduced_motion" else {"start", "trigger", "mid", "end"}
        )
        if any(
                not isinstance(trace, Mapping)
                or not isinstance(trace.get("samples"), list)
                or {sample.get("point") for sample in trace["samples"] if isinstance(sample, Mapping)} != required_points
                or any(
                    not isinstance(sample, Mapping)
                    or not isinstance(sample.get("sampled_at_ms"), (int, float))
                    or isinstance(sample.get("sampled_at_ms"), bool)
                    or sample.get("sampled_at_ms") < 0
                    or not isinstance(sample.get("resource_state"), Mapping)
                    or not sample.get("resource_state")
                    for sample in trace["samples"]
                )
            for trace in traces
        ):
            raise DeliveryError(f"{check_kind} verification has no animation samples: {result.get('case_id')}")
    if check_kind == "performance":
        observation = result.get("performance_observation")
        budget = case.get("performance_budget")
        if not isinstance(observation, Mapping) or not isinstance(budget, Mapping):
            raise DeliveryError(f"performance verification has no observation: {result.get('case_id')}")
        budget_keys = (
            "target_fps",
            "max_draw_calls",
            "max_texture_size",
            "max_frame_ms",
            "max_texture_memory_mb",
            "initial_ready_ms",
        )
        normalized_budget = {key: float(budget[key]) for key in budget_keys}
        if observation.get("budget") != normalized_budget:
            raise DeliveryError(f"performance observation budget does not match its case: {result.get('case_id')}")
        measurement_source = observation.get("measurement_source")
        if not isinstance(measurement_source, str) or re.fullmatch(
            r"(?:browser-driver-frame-sampling|scene-renderer/[A-Za-z0-9._-]+)", measurement_source
        ) is None:
            raise DeliveryError(f"performance observation has no trusted measurement source: {result.get('case_id')}")
        sampled_at_ms = observation.get("sampled_at_ms")
        if not isinstance(sampled_at_ms, (int, float)) or isinstance(sampled_at_ms, bool) or sampled_at_ms < 0:
            raise DeliveryError(f"performance observation has no sampling timestamp: {result.get('case_id')}")
        performance_entries = [item.get("value") for item in nested if item.get("kind") == "performance"]
        if not performance_entries or any(item != observation for item in performance_entries):
            raise DeliveryError(f"performance evidence does not match its result: {result.get('case_id')}")
        _verify_scene_renderer_performance(result, case)
        if result.get("status") == "passed" and observation.get("passed") is not True:
            raise DeliveryError(f"passed performance result has a failed observation: {result.get('case_id')}")
        if result.get("status") == "failed" and observation.get("passed") is True:
            raise DeliveryError(f"failed performance result has a passing observation: {result.get('case_id')}")
    if check_kind == "accessibility":
        accessibility = [item for item in nested if item.get("kind") == "accessibility"]
        if not accessibility or any(not isinstance(item.get("snapshot"), (Mapping, list)) or not item.get("snapshot") for item in accessibility):
            raise DeliveryError(f"accessibility verification has no structured snapshot: {result.get('case_id')}")
        if any(
            isinstance(item.get("snapshot"), Mapping)
            and item["snapshot"].get("missing_name_count", 0) != 0
            for item in accessibility
        ):
            raise DeliveryError(f"accessibility verification contains unnamed controls: {result.get('case_id')}")
    result_copy = dict(result)
    admission = _verify_renderer_admission_record(root, result_copy, case)
    if admission is not None:
        result_copy["renderer_admission"] = admission
    return VerifiedCaseEvidence(result=result_copy, case=dict(case), _token=_VERIFIED_CASE_TOKEN)


def _completion_source_hashes(root: Path, manifest: Mapping[str, Any]) -> dict[str, str]:
    """Capture the files read for a completed revision.

    The state machine uses this map on later status reads.  If any recorded
    input, report, verification run, evidence file, or delivered source has
    changed, the completed revision is made stale before it can be reused.
    """

    relative_paths: set[str] = {
        ".pixsembly/actions/queue.json",
        ".pixsembly/scope/pages.json",
        ".pixsembly/design/version.json",
        ".pixsembly/assets/registry.json",
        ".pixsembly/frontend/manifest.json",
        ".pixsembly/verification/criteria.json",
        ".pixsembly/verification/entrypoints.json",
        ".pixsembly/verification/acceptance.json",
        ".pixsembly/verification/cases.json",
        ".pixsembly/verification/final-report.json",
        ".pixsembly/delivery/manifest.json",
    }
    for item in manifest.get("files", []):
        if isinstance(item, Mapping) and isinstance(item.get("path"), str):
            relative_paths.add(item["path"])
    verification_root = root / ".pixsembly" / "verification"
    if verification_root.is_dir() and not verification_root.is_symlink():
        for path in verification_root.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            relative_paths.add(path.relative_to(root).as_posix())
    actions_root = root / ".pixsembly" / "actions"
    if actions_root.is_dir() and not actions_root.is_symlink():
        for path in actions_root.rglob("*"):
            if path.is_symlink() or not path.is_file() or path.name == "current.json":
                continue
            relative_paths.add(path.relative_to(root).as_posix())
    for directory_name in ("design", "assets", "frontend", "scope"):
        directory = root / ".pixsembly" / directory_name
        if directory.is_dir() and not directory.is_symlink():
            for path in directory.rglob("*"):
                if path.is_symlink() or not path.is_file():
                    continue
                relative_paths.add(path.relative_to(root).as_posix())
    scene_renders_root = root / ".pixsembly" / "scene-renders"
    if scene_renders_root.is_dir() and not scene_renders_root.is_symlink():
        for path in scene_renders_root.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            relative_paths.add(path.relative_to(root).as_posix())
    hashes: dict[str, str] = {}
    for relative in sorted(relative_paths):
        _check_real_components(root, relative)
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise DeliveryError(f"completion source is missing: {relative}")
        hashes[relative] = sha256_file(path)
    return hashes


def _current_exception(criteria: Mapping[str, Any], exception_id: str, case_id: str, criteria_sha: str) -> bool:
    """Accept a waiver only when the criteria names the current exception."""

    raw = criteria.get("exceptions", [])
    if isinstance(raw, Mapping):
        candidates = raw.get("items", raw.get("exceptions", []))
    else:
        candidates = raw
    if not isinstance(candidates, list):
        return False
    for candidate in candidates:
        if not isinstance(candidate, Mapping) or candidate.get("exception_id") != exception_id:
            continue
        if candidate.get("status") not in {"accepted", "active", "current"}:
            continue
        bound = candidate.get("criteria_sha256")
        if bound is not None and bound != criteria_sha:
            continue
        case_ids = candidate.get("case_ids")
        if case_ids is None:
            case_ids = [candidate.get("case_id")]
        if isinstance(case_ids, list) and case_id in case_ids:
            return True
    return False


def _expected_case_map(
    pages: Mapping[str, Any],
    criteria: Mapping[str, Any],
    cases: Mapping[str, Any],
    *,
    root: Path,
    acceptance_records: list[Mapping[str, Any]] | None = None,
    design: Mapping[str, Any] | None = None,
) -> dict[str, Mapping[str, Any]]:
    """Rebuild the required case matrix and compare it with the stored file."""

    try:
        criteria_covers_requirements(criteria, pages)
        expected = expand_cases(
            pages,
            criteria,
            acceptance_records=acceptance_records,
            design=design,
            project_root=root,
        )
    except Exception as exc:
        raise DeliveryError("verification criteria cannot produce a complete case matrix") from exc
    stored = cases.get("cases")
    if not isinstance(stored, list) or not stored:
        raise DeliveryError("verification cases are missing")
    expected_by_id = {str(item.get("case_id")): item for item in expected if isinstance(item, Mapping)}
    stored_by_id = {str(item.get("case_id")): item for item in stored if isinstance(item, Mapping)}
    if len(stored_by_id) != len(stored) or set(stored_by_id) != set(expected_by_id):
        raise DeliveryError("stored verification cases do not match the required case matrix")
    for case_id, expected_case in expected_by_id.items():
        if canonical_json(stored_by_id[case_id]) != canonical_json(expected_case):
            raise DeliveryError(f"stored verification case does not match current inputs: {case_id}")
    return expected_by_id


def _load_acceptance_records(root: Path, pages: Mapping[str, Any], revision: int) -> list[Mapping[str, Any]]:
    """Read the independent acceptance record used to build the case matrix."""

    relative = ".pixsembly/verification/acceptance.json"
    path = root / relative
    _check_real_components(root, relative)
    if path.is_symlink() or not path.is_file():
        raise DeliveryError("independent acceptance record is missing")
    try:
        value = read_json(path)
    except Exception as exc:
        raise DeliveryError("independent acceptance record is invalid JSON") from exc
    if not isinstance(value, Mapping) or value.get("schema_version") != "2.0":
        raise DeliveryError("independent acceptance record is invalid")
    if value.get("project_id") != pages.get("project_id") or value.get("revision", revision) != revision:
        raise DeliveryError("independent acceptance record is not bound to the current revision")
    records = value.get("records")
    if not isinstance(records, list) or not records or any(not isinstance(item, Mapping) for item in records):
        raise DeliveryError("independent acceptance record has no records")
    try:
        validate_acceptance_records(records, pages)
    except Exception as exc:
        raise DeliveryError("independent acceptance record is invalid") from exc
    return [dict(item) for item in records]


def verify_completion_evidence(project_root: Path, report: Mapping[str, Any], manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Rebuild completion facts from current files instead of report booleans.

    A report is a summary written by a worker and is therefore not sufficient
    proof on its own.  Completion reads the records that describe the page
    list, design, assets, frontend and verification results again and checks
    their hashes and relationships.  Missing records fail closed.
    """

    root = Path(project_root)
    if not isinstance(report, Mapping) or not isinstance(manifest, Mapping):
        raise DeliveryError("completion evidence is invalid")
    project_id = manifest.get("project_id")
    revision = manifest.get("revision")
    if report.get("project_id") != project_id or report.get("revision") != revision:
        raise DeliveryError("completion report is not bound to the manifest")
    manifest_files = manifest.get("files")
    if not isinstance(manifest_files, list):
        raise DeliveryError("delivery manifest has no files")
    manifest_paths = {
        item.get("path")
        for item in manifest_files
        if isinstance(item, Mapping) and isinstance(item.get("path"), str)
    }
    if _strict_delivery_project(root):
        missing_manifest_files = sorted(_required_delivery_files(root) - manifest_paths)
        if missing_manifest_files:
            raise DeliveryError("delivery manifest is missing required files: " + ", ".join(missing_manifest_files))

    pages, pages_sha = _read_record(root, ".pixsembly/scope/pages.json", "pages.schema.json")
    try:
        validate_pages(pages)
    except Exception as exc:
        raise DeliveryError("pages record is invalid") from exc
    if pages.get("project_id") != project_id:
        raise DeliveryError("pages project_id does not match delivery")

    design, design_sha = _read_record(root, ".pixsembly/design/version.json", "design.schema.json")
    if design.get("project_id") != project_id or design.get("confirmed") is not True:
        raise DeliveryError("design version is not current and confirmed")
    try:
        validate_design_version(design, pages)
    except Exception as exc:
        raise DeliveryError("design version does not cover the current pages") from exc
    if not _confirmation_binds_files(
        root,
        {
            ".pixsembly/design/version.json": design_sha,
            ".pixsembly/scope/pages.json": pages_sha,
        },
        "design",
    ):
        raise DeliveryError("design confirmation is missing or stale")
    for field in ("page_specs", "prototypes"):
        for reference in design.get(field, []):
            relative = reference.get("path") if isinstance(reference, Mapping) else None
            if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts or "\\" in relative:
                raise DeliveryError(f"design reference path is unsafe: {relative}")
            path = root / relative
            _check_real_components(root, relative)
            if path.is_symlink() or not path.is_file() or sha256_file(path) != reference.get("sha256"):
                raise DeliveryError(f"design reference changed: {relative}")
    for field in ("tokens", "reconciliation"):
        reference = design.get(field)
        if isinstance(reference, str):
            reference = {"path": reference}
        if isinstance(reference, Mapping) and reference.get("path") is not None:
            relative = reference.get("path")
            expected_sha = reference.get("sha256")
            if not isinstance(relative, str):
                raise DeliveryError(f"design {field} reference is incomplete")
            _check_real_components(root, relative)
            path = root / relative
            if path.is_symlink() or not path.is_file() or (expected_sha is not None and sha256_file(path) != expected_sha):
                raise DeliveryError(f"design {field} reference changed: {relative}")
            if field == "reconciliation":
                try:
                    reconciliation = read_json(path)
                    from .design_records import validate_reconciliation

                    validate_reconciliation(reconciliation)
                except Exception as exc:
                    raise DeliveryError("design reconciliation is invalid") from exc

    assets, assets_sha = _read_record(root, ".pixsembly/assets/registry.json", "asset.schema.json")
    if assets.get("project_id") != project_id or assets.get("confirmed") is not True:
        raise DeliveryError("asset registry is not current and confirmed")
    if assets.get("revision", revision) != revision:
        raise DeliveryError("asset registry revision does not match delivery")
    if assets.get("assets") and not _confirmation_binds_files(
        root,
        {
            ".pixsembly/assets/registry.json": assets_sha,
            ".pixsembly/design/version.json": design_sha,
            ".pixsembly/scope/pages.json": pages_sha,
        },
        "assets",
    ):
        raise DeliveryError("asset confirmation is missing or stale")
    page_elements: list[Any] = []
    for page in pages.get("pages", []):
        if isinstance(page, Mapping):
            page_elements.extend(page.get("elements", page.get("visible_elements", [])) or [])
    page_element_ids = set(element_ids(page_elements))
    specification_element_ids: set[str] = set()
    for reference in design.get("page_specs", []):
        if not isinstance(reference, Mapping):
            continue
        relative = reference.get("path")
        if not isinstance(relative, str):
            continue
        try:
            specification_element_ids.update(visible_element_ids(read_json(root / relative)))
        except Exception as exc:
            raise DeliveryError(f"page specification is not valid JSON: {relative}") from exc
    if page_element_ids and specification_element_ids and page_element_ids != specification_element_ids:
        raise DeliveryError("page specifications and pages list different visible elements")
    covered_elements = sorted(specification_element_ids or page_element_ids)
    try:
        validate_registry(
            assets,
            covered_elements,
            covered_elements,
            project_root=root,
            require_public_path=True,
        )
    except Exception as exc:
        raise DeliveryError("asset registry does not cover current page elements") from exc
    try:
        validate_design_artifacts(
            root,
            design,
            pages,
            assets=assets,
            require_production_measurements=True,
            require_runtime_models=True,
            require_state_matrix=True,
            require_renderer_dependencies=True,
        )
    except ExperienceRecordError as exc:
        raise DeliveryError(str(exc)) from exc
    for asset in assets.get("assets", []):
        if not isinstance(asset, Mapping) or not asset.get("source_path"):
            continue
        relative_source = asset.get("source_path")
        if not isinstance(relative_source, str) or not relative_source:
            raise DeliveryError("asset source path is unsafe")
        source_path = Path(relative_source) if Path(relative_source).is_absolute() else root / relative_source
        if not Path(relative_source).is_absolute():
            if ".." in Path(relative_source).parts or "\\" in relative_source:
                raise DeliveryError("asset source path is unsafe")
            _check_real_components(root, relative_source)
        if source_path.is_symlink() or not source_path.is_file() or sha256_file(source_path) != asset.get("sha256"):
            raise DeliveryError(f"asset source changed: {relative_source}")
        if not Path(relative_source).is_absolute() and not relative_source.startswith(".pixsembly/") and relative_source not in manifest_paths:
            raise DeliveryError(f"asset source is missing from delivery manifest: {relative_source}")
        public_path = asset.get("public_path")
        if asset.get("implementation") in {"existing_image", "generated_opaque_image", "generated_transparent_image"}:
            if not isinstance(public_path, str) or not public_path:
                raise DeliveryError("confirmed image is missing public_path")
        if public_path is not None:
            if not isinstance(public_path, str) or Path(public_path).is_absolute() or ".." in Path(public_path).parts or "." in Path(public_path).parts or "\\" in public_path:
                raise DeliveryError("asset public path is unsafe")
            public_file = root / public_path
            if public_file.is_symlink() or not public_file.is_file() or sha256_file(public_file) != asset.get("sha256"):
                raise DeliveryError(f"asset public file is missing or changed: {public_path}")
            if public_path not in manifest_paths:
                raise DeliveryError(f"asset public file is missing from delivery manifest: {public_path}")

    frontend, frontend_sha = _read_record(root, ".pixsembly/frontend/manifest.json", "frontend.schema.json")
    if frontend.get("project_id") != project_id or frontend.get("status") != "passed":
        raise DeliveryError("frontend manifest is not passed")
    frontend_files = frontend.get("files")
    if not isinstance(frontend_files, list) or not frontend_files:
        raise DeliveryError("frontend manifest has no files")
    for item in frontend_files:
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
            raise DeliveryError("frontend manifest contains an invalid file")
        relative = item["path"]
        if Path(relative).is_absolute() or ".." in Path(relative).parts or "\\" in relative or ".pixsembly" in Path(relative).parts:
            raise DeliveryError(f"frontend manifest path is unsafe: {relative}")
        _check_real_components(root, relative)
        file_path = root / relative
        if file_path.is_symlink() or not file_path.is_file() or sha256_file(file_path) != item.get("sha256"):
            raise DeliveryError(f"frontend file changed: {relative}")
        if relative not in manifest_paths:
            raise DeliveryError(f"frontend file is missing from delivery manifest: {relative}")
    required_ids = required_requirement_ids(pages)
    requirement_map = frontend.get("requirement_map")
    if not isinstance(requirement_map, Mapping) or not required_ids.issubset(set(requirement_map)):
        missing = sorted(required_ids - set(requirement_map or {}))
        raise DeliveryError("frontend manifest does not cover required requirements: " + ", ".join(missing))
    frontend_file_paths = {
        item.get("path")
        for item in frontend_files
        if isinstance(item, Mapping) and isinstance(item.get("path"), str)
    }
    route_by_requirement: dict[str, str] = {}
    for page in pages.get("pages", []):
        if not isinstance(page, Mapping):
            continue
        route = str(page.get("route", "/"))
        page_requirement = page.get("requirement_id")
        if isinstance(page_requirement, str):
            route_by_requirement[page_requirement] = route
        for field in ("states", "interactions", "motion"):
            for record in page.get(field, []) if isinstance(page.get(field, []), list) else []:
                if isinstance(record, Mapping) and isinstance(record.get("requirement_id"), str):
                    route_by_requirement[record["requirement_id"]] = route
    route_map = frontend.get("route_map")
    entrypoint_map = frontend.get("entrypoint_map")
    if not isinstance(route_map, Mapping) or not isinstance(entrypoint_map, Mapping):
        raise DeliveryError("frontend manifest is missing route and entrypoint mappings")
    for requirement_id in sorted(required_ids):
        mapped_files = requirement_map.get(requirement_id)
        if not isinstance(mapped_files, list) or not mapped_files:
            raise DeliveryError(f"frontend requirement mapping is empty: {requirement_id}")
        for relative in mapped_files:
            if not isinstance(relative, str) or relative not in frontend_file_paths:
                raise DeliveryError(f"frontend requirement mapping names an unknown file: {requirement_id}")
            try:
                source = (root / relative).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise DeliveryError(f"frontend requirement source cannot be read: {requirement_id}") from exc
            if requirement_id not in source:
                raise DeliveryError(f"frontend source does not contain requirement_id: {requirement_id}")
        expected_route = route_by_requirement.get(requirement_id)
        if expected_route is None or route_map.get(requirement_id) != expected_route:
            raise DeliveryError(f"frontend route mapping does not match pages: {requirement_id}")
        if entrypoint_map.get(requirement_id) != f"route:{expected_route}":
            raise DeliveryError(f"frontend entrypoint mapping does not match route: {requirement_id}")

    criteria, criteria_sha = _read_record(root, ".pixsembly/verification/criteria.json", "verification.schema.json")
    entrypoints, entrypoints_sha = _read_record(root, ".pixsembly/verification/entrypoints.json", "verification.schema.json")
    acceptance_records = _load_acceptance_records(root, pages, int(revision))
    cases, cases_sha = _read_record(root, ".pixsembly/verification/cases.json", "verification.schema.json")
    if any(record.get("project_id") != project_id or record.get("revision") != revision for record in (criteria, entrypoints, cases)):
        raise DeliveryError("verification records are not bound to the current project revision")

    try:
        validate_entrypoints(entrypoints, pages)
    except Exception as exc:
        raise DeliveryError("verification entrypoints do not cover the current pages") from exc
    try:
        validate_case_entrypoint_bindings(cases, entrypoints, pages)
    except Exception as exc:
        raise DeliveryError("verification cases are not bound to their entrypoints") from exc
    expected_cases = _expected_case_map(
        pages,
        criteria,
        cases,
        root=root,
        acceptance_records=acceptance_records,
        design=design,
    )
    scene_payload_by_id: dict[str, Mapping[str, Any]] = {}
    complex_case_present = any(
        isinstance(case, Mapping) and isinstance(case.get("scene_id"), str)
        for case in expected_cases.values()
    )
    if complex_case_present:
        try:
            current_scene_payloads = build_scene_payload(root, pages, design, assets)
        except SceneRendererError as exc:
            current_scene_payloads = {}
            # State and timeline records can still be inspected when an
            # external renderer is unavailable; performance cases cannot.
            if any(case.get("check_kind") == "performance" for case in expected_cases.values() if isinstance(case, Mapping)):
                raise DeliveryError("current scene payload cannot be rebuilt for a performance case") from exc
        for payload in (
            current_scene_payloads.get("pages", {}).values()
            if isinstance(current_scene_payloads, Mapping)
            else []
        ):
            if not isinstance(payload, Mapping):
                continue
            scene = payload.get("scene")
            if isinstance(scene, Mapping) and isinstance(scene.get("scene_id"), str):
                scene_payload_by_id[scene["scene_id"]] = payload
        for case in expected_cases.values():
            if not isinstance(case, Mapping) or case.get("check_kind") != "performance":
                continue
            payload = scene_payload_by_id.get(str(case.get("scene_id")))
            if payload is None:
                raise DeliveryError(f"performance case has no current scene payload: {case.get('case_id')}")
            for field in ("scene_payload_sha256", "renderer_payload_sha256"):
                expected_value = case.get(field)
                if expected_value is not None and payload.get(field) != expected_value:
                    raise DeliveryError(f"performance case {field} is not bound to current scene input: {case.get('case_id')}")

    # A run is immutable.  Only results from the current project revision and
    # explicitly marked current participate in completion; old runs remain
    # available for audit without making a later completion impossible.
    runs_dir = root / ".pixsembly" / "verification" / "runs"
    if runs_dir.is_symlink() or not runs_dir.is_dir():
        raise DeliveryError("verification runs directory is missing")
    try:
        latest_results = latest_case_results(
            root,
            project_id=str(project_id),
            revision=int(revision),
        )
    except VerificationError as exc:
        raise DeliveryError(str(exc)) from exc
    for case_id in latest_results:
        if case_id not in expected_cases:
            raise DeliveryError(f"verification result references an unknown case: {case_id}")
    result_records = list(latest_results.values())
    verified_results: list[VerifiedCaseEvidence] = []
    for item in result_records:
        verified_results.append(
            _verify_evidence_files(root, item, expected_cases[str(item.get("case_id"))], design)
        )
    if not result_records:
        raise DeliveryError("verification has no run results")
    recomputed_page_delivery = derive_page_delivery(
        pages,
        list(expected_cases.values()),
        verified_results,
    )
    if isinstance(report.get("page_delivery"), list):
        if canonical_json(report.get("page_delivery")) != canonical_json(recomputed_page_delivery):
            raise DeliveryError("final report page delivery levels are stale")
    elif any(
        isinstance(page, Mapping)
        and page.get("required") is True
        and page.get("render_mode", "dom") in {"canvas_2d", "webgl_3d", "mixed"}
        for page in pages.get("pages", [])
        if isinstance(pages.get("pages"), list)
    ):
        raise DeliveryError("final report has no page delivery levels")
    current_criteria_sha = "sha256:" + hashlib.sha256(canonical_json(criteria)).hexdigest()
    required_case_ids = set(expected_cases)
    results_by_case: dict[str, list[Mapping[str, Any]]] = {}
    for result in result_records:
        results_by_case.setdefault(str(result.get("case_id")), []).append(result)
    for case_id in required_case_ids:
        matches = results_by_case.get(str(case_id), [])
        if len(matches) != 1:
            raise DeliveryError(f"required verification case does not have one result: {case_id}")
        result = matches[0]
        if result.get("status") not in {"passed", "waived"} or result.get("stale") is True:
            raise DeliveryError(f"required verification case is not passed: {case_id}")
        if result.get("criteria_sha256") != current_criteria_sha:
            raise DeliveryError(f"verification case is bound to an old criteria record: {case_id}")
        if result.get("status") == "waived" and not _current_exception(criteria, str(result.get("exception_id")), str(case_id), current_criteria_sha):
            raise DeliveryError(f"waived verification case has no current exception: {case_id}")

    # The action queue and its immutable result files are the evidence that
    # each stage actually ran.  The final report may summarize these results,
    # but its boolean fields cannot replace them.
    _verify_action_history(root, str(project_id), int(revision))

    waived_case_ids = sorted(
        case_id for case_id, matches in results_by_case.items() if matches and matches[0].get("status") == "waived"
    )

    if report.get("status") not in {"passed", "passed_with_waivers"} or report.get("errors"):
        raise DeliveryError("final report is not a successful report")
    if any(report.get(field) is not True for field in ("scope_confirmed", "design_confirmed", "frontend_complete", "verification_complete")):
        raise DeliveryError("final report is missing completion evidence")
    page_delivery = report.get("page_delivery")
    complex_pages = [
        page for page in pages.get("pages", [])
        if isinstance(page, Mapping) and page.get("required") is True and page.get("render_mode", "dom") in {"canvas_2d", "webgl_3d", "mixed"}
    ]
    if complex_pages:
        if not isinstance(page_delivery, list):
            raise DeliveryError("final report has no page delivery levels")
        page_levels = {str(item.get("page_id")): item for item in page_delivery if isinstance(item, Mapping)}
        for page in complex_pages:
            record = page_levels.get(str(page.get("id")))
            if not isinstance(record, Mapping) or record.get("actual_level") != record.get("required_level"):
                raise DeliveryError(f"page delivery level is incomplete: {page.get('id')}")
    if report.get("install_status") == "not_applicable":
        if report.get("install_replacement_status") != "passed":
            raise DeliveryError("final report has no passed static replacement check")
    elif report.get("install_status") != "passed":
        raise DeliveryError("final report contains an installation status that is not passed")
    for field in ("test_status", "build_status"):
        if field not in report or report.get(field) not in {"passed", "not_applicable"}:
            raise DeliveryError(f"final report contains a {field} that is not passed")
    if any(report.get(field) != "passed" for field in ("security_status", "isolation_status")):
        raise DeliveryError("final report contains a security or isolation status that is not passed")
    required_ids = sorted(required_requirement_ids(pages))
    if report.get("required_requirements") != required_ids:
        raise DeliveryError("final report does not list the current required requirements")
    report_case_ids = report.get("required_cases")
    if not isinstance(report_case_ids, list) or set(report_case_ids) != required_case_ids or len(report_case_ids) != len(required_case_ids):
        raise DeliveryError("final report does not list the current required cases")
    report_waived = report.get("waived_cases", [])
    if not isinstance(report_waived, list) or set(report_waived) != set(waived_case_ids) or len(report_waived) != len(waived_case_ids):
        raise DeliveryError("final report does not list the current waived cases")
    if report.get("status") == "passed" and waived_case_ids:
        raise DeliveryError("final report status does not include current waivers")
    if report.get("status") == "passed_with_waivers" and not waived_case_ids:
        raise DeliveryError("final report declares waivers but none are current")
    return {
        "pages": pages_sha,
        "design": design_sha,
        "assets": assets_sha,
        "frontend": frontend_sha,
        "criteria": criteria_sha,
        "entrypoints": entrypoints_sha,
        "cases": cases_sha,
        "result_count": len(result_records),
        "sources": _completion_source_hashes(root, manifest),
    }


def _ids(values: Iterable[Any], location: str) -> set[str]:
    result: set[str] = set()
    for value in values:
        if isinstance(value, Mapping):
            value = value.get(
                "requirement_id",
                value.get("asset_id", value.get("element_id", value.get("exception_id", value.get("case_id")))),
            )
        if not isinstance(value, str) or not value:
            raise DeliveryError(f"{location} contains an invalid id")
        result.add(value)
    return result


_PAGE_LEVEL_ORDER = ("static_ready", "2d_ready", "dynamic_2d_ready", "3d_ready")


def _derive_page_delivery_from_results(
    pages: Mapping[str, Any],
    required_cases: Sequence[Mapping[str, Any]],
    case_results: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Compute a candidate page layer from result mappings.

    This helper is intentionally not a production evidence boundary.  The
    public production function below accepts only ``VerifiedCaseEvidence``.
    """

    results_by_case = {
        str(result.get("case_id")): result
        for result in case_results
        if isinstance(result, Mapping) and isinstance(result.get("case_id"), str)
    }
    records: list[dict[str, Any]] = []
    for page in pages.get("pages", []) if isinstance(pages.get("pages"), list) else []:
        if not isinstance(page, Mapping):
            continue
        page_id = str(page.get("id", ""))
        render_mode = str(page.get("render_mode", "dom"))
        if render_mode in {"webgl_3d", "mixed"}:
            required_level = "3d_ready"
        elif render_mode == "canvas_2d":
            has_dynamic_requirement = any(
                isinstance(case, Mapping)
                and case.get("route") == page.get("route")
                and case.get("check_kind") in {"motion", "reduced_motion", "state"}
                for case in required_cases
            )
            required_level = "dynamic_2d_ready" if has_dynamic_requirement else "2d_ready"
        else:
            required_level = "static_ready"
        page_cases = [
            case for case in required_cases
            if isinstance(case, Mapping)
            and (
                case.get("route") == page.get("route")
                or case.get("requirement_id") == page.get("requirement_id")
            )
        ]
        case_ids = [str(case.get("case_id")) for case in page_cases if isinstance(case.get("case_id"), str)]
        missing = [
            case_id for case_id in case_ids
            if results_by_case.get(case_id, {}).get("status") not in {"passed", "waived"}
        ]
        all_cases_passed = bool(page_cases) and not missing
        has_external_receipt = bool(case_ids) and all(
            isinstance(results_by_case.get(case_id, {}).get("renderer_response"), Mapping)
            and results_by_case[case_id]["renderer_response"].get("status") == "passed"
            and results_by_case[case_id]["renderer_response"].get("production_verified") is True
            and isinstance(results_by_case[case_id]["renderer_response"].get("response_path"), str)
            and isinstance(results_by_case[case_id].get("evidence"), list)
            and any(isinstance(item, Mapping) and item.get("kind") == "scene_binding" for item in results_by_case[case_id]["evidence"])
            for case_id in case_ids
        )
        has_production_browser = bool(case_ids) and all(
            (
                isinstance(results_by_case.get(case_id, {}).get("session_receipt"), Mapping)
                and results_by_case[case_id]["session_receipt"].get("source") == "playwright-container"
                and results_by_case[case_id]["session_receipt"].get("test_only") is not True
            )
            or (
                isinstance(results_by_case.get(case_id, {}).get("execution"), Mapping)
                and isinstance(results_by_case[case_id]["execution"].get("session_receipt"), Mapping)
                and results_by_case[case_id]["execution"]["session_receipt"].get("source") == "playwright-container"
                and results_by_case[case_id]["execution"]["session_receipt"].get("test_only") is not True
            )
            for case_id in case_ids
        )
        if not page_cases:
            actual_level = "not_run"
            status = "not_run"
            reason = "page has no generated verification cases"
        elif not all_cases_passed:
            statuses = {results_by_case.get(case_id, {}).get("status") for case_id in case_ids}
            actual_level = "runtime_unavailable" if "not_run" in statuses else "not_run"
            status = (
                "failed" if "failed" in statuses else
                "runtime_unavailable" if actual_level == "runtime_unavailable" else
                "not_run"
            )
            reason = "required page cases are not all passed"
        elif render_mode in {"webgl_3d", "mixed"} and not has_external_receipt:
            actual_level = "2d_ready" if render_mode == "mixed" else "not_run"
            status = "runtime_unavailable"
            reason = "no trusted external scene-renderer receipt is bound to the page"
        elif render_mode in {"webgl_3d", "mixed"} and not has_production_browser:
            actual_level = "2d_ready" if render_mode == "mixed" else "not_run"
            status = "runtime_unavailable"
            reason = "no production browser evidence is bound to the page"
        elif render_mode == "canvas_2d" and required_level == "dynamic_2d_ready":
            actual_level = "dynamic_2d_ready"
            status = "passed"
            reason = None
        elif render_mode == "canvas_2d":
            actual_level = "2d_ready"
            status = "passed"
            reason = None
        else:
            actual_level = "3d_ready" if render_mode in {"webgl_3d", "mixed"} else "static_ready"
            status = "passed"
            reason = None
        record = {
            "page_id": page_id,
            "required_level": required_level,
            "actual_level": actual_level,
            "status": status,
            "render_mode": render_mode,
            "case_ids": case_ids,
        }
        if reason:
            record["reason"] = reason
        records.append(record)
    return records


def derive_candidate_page_delivery(
    pages: Mapping[str, Any],
    required_cases: Sequence[Mapping[str, Any]],
    case_results: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Compute a display-only candidate level for an in-progress report."""

    return _derive_page_delivery_from_results(pages, required_cases, case_results)


def derive_report_page_delivery(
    pages: Mapping[str, Any],
    required_cases: Sequence[Mapping[str, Any]],
    case_results: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Build a conservative report view without treating raw 3D results as proof."""

    records = _derive_page_delivery_from_results(pages, required_cases, case_results)
    for record in records:
        if record.get("render_mode") not in {"webgl_3d", "mixed"}:
            continue
        case_ids = set(record.get("case_ids", []))
        verified = {
            str(item.get("case_id"))
            for item in case_results
            if isinstance(item, Mapping) and item.get("_verified_evidence") is True
        }
        if not case_ids or not case_ids.issubset(verified):
            record["actual_level"] = "2d_ready" if record.get("render_mode") == "mixed" else "not_run"
            record["status"] = "runtime_unavailable"
            record["reason"] = "3D page evidence has not been revalidated from disk"
    return records


def derive_page_delivery(
    pages: Mapping[str, Any],
    required_cases: Sequence[Mapping[str, Any]],
    verified_results: Sequence[VerifiedCaseEvidence],
) -> list[dict[str, Any]]:
    """Derive delivery levels only from disk-revalidated case evidence."""

    if not isinstance(verified_results, Sequence) or any(
        not isinstance(item, VerifiedCaseEvidence) or item.source != "disk_revalidated"
        for item in verified_results
    ):
        raise DeliveryError("page delivery requires disk-revalidated case evidence")
    for item in verified_results:
        if item.result.get("status") == "waived":
            for page in pages.get("pages", []) if isinstance(pages.get("pages"), list) else []:
                if isinstance(page, Mapping) and page.get("render_mode") in {"webgl_3d", "mixed"}:
                    page_requirement = page.get("requirement_id")
                    if item.case.get("requirement_id") == page_requirement or item.case.get("route") == page.get("route"):
                        raise DeliveryError(f"3D case cannot be waived: {item.result.get('case_id')}")
    records = _derive_page_delivery_from_results(
        pages,
        required_cases,
        [item.result for item in verified_results],
    )
    results_by_case = {str(item.result.get("case_id")): item.result for item in verified_results}
    for record in records:
        if record.get("render_mode") not in {"webgl_3d", "mixed"}:
            continue
        case_ids = [str(value) for value in record.get("case_ids", [])]
        missing_admission = [
            case_id
            for case_id in case_ids
            if not isinstance(results_by_case.get(case_id, {}).get("renderer_admission"), Mapping)
            or results_by_case[case_id]["renderer_admission"].get("admission_status") != "passed"
            or results_by_case[case_id]["renderer_admission"].get("production_eligible") is not True
            or results_by_case[case_id]["renderer_admission"].get("test_only") is True
        ]
        if missing_admission:
            record["actual_level"] = "2d_ready" if record.get("render_mode") == "mixed" else "not_run"
            record["status"] = "runtime_unavailable"
            record["reason"] = "current renderer-admission evidence is missing or not production-eligible"
    return records


def evaluate_delivery(
    *,
    project_id: str | None = None,
    required_requirements: Sequence[Any],
    design_requirements: Sequence[Any],
    required_cases: Sequence[Mapping[str, Any]],
    case_results: Sequence[Mapping[str, Any]],
    design_assets: Sequence[Any],
    registered_assets: Sequence[Any],
    frontend_requirements: Sequence[Any],
    conflicts: Sequence[Any],
    install_status: str,
    security_status: str,
    isolation_status: str,
    install_replacement_status: str | None = None,
    exceptions: Sequence[Any],
    criteria: Mapping[str, Any] | None = None,
    scope_confirmed: bool = False,
    design_confirmed: bool = False,
    frontend_complete: bool = False,
    verification_complete: bool = False,
    revision: int = 0,
    test_status: str | None = None,
    build_status: str | None = None,
    page_delivery: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a conservative, explainable delivery decision."""

    errors: list[str] = []
    test_status = test_status or "not_run"
    build_status = build_status or "not_run"
    required_ids = _ids(required_requirements, "required_requirements")
    if not required_ids.issubset(_ids(design_requirements, "design_requirements")):
        errors.append("design does not cover every required requirement")
    if _ids(design_assets, "design_assets") != _ids(registered_assets, "registered_assets"):
        errors.append("asset registry does not cover the design exactly")
    if not required_ids.issubset(_ids(frontend_requirements, "frontend_requirements")):
        errors.append("frontend manifest does not cover every required requirement")
    exception_ids = _ids(exceptions, "exceptions") if exceptions else set()
    results_by_case: dict[str, list[Mapping[str, Any]]] = {}
    for result in case_results:
        if not isinstance(result, Mapping) or not isinstance(result.get("case_id"), str):
            errors.append("case result has no case_id")
            continue
        results_by_case.setdefault(result["case_id"], []).append(result)
    waived = False
    # A missing installation or build result is not an exception.  Only a
    # technical step that genuinely does not exist for the selected stack may
    # use not_applicable, and it must point to a passed replacement check.
    allowed_not_applicable = {"package_check", "static_replacement"}
    allowed_waiver_kinds = {"visual", "browser_compatibility", "third_party_dynamic", "accessibility_warning"}
    waivable_ids: set[str] = set()
    if isinstance(criteria, Mapping):
        raw_ids = criteria.get("waivable_case_ids", [])
        if isinstance(raw_ids, Sequence) and not isinstance(raw_ids, (str, bytes)):
            waivable_ids = {value for value in raw_ids if isinstance(value, str)}
    seen_required_cases: set[str] = set()
    for case in required_cases:
        if not isinstance(case, Mapping) or not isinstance(case.get("case_id"), str):
            errors.append("required case has no case_id")
            continue
        case_id = case["case_id"]
        if case_id in seen_required_cases:
            errors.append(f"required case {case_id} is listed more than once")
            continue
        seen_required_cases.add(case_id)
        results = results_by_case.get(case_id, [])
        if len(results) != 1:
            errors.append(f"required case {case_id} must have exactly one current result")
            continue
        result = results[0]
        status = result.get("status")
        if result.get("stale") is True or result.get("current") is False:
            errors.append(f"required case {case_id} result is stale")
            continue
        if criteria is not None and not is_verification_current(result, criteria):
            errors.append(f"required case {case_id} is missing the current criteria hash")
            continue
        if status == "passed":
            continue
        if status == "waived":
            exception_id = result.get("exception_id")
            if not isinstance(exception_id, str) or exception_id not in exception_ids:
                errors.append(f"waived case {case_id} has no current exception")
            elif case.get("check_kind") not in allowed_waiver_kinds or case_id not in waivable_ids:
                errors.append(f"case {case_id} is not waivable under the current criteria")
            else:
                waived = True
            continue
        if status == "not_applicable":
            if case.get("check_kind") not in allowed_not_applicable:
                errors.append(f"required business case {case_id} cannot be not_applicable")
            elif not isinstance(result.get("replacement_case_id"), str):
                errors.append(f"not_applicable case {case_id} needs replacement_case_id")
            else:
                replacement = results_by_case.get(result["replacement_case_id"], [])
                if len(replacement) != 1 or replacement[0].get("status") != "passed":
                    errors.append(f"replacement for {case_id} has not passed")
            continue
        errors.append(f"required case {case_id} is {status or 'missing'}")
    for conflict in conflicts:
        if isinstance(conflict, Mapping) and conflict.get("status") == "unresolved":
            errors.append("unresolved design conflict remains")
    if install_status == "not_applicable":
        if install_replacement_status != "passed":
            errors.append("installation is not applicable but its replacement check did not pass")
    elif install_status != "passed":
        errors.append("installation status is not passed")
    for label, status in (("test", test_status), ("build", build_status)):
        if status not in {"passed", "not_applicable"}:
            errors.append(f"{label} status is not passed")
    for label, status in (("security", security_status), ("isolation", isolation_status)):
        if status != "passed":
            errors.append(f"{label} status is not passed")
    if not scope_confirmed:
        errors.append("scope confirmation is missing")
    if not design_confirmed:
        errors.append("design confirmation is missing")
    if not frontend_complete:
        errors.append("frontend coverage is incomplete")
    if not verification_complete:
        errors.append("verification evidence is incomplete")
    if page_delivery is not None:
        for page in page_delivery:
            if not isinstance(page, Mapping):
                errors.append("page delivery record is invalid")
                continue
            if page.get("actual_level") != page.get("required_level"):
                errors.append(
                    f"page {page.get('page_id')} has {page.get('actual_level')} but requires {page.get('required_level')}"
                )
            if page.get("render_mode") in {"webgl_3d", "mixed"} and page.get("actual_level") == "3d_ready":
                page_case_ids = set(page.get("case_ids", []))
                verified_case_ids = {
                    str(item.get("case_id"))
                    for item in case_results
                    if isinstance(item, Mapping) and item.get("_verified_evidence") is True
                }
                if not page_case_ids or not page_case_ids.issubset(verified_case_ids):
                    errors.append(f"page {page.get('page_id')} has no disk-revalidated 3D evidence")
    report = {
        "schema_version": "2.0",
        "revision": revision,
        "status": "failed" if errors else ("passed_with_waivers" if waived else "passed"),
        "errors": errors,
        "scope_confirmed": scope_confirmed,
        "design_confirmed": design_confirmed,
        "frontend_complete": frontend_complete,
        "verification_complete": verification_complete,
        "install_status": install_status,
        "install_replacement_status": install_replacement_status,
        "security_status": security_status,
        "isolation_status": isolation_status,
        "required_requirements": sorted(required_ids),
        "required_cases": [case.get("case_id") for case in required_cases if isinstance(case, Mapping)],
        "waived_cases": [result.get("case_id") for result in case_results if result.get("status") == "waived"],
    }
    if page_delivery is not None:
        report["page_delivery"] = [dict(item) for item in page_delivery]
    report["test_status"] = test_status
    report["build_status"] = build_status
    if project_id is not None:
        if not isinstance(project_id, str) or not project_id:
            raise DeliveryError("project_id must be a non-empty string")
        report["project_id"] = project_id
    return report


def _safe_relative(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise DeliveryError("manifest path must be a relative path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts:
        raise DeliveryError("manifest path is unsafe")
    if path.parts[0] == ".pixsembly":
        if len(path.parts) < 2 or path.parts[1] not in {"scope", "design", "assets", "frontend", "verification", "delivery"}:
            raise DeliveryError("manifest path points to an internal record that cannot be delivered")
        if any(part.startswith(".") for part in path.parts[1:]):
            raise DeliveryError("manifest path is unsafe")
    elif any(part.startswith(".") for part in path.parts):
        raise DeliveryError("manifest path is unsafe")
    return path.as_posix()


def _strict_delivery_project(root: Path) -> bool:
    """Enable the complete file-set check only for an initialized delivery."""

    required = (
        root / ".pixsembly/project.json",
        root / ".pixsembly/scope/pages.json",
        root / ".pixsembly/design/version.json",
        root / ".pixsembly/assets/registry.json",
        root / ".pixsembly/frontend/manifest.json",
        root / ".pixsembly/verification/criteria.json",
        root / ".pixsembly/verification/entrypoints.json",
        root / ".pixsembly/verification/acceptance.json",
    )
    return all(path.is_file() and not path.is_symlink() for path in required)


def _referenced_file_paths(root: Path, record: Mapping[str, Any], *fields: str) -> set[str]:
    paths: set[str] = set()
    for field in fields:
        values = record.get(field, [])
        if not isinstance(values, list):
            continue
        for item in values:
            if isinstance(item, Mapping) and isinstance(item.get("path"), str):
                paths.add(item["path"])
    return paths


def _required_delivery_files(root: Path) -> set[str]:
    """Return the complete safe file set for an initialized project."""

    required: set[str] = {
        ".pixsembly/scope/pages.json",
        ".pixsembly/design/version.json",
        ".pixsembly/assets/registry.json",
        ".pixsembly/frontend/manifest.json",
        ".pixsembly/frontend/write-plan.json",
        ".pixsembly/verification/criteria.json",
        ".pixsembly/verification/entrypoints.json",
        ".pixsembly/verification/acceptance.json",
        ".pixsembly/verification/cases.json",
        ".pixsembly/verification/final-report.json",
        ".pixsembly/delivery/runbook.md",
    }
    stage_gate_path = root / STAGE_GATE_PATH
    if stage_gate_path.is_file() and not stage_gate_path.is_symlink():
        required.add(STAGE_GATE_PATH)
    try:
        design = read_json(root / ".pixsembly/design/version.json")
        assets = read_json(root / ".pixsembly/assets/registry.json")
        frontend = read_json(root / ".pixsembly/frontend/manifest.json")
    except Exception as exc:
        raise DeliveryError("cannot determine the complete delivery file set") from exc

    def add_project_file(value: Any) -> None:
        if not isinstance(value, str) or not value or Path(value).is_absolute() or "\\" in value:
            return
        path = Path(value)
        if ".." in path.parts or "." in path.parts:
            raise DeliveryError(f"referenced delivery path is unsafe: {value}")
        required.add(path.as_posix())

    def read_referenced_records(field: str, schema: str, collection: str) -> list[Mapping[str, Any]]:
        values: list[Mapping[str, Any]] = []
        references = design.get(field, []) if isinstance(design, Mapping) else []
        if not isinstance(references, list):
            return values
        for reference in references:
            if not isinstance(reference, Mapping) or not isinstance(reference.get("path"), str):
                continue
            add_project_file(reference["path"])
            path = root / reference["path"]
            if path.is_symlink() or not path.is_file():
                raise DeliveryError(f"referenced delivery record is missing: {reference['path']}")
            try:
                record = read_json(path)
                validate_document(record, schema)
            except Exception as exc:
                raise DeliveryError(f"referenced delivery record is invalid: {reference['path']}") from exc
            if isinstance(record, Mapping):
                values.extend(item for item in record.get(collection, []) if isinstance(item, Mapping))
        return values
    if isinstance(design, Mapping):
        required.update(
            _referenced_file_paths(
                root,
                design,
                "page_specs",
                "prototypes",
                "inputs",
                "outputs",
                "scene_specs",
                "entity_specs",
                "measurements",
                "timelines",
                "state_matrices",
            )
        )
        document = design.get("design_document")
        if isinstance(document, Mapping) and isinstance(document.get("path"), str):
            required.add(document["path"])
        elif isinstance(document, str):
            required.add(document)
        for field in ("tokens", "reconciliation"):
            reference = design.get(field)
            if isinstance(reference, Mapping) and isinstance(reference.get("path"), str):
                required.add(reference["path"])
            elif isinstance(reference, str):
                required.add(reference)
        scene_records = read_referenced_records("scene_specs", "scene.schema.json", "scenes")
        entity_records = read_referenced_records("entity_specs", "entity.schema.json", "entities")
        measurement_records = read_referenced_records("measurements", "measurement.schema.json", "measurements")
        read_referenced_records("timelines", "timeline.schema.json", "timelines")
        read_referenced_records("state_matrices", "state-matrix.schema.json", "matrices")
        for scene in scene_records:
            renderer = scene.get("renderer")
            if isinstance(renderer, Mapping):
                add_project_file(renderer.get("entrypoint"))
                for dependency in renderer.get("runtime_dependencies", []) if isinstance(renderer.get("runtime_dependencies", []), list) else []:
                    if isinstance(dependency, Mapping):
                        add_project_file(dependency.get("path"))
            capabilities = scene.get("capability_requirements")
            if isinstance(capabilities, Mapping):
                for font in capabilities.get("fonts", []) if isinstance(capabilities.get("fonts", []), list) else []:
                    add_project_file(font)
            observation = scene.get("performance_observation")
            if isinstance(observation, Mapping):
                add_project_file(observation.get("renderer_receipt_path"))
        for entity in entity_records:
            for state in entity.get("states", []) if isinstance(entity.get("states", []), list) else []:
                if not isinstance(state, Mapping):
                    continue
                for source in state.get("source_files", []) if isinstance(state.get("source_files", []), list) else []:
                    add_project_file(source)
                for reference in state.get("source_references", []) if isinstance(state.get("source_references", []), list) else []:
                    if isinstance(reference, Mapping):
                        add_project_file(reference.get("path"))
        for measurement in measurement_records:
            add_project_file(measurement.get("input_path"))
            add_project_file(measurement.get("evidence_path"))
            typography = measurement.get("typography")
            if isinstance(typography, Mapping):
                add_project_file(typography.get("font_file"))
            proof = measurement.get("measurement_proof")
            if isinstance(proof, Mapping):
                add_project_file(proof.get("tool_path"))
                add_project_file(proof.get("receipt_path"))
    if isinstance(assets, Mapping):
        for asset in assets.get("assets", []):
            if not isinstance(asset, Mapping):
                continue
            for field in ("source_path", "public_path"):
                value = asset.get(field)
                if isinstance(value, str) and not Path(value).is_absolute():
                    required.add(value)
            for reference in asset.get("source_files", []) if isinstance(asset.get("source_files", []), list) else []:
                if isinstance(reference, Mapping) and isinstance(reference.get("path"), str) and not Path(reference["path"]).is_absolute():
                    required.add(reference["path"])
            for state in asset.get("states", []) if isinstance(asset.get("states", []), list) else []:
                if not isinstance(state, Mapping):
                    continue
                for reference in state.get("source_files", []) if isinstance(state.get("source_files", []), list) else []:
                    if isinstance(reference, Mapping) and isinstance(reference.get("path"), str) and not Path(reference["path"]).is_absolute():
                        required.add(reference["path"])
            for view in asset.get("views", []) if isinstance(asset.get("views", []), list) else []:
                if not isinstance(view, Mapping):
                    continue
                reference = view.get("source_file")
                if isinstance(reference, Mapping) and isinstance(reference.get("path"), str) and not Path(reference["path"]).is_absolute():
                    required.add(reference["path"])
            model_spec = asset.get("model_spec")
            if isinstance(model_spec, Mapping):
                materials = model_spec.get("materials")
                if isinstance(materials, Mapping):
                    for texture in materials.get("textures", []) if isinstance(materials.get("textures", []), list) else []:
                        if isinstance(texture, Mapping):
                            reference = texture.get("file")
                            if isinstance(reference, Mapping) and isinstance(reference.get("path"), str) and not Path(reference["path"]).is_absolute():
                                required.add(reference["path"])
                animations = model_spec.get("animations")
                if isinstance(animations, Mapping):
                    for clip in animations.get("clips", []) if isinstance(animations.get("clips", []), list) else []:
                        if isinstance(clip, Mapping):
                            for reference in clip.get("source_files", []) if isinstance(clip.get("source_files", []), list) else []:
                                if isinstance(reference, Mapping) and isinstance(reference.get("path"), str) and not Path(reference["path"]).is_absolute():
                                    required.add(reference["path"])
                processing = model_spec.get("processing")
                if isinstance(processing, Mapping):
                    for step in processing.get("steps", []) if isinstance(processing.get("steps", []), list) else []:
                        if isinstance(step, Mapping):
                            for reference in step.get("inputs", []) if isinstance(step.get("inputs", []), list) else []:
                                if isinstance(reference, Mapping) and isinstance(reference.get("path"), str) and not Path(reference["path"]).is_absolute():
                                    required.add(reference["path"])
                            for reference in step.get("outputs", []) if isinstance(step.get("outputs", []), list) else []:
                                if isinstance(reference, Mapping) and isinstance(reference.get("path"), str) and not Path(reference["path"]).is_absolute():
                                    required.add(reference["path"])
    if isinstance(frontend, Mapping):
        for item in frontend.get("files", []):
            if isinstance(item, Mapping) and isinstance(item.get("path"), str):
                required.add(item["path"])
    for directory_name in ("runs", "evidence", "screenshots", "diffs"):
        directory = root / ".pixsembly" / "verification" / directory_name
        if directory.is_dir() and not directory.is_symlink():
            for path in directory.rglob("*"):
                if path.is_file() and not path.is_symlink():
                    required.add(path.relative_to(root).as_posix())
    return required


def _check_real_components(root: Path, relative: str) -> None:
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise DeliveryError(f"delivery path contains a symbolic link: {relative}")


def build_manifest(
    project_root: Path,
    *,
    project_id: str,
    files: Sequence[str],
    report: Mapping[str, Any],
    design_version: str | None = None,
    revision: int = 0,
    report_path: str = ".pixsembly/verification/final-report.json",
) -> dict[str, Any]:
    root = Path(project_root)
    if not isinstance(report, Mapping) or report.get("status") not in {"passed", "passed_with_waivers"}:
        raise DeliveryError("delivery report does not permit a manifest")
    try:
        validate_document(dict(report), "final-report.schema.json")
    except Exception as exc:
        raise DeliveryError("delivery report does not match the final report Schema") from exc
    if report.get("project_id") != project_id:
        raise DeliveryError("delivery report project_id does not match manifest project")
    if report.get("revision") != revision:
        raise DeliveryError("delivery report revision does not match manifest revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise DeliveryError("manifest revision is invalid")
    if not isinstance(report_path, str) or report_path != ".pixsembly/verification/final-report.json":
        raise DeliveryError("report_path must point to the final report")
    report_file = root / report_path
    _check_real_components(root, report_path)
    if report_file.is_symlink() or not report_file.is_file():
        raise DeliveryError("final report must already be stored on disk")
    try:
        stored_report = read_json(report_file)
    except Exception as exc:
        raise DeliveryError("final report is invalid JSON") from exc
    if not isinstance(stored_report, Mapping) or canonical_json(stored_report) != canonical_json(report):
        raise DeliveryError("stored final report does not match the supplied report")
    required_files = _required_delivery_files(root) if _strict_delivery_project(root) else set()
    if required_files:
        unsafe = [relative for relative in required_files if Path(relative).is_absolute()]
        if unsafe:
            raise DeliveryError("delivery file set contains an absolute path")
        supplied = {_safe_relative(raw_path) for raw_path in files}
        missing = sorted(required_files - supplied)
        if missing:
            raise DeliveryError("delivery manifest is missing required files: " + ", ".join(missing))
    records: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for raw_path in files:
        relative = _safe_relative(raw_path)
        if relative in seen_paths:
            raise DeliveryError(f"delivery file is listed more than once: {relative}")
        seen_paths.add(relative)
        _check_real_components(root, relative)
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise DeliveryError(f"delivery file is not a regular file: {relative}")
        records.append({"path": relative, "sha256": sha256_file(path), "size": path.stat().st_size})
    manifest = {
        "schema_version": "2.0",
        "project_id": project_id,
        "revision": revision,
        "status": report["status"],
        "report_path": report_path,
        "design_version": design_version,
        "report_sha256": sha256_file(report_file),
        "files": records,
    }
    validate_document(manifest, "delivery.schema.json")
    return manifest


def verify_manifest(project_root: Path, manifest: Mapping[str, Any], *, expected_project_id: str | None = None, expected_revision: int | None = None) -> bool:
    root = Path(project_root)
    if not isinstance(manifest, Mapping):
        raise DeliveryError("manifest is invalid")
    try:
        validate_document(dict(manifest), "delivery.schema.json")
    except Exception as exc:
        raise DeliveryError("manifest is invalid") from exc
    if expected_project_id is not None and manifest.get("project_id") != expected_project_id:
        raise DeliveryError("manifest project_id does not match project")
    if manifest.get("report_path") != ".pixsembly/verification/final-report.json":
        raise DeliveryError("manifest must point to the final report")
    if expected_revision is not None and manifest.get("revision") != expected_revision:
        raise DeliveryError("manifest revision does not match project")
    report_path = root / str(manifest["report_path"])
    _check_real_components(root, str(manifest["report_path"]))
    if report_path.is_symlink() or not report_path.is_file():
        raise DeliveryError("final report is missing")
    try:
        report = read_json(report_path)
    except Exception as exc:
        raise DeliveryError("final report is invalid JSON") from exc
    if not isinstance(report, Mapping) or report.get("status") != manifest.get("status"):
        raise DeliveryError("final report status does not match manifest")
    try:
        validate_document(dict(report), "final-report.schema.json")
    except Exception as exc:
        raise DeliveryError("final report does not match its Schema") from exc
    if report.get("project_id") != manifest.get("project_id"):
        raise DeliveryError("final report project_id does not match manifest")
    if report.get("revision") != manifest.get("revision"):
        raise DeliveryError("final report revision does not match manifest")
    stage_reference = report.get("stage_gates")
    if _strict_delivery_project(root) and not isinstance(stage_reference, Mapping):
        raise DeliveryError("final report has no stage-gate reference")
    if isinstance(stage_reference, Mapping):
        try:
            verify_stage_gates(
                root,
                project_id=str(manifest.get("project_id")),
                revision=int(manifest.get("revision", 0)),
                report=report,
                expected=stage_reference,
            )
        except (StageGateError, ValueError) as exc:
            raise DeliveryError("stage-gate evidence is missing or stale") from exc
    if "errors" not in report or report.get("errors"):
        raise DeliveryError("final report contains errors")
    if "scope_confirmed" not in report or not all(
        isinstance(report.get(field), bool) and report.get(field) for field in
        ("scope_confirmed", "design_confirmed", "frontend_complete", "verification_complete")
    ):
        raise DeliveryError("final report is missing completion evidence")
    if report.get("install_status") == "not_applicable":
        if report.get("install_replacement_status") != "passed":
            raise DeliveryError("final report has no passed static replacement check")
    elif report.get("install_status") != "passed":
        raise DeliveryError("final report contains an installation status that is not passed")
    for field in ("test_status", "build_status"):
        if field not in report or report.get(field) not in {"passed", "not_applicable"}:
            raise DeliveryError(f"final report contains a {field} that is not passed")
    if any(report.get(field) != "passed" for field in ("security_status", "isolation_status")):
        raise DeliveryError("final report contains a security or isolation status that is not passed")
    if sha256_file(report_path) != manifest.get("report_sha256"):
        raise DeliveryError("final report changed")
    files = manifest.get("files")
    seen_paths: set[str] = set()
    for raw in files:
        relative = _safe_relative(raw.get("path"))
        if relative in seen_paths:
            raise DeliveryError(f"delivery file is listed more than once: {relative}")
        seen_paths.add(relative)
        _check_real_components(root, relative)
        path = root / relative
        if path.is_symlink() or not path.is_file() or sha256_file(path) != raw.get("sha256") or path.stat().st_size != raw.get("size"):
            raise DeliveryError(f"delivery file changed: {relative}")
    if _strict_delivery_project(root):
        required_files = _required_delivery_files(root)
        missing = sorted(required_files - seen_paths)
        if missing:
            raise DeliveryError("delivery manifest is missing required files: " + ", ".join(missing))
    return True


__all__ = [
    "DeliveryError",
    "VerifiedCaseEvidence",
    "build_manifest",
    "check_delivery",
    "derive_candidate_page_delivery",
    "derive_page_delivery",
    "derive_report_page_delivery",
    "evaluate_delivery",
    "verify_delivery_manifest",
    "verify_manifest",
]

check_delivery = evaluate_delivery
verify_delivery_manifest = verify_manifest
