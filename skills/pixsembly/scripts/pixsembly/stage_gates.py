"""Versioned gates for the implementation stages used by delivery checks."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .actions import action_spec_sha256
from .contracts import atomic_write_json, canonical_json, read_json, sha256_file, validate_document


class StageGateError(RuntimeError):
    """Raised when a stage-gate record is missing or no longer current."""


STAGE_GATE_PATH = ".pixsembly/verification/stage-gates.json"
_INPUT_FILES = (
    ".pixsembly/scope/pages.json",
    ".pixsembly/design/version.json",
    ".pixsembly/assets/registry.json",
    ".pixsembly/frontend/manifest.json",
    ".pixsembly/verification/criteria.json",
    ".pixsembly/verification/entrypoints.json",
    ".pixsembly/verification/acceptance.json",
    ".pixsembly/verification/cases.json",
)
_STAGES = (
    ("A", "protocol_and_inputs", ("scope", "design", "assets", "frontend")),
    ("B", "browser_and_scene", ("verification",)),
    ("C", "delivery_recalculation", ("verification", "delivery")),
    ("D", "skill_package", ("delivery",)),
)


def _path(root: Path, relative: str) -> Path:
    path = Path(root) / relative
    if path.is_symlink() or not path.is_file():
        raise StageGateError(f"stage-gate file is missing: {relative}")
    return path


def _file_records(root: Path, paths: tuple[str, ...] | list[str]) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    for relative in paths:
        path = _path(root, relative)
        records.append({"path": relative, "sha256": sha256_file(path)})
    return records


def _gate_input_sha256(root: Path, project_id: str, revision: int) -> str:
    payload = {
        "schema_version": "1.0",
        "project_id": project_id,
        "revision": revision,
        "files": _file_records(root, list(_INPUT_FILES)),
    }
    import hashlib

    return "sha256:" + hashlib.sha256(canonical_json(payload)).hexdigest()


def _queue_actions(root: Path) -> list[dict[str, str]]:
    path = Path(root) / ".pixsembly/actions/queue.json"
    if path.is_symlink() or not path.is_file():
        return []
    try:
        queue = read_json(path)
    except Exception:
        return []
    if not isinstance(queue, list):
        return []
    result: list[dict[str, str]] = []
    for action in queue:
        if not isinstance(action, Mapping):
            continue
        action_id = action.get("action_id")
        phase = action.get("phase")
        if not isinstance(action_id, str) or not isinstance(phase, str):
            continue
        result.append({
            "action_id": action_id,
            "phase": phase,
            "action_spec_sha256": action_spec_sha256(action),
        })
    return result


def _commands(root: Path) -> list[dict[str, Any]]:
    history = Path(root) / ".pixsembly/actions/history"
    if history.is_symlink() or not history.is_dir():
        return []
    result: list[dict[str, Any]] = []
    for path in sorted(history.glob("*.result.json")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            record = read_json(path)
        except Exception:
            continue
        runtime = record.get("runtime") if isinstance(record, Mapping) else None
        if not isinstance(runtime, Mapping):
            continue
        argv = runtime.get("argv")
        purpose = runtime.get("purpose")
        if not isinstance(argv, list) or not argv or any(not isinstance(item, str) for item in argv):
            continue
        if purpose not in {"install", "start", "test", "build"}:
            continue
        result.append({
            "path": path.relative_to(root).as_posix(),
            "sha256": sha256_file(path),
            "argv": list(argv),
            "purpose": purpose,
            "status": str(record.get("status", "unknown")),
            "exit_code": runtime.get("exit_code") if isinstance(runtime.get("exit_code"), int) else None,
        })
    return result


def _strict_project(root: Path) -> bool:
    """Use evidence-level gates for initialized projects.

    Small unit fixtures intentionally exercise the hash-chain code without a
    full Pixsembly project.  Production projects have `.pixsembly/project.json`
    and must satisfy the stronger checks below.
    """

    project = Path(root) / ".pixsembly/project.json"
    return project.is_file() and not project.is_symlink()


def _completed_action_phases(root: Path) -> set[str]:
    path = Path(root) / ".pixsembly/actions/queue.json"
    if path.is_symlink() or not path.is_file():
        return set()
    try:
        queue = read_json(path)
    except Exception:
        return set()
    if not isinstance(queue, list):
        return set()
    return {
        str(item.get("phase"))
        for item in queue
        if isinstance(item, Mapping)
        and item.get("status") == "completed"
        and isinstance(item.get("phase"), str)
    }


def _successful_command_purposes(root: Path) -> set[str]:
    return {
        str(item.get("purpose"))
        for item in _commands(root)
        if item.get("status") == "completed" and item.get("exit_code") == 0
    }


def _stage_status(stage_id: str, root: Path, report: Mapping[str, Any]) -> tuple[str, list[str], list[str]]:
    if stage_id == "A":
        files = list(_INPUT_FILES[:4])
        try:
            _file_records(root, files)
        except StageGateError:
            return "not_run", files, ["scope/design/assets/frontend inputs are missing"]
        if _strict_project(root) and not {"scope", "design", "assets", "frontend"}.issubset(_completed_action_phases(root)):
            return "not_run", files, ["scope, design, assets and frontend actions are not all completed"]
        return "passed", files, ["input files are current and schema-checked before delivery"]
    if stage_id == "B":
        files = list(_INPUT_FILES[4:])
        try:
            _file_records(root, files)
        except StageGateError:
            return "not_run", files, ["verification records are missing"]
        if report.get("verification_complete") is not True:
            return "not_run", files, ["browser or scene cases are not all passed"]
        if _strict_project(root):
            try:
                from .verification import latest_case_results
                from .delivery import _verify_evidence_files

                cases = read_json(Path(root) / ".pixsembly/verification/cases.json")
                design_path = Path(root) / ".pixsembly/design/version.json"
                design = read_json(design_path) if design_path.is_file() and not design_path.is_symlink() else None
                current = latest_case_results(
                    Path(root),
                    project_id=str(report.get("project_id")),
                    revision=int(report.get("revision", 0)),
                )
                required = [item.get("case_id") for item in cases.get("cases", []) if isinstance(item, Mapping)]
                if not required or any(current.get(case_id, {}).get("status") not in {"passed", "waived"} for case_id in required):
                    return "not_run", files, ["current verification results do not cover every required case"]
                case_by_id = {
                    str(item.get("case_id")): item
                    for item in cases.get("cases", [])
                    if isinstance(item, Mapping) and isinstance(item.get("case_id"), str)
                }
                for case_id in required:
                    case = case_by_id.get(str(case_id))
                    result = current.get(str(case_id))
                    if not isinstance(case, Mapping) or not isinstance(result, Mapping):
                        return "not_run", files, ["current verification result cannot be bound to its case"]
                    if case.get("render_mode") in {"webgl_3d", "mixed"} and result.get("status") == "waived":
                        return "not_run", files, ["3D verification cases cannot be waived"]
                    _verify_evidence_files(Path(root), result, case, design)
            except Exception:
                return "not_run", files, ["current verification results cannot be revalidated"]
        return "passed", files, ["unsupported browser or scene actions remain not_run"]
    if stage_id == "C":
        files = [".pixsembly/verification/cases.json"]
        if report.get("status") not in {"passed", "passed_with_waivers"} or report.get("errors"):
            return "not_run", files, ["delivery report is not successful"]
        if _strict_project(root):
            if not {"test", "build"}.issubset(_successful_command_purposes(root)):
                return "not_run", files, ["successful test and build command records are missing"]
            try:
                from .delivery import _verify_evidence_files, derive_page_delivery
                from .verification import latest_case_results

                cases_record = read_json(Path(root) / ".pixsembly/verification/cases.json")
                design_path = Path(root) / ".pixsembly/design/version.json"
                design = read_json(design_path) if design_path.is_file() and not design_path.is_symlink() else None
                current = latest_case_results(
                    Path(root),
                    project_id=str(report.get("project_id")),
                    revision=int(report.get("revision", 0)),
                )
                required_cases = [item for item in cases_record.get("cases", []) if isinstance(item, Mapping)]
                verified = [
                    _verify_evidence_files(Path(root), current[str(item["case_id"])], item, design)
                    for item in required_cases
                    if isinstance(item.get("case_id"), str) and item.get("case_id") in current
                ]
                page_records = derive_page_delivery(pages=read_json(Path(root) / ".pixsembly/scope/pages.json"), required_cases=required_cases, verified_results=verified)
                if any(item.get("status") != "passed" or item.get("actual_level") != item.get("required_level") for item in page_records):
                    return "not_run", files, ["page delivery has not been derived from verified evidence"]
            except Exception:
                return "not_run", files, ["delivery evidence cannot be revalidated"]
        return "passed", files, ["old results, partial outputs and unsigned external responses are rejected"]
    files = [".pixsembly/frontend/manifest.json"]
    install_status = report.get("install_status")
    replacement = report.get("install_replacement_status")
    if install_status == "passed" or (install_status == "not_applicable" and replacement == "passed"):
        if _strict_project(root) and install_status == "passed" and "install" not in _successful_command_purposes(root):
            return "not_run", files, ["successful Skill package install command record is missing"]
        return "passed", files, ["Skill package verification is independent from page completion"]
    return "not_run", files, ["Skill package has not passed its package-outside-install check"]


def _stage_body(stage: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in stage.items() if key != "gate_sha256"}


def _record_body(record: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in record.items() if key != "record_sha256"}


def build_stage_gates(root: Path, report: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(report, Mapping):
        raise StageGateError("stage gates require a final report")
    project_id = report.get("project_id")
    revision = report.get("revision")
    if not isinstance(project_id, str) or not project_id or not isinstance(revision, int) or isinstance(revision, bool):
        raise StageGateError("stage gates are not bound to a project revision")
    stages: list[dict[str, Any]] = []
    previous: str | None = None
    for stage_id, name, phases in _STAGES:
        status, files, negative_conditions = _stage_status(stage_id, root, report)
        stage = {
            "stage_id": stage_id,
            "name": name,
            "required_phases": list(phases),
            "status": status,
            "files": _file_records(root, files),
            "negative_conditions": negative_conditions,
        }
        if previous is not None:
            stage["previous_gate_sha256"] = previous
        import hashlib

        stage["gate_sha256"] = "sha256:" + hashlib.sha256(canonical_json(_stage_body(stage))).hexdigest()
        previous = stage["gate_sha256"]
        stages.append(stage)
    record: dict[str, Any] = {
        "schema_version": "1.0",
        "project_id": project_id,
        "revision": revision,
        "gate_input_sha256": _gate_input_sha256(root, project_id, revision),
        "actions": _queue_actions(root),
        "commands": _commands(root),
        "stages": stages,
    }
    import hashlib

    record["record_sha256"] = "sha256:" + hashlib.sha256(canonical_json(_record_body(record))).hexdigest()
    validate_document(record, "stage-gates.schema.json")
    path = Path(root) / STAGE_GATE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, record)
    return record


def stage_gate_reference(root: Path) -> dict[str, str]:
    path = _path(Path(root), STAGE_GATE_PATH)
    return {"path": STAGE_GATE_PATH, "sha256": sha256_file(path)}


def verify_stage_gates(
    root: Path,
    *,
    project_id: str,
    revision: int,
    report: Mapping[str, Any],
    expected: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    path = _path(Path(root), STAGE_GATE_PATH)
    try:
        record = read_json(path)
        validate_document(record, "stage-gates.schema.json")
    except Exception as exc:
        raise StageGateError("stage-gate record is invalid") from exc
    if record.get("project_id") != project_id or record.get("revision") != revision:
        raise StageGateError("stage-gate record is bound to another revision")
    if expected is not None and (
        expected.get("path") != STAGE_GATE_PATH or expected.get("sha256") != sha256_file(path)
    ):
        raise StageGateError("stage-gate reference is stale")
    import hashlib

    if record.get("record_sha256") != "sha256:" + hashlib.sha256(canonical_json(_record_body(record))).hexdigest():
        raise StageGateError("stage-gate record checksum is invalid")
    if record.get("gate_input_sha256") != _gate_input_sha256(Path(root), project_id, revision):
        raise StageGateError("stage-gate input files changed")
    current_actions = _queue_actions(Path(root))
    if record.get("actions") != current_actions:
        raise StageGateError("stage-gate action definitions changed")
    if record.get("commands") != _commands(Path(root)):
        raise StageGateError("stage-gate command records changed")
    expected_stages: list[Mapping[str, Any]] = []
    previous: str | None = None
    for stage_id, name, phases in _STAGES:
        status, files, negative_conditions = _stage_status(stage_id, Path(root), report)
        stage = {
            "stage_id": stage_id,
            "name": name,
            "required_phases": list(phases),
            "status": status,
            "files": _file_records(Path(root), files),
            "negative_conditions": negative_conditions,
        }
        if previous is not None:
            stage["previous_gate_sha256"] = previous
        stage["gate_sha256"] = "sha256:" + hashlib.sha256(canonical_json(_stage_body(stage))).hexdigest()
        expected_stages.append(stage)
        previous = stage["gate_sha256"]
    if record.get("stages") != expected_stages:
        raise StageGateError("stage-gate statuses or evidence changed")
    if any(stage.get("status") != "passed" for stage in expected_stages):
        raise StageGateError("required stage gate is not passed")
    return {"path": STAGE_GATE_PATH, "sha256": sha256_file(path), "stages": [stage["stage_id"] for stage in expected_stages]}


__all__ = ["STAGE_GATE_PATH", "StageGateError", "build_stage_gates", "stage_gate_reference", "verify_stage_gates"]
