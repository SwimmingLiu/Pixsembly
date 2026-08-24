"""Create and verify the exact scope in which Pixsembly may operate."""

from __future__ import annotations

import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from .contracts import ContractError, atomic_write_json, read_json, sha256_file, validate_document
from .locks import project_lock
from .state import StateError, _input_record, _load_project, _load_queue, _save_project, _save_queue, _root


class ScopeError(ValueError):
    """Raised when a requested command or path is outside user-confirmed scope."""


class AuthorizationStale(ScopeError):
    """Raised when an authorization no longer matches its page input."""


_DIGEST = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COMMAND_PURPOSES = {"install", "start", "test", "build"}


def _relative_path(value: str, *, allow_dot: bool = False) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ScopeError("path must be a non-empty project-relative string")
    path = Path(value)
    if path.is_absolute() or any(part in {"..", ""} for part in path.parts):
        raise ScopeError("path must be project-relative")
    normalized = path.as_posix()
    if not allow_dot and normalized == ".":
        raise ScopeError("path cannot be the project root")
    if any(part in {".git", ".git-hooks", ".pixsembly"} for part in path.parts) or any(
        part == ".env" or part.startswith(".env.") for part in path.parts
    ):
        raise ScopeError("path is reserved")
    return normalized


def _env_names(values: Sequence[str], field: str) -> list[str]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        raise ScopeError(f"{field} must be an array")
    result = []
    for value in values:
        if not isinstance(value, str) or _ENV_NAME.fullmatch(value) is None:
            raise ScopeError(f"{field} contains an invalid variable name")
        result.append(value)
    return sorted(set(result))


def _scope_directory(root: Path) -> Path:
    directory = root / ".pixsembly" / "scope"
    try:
        metadata = os.lstat(directory)
    except FileNotFoundError:
        directory.mkdir()
        metadata = os.lstat(directory)
    if os.path.islink(directory) or not stat.S_ISDIR(metadata.st_mode):
        raise ScopeError("scope directory must be a real directory")
    return directory


