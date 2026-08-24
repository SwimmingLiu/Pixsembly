"""Execute a claimed action through the confirmed scope and isolated runtime."""

from __future__ import annotations

import time
import re
import os
import shutil
import shlex
import subprocess
import hashlib
import json
import stat
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from .contracts import ContractError, atomic_write_json, read_json, sha256_file, validate_document
from .actions import action_spec_sha256
from .isolated import IsolationSpec, RuntimeUnavailable, run_isolated
from .scope import authorize_command, load_authorization
from .receipt_crypto import ReceiptError, sign_runtime, verify_network_policy_receipt, verify_signed_receipt
from .state import (
    ActionUnavailable,
    StateError,
    _action_by_id,
    _execution_layout,
    _execution_path,
    _load_project,
    _load_queue,
    _project_copy_manifest,
    _root,
    _validate_execution_claim,
)


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _redact(value: Any) -> Any:
    if hasattr(value, "returncode") and hasattr(value, "stdout") and hasattr(value, "stderr"):
        return _redact({"returncode": value.returncode, "stdout": value.stdout, "stderr": value.stderr})
    if isinstance(value, str):
        value = re.sub(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*[^\s,;]+", r"\1=[redacted]", value)
        return re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "[redacted]", value)
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _verify_project_copy(execution: dict[str, Any], project_copy: Path) -> None:
    files = execution.get("project_copy_files")
    if not isinstance(files, dict) or not files:
        raise StateError("execution has no project copy manifest")
    for relative, expected in files.items():
        if not isinstance(relative, str):
            raise StateError("project copy manifest contains an unsafe path")
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts or "." in path.parts or "\\" in relative:
            raise StateError("project copy manifest contains an unsafe path")
        candidate = project_copy / path
        if candidate.is_symlink() or not candidate.is_file():
            raise StateError(f"project copy changed: {relative}")
        from .contracts import sha256_file

        if sha256_file(candidate) != expected:
            raise StateError(f"project copy changed: {relative}")


def _read_regular_bytes(path: Path, root: Path, expected_sha256: str | None = None) -> tuple[bytes, os.stat_result]:
    """Read one regular file without following a replacement or symlink."""

    current = path.parent
    while True:
        try:
            metadata = os.lstat(current)
        except OSError as exc:
            raise StateError("executor output path cannot be inspected") from exc
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise StateError("executor output path contains a symbolic link")
        if current == root:
            break
        if current == current.parent:
            raise StateError("executor output path escaped the project copy")
        current = current.parent

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise StateError("executor output source is missing or unsafe") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise StateError("executor output source is not a regular file")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    if (before.st_dev, before.st_ino, before.st_size) != (after.st_dev, after.st_ino, after.st_size):
        raise StateError("executor output changed while it was being read")
    try:
        current_path = os.lstat(path)
    except OSError as exc:
        raise StateError("executor output source disappeared") from exc
    if (
        stat.S_ISLNK(current_path.st_mode)
        or (current_path.st_dev, current_path.st_ino, current_path.st_size)
        != (before.st_dev, before.st_ino, before.st_size)
    ):
        raise StateError("executor output source was replaced")
    data = b"".join(chunks)
    checksum = "sha256:" + hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and checksum != expected_sha256:
        raise StateError("executor output checksum changed while it was being read")
    return data, before


