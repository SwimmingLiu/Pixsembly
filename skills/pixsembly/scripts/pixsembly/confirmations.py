"""Persist confirmation requests, confirmations, and rejections."""

from __future__ import annotations

import os
import re
import secrets
import stat
import hashlib
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

from .contracts import ContractError, atomic_write_json, read_json, sha256_file, validate_document
from .event_protocol import ConfirmationRequest, EventError, consume_event
from .locks import project_lock
from .scope import load_authorization
from .state import _action_by_id, _iso, _load_project, _load_queue, _now, _pixsembly, _root, _save_project, _save_queue
from .actions import action_spec_sha256, default_action_graph, new_action


class ConfirmationStateError(RuntimeError):
    """Raised when a request is missing, stale, or already consumed."""


def _confirmation_action_matches(action: Mapping[str, Any], confirmation_type: str) -> bool:
    """Bind a confirmation request to the task that owns that decision."""

    phase = action.get("phase")
    if confirmation_type == "scope" and phase == "scope":
        return True
    if confirmation_type == "design" and phase == "design":
        return True
    if confirmation_type == "assets" and phase == "assets":
        return True
    if confirmation_type == "exception" and (phase == "user" or action.get("kind") == "ask_user"):
        return True
    action_id = str(action.get("action_id", ""))
    suffix = action_id.rsplit(":", 1)[-1].split("-retry-", 1)[0]
    if action.get("kind") == "ask_user":
        return True
    return suffix.startswith(confirmation_type)


def _confirmation_directory(root: Path) -> Path:
    directory = _pixsembly(root) / "confirmations"
    try:
        metadata = os.lstat(directory)
    except FileNotFoundError:
        directory.mkdir()
        metadata = os.lstat(directory)
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise ConfirmationStateError("confirmation directory must be a real directory")
    return directory


def _request_path(root: Path, action_id: str) -> Path:
    if not isinstance(action_id, str) or not action_id or "/" in action_id or "\\" in action_id:
        raise ConfirmationStateError("action_id contains unsafe characters")
    return _confirmation_directory(root) / f"{action_id}.request.json"