def _command(command: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(command, Mapping):
        raise ScopeError("each command must be an object")
    allowed = {"argv", "cwd", "env_names", "secret_names", "network", "purpose"}
    unknown = set(command) - allowed
    if unknown:
        raise ScopeError("command contains unknown fields")
    argv = command.get("argv")
    if not isinstance(argv, Sequence) or isinstance(argv, (str, bytes)) or not argv:
        raise ScopeError("command argv must be a non-empty array")
    if any(not isinstance(part, str) or not part or "\x00" in part for part in argv):
        raise ScopeError("command argv contains an invalid argument")
    cwd = _relative_path(command.get("cwd", "."), allow_dot=True)
    env_names = _env_names(command.get("env_names", []), "command.env_names")
    secret_names = _env_names(command.get("secret_names", []), "command.secret_names")
    network = command.get("network", "none")
    if network not in {"none", "isolated", "proxy"}:
        raise ScopeError("command network mode is not supported")
    purpose = command.get("purpose")
    if purpose is not None and (not isinstance(purpose, str) or purpose not in _COMMAND_PURPOSES):
        raise ScopeError("command purpose is not supported")
    normalized = {"argv": list(argv), "cwd": cwd, "env_names": env_names, "secret_names": secret_names, "network": network}
    if purpose is not None:
        normalized["purpose"] = purpose
    return normalized


def _paths(values: Sequence[str], field: str) -> list[str]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        raise ScopeError(f"{field} must be an array")
    return sorted({_relative_path(value) for value in values})


def build_authorization(
    project_root: Path,
    pages_path: Path,
    *,
    commands: Sequence[Mapping[str, Any]],
    allowed_write_paths: Sequence[str],
    allowed_create_paths: Sequence[str],
    isolation: Mapping[str, Any],
    network: Mapping[str, Any],
    env_names: Sequence[str],
    secret_names: Sequence[str],
    assurance: str,
    page_server: Mapping[str, Any] | None = None,
    env_snapshot: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Write scope/authorization.json and bind its checksum to project.json."""

    root = _root(project_root)
    pages = Path(pages_path)
    if not pages.is_absolute():
        pages = root / pages
    try:
        metadata = os.lstat(pages)
    except OSError as exc:
        raise ScopeError("pages file is not available") from exc
    if not os.path.isfile(pages) or os.path.islink(pages):
        raise ScopeError("pages file must be a regular non-link file")
    if not isinstance(isolation, Mapping) or set(isolation) != {"runtime", "image"}:
        raise ScopeError("isolation must contain runtime and immutable image")
    if isolation.get("runtime") not in {"docker", "podman"} or not isinstance(isolation.get("image"), str):
        raise ScopeError("isolation runtime is not supported")
    if _DIGEST.fullmatch(isolation["image"]) is None:
        raise ScopeError("isolation image must use an immutable sha256 digest")
    if not isinstance(network, Mapping) or not {"mode", "destinations"}.issubset(network) or set(network) - {"mode", "destinations", "name"}:
        raise ScopeError("network must contain mode and destinations")
    if network.get("mode") not in {"none", "isolated", "proxy"}:
        raise ScopeError("network mode is not supported")
    destinations = network.get("destinations")
    if not isinstance(destinations, Sequence) or isinstance(destinations, (str, bytes)):
        raise ScopeError("network destinations must be an array")
    if any(
        not isinstance(item, str)
        or not item
        or any(char.isspace() or char in {",", "\x00"} for char in item)
        for item in destinations
    ):
        raise ScopeError("network destination is invalid")
    if network["mode"] == "none" and destinations:
        raise ScopeError("network none cannot have destinations")
    if network["mode"] in {"isolated", "proxy"} and not isinstance(network.get("name"), str):
        raise ScopeError("isolated and proxy networks require a network name")
    if network.get("name") is not None and re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", str(network["name"])) is None:
        raise ScopeError("network name is invalid")
    if assurance not in {"verified_host_event", "declared_user_response"}:
        raise ScopeError("assurance is not supported")

    project = _load_project(root)
    normalized_env_names = _env_names(env_names, "env_names")
    normalized_secret_names = _env_names(secret_names, "secret_names")
    if set(normalized_env_names) & set(normalized_secret_names):
        raise ScopeError("an environment variable cannot also be a secret")
    snapshot = dict(env_snapshot or {})
    if any(not isinstance(name, str) or name not in normalized_env_names for name in snapshot):
        raise ScopeError("env_snapshot contains an unauthorized variable")
    if any(not isinstance(value, str) or "\x00" in value for value in snapshot.values()):
        raise ScopeError("env_snapshot contains an invalid value")
    normalized_commands = [_command(command) for command in commands]
    normalized_page_server = _command(page_server) if page_server is not None else None
    authorized_commands = normalized_commands + ([normalized_page_server] if normalized_page_server is not None else [])
    if any(not set(command["env_names"]).issubset(set(normalized_env_names)) for command in authorized_commands):
        raise ScopeError("command requests an environment variable outside env_names")
    if any(not set(command["secret_names"]).issubset(set(normalized_secret_names)) for command in authorized_commands):
        raise ScopeError("command requests a secret outside secret_names")
    # A command cannot request a broader network than the project-level
    # authorization.  ``none`` is always safe; an isolated project network
    # may run isolated commands but cannot silently switch to a proxy.
    project_network_mode = str(network["mode"])
    for command in authorized_commands:
        command_network = command["network"]
        if command_network == "none":
            continue
        if project_network_mode == "none":
            raise ScopeError("command network exceeds the project authorization")
        if project_network_mode == "isolated" and command_network == "proxy":
            raise ScopeError("proxy command exceeds the isolated project network")
    authorization = {
        "schema_version": "2.0",
        "project_id": project["project_id"],
        "pages_path": str(pages),
        "pages_sha256": sha256_file(pages),
        "commands": normalized_commands,
        "page_server": normalized_page_server,
        "allowed_write_paths": _paths(allowed_write_paths, "allowed_write_paths"),
        "allowed_create_paths": _paths(allowed_create_paths, "allowed_create_paths"),
        "isolation": {"runtime": isolation["runtime"], "image": isolation["image"]},
        "network": {
            "mode": network["mode"],
            "destinations": sorted(set(destinations)),
            **({"name": network["name"]} if network.get("name") is not None else {}),
        },
        "env_names": normalized_env_names,
        "secret_names": _env_names(secret_names, "secret_names"),
        "env_snapshot": snapshot,
        "assurance": assurance,
    }
    validate_document(authorization, "scope.schema.json")
    with project_lock(root):
        project = _load_project(root)
        queue = _load_queue(root)
        scope_action = next(
            (
                item
                for item in reversed(queue)
                if item.get("kind") == "author_file"
                and (item.get("phase") == "scope" or str(item.get("action_id", "")).split(":")[-1].startswith("scope"))
                and item.get("status") in {"ready", "waiting_for_user"}
            ),
            None,
        )
        if scope_action is not None and scope_action.get("status") == "waiting_for_user":
            raise ScopeError("cannot replace authorization while scope confirmation is pending")
        if scope_action is None:
            previous_scope = next(
                (
                    item
                    for item in reversed(queue)
                    if item.get("kind") == "author_file"
                    and (item.get("phase") == "scope" or str(item.get("action_id", "")).split(":")[-1].startswith("scope"))
                ),
                None,
            )
            if previous_scope is not None and previous_scope.get("status") == "running":
                raise ScopeError("cannot replace authorization while scope action is running")
            page_input = _input_record(pages, "pages")
            new_id = f"{project['project_id']}:scope-reconfirm-{uuid.uuid4().hex[:12]}"
            from .actions import action_spec_sha256, new_action

            scope_action = new_action(
                project_id=project["project_id"],
                action_id=new_id,
                kind="author_file",
                inputs=[page_input],
                phase="scope",
            )
            queue.append(scope_action)
            if previous_scope is not None:
                for dependent in queue:
                    if dependent is scope_action:
                        continue
                    dependencies = dependent.get("depends_on") or []
                    if previous_scope.get("action_id") in dependencies:
                        dependent["depends_on"] = [
                            new_id if value == previous_scope.get("action_id") else value
                            for value in dependencies
                        ]
                        if dependent.get("status") == "completed":
                            dependent["status"] = "stale"
                        dependent["action_spec_sha256"] = action_spec_sha256(dependent)
            project["current_action_id"] = new_id
        # Check the queue before replacing the candidate file.  A running
        # scope task owns the input snapshot it is processing; replacing its
        # authorization here would make that execution point at different
        # bytes even though this call is rejected.
        path = _scope_directory(root) / "authorization.json"
        atomic_write_json(path, authorization)
        checksum = sha256_file(path)
        project["authorization"] = {"path": ".pixsembly/scope/authorization.json", "sha256": checksum}
        project["active_authorization"] = None
        project["authorization_confirmation"] = None
        if project.get("status") == "completed" or any(item.get("status") == "stale" for item in queue):
            project["status"] = "stale"
            project["completion_outcome"] = None
        _save_queue(root, queue)
        _save_project(root, project)
    return authorization


def _load_authorization_file(root: Path, binding: Mapping[str, Any], *, require_active: bool) -> dict[str, Any]:
    expected_path = ".pixsembly/scope/authorization.json"
    if binding.get("path") != expected_path or not binding.get("sha256"):
        raise AuthorizationStale("project has no confirmed authorization")
    _scope_directory(root)
    path = root / expected_path
    if os.path.islink(path):
        raise AuthorizationStale("authorization file is a symbolic link")
    try:
        authorization = read_json(path)
        validate_document(authorization, "scope.schema.json")
    except (ContractError, OSError) as exc:
        raise AuthorizationStale("authorization file is invalid") from exc
    if sha256_file(path) != binding["sha256"]:
        raise AuthorizationStale("authorization checksum changed")
    if require_active:
        pages = Path(authorization["pages_path"])
        if os.path.islink(pages) or sha256_file(pages) != authorization["pages_sha256"]:
            raise AuthorizationStale("pages input changed")
    return authorization


def load_authorization(project_root: Path, *, require_confirmation: bool = True) -> dict[str, Any]:
    """Read only the active authorization, unless loading a candidate for confirmation."""

    root = _root(project_root)
    project = _load_project(root)
    binding = (project.get("active_authorization") if require_confirmation else project.get("authorization")) or {}
    authorization = _load_authorization_file(root, binding, require_active=require_confirmation)
    if authorization.get("project_id") != project.get("project_id"):
        raise AuthorizationStale("authorization project_id does not match project")
    if require_confirmation:
        expected_path = ".pixsembly/scope/authorization.json"
        confirmation = project.get("authorization_confirmation") or {}
        if confirmation.get("authorization_sha256") != binding.get("sha256"):
            raise AuthorizationStale("authorization confirmation does not match active authorization")
        confirmation_path = root / str(confirmation.get("path", ""))
        if confirmation_path.is_symlink() or not confirmation_path.is_file():
            raise AuthorizationStale("authorization confirmation is missing")
        if sha256_file(confirmation_path) != confirmation.get("sha256"):
            raise AuthorizationStale("authorization confirmation changed")
        try:
            confirmation_record = read_json(confirmation_path)
        except ContractError as exc:
            raise AuthorizationStale("authorization confirmation is invalid") from exc
        if confirmation_record.get("status") != "confirmed" or confirmation_record.get("confirmation_type") != "scope":
            raise AuthorizationStale("authorization confirmation is not active")
        if confirmation_record.get("files", {}).get(expected_path) != binding.get("sha256"):
            raise AuthorizationStale("authorization confirmation does not bind the file")
    return authorization


def authorize_command(
    project_root: Path,
    argv: Sequence[str],
    *,
    cwd: str,
    env_names: Sequence[str],
    network: str,
    secret_names: Sequence[str] = (),
    purpose: str | None = None,
) -> dict[str, Any]:
    """Return the matching confirmed command or reject it."""

    authorization = load_authorization(project_root)
    normalized = {
        "argv": list(argv),
        "cwd": _relative_path(cwd, allow_dot=True),
        "env_names": _env_names(env_names, "env_names"),
        "secret_names": _env_names(secret_names, "secret_names"),
        "network": network,
    }
    if purpose is not None:
        if purpose not in _COMMAND_PURPOSES:
            raise ScopeError("command purpose is not supported")
        normalized["purpose"] = purpose
    for command in authorization["commands"]:
        if command == normalized:
            return command
    raise ScopeError("command is not authorized")