def _write_regular_bytes(path: Path, data: bytes, mode: int) -> None:
    """Create a new regular output file without following a target link."""

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, stat.S_IMODE(mode))
    except OSError as exc:
        raise StateError("executor output target already exists or is unsafe") from exc
    try:
        offset = 0
        while offset < len(data):
            offset += os.write(fd, data[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        metadata = os.lstat(path)
    except OSError as exc:
        raise StateError("executor output target disappeared") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise StateError("executor output target is unsafe")
    os.chmod(path, stat.S_IMODE(mode))


def _capture_changed_outputs(project_copy: Path, scratch: Path, before: dict[str, str]) -> dict[str, str]:
    """Copy executor-produced files before the caller can submit a result."""

    after = _project_copy_manifest(project_copy)
    changed = {
        relative: checksum
        for relative, checksum in after.items()
        if before.get(relative) != checksum
    }
    output_root = scratch / "outputs"
    if changed:
        if output_root.is_symlink() or (output_root.exists() and not output_root.is_dir()):
            raise StateError("executor output directory is unsafe")
        output_root.mkdir(exist_ok=True)
    for relative in changed:
        source = project_copy / relative
        target = output_root / relative
        current = output_root
        for part in Path(relative).parts[:-1]:
            current = current / part
            if current.is_symlink() or (current.exists() and not current.is_dir()):
                raise StateError("executor output path contains a symbolic link")
            current.mkdir(exist_ok=True)
        if target.is_symlink() or target.exists():
            raise StateError("executor output target already exists")
        data, source_stat = _read_regular_bytes(source, project_copy, changed[relative])
        _write_regular_bytes(target, data, source_stat.st_mode)
        copied, target_stat = _read_regular_bytes(target, output_root, changed[relative])
        if copied != data or stat.S_IMODE(target_stat.st_mode) != stat.S_IMODE(source_stat.st_mode):
            raise StateError("executor output changed while it was being copied")
    return changed


def _output_file_details(project_copy: Path, changed: dict[str, str]) -> list[dict[str, Any]]:
    """Describe executor-produced files without exposing their contents."""

    details: list[dict[str, Any]] = []
    for relative, checksum in sorted(changed.items()):
        path = project_copy / relative
        _data, metadata = _read_regular_bytes(path, project_copy, checksum)
        details.append(
            {
                "path": relative,
                "size": metadata.st_size,
                "mode": metadata.st_mode & 0o777,
                "sha256": checksum,
            }
        )
    return details


def sha256_file_value(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _executor_command() -> list[str] | None:
    """Return the explicitly configured independent executor command."""

    value = os.environ.get("PIXSEMBLY_EXECUTOR_COMMAND")
    if not value:
        return None
    try:
        command = shlex.split(value)
    except ValueError as exc:
        raise RuntimeUnavailable("independent executor command is invalid") from exc
    if not command or any(not item for item in command):
        raise RuntimeUnavailable("independent executor command is invalid")
    return command


def _submit_to_executor(root: Path, execution: dict[str, Any]) -> dict[str, Any]:
    """Submit only the execution identity to a separate executor process."""

    try:
        command = _executor_command()
    except RuntimeUnavailable as exc:
        return {
            "status": "runtime_unavailable",
            "reason": str(exc),
            "execution_id": execution.get("execution_id"),
        }
    if command is None:
        return {
            "status": "runtime_unavailable",
            "reason": "independent executor is not configured; refusing in-process execution",
            "execution_id": execution.get("execution_id"),
        }
    try:
        canonical_root = Path(os.path.realpath(root))
        _execution_dir, _scratch, canonical_project_copy = _execution_layout(canonical_root, str(execution.get("execution_id", "")))
        canonical_project_copy_relative = Path(os.path.realpath(canonical_project_copy)).relative_to(canonical_root).as_posix()
    except (ActionUnavailable, OSError, ValueError) as exc:
        return {
            "status": "runtime_unavailable",
            "reason": "execution project copy is not canonical",
            "execution_id": execution.get("execution_id"),
        }
    request = {
        "schema_version": "2.0",
        "kind": "execute_request",
        "execution_id": execution.get("execution_id"),
        "action_spec_sha256": execution.get("action_spec_sha256"),
        "project_root": str(root),
        "project_copy": canonical_project_copy_relative,
    }
    executor_env = os.environ.copy()
    # The coordinator must not pass private keys or project secret values to
    # the process that it starts. A deployed executor obtains those values
    # from its own service account, file mount, or secret manager.
    blocked_env = {
        "PIXSEMBLY_EXECUTOR_PRIVATE_KEY",
        "PIXSEMBLY_EXECUTOR_PRIVATE_KEY_FILE",
        "PIXSEMBLY_NETWORK_POLICY_RECEIPT_FILE",
        "PIXSEMBLY_NETWORK_POLICY_RECEIPT_DIR",
        "PIXSEMBLY_EXECUTOR_PROJECT_ROOT",
    }
    try:
        authorization = load_authorization(root)
    except Exception:
        authorization = None
    if isinstance(authorization, Mapping):
        secret_names = authorization.get("secret_names", [])
        if isinstance(secret_names, list):
            blocked_env.update(name for name in secret_names if isinstance(name, str))
    for name in blocked_env:
        executor_env.pop(name, None)
    try:
        completed = subprocess.run(
            command,
            input=json.dumps(request, ensure_ascii=False) + "\n",
            capture_output=True,
            text=True,
            check=False,
            timeout=execution_timeout_seconds(execution),
            start_new_session=True,
            env=executor_env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "status": "runtime_unavailable",
            "reason": "independent executor could not be reached",
            "execution_id": execution.get("execution_id"),
        }
    if completed.returncode != 0:
        return {
            "status": "runtime_unavailable",
            "reason": "independent executor returned an error",
            "execution_id": execution.get("execution_id"),
        }
    try:
        response = json.loads(completed.stdout.strip())
    except (TypeError, json.JSONDecodeError) as exc:
        raise RuntimeUnavailable("independent executor returned invalid JSON") from exc
    if not isinstance(response, dict) or response.get("kind") != "execute_response":
        raise RuntimeUnavailable("independent executor returned an invalid response")
    try:
        validate_document(response, "executor-response.schema.json")
    except Exception as exc:
        raise RuntimeUnavailable("independent executor response does not match its schema") from exc
    if response.get("execution_id") != execution.get("execution_id") or response.get("action_spec_sha256") != execution.get("action_spec_sha256"):
        raise RuntimeUnavailable("independent executor response is not bound to the execution")
    if response.get("status") != "executed":
        return {"status": "runtime_unavailable", "reason": str(response.get("reason", "executor did not execute")), "execution_id": execution.get("execution_id")}
    receipt = response.get("receipt")
    if not isinstance(receipt, dict):
        raise RuntimeUnavailable("independent executor response has no signed receipt")
    try:
        runtime = verify_signed_receipt(receipt)
    except ReceiptError as exc:
        raise RuntimeUnavailable("independent executor returned an invalid signature") from exc
    if runtime.get("execution_id") != execution.get("execution_id") or runtime.get("action_spec_sha256") != execution.get("action_spec_sha256"):
        raise RuntimeUnavailable("independent executor receipt is not bound to the execution")
    return {"status": "executed", "execution_id": execution.get("execution_id"), "runtime": runtime, "receipt": receipt}


def execution_timeout_seconds(execution: dict[str, Any]) -> int:
    expires_at = float(execution.get("expires_at", 0))
    remaining = int(max(1, expires_at - time.time())) if expires_at else 300
    return min(remaining, 900)


def execute_action(
    project_root: Path,
    execution_id: str,
    *,
    process_runner: Callable[[Sequence[str]], object] | None = None,
    runtime_detector: Callable[[], str | None] | None = None,
    _executor_worker: bool = False,
    _network_policy_receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return runtime_unavailable instead of falling back to a host process."""

    root = _root(project_root)
    try:
        execution = read_json(_execution_path(root, execution_id))
    except Exception as exc:
        raise ActionUnavailable("execution does not exist") from exc
    scratch, project_copy, claim_files = _validate_execution_claim(root, execution, execution_id)
    if execution.get("status") != "running":
        raise ActionUnavailable("execution is no longer running")
    if float(execution.get("expires_at", 0)) <= time.time():
        raise ActionUnavailable("execution lease has expired")
    project = _load_project(root)
    action = _action_by_id(_load_queue(root), execution["action_id"])
    if execution.get("action_spec_sha256") != action_spec_sha256(action):
        raise StateError("execution is bound to a changed action specification")
    command = action.get("command")
    if not isinstance(command, dict):
        return {"status": "runtime_unavailable", "reason": "action has no confirmed command"}
    if process_runner is None and not _executor_worker:
        return _submit_to_executor(root, execution)
    authorization = load_authorization(root)
    try:
        authorized = authorize_command(
            root,
            command["argv"],
            cwd=command["cwd"],
            env_names=command["env_names"],
            network=command["network"],
            secret_names=command.get("secret_names", []),
            purpose=command.get("purpose"),
        )
    except Exception as exc:
        raise StateError("action command is not authorized") from exc
    _verify_project_copy({"project_copy_files": claim_files}, project_copy)
    secret_dir = scratch / "secrets"
    action_secret_names = list(authorized.get("secret_names", []))

    def cleanup_secret_dir() -> None:
        if not secret_dir.exists():
            return
        if secret_dir.is_symlink() or not secret_dir.is_dir():
            raise StateError("secret cleanup failed: secret directory is unsafe")
        errors: list[str] = []
        try:
            children = list(secret_dir.iterdir())
        except OSError as exc:
            raise StateError("secret cleanup failed: cannot read secret directory") from exc
        for child in children:
            if child.is_symlink() or not child.is_file():
                errors.append(child.name)
                continue
            try:
                child.unlink()
            except OSError:
                errors.append(child.name)
        try:
            secret_dir.rmdir()
        except OSError:
            errors.append(secret_dir.name)
        if errors:
            raise StateError("secret cleanup failed: " + ", ".join(sorted(errors)))

    env_snapshot = authorization.get("env_snapshot", {})
    if not isinstance(env_snapshot, dict):
        raise StateError("authorization environment snapshot is invalid")
    env_values = {
        name: value
        for name, value in env_snapshot.items()
        if name in set(authorized.get("env_names", [])) and isinstance(value, str)
    }
    if set(authorized.get("env_names", [])) - set(env_values):
        # Missing values are intentionally omitted from the container.
        env_values = {name: env_values[name] for name in authorized.get("env_names", []) if name in env_values}

    if action_secret_names:
        try:
            if secret_dir.exists() or secret_dir.is_symlink():
                raise StateError("secret directory already exists")
            secret_dir.mkdir()
            for name in action_secret_names:
                if not isinstance(name, str) or not name:
                    raise StateError("authorization contains an invalid secret name")
                value = os.environ.get(name)
                if value is None:
                    raise StateError(f"required secret is not available: {name}")
                secret_path = secret_dir / name
                if secret_path.exists() or secret_path.is_symlink():
                    raise StateError("secret path already exists")
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(secret_path, flags, 0o400)
                try:
                    data = value.encode("utf-8")
                    offset = 0
                    while offset < len(data):
                        offset += os.write(fd, data[offset:])
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except Exception:
            cleanup_secret_dir()
            raise
    required_runtime = authorization["isolation"]["runtime"]
    authorized_destinations = list(authorization.get("network", {}).get("destinations", []))
    # A command that explicitly uses network=none has no effective network
    # destinations, even when the project authorization permits destinations
    # for other commands.
    effective_destinations = authorized_destinations if authorized["network"] != "none" else []
    if process_runner is None and effective_destinations:
        if not isinstance(_network_policy_receipt, Mapping):
            return {
                "status": "runtime_unavailable",
                "reason": "network destination enforcement is not verified",
                "execution_id": execution_id,
            }
        try:
            validate_document(_network_policy_receipt, "network-policy-receipt.schema.json")
            verify_network_policy_receipt(_network_policy_receipt)
        except (ReceiptError, ContractError):
            return {
                "status": "runtime_unavailable",
                "reason": "network destination enforcement is not verified",
                "execution_id": execution_id,
            }
        if (
            _network_policy_receipt.get("execution_id") != execution_id
            or _network_policy_receipt.get("mode") != authorized["network"]
            or _network_policy_receipt.get("destinations") != effective_destinations
            or _network_policy_receipt.get("action_spec_sha256") != execution.get("action_spec_sha256")
            or _network_policy_receipt.get("network_name") != authorization.get("network", {}).get("name")
        ):
            return {
                "status": "runtime_unavailable",
                "reason": "network policy receipt does not match the execution",
                "execution_id": execution_id,
            }

    def authorized_runtime() -> str | None:
        return required_runtime if shutil.which(required_runtime) else None

    try:
        try:
            started_at = time.time()
            result = run_isolated(
                IsolationSpec(
                    image=authorization["isolation"]["image"],
                    command=authorized["argv"],
                    project_copy=project_copy,
                    network=authorized["network"],
                    cwd=authorized["cwd"],
                    env_names=authorized["env_names"],
                    secret_names=action_secret_names,
                    secret_dir=secret_dir if action_secret_names else None,
                    network_name=authorization.get("network", {}).get("name"),
                    network_destinations=effective_destinations,
                    env_values=env_values,
                    network_policy_receipt=_network_policy_receipt,
                    execution_id=execution_id,
                    action_spec_sha256=execution["action_spec_sha256"],
                ),
                process_runner=process_runner,
                runtime_detector=runtime_detector or authorized_runtime,
            )
        except RuntimeUnavailable as exc:
            return {"status": "runtime_unavailable", "reason": str(exc), "execution_id": execution_id}
        finished_at = time.time()
        if isinstance(result, dict):
            exit_code = result.get("returncode", result.get("exit_code"))
        else:
            exit_code = getattr(result, "returncode", None)
        output_files = _capture_changed_outputs(project_copy, scratch, claim_files)
        output_details = _output_file_details(project_copy, output_files)
        final_project_copy_files = _project_copy_manifest(project_copy)
        env_value_digests = {
            name: sha256_file_value(value)
            for name, value in env_values.items()
        }
        runtime_record = {
            "execution_id": execution_id,
            "action_spec_sha256": execution["action_spec_sha256"],
            "argv": list(authorized["argv"]),
            "purpose": command.get("purpose"),
            "runtime": required_runtime,
            "image": authorization["isolation"]["image"],
            "project_copy": Path(os.path.realpath(project_copy)).relative_to(Path(os.path.realpath(root))).as_posix(),
            "project_copy_files": claim_files,
            "project_copy_files_after": final_project_copy_files,
            "output_files": output_files,
            "output_file_details": output_details,
            "cwd": authorized["cwd"],
            "network": authorized["network"],
            "network_name": (
                _network_policy_receipt.get("network_name")
                if isinstance(_network_policy_receipt, Mapping)
                else authorization.get("network", {}).get("name")
            ),
            "network_instance_id": (
                _network_policy_receipt.get("network_instance_id")
                if isinstance(_network_policy_receipt, Mapping)
                else None
            ),
            "rules_sha256": (
                _network_policy_receipt.get("rules_sha256")
                if isinstance(_network_policy_receipt, Mapping)
                else None
            ),
            "network_destinations": effective_destinations,
            "network_policy_receipt": dict(_network_policy_receipt) if isinstance(_network_policy_receipt, Mapping) else None,
            "env_names": list(authorized["env_names"]),
            "env_value_digests": env_value_digests,
            "secret_names": list(action_secret_names),
            "exit_code": exit_code,
            "started_at": _iso(started_at),
            "finished_at": _iso(finished_at),
        }
        # The executor, rather than the caller that later submits a result,
        # owns this receipt.  `record_action` requires its checksum and the
        # exact runtime object, so a caller cannot mark an execution complete
        # by writing only a self-consistent result JSON file.
        receipt_path = scratch / "runtime-receipt.json"
        receipt = {
            "schema_version": "2.0",
            "kind": "isolated_execution_receipt",
            "source": "injected-executor" if process_runner is not None else "pixsembly-executor",
            "execution_id": execution_id,
            "action_spec_sha256": execution["action_spec_sha256"],
            "runtime": runtime_record,
        }
        if process_runner is None:
            try:
                receipt.update(sign_runtime(runtime_record))
            except ReceiptError as exc:
                raise RuntimeUnavailable(str(exc)) from exc
        else:
            receipt["test_only"] = True
        atomic_write_json(receipt_path, receipt)
        # Publish one canonical receipt reference in the execution record.
        # The path is fixed by the execution layout; the checksum makes the
        # record and the file agree before `record` accepts any result.
        execution_path = _execution_path(root, execution_id)
        execution["runtime_receipt"] = {
            "path": "runtime-receipt.json",
            "sha256": sha256_file(receipt_path),
        }
        atomic_write_json(execution_path, execution)
        return {
            "status": "executed",
            "execution_id": execution_id,
            "runtime": runtime_record,
            "result": _redact(result),
        }
    finally:
        cleanup_secret_dir()


__all__ = ["execute_action"]