def _file_references(files: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(files, Mapping):
        raise ConfirmationStateError("confirmation files must be an object")
    result: dict[str, str] = {}
    for path, checksum in files.items():
        candidate = Path(path) if isinstance(path, str) else None
        if candidate is None or not path or candidate.is_absolute() or ".." in candidate.parts or "\\" in path:
            raise ConfirmationStateError("confirmation file path is unsafe")
        if not isinstance(checksum, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", checksum) is None:
            raise ConfirmationStateError("confirmation file checksum is invalid")
        result[path] = checksum
    return dict(sorted(result.items()))


def create_confirmation_request(
    project_root: Path,
    *,
    action_id: str,
    confirmation_type: str,
    content: Any,
    files: Mapping[str, str],
    nonce: str | None = None,
) -> dict[str, Any]:
    root = _root(project_root)
    project = _load_project(root)
    if confirmation_type not in {"scope", "design", "assets", "exception"}:
        raise ConfirmationStateError("unsupported confirmation type")
    path = _request_path(root, action_id)
    if path.exists() or path.is_symlink():
        raise ConfirmationStateError("confirmation request already exists")
    from .contracts import canonical_json
    import hashlib

    # Keep the public record uniform even when an older caller supplies a
    # small mapping such as ``{"allowed": ["src"]}``.  The original values
    # remain visible in the item list, while the persisted shape is explicit
    # enough for the Schema and for a person reviewing the request.
    if not isinstance(content, Mapping) or not {
        "confirmation_type", "summary", "items"
    }.issubset(content):
        if isinstance(content, Mapping):
            items = [
                {
                    "label": str(key),
                    "value": value if isinstance(value, (str, int, float, bool)) or value is None else str(value),
                }
                for key, value in content.items()
            ]
        else:
            items = [{"label": "content", "value": str(content)}]
        content = {
            "confirmation_type": confirmation_type,
            "summary": f"请确认 {confirmation_type} 范围。",
            "items": items or [{"label": "content", "value": None}],
        }

    content_sha256 = "sha256:" + hashlib.sha256(canonical_json(content)).hexdigest()
    request = {
        "schema_version": "2.0",
        "project_id": project["project_id"],
        "action_id": action_id,
        "nonce": nonce or secrets.token_urlsafe(24),
        "confirmation_type": confirmation_type,
        "content": content,
        "content_sha256": content_sha256,
        "files": _file_references(files),
        "status": "pending",
    }
    validate_document(request, "confirmation.schema.json")
    with project_lock(root):
        project = _load_project(root)
        queue = _load_queue(root)
        try:
            action = _action_by_id(queue, action_id)
        except Exception as exc:
            raise ConfirmationStateError("confirmation action does not exist") from exc
        if not _confirmation_action_matches(action, confirmation_type):
            raise ConfirmationStateError("confirmation type does not match its action")
        if action.get("status") not in {"ready", "failed", "waiting_for_user"}:
            raise ConfirmationStateError("confirmation action is not available")
        if path.exists() or path.is_symlink():
            raise ConfirmationStateError("confirmation request already exists")
        atomic_write_json(path, request)
        action["status"] = "waiting_for_user"
        project["status"] = "waiting_for_user"
        project["current_action_id"] = action_id
        _save_queue(root, queue)
        _save_project(root, project)
    return request


def _load_request(root: Path, action_id: str) -> dict[str, Any]:
    path = _request_path(root, action_id)
    try:
        request = read_json(path)
        validate_document(request, "confirmation.schema.json")
    except (ContractError, OSError) as exc:
        raise ConfirmationStateError("confirmation request is missing or invalid") from exc
    if request.get("status") != "pending":
        raise ConfirmationStateError("confirmation request already consumed")
    project = _load_project(root)
    if request.get("project_id") != project.get("project_id") or request.get("action_id") != action_id:
        raise ConfirmationStateError("confirmation request is bound to another project or action")
    return request


def _load_event(event_path: Path) -> Mapping[str, Any]:
    if os.path.islink(event_path) or not os.path.isfile(event_path):
        raise ConfirmationStateError("event must be a regular file")
    try:
        event = read_json(event_path)
    except ContractError as exc:
        raise ConfirmationStateError("event is not valid JSON") from exc
    if not isinstance(event, Mapping):
        raise ConfirmationStateError("event must be an object")
    return event


def _consume(
    root: Path,
    action_id: str,
    event_path: Path,
    *,
    signature_verifier: Callable[[Mapping[str, str], str], bool] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], Path]:
    request = _load_request(root, action_id)
    event = _load_event(event_path)
    live_request = ConfirmationRequest(request)
    try:
        record = consume_event(live_request, event, signature_verifier=signature_verifier)
    except EventError as exc:
        raise ConfirmationStateError(str(exc)) from exc
    return request, dict(record), _request_path(root, action_id)


def _verify_request_files(root: Path, request: Mapping[str, Any]) -> None:
    files = request.get("files")
    if not isinstance(files, Mapping):
        raise ConfirmationStateError("confirmation files are invalid")
    for relative, expected in files.items():
        if (
            not isinstance(relative, str)
            or not relative
            or relative.startswith("/")
            or "\\" in relative
            or ".." in Path(relative).parts
            or "." in Path(relative).parts
        ):
            raise ConfirmationStateError("confirmation file path is unsafe")
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        parent_fd = os.open(root, flags)
        try:
            parts = Path(relative).parts
            for part in parts[:-1]:
                child_fd = os.open(part, flags, dir_fd=parent_fd)
                os.close(parent_fd)
                parent_fd = child_fd
            file_fd = os.open(parts[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
            try:
                metadata = os.fstat(file_fd)
                if not stat.S_ISREG(metadata.st_mode):
                    raise ConfirmationStateError(f"confirmation file changed: {relative}")
                digest = hashlib.sha256()
                os.lseek(file_fd, 0, os.SEEK_SET)
                while True:
                    chunk = os.read(file_fd, 1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                actual = "sha256:" + digest.hexdigest()
            finally:
                os.close(file_fd)
        except (OSError, ValueError) as exc:
            raise ConfirmationStateError(f"confirmation file changed: {relative}") from exc
        finally:
            os.close(parent_fd)
        if actual != expected:
            raise ConfirmationStateError(f"confirmation file changed: {relative}")


def _finish_confirmation_action(root: Path, project: dict[str, Any], queue: list[dict[str, Any]], action_id: str) -> None:
    action = next((item for item in queue if item.get("action_id") == action_id), None)
    if action is not None:
        action["status"] = "completed"
        action["completed_at"] = _iso(_now())
        action["waiting_for_user"] = False
        action["lease"] = None
        for dependent in queue:
            if action_id not in (dependent.get("depends_on") or []):
                continue
            if dependent.get("status") in {"stale", "failed", "abandoned"}:
                dependencies = dependent.get("depends_on") or []
                if all(
                    next((item for item in queue if item.get("action_id") == dependency), {}).get("status") == "completed"
                    for dependency in dependencies
                ):
                    dependent["status"] = "ready"
    if any(item.get("status") == "waiting_for_user" for item in queue):
        project["status"] = "waiting_for_user"
    else:
        project["status"] = "stale" if any(item.get("status") == "stale" for item in queue) else "ready"
    if project["status"] == "stale":
        project["completion_outcome"] = None
    project["current_action_id"] = next(
        (item.get("action_id") for item in queue if item.get("status") == "ready"),
        None,
    )


def confirm_project(
    project_root: Path,
    action_id: str,
    event_path: Path,
    *,
    signature_verifier: Callable[[Mapping[str, str], str], bool] | None = None,
) -> dict[str, Any]:
    root = _root(project_root)
    with project_lock(root):
        project = _load_project(root)
        queue = _load_queue(root)
        request_preview = _load_request(root, action_id)
        confirmation_type = request_preview.get("confirmation_type")
        authorization = load_authorization(root, require_confirmation=confirmation_type != "scope")
        event = _load_event(Path(event_path))
        if event.get("assurance") != authorization["assurance"]:
            raise ConfirmationStateError("confirmation assurance does not match authorization")
        # Validate the files and candidate authorization before consuming the
        # nonce.  A stale request remains pending so the user can review a
        # newly generated request instead of leaving a half-confirmed record.
        _verify_request_files(root, request_preview)
        candidate: Mapping[str, Any] | None = None
        if confirmation_type == "scope":
            candidate = load_authorization(root, require_confirmation=False)
            authorization_path = root / ".pixsembly/scope/authorization.json"
            authorization_sha256 = sha256_file(authorization_path)
            if authorization_sha256 != project.get("authorization", {}).get("sha256"):
                raise ConfirmationStateError("candidate authorization changed")
            pages_path = Path(candidate["pages_path"])
            if pages_path.is_symlink() or not pages_path.is_file() or sha256_file(pages_path) != candidate.get("pages_sha256"):
                raise ConfirmationStateError("pages input changed before scope confirmation")
            if candidate.get("project_id") != project.get("project_id"):
                raise ConfirmationStateError("authorization project_id does not match project")
        request, record, request_path = _consume(
            root, action_id, Path(event_path), signature_verifier=signature_verifier
        )
        if candidate is not None and event.get("assurance") != candidate.get("assurance"):
            raise ConfirmationStateError("confirmation assurance does not match candidate authorization")
        if record["assurance"] != authorization["assurance"]:
            raise ConfirmationStateError("confirmation assurance does not match authorization")
        record["status"] = "confirmed"
        record["request_sha256"] = request["content_sha256"]
        record["project_id"] = project["project_id"]
        validate_document(record, "confirmation-record.schema.json")
        output = _confirmation_directory(root) / f"{action_id}.confirmation.json"
        atomic_write_json(output, record)
        request["status"] = "confirmed"
        request["record_path"] = str(output.relative_to(root))
        atomic_write_json(request_path, request)
        if request.get("confirmation_type") == "scope":
            assert candidate is not None
            authorization_path = root / ".pixsembly/scope/authorization.json"
            authorization_sha256 = sha256_file(authorization_path)
            project["active_authorization"] = {
                "path": ".pixsembly/scope/authorization.json",
                "sha256": authorization_sha256,
            }
            project["authorization_confirmation"] = {
                "path": str(output.relative_to(root)),
                "sha256": sha256_file(output),
                "authorization_sha256": authorization_sha256,
            }
        _finish_confirmation_action(root, project, queue, action_id)
        if request.get("confirmation_type") == "scope" and project.get("action_plan") == "default":
            # A descriptor without an action list starts with scope only. Once
            # the user confirms the scope, materialize the remaining stages so
            # ``next`` can advance through the complete delivery chain.
            existing_ids = {item.get("action_id") for item in queue}
            if not any(
                isinstance(item, Mapping)
                and item.get("phase") in {"design", "assets", "frontend", "verification", "delivery"}
                for item in queue
            ):
                command = None
                commands = candidate.get("commands") if isinstance(candidate, Mapping) else None
                if isinstance(commands, list) and commands and isinstance(commands[0], Mapping):
                    command = dict(commands[0])
                generated = default_action_graph(
                    project_id=str(project.get("project_id")),
                    inputs=list(project.get("inputs", [])),
                    verification_command=command,
                )
                if any(item.get("action_id") in existing_ids for item in generated):
                    raise ConfirmationStateError("default action graph contains a duplicate action")
                queue.extend(generated)
                project["current_action_id"] = generated[0]["action_id"]
        _save_queue(root, queue)
        _save_project(root, project)
        return record


def reject_project(project_root: Path, action_id: str, event_path: Path) -> dict[str, Any]:
    root = _root(project_root)
    with project_lock(root):
        project = _load_project(root)
        queue = _load_queue(root)
        request_preview = _load_request(root, action_id)
        authorization = load_authorization(root, require_confirmation=request_preview.get("confirmation_type") != "scope")
        event = _load_event(Path(event_path))
        if event.get("assurance") != authorization["assurance"]:
            raise ConfirmationStateError("confirmation assurance does not match authorization")
        request, record, request_path = _consume(root, action_id, Path(event_path))
        reason = event.get("reason") or event.get("response_text")
        if not isinstance(reason, str) or not reason.strip():
            raise ConfirmationStateError("rejection reason is required")
        record["status"] = "rejected"
        record["reason"] = reason
        record["request_sha256"] = request["content_sha256"]
        record["project_id"] = project["project_id"]
        validate_document(record, "confirmation-record.schema.json")
        output = _confirmation_directory(root) / f"{action_id}.rejection.json"
        atomic_write_json(output, record)
        request["status"] = "rejected"
        request["record_path"] = str(output.relative_to(root))
        atomic_write_json(request_path, request)
        action = next((item for item in queue if item.get("action_id") == action_id), None)
        if action is not None:
            action["status"] = "failed"
            action["waiting_for_user"] = False
            action["lease"] = None
            replacement_id = f"{action_id}-retry-{uuid.uuid4().hex[:12]}"
            replacement = new_action(
                project_id=project["project_id"],
                action_id=replacement_id,
                kind=action["kind"],
                inputs=list(action.get("inputs", [])),
                command=dict(action["command"]) if isinstance(action.get("command"), Mapping) else None,
                depends_on=list(action.get("depends_on", [])),
                phase=action.get("phase") if isinstance(action.get("phase"), str) else None,
            )
            action["superseded_by"] = replacement_id
            queue.append(replacement)
            for dependent in queue:
                if dependent is replacement:
                    continue
                dependencies = dependent.get("depends_on") or []
                if action_id in dependencies:
                    dependent["depends_on"] = [
                        replacement_id if value == action_id else value for value in dependencies
                    ]
                    if dependent.get("status") == "completed":
                        dependent["status"] = "stale"
                    dependent["action_spec_sha256"] = action_spec_sha256(dependent)
            project["current_action_id"] = replacement_id
        project["status"] = "stale" if any(item.get("status") == "stale" for item in queue) else "ready"
        project["completion_outcome"] = None
        _save_queue(root, queue)
        _save_project(root, project)
        return record
