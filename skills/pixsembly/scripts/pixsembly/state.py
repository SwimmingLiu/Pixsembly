"""Project state and action lifecycle for the public Pixsembly CLI."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import hashlib
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .actions import ActionFormatError, _PHASE_KINDS, action_spec_sha256, new_action, validate_action_id
from .contracts import ContractError, atomic_write_json, canonical_json, read_json, sha256_file, validate_document
from .locks import project_lock
from .snapshots import SnapshotError, copy_byte_snapshot
from .journal import recover_journals, update_journal_entry, write_journal_entry


class StateError(RuntimeError):
    """Raised when a project record or input violates the lifecycle rules."""


class ActionUnavailable(StateError):
    """Raised when an action is not ready for the requested operation."""


class InputChanged(StateError):
    """Raised when an input no longer matches the claimed bytes and file identity."""


class CandidateOutsideScratch(StateError):
    """Raised when a result is not a regular file inside its execution scratch."""


class LeaseExpired(StateError):
    """Raised when an execution lease has elapsed."""


_EXECUTION_ID_PATTERN = re.compile(r"^exec-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$")


def is_safe_execution_id(value: Any) -> bool:
    """Return whether an execution id is safe for path derivation."""

    return isinstance(value, str) and _EXECUTION_ID_PATTERN.fullmatch(value) is not None


def _root(project_root: Path) -> Path:
    root = Path(project_root)
    try:
        metadata = os.lstat(root)
    except OSError as exc:
        raise StateError(f"project root is not available: {root}") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise StateError("project root must be a directory")
    return root


def _ensure_directory(path: Path) -> None:
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        path.mkdir(parents=True)
        metadata = os.lstat(path)
    except OSError as exc:
        raise StateError(f"cannot inspect directory: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise StateError(f"expected a directory: {path}")


def _pixsembly(root: Path) -> Path:
    directory = root / ".pixsembly"
    _ensure_directory(directory)
    return directory


def _relative(root: Path, path: Path) -> str:
    return Path(os.path.realpath(path)).relative_to(Path(os.path.realpath(root))).as_posix()


def _regular_input(path: Path) -> os.stat_result:
    try:
        metadata = os.lstat(path)
    except OSError as exc:
        raise StateError(f"cannot inspect input: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode):
        raise StateError(f"input is a symbolic link: {path}")
    if not stat.S_ISREG(metadata.st_mode):
        raise StateError(f"input must be a regular file: {path}")
    return metadata


def _input_record(path: Path, kind: str) -> dict[str, Any]:
    metadata = _regular_input(path)
    return {
        "path": str(path),
        "kind": kind,
        "sha256": sha256_file(path),
        "device": metadata.st_dev,
        "inode": metadata.st_ino,
    }


def _project_path(root: Path) -> Path:
    return _pixsembly(root) / "project.json"


def _queue_path(root: Path) -> Path:
    return _pixsembly(root) / "actions" / "queue.json"


def _current_path(root: Path) -> Path:
    return _pixsembly(root) / "actions" / "current.json"


def _load_project(root: Path) -> dict[str, Any]:
    try:
        value = read_json(_project_path(root))
        validate_document(value, "project.schema.json")
    except (ContractError, FileNotFoundError) as exc:
        raise StateError("project.json is missing or invalid") from exc
    status = value.get("status")
    outcome = value.get("completion_outcome")
    if status == "completed" and outcome not in {"passed", "passed_with_waivers"}:
        raise StateError("completed project must have a completion outcome")
    if status != "completed" and outcome is not None:
        raise StateError("unfinished project cannot have a completion outcome")
    authorization = value.get("authorization") or {}
    if authorization.get("path") != ".pixsembly/scope/authorization.json":
        raise StateError("project authorization path is invalid")
    active = value.get("active_authorization")
    confirmation = value.get("authorization_confirmation")
    if active is not None and confirmation is None:
        raise StateError("active authorization must have a confirmation")
    if active is not None and active.get("path") != ".pixsembly/scope/authorization.json":
        raise StateError("active authorization path is invalid")
    return value


def _save_project(root: Path, project: dict[str, Any]) -> None:
    project["revision"] = int(project.get("revision", 0)) + 1
    validate_document(project, "project.schema.json")
    atomic_write_json(_project_path(root), project)


def _refresh_completed_revision(root: Path) -> dict[str, Any]:
    """Move a completed project to a new revision when a source changed.

    A completed record is immutable evidence.  If one of its source files is
    replaced or edited later, the evidence cannot continue to describe the
    project.  The first state-reading operation records a new revision and
    creates a fresh action instead of silently reusing the old delivery.
    """

    project = _load_project(root)
    if project.get("status") != "completed":
        return project
    changed = False
    completion_sources = project.get("completion_sources")
    if isinstance(completion_sources, Mapping):
        for relative, expected_sha in completion_sources.items():
            relative_path = Path(relative) if isinstance(relative, str) else None
            if (
                relative_path is None
                or relative_path.is_absolute()
                or ".." in relative_path.parts
                or "\\" in relative
                or not isinstance(expected_sha, str)
            ):
                changed = True
                break
            try:
                path = root / relative_path
                _regular_input(path)
                if sha256_file(path) != expected_sha:
                    changed = True
                    break
            except (StateError, ContractError, OSError):
                changed = True
                break
    current_inputs: list[dict[str, Any]] = []
    for item in project.get("inputs", []):
        try:
            current = _input_record(Path(item["path"]), item.get("kind", "project_material"))
        except (StateError, ContractError, OSError):
            changed = True
            current_inputs.append(dict(item))
            continue
        current_inputs.append(current)
        if current.get("sha256") != item.get("sha256") or current.get("device") != item.get("device") or current.get("inode") != item.get("inode"):
            changed = True
    if not changed:
        return project
    queue = _load_queue(root)
    new_id = f"{project['project_id']}:revision-{int(project.get('revision', 0)) + 1}-{uuid.uuid4().hex[:12]}"
    replacement = new_action(
        project_id=project["project_id"],
        action_id=new_id,
        kind="author_file",
        inputs=current_inputs,
        phase="frontend",
    )
    # Keep the old completed evidence for audit, but make the replacement
    # relationship explicit so completion cannot count both revisions.
    for old in queue:
        if old.get("status") == "completed" and old.get("action_id") == project.get("current_action_id"):
            old["superseded_by"] = new_id
    queue.append(replacement)
    project["inputs"] = current_inputs
    project["status"] = "stale"
    project["completion_outcome"] = None
    project["completion_sources"] = None
    project["current_action_id"] = new_id
    _save_queue(root, queue)
    _save_project(root, project)
    return project


def _load_queue(root: Path) -> list[dict[str, Any]]:
    try:
        value = read_json(_queue_path(root))
        validate_document(value, "queue.schema.json")
    except ContractError as exc:
        raise StateError("action queue is missing or invalid") from exc
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise StateError("action queue must be an array of objects")
    identifiers: set[str] = set()
    graph: dict[str, list[str]] = {}
    try:
        project_id = read_json(_project_path(root)).get("project_id")
    except Exception:
        project_id = None
    for item in value:
        if project_id is not None and item.get("project_id") != project_id:
            raise StateError("action queue contains another project")
        contract = item.get("output_contract")
        if not isinstance(contract, Mapping) or contract.get("producer") != item.get("kind"):
            raise StateError("action queue contains an invalid output contract")
        phase = item.get("phase")
        if phase not in {"scope", "design", "assets", "frontend", "verification", "delivery", "user"}:
            raise StateError("action queue contains an invalid phase")
        if item.get("kind") not in _PHASE_KINDS.get(phase, set()):
            raise StateError(f"action queue contains an invalid kind for phase: {phase}")
        if item.get("scope_required") is not (phase not in {"scope", "user"}):
            raise StateError("action scope requirement does not match its phase")
        roots = contract.get("allowed_output_roots")
        if not isinstance(roots, list) or not roots or any(
            not isinstance(root_name, str) or not root_name.startswith(".pixsembly/")
            for root_name in roots
        ):
            raise StateError("action queue contains unsafe output roots")
        identifier = item.get("action_id")
        try:
            validate_action_id(identifier)
        except ActionFormatError as exc:
            raise StateError("action queue contains an invalid action_id") from exc
        if item.get("action_spec_sha256") != action_spec_sha256(item):
            raise StateError(f"action queue contains a changed action specification: {identifier}")
        if identifier in identifiers:
            raise StateError(f"action queue contains duplicate action_id: {identifier}")
        identifiers.add(identifier)
        dependencies = item.get("depends_on", [])
        if not isinstance(dependencies, list) or any(not isinstance(dep, str) for dep in dependencies):
            raise StateError(f"action {identifier} has invalid depends_on")
        graph[identifier] = list(dependencies)
    unknown = sorted({dependency for dependencies in graph.values() for dependency in dependencies if dependency not in identifiers})
    if unknown:
        raise StateError("action queue references unknown dependencies: " + ", ".join(unknown))
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(identifier: str) -> None:
        if identifier in visiting:
            raise StateError("action queue dependency graph contains a cycle")
        if identifier in visited:
            return
        visiting.add(identifier)
        for dependency in graph[identifier]:
            visit(dependency)
        visiting.remove(identifier)
        visited.add(identifier)

    for identifier in graph:
        visit(identifier)
    return value


def _save_queue(root: Path, queue: list[dict[str, Any]]) -> None:
    actions_dir = _pixsembly(root) / "actions"
    _ensure_directory(actions_dir)
    atomic_write_json(_queue_path(root), queue)
    current = next(
        (item for item in queue if item.get("status") in {"running", "ready", "waiting_for_user", "stale"}),
        queue[-1] if queue else {"status": "completed"},
    )
    atomic_write_json(_current_path(root), current)


def _dependencies_completed(action: Mapping[str, Any], queue: list[Mapping[str, Any]]) -> bool:
    dependencies = action.get("depends_on", [])
    if dependencies is None:
        return True
    if not isinstance(dependencies, list):
        return False
    by_id = {item.get("action_id"): item for item in queue}
    return all(by_id.get(dependency, {}).get("status") == "completed" for dependency in dependencies)


def _refresh_dependency_states(queue: list[dict[str, Any]]) -> None:
    """Make dependency blocking visible without silently claiming work."""

    for action in queue:
        if action.get("status") == "stale" and _dependencies_completed(action, queue):
            action["status"] = "ready"
        if action.get("status") == "ready" and not _dependencies_completed(action, queue):
            action["waiting_for_user"] = False


def _copy_project_tree(root: Path, destination: Path) -> None:
    """Copy the candidate project without following links or copying state."""

    def sensitive_name(name: str) -> bool:
        # These files commonly contain credentials or package-manager tokens.
        # They are deliberately omitted even when the project itself uses a
        # hidden-file convention.
        return (
            name == ".env"
            or name.startswith(".env.")
            or name in {".npmrc", ".yarnrc", ".yarnrc.yml", ".pypirc", ".netrc", ".aws", ".ssh", ".azure", ".gcloud"}
        )

    destination.mkdir(parents=True, exist_ok=False)

    def copy_directory(source: Path, target: Path) -> None:
        metadata = os.lstat(source)
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise StateError(f"project copy source is not a real directory: {source}")
        target.mkdir()
        for child in sorted(source.iterdir(), key=lambda item: item.name):
            if child.name in {".pixsembly", ".git", "node_modules"} or sensitive_name(child.name):
                continue
            child_metadata = os.lstat(child)
            if stat.S_ISLNK(child_metadata.st_mode):
                raise StateError(f"project copy refuses a symbolic link: {child}")
            child_target = target / child.name
            if stat.S_ISDIR(child_metadata.st_mode):
                copy_directory(child, child_target)
            elif stat.S_ISREG(child_metadata.st_mode):
                shutil.copyfile(child, child_target)
                shutil.copystat(child, child_target, follow_symlinks=False)
            else:
                raise StateError(f"project copy refuses a special file: {child}")

    # The destination is inside .pixsembly, which is intentionally excluded
    # from the copy.  The command sees the user project and candidate files,
    # but not project locks, confirmations or host paths.
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if child.name in {".pixsembly", ".git", "node_modules"} or sensitive_name(child.name):
            continue
        metadata = os.lstat(child)
        if stat.S_ISLNK(metadata.st_mode):
            raise StateError(f"project copy refuses a symbolic link: {child}")
        target = destination / child.name
        if stat.S_ISDIR(metadata.st_mode):
            copy_directory(child, target)
        elif stat.S_ISREG(metadata.st_mode):
            shutil.copyfile(child, target)
            shutil.copystat(child, target, follow_symlinks=False)
        else:
            raise StateError(f"project copy refuses a special file: {child}")


def _apply_frontend_candidate(root: Path, project_copy: Path) -> None:
    """Apply the checked write plan to the private project copy.

    ``.pixsembly`` is deliberately excluded from the copy.  The write plan is
    the explicit boundary that brings candidate source files into the copy
    used by installation, tests, builds and browser checks.
    """

    plan_path = root / ".pixsembly/frontend/write-plan.json"
    if plan_path.is_symlink() or not plan_path.is_file():
        return
    try:
        plan = read_json(plan_path)
        validate_document(plan, "write-plan.schema.json")
    except Exception as exc:
        raise StateError("frontend write plan is invalid") from exc
    if not isinstance(plan, Mapping) or plan.get("status") not in {"ready", "passed"}:
        raise StateError("frontend write plan is not ready")
    entries = plan.get("files")
    if not isinstance(entries, list) or not entries:
        raise StateError("frontend write plan has no files")
    for entry in entries:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("path"), str):
            raise StateError("frontend write plan contains an invalid file")
        relative = Path(entry["path"])
        if relative.is_absolute() or ".." in relative.parts or "." in relative.parts or "\\" in entry["path"]:
            raise StateError("frontend write plan contains an unsafe path")
        content = entry.get("content")
        if not isinstance(content, str):
            raise StateError("frontend write plan content must be text")
        data = content.encode("utf-8")
        expected = entry.get("content_sha256")
        actual = "sha256:" + hashlib.sha256(data).hexdigest()
        if expected != actual:
            raise StateError(f"frontend write plan content changed: {entry['path']}")
        destination = project_copy / relative
        current = project_copy
        for part in relative.parts[:-1]:
            current = current / part
            if current.is_symlink() or (current.exists() and not current.is_dir()):
                raise StateError(f"frontend candidate parent is unsafe: {entry['path']}")
            current.mkdir(exist_ok=True)
        if destination.is_symlink() or (destination.exists() and not destination.is_file()):
            raise StateError(f"frontend candidate target is unsafe: {entry['path']}")
        destination.write_bytes(data)

    # Published image paths are copied from the checked asset registry when a
    # registry explicitly provides both a project-relative source and a public
    # path.  Host absolute paths are never written into the project copy.
    registry_path = root / ".pixsembly/assets/registry.json"
    if registry_path.is_symlink() or not registry_path.is_file():
        return
    try:
        registry = read_json(registry_path)
        validate_document(registry, "asset.schema.json")
    except Exception as exc:
        raise StateError("asset registry is invalid") from exc
    for asset in registry.get("assets", []) if isinstance(registry, Mapping) else []:
        if not isinstance(asset, Mapping):
            continue
        source_name = asset.get("source_path")
        public_name = asset.get("public_path")
        if not isinstance(source_name, str) or not isinstance(public_name, str):
            continue
        source = Path(source_name) if Path(source_name).is_absolute() else root / source_name
        public = Path(public_name)
        if public.is_absolute() or ".." in public.parts or "." in public.parts or "\\" in public_name:
            raise StateError("asset public path is unsafe")
        if source.is_symlink() or not source.is_file() or sha256_file(source) != asset.get("sha256"):
            raise StateError(f"asset source changed: {source_name}")
        target = project_copy / public
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise StateError(f"asset public target is unsafe: {public_name}")
        shutil.copyfile(source, target)


def _project_copy_manifest(project_copy: Path) -> dict[str, str]:
    """Return the relative file list used for an isolated execution."""

    result: dict[str, str] = {}
    for path in sorted(project_copy.rglob("*")):
        if path.is_dir():
            continue
        if path.is_symlink() or not path.is_file():
            raise StateError(f"project copy contains an unsafe entry: {path}")
        result[path.relative_to(project_copy).as_posix()] = sha256_file(path)
    return result


def _execution_layout(root: Path, execution_id: str) -> tuple[Path, Path, Path]:
    """Return the only valid execution, scratch, and project-copy paths."""

    if not is_safe_execution_id(execution_id):
        raise ActionUnavailable("execution_id contains unsafe characters")
    execution_dir = _pixsembly(root) / "actions" / "executions" / execution_id
    scratch = execution_dir / "scratch"
    project_copy = scratch / "project"
    return execution_dir, scratch, project_copy


def _claim_manifest_path(root: Path, execution_id: str) -> Path:
    execution_dir, _scratch, _project_copy = _execution_layout(root, execution_id)
    return execution_dir / "project-copy-manifest.json"


def _execution_binding_path(root: Path, execution_id: str) -> Path:
    execution_dir, _scratch, _project_copy = _execution_layout(root, execution_id)
    return execution_dir / "execution-binding.json"


def _execution_binding_fields(execution: Mapping[str, Any]) -> dict[str, Any]:
    """Return the execution fields that must not change after claim."""

    return {
        key: execution.get(key)
        for key in (
            "execution_id",
            "project_id",
            "action_id",
            "action_spec_sha256",
            "scratch",
            "project_copy",
            "project_copy_files",
            "inputs",
        )
    }


def _validate_execution_binding(root: Path, execution: Mapping[str, Any], execution_id: str) -> None:
    """Verify the immutable claim snapshot when a real execution is used."""

    # Minimal records are kept usable for pure workflow unit tests.  A record
    # created by claim_action always contains claimed_at and inputs, so every
    # production execution takes this check.
    if "claimed_at" not in execution and "inputs" not in execution:
        return
    path = _execution_binding_path(root, execution_id)
    if path.is_symlink() or not path.is_file():
        raise StateError("execution binding is missing")
    try:
        binding = read_json(path)
    except (ContractError, OSError) as exc:
        raise StateError("execution binding is invalid") from exc
    if not isinstance(binding, Mapping) or binding.get("execution_id") != execution_id:
        raise StateError("execution binding is not bound to the execution")
    fields = binding.get("fields")
    checksum = binding.get("sha256")
    if not isinstance(fields, Mapping) or not isinstance(checksum, str):
        raise StateError("execution binding is invalid")
    expected = "sha256:" + hashlib.sha256(canonical_json(dict(fields))).hexdigest()
    if checksum != expected or dict(fields) != _execution_binding_fields(execution):
        raise StateError("execution record changed after claim")


def _load_claim_manifest(root: Path, execution_id: str) -> dict[str, str]:
    """Read the baseline file list created when the execution was claimed."""

    path = _claim_manifest_path(root, execution_id)
    if path.is_symlink() or not path.is_file():
        raise StateError("execution project copy manifest is missing")
    try:
        value = read_json(path)
    except (ContractError, OSError) as exc:
        raise StateError("execution project copy manifest is invalid") from exc
    if not isinstance(value, Mapping):
        raise StateError("execution project copy manifest is invalid")
    if value.get("execution_id") != execution_id:
        raise StateError("execution project copy manifest is not bound to the execution")
    _execution_dir, _scratch, expected_project_copy = _execution_layout(root, execution_id)
    if value.get("project_copy") != _relative(root, expected_project_copy):
        raise StateError("execution project copy manifest path is invalid")
    files = value.get("files")
    if not isinstance(files, Mapping) or not files:
        raise StateError("execution project copy manifest has no files")
    normalized: dict[str, str] = {}
    for relative, checksum in files.items():
        if (
            not isinstance(relative, str)
            or not relative
            or Path(relative).is_absolute()
            or "." in Path(relative).parts
            or ".." in Path(relative).parts
            or "\\" in relative
            or not isinstance(checksum, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", checksum)
        ):
            raise StateError("execution project copy manifest contains an unsafe file")
        normalized[relative] = checksum
    return normalized


def _validate_execution_claim(root: Path, execution: Mapping[str, Any], execution_id: str) -> tuple[Path, Path, dict[str, str]]:
    """Reject rewritten paths or baseline files before any execution work."""

    _execution_dir, expected_scratch, expected_project_copy = _execution_layout(root, execution_id)
    expected_scratch_relative = _relative(root, expected_scratch)
    expected_project_relative = _relative(root, expected_project_copy)
    if execution.get("execution_id") != execution_id:
        raise StateError("execution record is not bound to its directory")
    if execution.get("scratch") != expected_scratch_relative or execution.get("project_copy") != expected_project_relative:
        raise StateError("execution paths do not match execution_id")
    claim_files = _load_claim_manifest(root, execution_id)
    if execution.get("project_copy_files") != claim_files:
        raise StateError("execution project copy files do not match the claim")
    _validate_execution_binding(root, execution, execution_id)
    if expected_scratch.is_symlink() or not expected_scratch.is_dir() or expected_project_copy.is_symlink() or not expected_project_copy.is_dir():
        raise StateError("execution project copy is missing")
    return expected_scratch, expected_project_copy, claim_files


def _action_by_id(queue: list[dict[str, Any]], action_id: str) -> dict[str, Any]:
    try:
        validate_action_id(action_id)
    except ActionFormatError as exc:
        raise ActionUnavailable(str(exc)) from exc
    for action in queue:
        if action.get("action_id") == action_id:
            return action
    raise ActionUnavailable(f"action not found: {action_id}")


def _now() -> float:
    return time.time()


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def init_project(project_root: Path, project_file: Path) -> dict[str, Any]:
    """Create a project record from a descriptor without following input links."""

    root = _root(project_root)
    descriptor = Path(project_file)
    _regular_input(descriptor)
    try:
        specification = read_json(descriptor)
    except ContractError as exc:
        raise StateError("project descriptor is invalid") from exc
    if not isinstance(specification, Mapping):
        raise StateError("project descriptor must be an object")
    project_id = specification.get("project_id")
    if not isinstance(project_id, str) or not project_id:
        raise StateError("project_id is required")
    raw_inputs = specification.get("inputs", [])
    if not isinstance(raw_inputs, list):
        raise StateError("inputs must be an array")
    inputs: list[dict[str, Any]] = []
    for item in raw_inputs:
        if not isinstance(item, Mapping):
            raise StateError("each input must be an object")
        raw_path = item.get("path")
        kind = item.get("kind", "project_material")
        if not isinstance(raw_path, str) or not raw_path:
            raise StateError("each input needs a path")
        if not isinstance(kind, str) or not kind:
            raise StateError("each input needs a kind")
        path = Path(raw_path)
        if not path.is_absolute():
            path = descriptor.parent / path
        path = Path(os.path.abspath(path))
        inputs.append(_input_record(path, kind))

    # Validate the complete queue before creating any project directory.  A
    # malformed action must leave the target untouched so the caller can fix
    # the descriptor and retry initialization.
    action_specs = specification.get("actions")
    action_plan = "explicit"
    if action_specs is None:
        action_plan = "default"
        action_specs = [{"action_id": f"{project_id}:scope", "kind": "author_file", "phase": "scope"}]
    if not isinstance(action_specs, list) or not action_specs:
        raise StateError("actions must be a non-empty array")
    actions: list[dict[str, Any]] = []
    action_ids: set[str] = set()
    for item in action_specs:
        if not isinstance(item, Mapping):
            raise StateError("each action must be an object")
        action_id = item.get("action_id")
        kind = item.get("kind")
        if not isinstance(action_id, str) or not isinstance(kind, str):
            raise StateError("each action needs action_id and kind")
        if action_id in action_ids:
            raise StateError(f"action_id is duplicated: {action_id}")
        action_ids.add(action_id)
        command = item.get("command")
        if command is not None and not isinstance(command, Mapping):
            raise StateError("action command must be an object")
        depends_on = item.get("depends_on", [])
        if not isinstance(depends_on, list) or any(not isinstance(value, str) for value in depends_on):
            raise StateError("action depends_on must be an array of action ids")
        phase = item.get("phase")
        if phase is not None and not isinstance(phase, str):
            raise StateError("action phase must be a string")
        try:
            actions.append(
                new_action(
                    project_id=project_id,
                    action_id=action_id,
                    kind=kind,
                    inputs=inputs,
                    command=dict(command) if isinstance(command, Mapping) else None,
                    depends_on=list(depends_on),
                    phase=phase,
                )
            )
        except ActionFormatError as exc:
            raise StateError(f"action specification is invalid: {exc}") from exc
    try:
        for action in actions:
            validate_document(action, "action.schema.json")
    except ContractError as exc:
        raise StateError("action specification is invalid") from exc
    if any(dependency not in action_ids for action in actions for dependency in action.get("depends_on", [])):
        raise StateError("action depends_on references an unknown action")
    graph = {action["action_id"]: list(action.get("depends_on", [])) for action in actions}
    visiting: set[str] = set()
    visited: set[str] = set()
    def visit(identifier: str) -> None:
        if identifier in visiting:
            raise StateError("action dependency graph contains a cycle")
        if identifier in visited:
            return
        visiting.add(identifier)
        for dependency in graph[identifier]:
            visit(dependency)
        visiting.remove(identifier)
        visited.add(identifier)
    for identifier in graph:
        visit(identifier)

    pixsembly = root / ".pixsembly"
    if pixsembly.exists() or pixsembly.is_symlink():
        raise StateError("project has already been initialized")
    for directory in (
        pixsembly,
        pixsembly / "actions",
        pixsembly / "actions" / "history",
        pixsembly / "actions" / "executions",
        pixsembly / "confirmations",
        pixsembly / "scope",
        pixsembly / "design",
        pixsembly / "assets",
        pixsembly / "frontend",
        pixsembly / "verification",
        pixsembly / "delivery",
        pixsembly / "journal",
        pixsembly / "locks",
    ):
        _ensure_directory(directory)
    lock_path = pixsembly / "locks" / "project.lock"
    try:
        descriptor = os.open(
            lock_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
    except FileExistsError:
        raise StateError("project has already been initialized")
    except OSError as exc:
        raise StateError("cannot create project.lock safely") from exc
    else:
        os.close(descriptor)

    authorization = {"path": ".pixsembly/scope/authorization.json", "sha256": None}
    project = {
        "schema_version": "2.0",
        "project_id": project_id,
        "status": "ready",
        "completion_outcome": None,
        "revision": 0,
        "current_action_id": actions[0]["action_id"],
        "action_plan": action_plan,
        "inputs": inputs,
        "authorization": authorization,
        "active_authorization": None,
        "authorization_confirmation": None,
        "completion_sources": None,
    }
    atomic_write_json(pixsembly / "actions" / "queue.json", actions)
    atomic_write_json(pixsembly / "actions" / "current.json", actions[0])
    atomic_write_json(pixsembly / "project.json", project)
    validate_document(project, "project.schema.json")
    return project


def next_action(project_root: Path) -> dict[str, Any]:
    """Return one ready or waiting item without claiming or changing it."""

    root = _root(project_root)
    with project_lock(root):
        project = _refresh_completed_revision(root)
        queue = _load_queue(root)
        _refresh_dependency_states(queue)
        if queue != _load_queue(root):
            _save_queue(root, queue)
    for action in queue:
        if action.get("status") in {"ready", "waiting_for_user"} and (
            action.get("status") == "waiting_for_user" or _dependencies_completed(action, queue)
        ):
            return json.loads(json.dumps(action))
    raise ActionUnavailable("no ready action")


def claim_action(project_root: Path, action_id: str, *, lease_seconds: int = 900) -> dict[str, Any]:
    """Claim one ready action and copy its inputs into a private scratch area."""

    root = _root(project_root)
    with project_lock(root):
        project = _refresh_completed_revision(root)
        queue = _load_queue(root)
        _refresh_dependency_states(queue)
        if any(item.get("status") == "running" for item in queue):
            raise ActionUnavailable("another action is already running")
        action = _action_by_id(queue, action_id)
        if action.get("status") != "ready" or not _dependencies_completed(action, queue):
            raise ActionUnavailable(f"action is not ready: {action_id}")
        # The phase and scope_required fields were written when this action
        # was created.  Do not derive authorization from an arbitrary action
        # id supplied by a caller at claim time.
        requires_scope = action.get("scope_required")
        if not isinstance(requires_scope, bool):
            requires_scope = action.get("kind") != "ask_user"
        if requires_scope:
            try:
                from .scope import load_authorization

                load_authorization(root)
            except Exception as exc:
                raise ActionUnavailable("scope authorization is required before this action") from exc
        execution_id = f"exec-{uuid.uuid4().hex}"
        execution_dir, scratch, project_copy = _execution_layout(root, execution_id)
        snapshots_dir = scratch / "snapshots"
        snapshots_dir.mkdir(parents=True, exist_ok=False)
        try:
            _copy_project_tree(root, project_copy)
            _apply_frontend_candidate(root, project_copy)
        except (OSError, StateError) as exc:
            raise StateError("cannot create an isolated project copy") from exc
        snapshot_records: list[dict[str, Any]] = []
        try:
            for index, item in enumerate(action.get("inputs", [])):
                source = Path(item["path"])
                current = _input_record(source, item.get("kind", "project_material"))
                if current["sha256"] != item.get("sha256") or current["inode"] != item.get("inode"):
                    raise InputChanged(f"input changed before claim: {source}")
                destination = snapshots_dir / f"{index}-{current['sha256'].split(':', 1)[1]}"
                relative = _relative(root, destination)
                copied = copy_byte_snapshot(source, destination, relative_path=relative)
                copied["expected_sha256"] = item["sha256"]
                copied["source_device"] = current["device"]
                copied["source_inode"] = current["inode"]
                snapshot_records.append(copied)
        except (KeyError, SnapshotError, OSError) as exc:
            raise StateError("cannot create immutable input snapshot") from exc

        now = _now()
        project_copy_files = _project_copy_manifest(project_copy)
        claim_manifest = {
            "schema_version": "2.0",
            "kind": "execution_project_copy_manifest",
            "execution_id": execution_id,
            "project_copy": _relative(root, project_copy),
            "files": project_copy_files,
        }
        claim_manifest_path = _claim_manifest_path(root, execution_id)
        atomic_write_json(claim_manifest_path, claim_manifest)
        try:
            os.chmod(claim_manifest_path, 0o444)
        except OSError:
            pass
        execution = {
            "schema_version": "2.0",
            "project_id": project["project_id"],
            "action_id": action_id,
            "action_spec_sha256": action_spec_sha256(action),
            "execution_id": execution_id,
            "status": "running",
            "claimed_at": _iso(now),
            "expires_at": now + lease_seconds,
            "scratch": _relative(root, scratch),
            "project_copy": _relative(root, project_copy),
            "project_copy_files": project_copy_files,
            "inputs": snapshot_records,
        }
        binding_fields = _execution_binding_fields(execution)
        binding = {
            "schema_version": "2.0",
            "kind": "execution_binding",
            "execution_id": execution_id,
            "fields": binding_fields,
            "sha256": "sha256:" + hashlib.sha256(canonical_json(binding_fields)).hexdigest(),
        }
        binding_path = _execution_binding_path(root, execution_id)
        atomic_write_json(binding_path, binding)
        try:
            os.chmod(binding_path, 0o444)
        except OSError:
            pass
        atomic_write_json(execution_dir / "execution.json", execution)
        action["status"] = "running"
        action["waiting_for_user"] = False
        action["lease"] = {"execution_id": execution_id, "expires_at": now + lease_seconds}
        project["status"] = "running"
        project["current_action_id"] = action_id
        _save_queue(root, queue)
        _save_project(root, project)
        return {**execution, "scratch": str(scratch), "project_copy": str(project_copy)}


def _execution_path(root: Path, execution_id: str) -> Path:
    execution_dir, _scratch, _project_copy = _execution_layout(root, execution_id)
    return execution_dir / "execution.json"


def _inside(path: Path, directory: Path) -> bool:
    try:
        path.relative_to(directory)
    except ValueError:
        return False
    return True


def _candidate_file(path: Path, scratch: Path) -> None:
    if path.is_symlink():
        raise CandidateOutsideScratch("result file must not be a symbolic link")
    current_parent = path.parent
    while current_parent != scratch and current_parent != current_parent.parent:
        if current_parent.is_symlink():
            raise CandidateOutsideScratch("result parent is a symbolic link")
        current_parent = current_parent.parent
    try:
        candidate = path.resolve(strict=False)
        scratch_root = scratch.resolve(strict=True)
    except OSError as exc:
        raise CandidateOutsideScratch("result path cannot be resolved") from exc
    if not _inside(candidate, scratch_root):
        raise CandidateOutsideScratch("result is outside execution scratch")
    current = scratch_root
    for part in candidate.relative_to(scratch_root).parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise CandidateOutsideScratch("result parent is a symbolic link")
    try:
        metadata = os.lstat(candidate)
    except OSError as exc:
        raise CandidateOutsideScratch("result file is missing") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise CandidateOutsideScratch("result must be a regular file")


def _read_executor_receipt(
    execution: Mapping[str, Any], scratch: Path, expected_execution_id: str, *, require_signed: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read the receipt written by ``execute_action`` itself.

    The result JSON is supplied by a caller.  This separate file is written
    before that caller can submit anything and is bound to the execution
    record by a checksum.  Without it, a caller could invent a successful
    runtime object without starting the isolated command.
    """

    # The receipt location is part of the execution protocol.  A caller may
    # include a checksum for audit, but it cannot redirect verification to a
    # different file.  All consumers call this helper so they cannot disagree
    # about which receipt was trusted.
    reference = execution.get("runtime_receipt")
    real_execution = "claimed_at" in execution or "inputs" in execution
    if real_execution and not isinstance(reference, Mapping):
        raise StateError("executor runtime receipt reference is missing")
    if reference is not None and (
        not isinstance(reference, Mapping)
        or reference.get("path") != "runtime-receipt.json"
    ):
        raise StateError("executor runtime receipt path is unsafe")
    receipt_path = scratch / "runtime-receipt.json"
    try:
        _candidate_file(receipt_path, scratch)
    except CandidateOutsideScratch as exc:
        raise StateError("executor runtime receipt is missing or changed") from exc
    expected_sha = reference.get("sha256") if isinstance(reference, Mapping) else None
    if real_execution and (not isinstance(expected_sha, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", expected_sha)):
        raise StateError("executor runtime receipt checksum is missing")
    if expected_sha is not None and (not isinstance(expected_sha, str) or sha256_file(receipt_path) != expected_sha):
        raise StateError("executor runtime receipt is missing or changed")
    try:
        receipt = read_json(receipt_path)
    except ContractError as exc:
        raise StateError("executor runtime receipt is invalid") from exc
    try:
        validate_document(receipt, "runtime-receipt.schema.json")
    except ContractError as exc:
        raise StateError("executor runtime receipt is invalid") from exc
    if (
        not isinstance(receipt, Mapping)
        or receipt.get("kind") != "isolated_execution_receipt"
        or receipt.get("execution_id") != expected_execution_id
        or receipt.get("action_spec_sha256") != execution.get("action_spec_sha256")
        or not isinstance(receipt.get("runtime"), Mapping)
    ):
        raise StateError("executor runtime receipt is not bound to the execution")
    source = receipt.get("source")
    if source == "pixsembly-executor":
        try:
            from .receipt_crypto import verify_network_policy_receipt, verify_signed_receipt

            runtime = verify_signed_receipt(receipt)
            destinations = runtime.get("network_destinations", [])
            policy = runtime.get("network_policy_receipt")
            if destinations:
                if not isinstance(policy, Mapping):
                    raise StateError("executor runtime receipt has no network policy receipt")
                validate_document(policy, "network-policy-receipt.schema.json")
                verify_network_policy_receipt(policy)
                if (
                    policy.get("execution_id") != expected_execution_id
                    or policy.get("action_spec_sha256") != execution.get("action_spec_sha256")
                    or policy.get("mode") != runtime.get("network")
                    or policy.get("destinations") != destinations
                    or policy.get("network_name") != runtime.get("network_name")
                    or policy.get("network_instance_id") != runtime.get("network_instance_id")
                    or policy.get("rules_sha256") != runtime.get("rules_sha256")
                ):
                    raise StateError("executor network policy receipt does not match the runtime")
            return dict(receipt), runtime
        except Exception as exc:
            raise StateError("executor runtime receipt signature is invalid") from exc
    if require_signed or source != "injected-executor" or receipt.get("test_only") is not True:
        raise StateError("executor runtime receipt is not signed by the production executor")
    return dict(receipt), dict(receipt["runtime"])


def _executor_runtime_receipt(
    execution: Mapping[str, Any], scratch: Path, expected_execution_id: str, *, require_signed: bool = False
) -> dict[str, Any]:
    """Return the verified runtime payload from the one canonical receipt."""

    _receipt, runtime = _read_executor_receipt(
        execution,
        scratch,
        expected_execution_id,
        require_signed=require_signed,
    )
    return runtime


def _safe_relative_output(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise StateError("result output path is invalid")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts or not value.startswith(".pixsembly/"):
        raise StateError("result output path must stay under .pixsembly")
    return path.as_posix()


def _publish_bytes_without_path_relookup(root: Path, relative: str, data: bytes) -> None:
    """Publish an internal result through O_NOFOLLOW directory descriptors."""

    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(root, flags)
    try:
        parts = Path(relative).parts
        for part in parts[:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        name = parts[-1]
        temporary = f".{name}.{uuid.uuid4().hex}.tmp"
        temp_fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=fd,
        )
        try:
            offset = 0
            while offset < len(data):
                offset += os.write(temp_fd, data[offset:])
            os.fsync(temp_fd)
        finally:
            os.close(temp_fd)
        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        os.close(fd)


def _owner_root(action_id: str, kind: str | None = None) -> str:
    if kind == "generate_image":
        return ".pixsembly/assets/"
    if kind == "execute":
        return ".pixsembly/verification/"
    if kind == "ask_user":
        return ".pixsembly/confirmations/"
    name = action_id.rsplit(":", 1)[-1].split("-retry-", 1)[0]
    return {
        "scope": ".pixsembly/scope/",
        "design": ".pixsembly/design/",
        "asset": ".pixsembly/assets/",
        "frontend": ".pixsembly/frontend/",
        "verification": ".pixsembly/verification/",
        "delivery": ".pixsembly/delivery/",
    }.get(name, ".pixsembly/actions/history/")


def _publish_result_outputs(
    root: Path,
    scratch: Path,
    action_id: str,
    outputs: Any,
    kind: str | None = None,
    output_contract: Mapping[str, Any] | None = None,
    executor_output_details: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[str]:
    if not isinstance(outputs, list) or not outputs:
        raise StateError("a completed result must publish at least one output")
    published: list[str] = []
    seen_targets: set[str] = set()
    contract = output_contract if isinstance(output_contract, Mapping) else {}
    if contract and contract.get("producer") != kind:
        raise StateError("result producer does not match action kind")
    raw_roots = contract.get("allowed_output_roots") if contract else None
    roots = [str(value) for value in raw_roots] if isinstance(raw_roots, list) else [_owner_root(action_id, kind)]
    if not roots or any(not value.startswith(".pixsembly/") for value in roots):
        raise StateError("action output contract has unsafe roots")
    required_files = {
        str(value) for value in (contract.get("required_files", []) if contract else [])
        if isinstance(value, str)
    }
    seen_required: set[str] = set()
    prepared: list[dict[str, Any]] = []
    for index, raw in enumerate(outputs):
        if not isinstance(raw, Mapping):
            raise StateError(f"result.outputs[{index}] must be an object")
        target_relative = _safe_relative_output(raw.get("path"))
        if target_relative in seen_targets:
            raise StateError(f"result output path is duplicated: {target_relative}")
        seen_targets.add(target_relative)
        if not any(target_relative.startswith(root_name.rstrip("/") + "/") for root_name in roots):
            raise StateError(f"result output is outside the action output contract: {target_relative}")
        if target_relative in required_files:
            seen_required.add(target_relative)
        source_relative = raw.get("source_path")
        if not isinstance(source_relative, str) or not source_relative or "\\" in source_relative:
            raise StateError("result source_path is invalid")
        source_relative_path = Path(source_relative)
        if source_relative_path.is_absolute() or "." in source_relative_path.parts or ".." in source_relative_path.parts:
            raise StateError("result source_path must be scratch-relative")
        source = scratch / source_relative
        _candidate_file(source, scratch)
        data = source.read_bytes()
        if sha256_file(source) != raw.get("sha256"):
            raise StateError(f"result output checksum does not match: {source_relative}")
        expected_detail = None
        if executor_output_details is not None and raw.get("project_copy_path") is not None:
            project_copy_path = raw.get("project_copy_path")
            if not isinstance(project_copy_path, str) or project_copy_path not in executor_output_details:
                raise StateError("result output is missing signed file details")
            expected_detail = executor_output_details[project_copy_path]
            metadata = source.stat()
            if (
                metadata.st_size != expected_detail.get("size")
                or stat.S_IMODE(metadata.st_mode) != expected_detail.get("mode")
                or raw.get("sha256") != expected_detail.get("sha256")
            ):
                raise StateError(f"result output details do not match: {source_relative}")
        target = root / target_relative
        current = root
        for part in target.relative_to(root).parts[:-1]:
            current = current / part
            if current.is_symlink() or (current.exists() and not current.is_dir()):
                raise StateError(f"result output parent is unsafe: {target_relative}")
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise StateError(f"result output target is unsafe: {target_relative}")
        if target.is_file() and sha256_file(target) != raw.get("sha256"):
            raise StateError(f"result output would replace an existing file: {target_relative}")
        prepared.append(
            {
                "path": target_relative,
                "data": data,
                "sha256": raw.get("sha256"),
                "previous": target.read_bytes() if target.is_file() else None,
                "previous_mode": stat.S_IMODE(os.lstat(target).st_mode) if target.is_file() else None,
                "mode": expected_detail.get("mode") if expected_detail is not None else None,
            }
        )
    missing_required = required_files - seen_required
    if missing_required:
        raise StateError("result is missing required outputs: " + ", ".join(sorted(missing_required)))
    journal = write_journal_entry(
        root,
        operation="action_result_publish",
        files=[
            {
                "path": item["path"],
                "previous_bytes": item["previous"].hex() if item["previous"] is not None else None,
                "previous_mode": item["previous_mode"],
                "new_sha256": item["sha256"],
                "new_mode": item["mode"],
            }
            for item in prepared
        ],
    )
    written: list[dict[str, Any]] = []
    try:
        update_journal_entry(journal, status="publishing")
        for item in prepared:
            _publish_bytes_without_path_relookup(root, item["path"], item["data"])
            written.append(item)
            target = root / item["path"]
            if item["mode"] is not None:
                os.chmod(target, item["mode"])
            if target.is_symlink() or not target.is_file() or sha256_file(target) != item["sha256"]:
                raise StateError(f"published output checksum changed: {item['path']}")
            metadata = os.lstat(target)
            if item["mode"] is not None and stat.S_IMODE(metadata.st_mode) != item["mode"]:
                raise StateError(f"published output permissions changed: {item['path']}")
            item["new_inode"] = metadata.st_ino
            update_journal_entry(journal, status="publishing", file_updates={item["path"]: {"new_inode": metadata.st_ino}})
            published.append(item["path"])
        update_journal_entry(journal, status="committed")
        return published
    except Exception as exc:
        try:
            update_journal_entry(journal, status="failed", error=str(exc))
        except Exception:
            pass
        # Roll back only files whose bytes still belong to this transaction.
        for item in reversed(written):
            target = root / item["path"]
            try:
                if target.is_symlink() or not target.is_file() or sha256_file(target) != item["sha256"]:
                    continue
                if item["previous"] is None:
                    target.unlink()
                else:
                    _publish_bytes_without_path_relookup(root, item["path"], item["previous"])
                    if item["previous_mode"] is not None:
                        os.chmod(target, item["previous_mode"])
            except OSError:
                continue
        try:
            update_journal_entry(journal, status="recovered")
        except Exception:
            pass
        raise


def _evidence_outputs(root: Path, scratch: Path, evidence: Any) -> list[dict[str, Any]]:
    """Turn browser evidence source files into ordinary action outputs.

    Browser execution happens in the claimed scratch directory.  An evidence
    entry that only names a logical project path would otherwise leave the
    artifact in scratch and let ``record`` store a hash for a file that is not
    actually present in the project.  Callers may provide ``source_path``;
    already-published evidence is accepted only when its bytes still match.
    """

    if not isinstance(evidence, list) or not evidence:
        raise StateError("execute result must include evidence")
    outputs: list[dict[str, Any]] = []
    for index, item in enumerate(evidence):
        if not isinstance(item, Mapping):
            raise StateError(f"result.evidence[{index}] must be an object")
        target_relative = _safe_relative_output(item.get("path"))
        if not target_relative.startswith(".pixsembly/verification/"):
            raise StateError("evidence must be published under .pixsembly/verification")
        expected_sha = item.get("sha256")
        if not isinstance(expected_sha, str):
            raise StateError(f"result.evidence[{index}] is missing sha256")
        source_relative = item.get("source_path")
        if source_relative is None:
            target = root / target_relative
            if target.is_symlink() or not target.is_file() or sha256_file(target) != expected_sha:
                raise StateError(f"evidence source_path is required before publishing: {target_relative}")
            continue
        if not isinstance(source_relative, str) or not source_relative or "\\" in source_relative:
            raise StateError(f"result.evidence[{index}].source_path is invalid")
        source_path = Path(source_relative)
        if source_path.is_absolute() or "." in source_path.parts or ".." in source_path.parts:
            raise StateError("evidence source_path must be scratch-relative")
        source = scratch / source_relative
        _candidate_file(source, scratch)
        if sha256_file(source) != expected_sha:
            raise StateError(f"evidence checksum does not match: {source_relative}")
        output = {"path": target_relative, "source_path": source_relative, "sha256": expected_sha}
        if "project_copy_path" in item:
            output["project_copy_path"] = item["project_copy_path"]
        outputs.append(output)
    return outputs


def _verify_executor_output_bindings(
    scratch: Path,
    outputs: Any,
    runtime: Mapping[str, Any],
    evidence: Any = None,
) -> None:
    """Require production result bytes to match the executor-signed outputs.

    Project outputs are copied by the executor to ``outputs/`` and carry the
    original path in ``project_copy_path``. Browser evidence is produced in a
    separate scratch location and must already be listed by the evidence
    record; it is not part of the project-copy manifest.
    """

    output_files = runtime.get("output_files")
    if not isinstance(output_files, Mapping):
        raise StateError("execute result has no signed output file manifest")
    output_details = runtime.get("output_file_details")
    if not isinstance(output_details, list):
        raise StateError("execute result has no signed output file details")
    details_by_path: dict[str, Mapping[str, Any]] = {}
    for index, detail in enumerate(output_details):
        if not isinstance(detail, Mapping):
            raise StateError(f"signed output detail {index} is invalid")
        relative = detail.get("path")
        if (
            not isinstance(relative, str)
            or not relative
            or Path(relative).is_absolute()
            or "." in Path(relative).parts
            or ".." in Path(relative).parts
            or "\\" in relative
        ):
            raise StateError("signed output detail path is unsafe")
        if relative in details_by_path or relative not in output_files:
            raise StateError("signed output details do not match the output manifest")
        size = detail.get("size")
        mode = detail.get("mode")
        checksum = detail.get("sha256")
        if (
            not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or not isinstance(mode, int)
            or isinstance(mode, bool)
            or mode < 0
            or mode & ~0o777
            or not isinstance(checksum, str)
            or checksum != output_files[relative]
        ):
            raise StateError("signed output detail is invalid")
        details_by_path[relative] = detail
    if set(details_by_path) != {str(path) for path in output_files}:
        raise StateError("signed output details do not cover the output manifest")
    if not isinstance(outputs, list) or not outputs:
        raise StateError("execute result has no outputs")
    evidence_entries = evidence if isinstance(evidence, list) else []
    evidence_pairs = {
        (item.get("path"), item.get("source_path"), item.get("sha256"))
        for item in evidence_entries
        if isinstance(item, Mapping)
    }
    bound_paths: set[str] = set()
    for index, item in enumerate(outputs):
        if not isinstance(item, Mapping):
            raise StateError(f"result.outputs[{index}] must be an object")
        project_copy_path = item.get("project_copy_path")
        source_path = item.get("source_path")
        if not isinstance(source_path, str) or not source_path:
            raise StateError("production output source_path is invalid")
        if project_copy_path is None:
            if not item.get("path", "").startswith(".pixsembly/verification/"):
                raise StateError("unbound production output is outside verification evidence")
            if (item.get("path"), source_path, item.get("sha256")) not in evidence_pairs:
                raise StateError("production evidence output is not listed in evidence")
            _candidate_file(scratch / source_path, scratch)
            if sha256_file(scratch / source_path) != item.get("sha256"):
                raise StateError("production evidence output checksum does not match")
            continue
        if not isinstance(project_copy_path, str) or not project_copy_path:
            raise StateError("production output project_copy_path is invalid")
        relative = Path(project_copy_path)
        if relative.is_absolute() or not relative.parts or "." in relative.parts or ".." in relative.parts or "\\" in project_copy_path:
            raise StateError("production output project_copy_path is unsafe")
        normalized = relative.as_posix()
        expected_sha = output_files.get(normalized)
        if not isinstance(expected_sha, str) or expected_sha != item.get("sha256"):
            raise StateError(f"production output is not in the signed output manifest: {project_copy_path}")
        expected_source = (Path("outputs") / relative).as_posix()
        if source_path != expected_source:
            raise StateError("production output source_path is not executor-owned")
        _candidate_file(scratch / source_path, scratch)
        source = scratch / source_path
        detail = details_by_path[normalized]
        metadata = source.stat()
        if (
            sha256_file(source) != item.get("sha256")
            or metadata.st_size != detail["size"]
            or stat.S_IMODE(metadata.st_mode) != detail["mode"]
        ):
            raise StateError("production output checksum does not match the signed output")
        bound_paths.add(normalized)
    if bound_paths != {str(path) for path in output_files}:
        raise StateError("production result does not publish exactly the signed output manifest")


def record_action(project_root: Path, execution_id: str, result_path: Path | Mapping[str, Any]) -> dict[str, Any]:
    """Publish a candidate result once, after lease and input checks."""

    root = _root(project_root)
    if isinstance(result_path, Mapping):
        candidate_value = result_path
        candidate_path = None
    else:
        candidate_value = None
        candidate_path = Path(result_path)
    with project_lock(root):
        execution_path = _execution_path(root, execution_id)
        try:
            execution = read_json(execution_path)
        except ContractError as exc:
            raise ActionUnavailable("execution does not exist") from exc
        scratch, project_copy, claim_files = _validate_execution_claim(root, execution, execution_id)
        if execution.get("status") != "running":
            raise ActionUnavailable("execution is no longer running")
        if float(execution.get("expires_at", 0)) <= _now():
            raise LeaseExpired("execution lease has expired")
        queue = _load_queue(root)
        action = _action_by_id(queue, execution["action_id"])
        project = _load_project(root)
        if action.get("status") != "running" or action.get("lease", {}).get("execution_id") != execution_id:
            raise ActionUnavailable("action is not owned by this execution")
        expected_action_spec_sha256 = action_spec_sha256(action)
        if execution.get("action_spec_sha256") != expected_action_spec_sha256:
            raise StateError("execution is bound to a changed action specification")
        for item in execution.get("inputs", []):
            source = Path(item["source_path"])
            current = _regular_input(source)
            if current.st_dev != item.get("source_device") or current.st_ino != item.get("source_inode"):
                raise InputChanged(f"input file identity changed: {source}")
            if sha256_file(source) != item.get("expected_sha256"):
                raise InputChanged(f"input bytes changed: {source}")

        if candidate_path is not None:
            _candidate_file(candidate_path, scratch)
            try:
                candidate_value = read_json(candidate_path)
            except ContractError as exc:
                raise StateError("result file is not valid JSON") from exc
        else:
            # A result is an artifact produced in the claimed scratch
            # directory.  Accepting an in-memory mapping would let a caller
            # skip the immutable file boundary and inject an arbitrary
            # completion record.  Input checks above intentionally run first
            # so a changed source is still reported as InputChanged.
            raise StateError("result must be a JSON file inside execution scratch")
        if not isinstance(candidate_value, Mapping):
            raise StateError("result must be a JSON object")

        candidate_value = dict(candidate_value)
        recorded_action_spec_sha256 = candidate_value.get("action_spec_sha256")
        if recorded_action_spec_sha256 is not None and recorded_action_spec_sha256 != expected_action_spec_sha256:
            raise StateError("result action specification does not match the claimed action")
        candidate_value["action_spec_sha256"] = expected_action_spec_sha256
        try:
            validate_document(candidate_value, "result.schema.json")
        except ContractError as exc:
            raise StateError("result does not match its output contract") from exc
        if candidate_value.get("project_id") != execution.get("project_id"):
            raise StateError("result project_id does not match execution")
        if candidate_value.get("action_id") != execution.get("action_id"):
            raise StateError("result action_id does not match execution")
        if candidate_value.get("kind") != action.get("kind"):
            raise StateError("result kind does not match action")
        if "revision" in candidate_value and candidate_value.get("revision") != project.get("revision"):
            raise StateError("result revision does not match project")
        candidate_value.setdefault("revision", project.get("revision"))
        outputs = candidate_value.get("outputs")
        if candidate_value.get("status") == "failed":
            if not isinstance(candidate_value.get("errors"), list) or not candidate_value.get("errors"):
                raise StateError("failed result must include errors")
        elif not isinstance(outputs, list) or not outputs:
            raise StateError("completed result must include outputs")
        executor_output_details: dict[str, Mapping[str, Any]] | None = None
        if action.get("kind") == "execute":
            evidence = candidate_value.get("evidence")
            if not isinstance(evidence, list) or not evidence:
                raise StateError("execute result must include evidence")
            executor_runtime: dict[str, Any] | None = None
            executor_receipt: dict[str, Any] | None = None
            if candidate_value.get("status") == "completed":
                executor_receipt, executor_runtime = _read_executor_receipt(
                    execution,
                    scratch,
                    execution_id,
                    # Keep the helper's direct production check strict. The
                    # record path reads a test-only receipt far enough to
                    # compare the submitted runtime first; it still rejects
                    # that receipt before publishing anything below.
                    require_signed=False,
                )
            if candidate_value.get("status") == "completed":
                runtime = candidate_value.get("runtime")
                if not isinstance(runtime, Mapping):
                    raise StateError("execute result must include a runtime record")
                if not isinstance(executor_receipt, Mapping):
                    raise StateError("executor runtime receipt is invalid")
                production_receipt = executor_receipt.get("source") == "pixsembly-executor"
                required_runtime_fields = {
                    "execution_id",
                    "action_spec_sha256",
                    "argv",
                    "runtime",
                    "image",
                    "project_copy",
                    "project_copy_files",
                    "output_files",
                    "cwd",
                    "network",
                    "network_destinations",
                    "env_names",
                    "secret_names",
                    "exit_code",
                    "started_at",
                    "finished_at",
                }
                if production_receipt:
                    required_runtime_fields.update({"output_file_details", "env_value_digests", "network_policy_receipt"})
                if not required_runtime_fields.issubset(runtime):
                    raise StateError("execute result runtime record is incomplete")
                for field, label in (
                    ("network_destinations", "network destinations"),
                    ("argv", "command"),
                    ("cwd", "working directory"),
                    ("runtime", "runtime"),
                    ("image", "image"),
                    ("project_copy", "project copy"),
                    ("project_copy_files", "project copy files"),
                    ("exit_code", "exit code"),
                ):
                    if runtime.get(field) != executor_runtime.get(field):
                        raise StateError(f"execute result {label} does not match executor receipt")
                if canonical_json(dict(runtime)) != canonical_json(executor_runtime):
                    raise StateError("execute result runtime does not match executor receipt")
                if runtime.get("execution_id") != execution_id:
                    raise StateError("execute result is not bound to the claimed execution")
                if runtime.get("action_spec_sha256") != expected_action_spec_sha256:
                    raise StateError("execute result is not bound to the claimed action specification")
                if runtime.get("project_copy") != execution.get("project_copy"):
                    raise StateError("execute result is not bound to the claimed project copy")
                if runtime.get("project_copy_files") != claim_files:
                    raise StateError("execute result project copy files do not match the claim")
                if production_receipt:
                    if not isinstance(runtime.get("output_file_details"), list) or not isinstance(runtime.get("env_value_digests"), Mapping):
                        raise StateError("execute result output and environment details are incomplete")
                    executor_output_details = {
                        item["path"]: item
                        for item in runtime["output_file_details"]
                        if isinstance(item, Mapping) and isinstance(item.get("path"), str)
                    }
                    if runtime.get("network_destinations") and not isinstance(runtime.get("network_policy_receipt"), Mapping):
                        raise StateError("execute result has no network policy receipt")
                command = action.get("command")
                if not isinstance(command, Mapping):
                    raise StateError("execute action has no confirmed command")
                if runtime.get("argv") != command.get("argv") or runtime.get("cwd") != command.get("cwd") or runtime.get("network") != command.get("network"):
                    raise StateError("execute result command does not match action")
                if runtime.get("env_names") != command.get("env_names") or runtime.get("secret_names", []) != command.get("secret_names", []):
                    raise StateError("execute result environment does not match action")
                try:
                    from .scope import load_authorization

                    active_authorization = load_authorization(root)
                except Exception as exc:
                    raise StateError("execute result has no current scope authorization") from exc
                if runtime.get("runtime") != active_authorization.get("isolation", {}).get("runtime") or runtime.get("image") != active_authorization.get("isolation", {}).get("image"):
                    raise StateError("execute result isolation does not match authorization")
                authorized_destinations = active_authorization.get("network", {}).get("destinations", [])
                expected_destinations = authorized_destinations if runtime.get("network") != "none" else []
                if runtime.get("network_destinations") != expected_destinations:
                    raise StateError("execute result network destinations do not match authorization")
                if not isinstance(runtime.get("argv"), list) or not runtime.get("argv"):
                    raise StateError("execute result runtime argv is invalid")
                if any(not isinstance(item, str) or not item for item in runtime.get("argv", [])):
                    raise StateError("execute result runtime argv is invalid")
                if not isinstance(runtime.get("exit_code"), int) or isinstance(runtime.get("exit_code"), bool) or runtime.get("exit_code") != 0:
                    raise StateError("execute result did not exit successfully")
                if ("claimed_at" in execution or "inputs" in execution) and not production_receipt:
                    raise StateError("executor runtime receipt is not signed by the production executor")
            if candidate_value.get("status") == "completed":
                evidence_outputs = _evidence_outputs(root, scratch, evidence)
                merged_outputs = list(outputs or [])
                existing_output_paths = {
                    item.get("path") for item in merged_outputs if isinstance(item, Mapping)
                }
                for evidence_output in evidence_outputs:
                    if evidence_output["path"] not in existing_output_paths:
                        merged_outputs.append(evidence_output)
                        existing_output_paths.add(evidence_output["path"])
                candidate_value = dict(candidate_value)
                candidate_value["outputs"] = merged_outputs
                outputs = merged_outputs
                # Signed production receipts own the output bytes.  Injected
                # executors remain available to unit tests and are rejected
                # by completion checks, so they retain the older fixture path.
                if production_receipt:
                    _verify_executor_output_bindings(scratch, outputs, executor_runtime, evidence)
        if action.get("kind") == "generate_image":
            if not all(isinstance(item, Mapping) and str(item.get("path", "")).startswith(".pixsembly/assets/") for item in (outputs or [])):
                raise StateError("image result must publish under .pixsembly/assets")
            service_receipt = candidate_value.get("service_receipt")
            if not isinstance(service_receipt, Mapping) or service_receipt.get("source") != "pixsembly-image-service" or service_receipt.get("test_only") is True:
                raise StateError("image result has no production image service receipt")
            try:
                validate_document(service_receipt, "image-service-receipt.schema.json")
            except Exception as exc:
                raise StateError("image service receipt is invalid") from exc
            try:
                from .receipt_crypto import verify_image_service_receipt

                verify_image_service_receipt(service_receipt)
            except Exception as exc:
                raise StateError("image service receipt signature is invalid") from exc
        if candidate_value.get("status") == "completed":
            _publish_result_outputs(
                root,
                scratch,
                execution["action_id"],
                candidate_value.get("outputs"),
                action.get("kind"),
                action.get("output_contract"),
                executor_output_details,
            )
        elif candidate_value.get("outputs"):
            raise StateError("failed result cannot publish outputs")

        history = _pixsembly(root) / "actions" / "history"
        history.mkdir(parents=True, exist_ok=True)
        result_file = history / f"{execution['action_id']}.result.json"
        atomic_write_json(result_file, dict(candidate_value))
        action["result_sha256"] = sha256_file(result_file)
        execution["status"] = "completed"
        execution["recorded_at"] = _iso(_now())
        atomic_write_json(execution_path, execution)
        action["status"] = "failed" if candidate_value.get("status") == "failed" else "completed"
        action["completed_at"] = _iso(_now())
        action["waiting_for_user"] = False
        action["lease"] = None
        if action["status"] == "completed":
            for dependent in queue:
                if execution["action_id"] in (dependent.get("depends_on") or []):
                    if dependent.get("status") in {"stale", "ready", "failed", "abandoned"} and _dependencies_completed(dependent, queue):
                        dependent["status"] = "ready"
                    elif dependent.get("status") == "completed":
                        dependent["status"] = "stale"
        project_current = next(
            (item["action_id"] for item in queue if item.get("status") == "ready"),
            None,
        )
        project["status"] = "failed" if candidate_value.get("status") == "failed" else "ready"
        project["current_action_id"] = project_current
        _save_queue(root, queue)
        _save_project(root, project)
        return {"status": "completed", "action_id": execution["action_id"], "result": dict(candidate_value)}


def recover_project(project_root: Path) -> dict[str, Any]:
    """Abandon an expired execution and create a fresh action identifier."""

    root = _root(project_root)
    with project_lock(root):
        recovered_transactions = recover_journals(root)
        project = _load_project(root)
        queue = _load_queue(root)
        action = next((item for item in queue if item.get("status") == "running"), None)
        if action is None:
            if recovered_transactions:
                return {"status": "recovered", "transactions": recovered_transactions}
            raise ActionUnavailable("no running action to recover")
        lease = action.get("lease") or {}
        if float(lease.get("expires_at", 0)) > _now():
            raise ActionUnavailable("running action lease has not expired")
        execution_id = lease.get("execution_id")
        if not isinstance(execution_id, str):
            raise StateError("running action has no execution id")
        execution_path = _execution_path(root, execution_id)
        execution = read_json(execution_path)
        execution["status"] = "abandoned"
        execution["abandoned_at"] = _iso(_now())
        atomic_write_json(execution_path, execution)
        action["status"] = "abandoned"
        action["lease"] = None
        new_id = f"{action['action_id']}-retry-{uuid.uuid4().hex[:12]}"
        replacement = new_action(
            project_id=project["project_id"],
            action_id=new_id,
            kind=action["kind"],
            inputs=list(action.get("inputs", [])),
            command=dict(action["command"]) if isinstance(action.get("command"), Mapping) else None,
            depends_on=list(action.get("depends_on", [])),
            phase=action.get("phase") if isinstance(action.get("phase"), str) else None,
        )
        action["superseded_by"] = new_id
        queue.append(replacement)
        # Consumers of an expired execution must follow the replacement
        # action.  A completed consumer becomes stale instead of continuing
        # to describe the abandoned input snapshot.
        for dependent in queue:
            if dependent is replacement:
                continue
            dependencies = dependent.get("depends_on") or []
            if action["action_id"] in dependencies:
                dependent["depends_on"] = [new_id if value == action["action_id"] else value for value in dependencies]
                if dependent.get("status") == "completed":
                    dependent["status"] = "stale"
                dependent["action_spec_sha256"] = action_spec_sha256(dependent)
        project["status"] = "ready"
        project["current_action_id"] = new_id
        _save_queue(root, queue)
        _save_project(root, project)
        return {"status": "ready", "old_execution_id": execution_id, "new_action_id": new_id}


def status_project(project_root: Path) -> dict[str, Any]:
    """Return the current project and action statuses without changing them."""

    root = _root(project_root)
    with project_lock(root):
        project = _refresh_completed_revision(root)
        queue = _load_queue(root)
        _refresh_dependency_states(queue)
        _save_queue(root, queue)
        if any(item.get("status") == "stale" for item in queue) and project.get("status") == "ready":
            project["status"] = "stale"
            project["completion_outcome"] = None
            project["completion_sources"] = None
            _save_project(root, project)
    return {
        "project_id": project["project_id"],
        "status": project["status"],
        "completion_outcome": project["completion_outcome"],
        "current_action_id": project.get("current_action_id"),
        "revision": project.get("revision", 0),
        "actions": [
            {"action_id": item["action_id"], "kind": item["kind"], "status": item["status"]}
            for item in queue
        ],
    }
