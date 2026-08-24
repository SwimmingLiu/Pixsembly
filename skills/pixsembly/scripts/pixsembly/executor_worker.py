"""Independent execution worker for production runtime receipts.

The command-line process submits only an execution identity.  This process
reads the claimed execution, starts the isolated runtime, writes the signed
receipt, and returns the same receipt over stdout.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping

from .contracts import ContractError, read_json, sha256_file, validate_document
from .execution import execute_action
from .receipt_crypto import ReceiptError, verify_network_policy_receipt, verify_signed_receipt
from .isolated import RuntimeUnavailable
from .state import ActionUnavailable, StateError, _execution_layout, is_safe_execution_id


class ExecutorRequestError(ValueError):
    """A parsed request that cannot be used for execution."""

    def __init__(self, message: str, request: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.request = dict(request) if isinstance(request, Mapping) else None


def _response(payload: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(dict(payload), ensure_ascii=False, sort_keys=True) + "\n")
    sys.stdout.flush()


def _load_request() -> dict[str, Any]:
    line = sys.stdin.readline()
    if not line:
        raise ValueError("executor request is missing")
    value = json.loads(line)
    if not isinstance(value, dict) or value.get("schema_version") != "2.0" or value.get("kind") != "execute_request":
        raise ValueError("executor request is invalid")
    try:
        validate_document(value, "executor-request.schema.json")
    except ContractError as exc:
        raise ExecutorRequestError(str(exc), value) from exc
    for field in ("execution_id", "action_spec_sha256", "project_root", "project_copy"):
        if not isinstance(value.get(field), str) or not value[field]:
            raise ValueError(f"executor request is missing {field}")
    if not is_safe_execution_id(value["execution_id"]):
        raise ValueError("executor request execution_id is unsafe")
    return value


def _network_policy_receipt(execution_id: str, project_root: Path) -> dict[str, Any] | None:
    directory_value = os.environ.get("PIXSEMBLY_NETWORK_POLICY_RECEIPT_DIR")
    if not directory_value:
        return None
    directory = Path(directory_value)
    if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
        raise ValueError("network policy receipt directory is missing or unsafe")
    path = directory / f"{execution_id}.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("network policy receipt is missing or unsafe")
    try:
        path.relative_to(project_root.resolve(strict=True))
    except ValueError:
        pass
    else:
        # A receipt in the project or execution tree can be replaced by the
        # caller.  The deployed controller writes it outside that tree and
        # removes group/other write access before the worker reads it.
        raise ValueError("network policy receipt must be outside the caller workspace")
    if directory.stat().st_mode & 0o022 or path.stat().st_mode & 0o022:
        raise ValueError("network policy receipt is writable by another user")
    value = read_json(path)
    if not isinstance(value, dict) or value.get("execution_id") != execution_id:
        raise ValueError("network policy receipt is not verified")
    try:
        validate_document(value, "network-policy-receipt.schema.json")
        verify_network_policy_receipt(value)
    except (ContractError, ReceiptError) as exc:
        raise ValueError("network policy receipt is not verified") from exc
    value["sha256"] = sha256_file(path)
    return value


def _trusted_project_root(request: Mapping[str, Any]) -> Path:
    """Resolve the project root from executor configuration, not the request."""

    configured = os.environ.get("PIXSEMBLY_EXECUTOR_PROJECT_ROOT")
    if not configured:
        raise ExecutorRequestError("trusted executor project root is not configured", request)
    try:
        trusted = Path(configured).resolve(strict=True)
        requested = Path(str(request["project_root"])).resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise ExecutorRequestError("trusted executor project root is invalid", request) from exc
    if trusted == Path("/") or not trusted.is_dir() or requested != trusted:
        raise ExecutorRequestError("executor request project root is not trusted", request)
    return trusted


def main() -> int:
    request: dict[str, Any] | None = None
    try:
        request = _load_request()
        # Validate the relative copy reference before resolving the root.  The
        # root itself is still rejected unless the worker has a trusted
        # service configuration.
        requested_root = Path(str(request["project_root"])).resolve(strict=True)
        _execution_dir, _scratch, requested_project_copy = _execution_layout(requested_root, request["execution_id"])
        if request["project_copy"] != requested_project_copy.relative_to(requested_root).as_posix():
            raise ExecutorRequestError("executor request project_copy does not match execution_id", request)
        root = _trusted_project_root(request)
        _execution_dir, _scratch, expected_project_copy = _execution_layout(root, request["execution_id"])
        expected_project_copy_relative = expected_project_copy.relative_to(root).as_posix()
        if request["project_copy"] != expected_project_copy_relative:
            raise ExecutorRequestError("executor request project_copy does not match execution_id", request)
        result = execute_action(
            root,
            request["execution_id"],
            _executor_worker=True,
            _network_policy_receipt=_network_policy_receipt(request["execution_id"], root),
        )
        if result.get("status") != "executed":
            _response(
                {
                    "schema_version": "2.0",
                    "kind": "execute_response",
                    "status": "runtime_unavailable",
                    "execution_id": request["execution_id"],
                    "action_spec_sha256": request["action_spec_sha256"],
                    "reason": result.get("reason", "executor did not execute"),
                }
            )
            return 0
        execution_path = root / ".pixsembly" / "actions" / "executions" / request["execution_id"] / "execution.json"
        execution = read_json(execution_path)
        receipt_path = root / ".pixsembly" / "actions" / "executions" / request["execution_id"] / "scratch" / "runtime-receipt.json"
        receipt = read_json(receipt_path)
        if not isinstance(receipt, dict) or receipt.get("source") != "pixsembly-executor":
            raise ValueError("executor did not publish a production receipt")
        verify_signed_receipt(receipt)
        _response(
            {
                "schema_version": "2.0",
                "kind": "execute_response",
                "status": "executed",
                "execution_id": request["execution_id"],
                "action_spec_sha256": request["action_spec_sha256"],
                "runtime": result.get("runtime"),
                "receipt": receipt,
            }
        )
        return 0
    except (ActionUnavailable, ContractError, OSError, ReceiptError, RuntimeUnavailable, StateError, ValueError) as exc:
        # A worker failure is part of the protocol.  Never let a traceback or
        # an implementation exception replace the response document.
        response: dict[str, Any] = {
            "schema_version": "2.0",
            "kind": "execute_response",
            "status": "runtime_unavailable",
            "reason": str(exc) or exc.__class__.__name__,
        }
        if request is None and isinstance(exc, ExecutorRequestError):
            request = exc.request
        if request is not None:
            execution_id = request.get("execution_id")
            action_spec_sha256 = request.get("action_spec_sha256")
            if isinstance(execution_id, str) and execution_id:
                response["execution_id"] = execution_id
            if isinstance(action_spec_sha256, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", action_spec_sha256):
                response["action_spec_sha256"] = action_spec_sha256
        _response(response)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
