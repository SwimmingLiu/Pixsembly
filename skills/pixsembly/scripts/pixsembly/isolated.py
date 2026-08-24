"""Run approved project commands only through Docker or Podman."""

from __future__ import annotations

import re
import shutil
import subprocess
import os
from dataclasses import dataclass
from collections.abc import Mapping
from pathlib import Path
from typing import Callable, Sequence

from .receipt_crypto import ReceiptError, verify_network_policy_receipt


class RuntimeUnavailable(RuntimeError):
    """Raised when no approved container runtime is available."""


_IMAGE = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class IsolationSpec:
    image: str
    command: Sequence[str]
    project_copy: Path
    network: str = "none"
    timeout_seconds: int = 300
    pids_limit: int = 128
    cpus: str = "2"
    memory: str = "1g"
    cwd: str = "."
    env_names: Sequence[str] = ()
    secret_names: Sequence[str] = ()
    secret_dir: Path | None = None
    network_name: str | None = None
    network_destinations: Sequence[str] = ()
    env_values: Mapping[str, str] | None = None
    network_policy_receipt: Mapping[str, object] | None = None
    # These fields are supplied by the independent executor.  They let the
    # isolation boundary check that a signed network record belongs to this
    # execution, rather than only checking its shape.
    execution_id: str | None = None
    action_spec_sha256: str | None = None
    # Browser runs keep the page tree read-only and expose only the evidence
    # directory as writable. Command execution leaves this unset.
    writable_evidence_root: Path | None = None
    project_copy_readonly: bool = False
    # Kept for compatibility with older test callers.  This flag is never
    # accepted as proof of network enforcement.
    network_policy_verified: bool = False


def detect_runtime() -> str | None:
    for runtime in ("docker", "podman"):
        if shutil.which(runtime):
            return runtime
    return None


def build_container_argv(*, runtime: str, spec: IsolationSpec) -> list[str]:
    if runtime not in {"docker", "podman"}:
        raise ValueError("unsupported container runtime")
    if not _IMAGE.fullmatch(spec.image):
        raise ValueError("image must use an immutable sha256 digest")
    if not spec.command or any(not isinstance(item, str) or not item for item in spec.command):
        raise ValueError("command must be a non-empty argument list")
    if any("--no-sandbox" in item for item in spec.command):
        raise ValueError("--no-sandbox is not allowed")
    copy = Path(spec.project_copy)
    if not copy.is_absolute() or copy == Path("/") or copy.is_symlink() or not copy.is_dir():
        raise ValueError("project_copy must be a real directory")
    evidence_root = None
    if spec.writable_evidence_root is not None:
        evidence_root = Path(spec.writable_evidence_root)
        if evidence_root.is_symlink() or not evidence_root.is_dir():
            raise ValueError("writable_evidence_root must be a real directory")
        try:
            evidence_root.resolve(strict=True).relative_to(copy.resolve(strict=True))
        except (OSError, ValueError) as exc:
            raise ValueError("writable_evidence_root must stay inside project_copy") from exc
    if spec.network not in {"none", "isolated", "proxy"} or spec.timeout_seconds <= 0 or spec.pids_limit <= 0:
        raise ValueError("isolation settings are not supported")
    if any(
        not isinstance(destination, str)
        or not destination
        or any(char.isspace() or char in {",", "\x00"} for char in destination)
        for destination in spec.network_destinations
    ):
        raise ValueError("network destinations are invalid")
    if spec.network == "none" and spec.network_destinations:
        raise ValueError("network none cannot have destinations")
    if not isinstance(spec.network_policy_verified, bool):
        raise ValueError("network_policy_verified must be a boolean")
    cwd = Path(spec.cwd)
    if cwd.is_absolute() or ".." in cwd.parts or "\\" in spec.cwd:
        raise ValueError("cwd must stay inside the project copy")
    names = list(spec.env_names) + list(spec.secret_names)
    if any(not isinstance(name, str) or not name or "=" in name or "\x00" in name for name in names):
        raise ValueError("environment and secret names are invalid")
    if len(set(names)) != len(names):
        raise ValueError("environment and secret names must be unique")
    if spec.secret_names and spec.secret_dir is None:
        raise ValueError("secret_dir is required when secret_names are configured")
    if spec.secret_dir is not None:
        secret_dir = Path(spec.secret_dir)
        if not secret_dir.is_absolute() or secret_dir.is_symlink() or not secret_dir.is_dir():
            raise ValueError("secret_dir must be a real directory")
        for name in spec.secret_names:
            secret_path = secret_dir / name
            if secret_path.is_symlink() or not secret_path.is_file():
                raise ValueError("secret_dir is missing a requested secret")
    # ``None`` is retained for legacy callers that only build an argv for
    # inspection. Production execution always passes an explicit snapshot,
    # including an empty mapping, so missing values are omitted there.
    env_values = ({name: "" for name in spec.env_names} if spec.env_values is None else dict(spec.env_values))
    if not isinstance(env_values, Mapping):
        raise ValueError("env_values must be an object")
    if any(name not in spec.env_names for name in env_values):
        raise ValueError("env_values contains an unauthorized name")
    if any(not isinstance(name, str) or not isinstance(value, str) or "\x00" in value for name, value in env_values.items()):
        raise ValueError("env_values contains an invalid value")
    policy = spec.network_policy_receipt
    if policy is not None and (not isinstance(policy, Mapping) or policy.get("enforced") is not True):
        raise ValueError("network policy receipt is invalid")
    if spec.network_name is not None:
        if not isinstance(spec.network_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", spec.network_name):
            raise ValueError("network_name is invalid")
    if spec.network == "proxy" and not spec.network_name:
        raise ValueError("proxy network requires an explicitly configured isolated proxy")
    if spec.network == "isolated" and not spec.network_name:
        raise ValueError("isolated network requires an explicitly configured network")
    network = "none" if spec.network == "none" else str(spec.network_name)
    argv = [
        runtime,
        "run",
        "--rm",
        "--init",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        "65532:65532",
        "--pids-limit",
        str(spec.pids_limit),
        "--cpus",
        spec.cpus,
        "--memory",
        spec.memory,
        "--network",
        network,
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev",
        "-v",
        f"{copy}:/workspace:{'ro' if spec.project_copy_readonly else 'rw'}",
        "--workdir",
        "/workspace" if str(cwd) == "." else f"/workspace/{cwd.as_posix()}",
        # Ordinary environment variables are passed only when the current
        # authorization contains a value.  A missing value is omitted rather
        # than inherited from the caller. Secrets are mounted as files.
        *[item for name in spec.env_names if name in env_values for item in ("--env", f"{name}={env_values[name]}")],
        *(["--mount", f"type=bind,src={Path(spec.secret_dir)},dst=/run/secrets,readonly"] if spec.secret_dir is not None else []),
        *( ["--mount", f"type=bind,src={evidence_root},dst=/workspace/.pixsembly/verification/evidence,rw"] if evidence_root is not None else []),
        spec.image,
        *spec.command,
    ]
    if spec.network_destinations:
        # Keep the authorized list on the container for audit.  The named
        # network or proxy must enforce the same list; a label alone is not
        # treated as an egress control.
        label = "pixsembly.network-destinations=" + ",".join(sorted(set(spec.network_destinations)))
        image_index = argv.index(spec.image)
        argv[image_index:image_index] = ["--label", label]
    return argv


def run_isolated(
    spec: IsolationSpec,
    *,
    runtime_detector: Callable[[], str | None] = detect_runtime,
    process_runner: Callable[[Sequence[str]], object] | None = None,
) -> object:
    runtime = runtime_detector()
    if runtime not in {"docker", "podman"}:
        raise RuntimeUnavailable("container runtime unavailable; refusing host execution")
    if spec.network_destinations and process_runner is None:
        # Docker labels only document destinations. An external egress
        # controller must enforce them; a caller-provided boolean cannot prove
        # that enforcement happened.
        policy = spec.network_policy_receipt
        if (
            not isinstance(policy, Mapping)
            or policy.get("enforced") is not True
            or policy.get("mode") != spec.network
            or policy.get("network_name") != spec.network_name
            or policy.get("destinations") != list(spec.network_destinations)
            or not isinstance(policy.get("network_instance_id"), str)
            or not policy.get("network_instance_id")
            or not isinstance(policy.get("rules_sha256"), str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", policy["rules_sha256"]) is None
        ):
            raise RuntimeUnavailable("network destination enforcement requires an external controller; refusing execution")
        if spec.execution_id is not None and policy.get("execution_id") != spec.execution_id:
            raise RuntimeUnavailable("network policy receipt is not bound to the execution; refusing execution")
        if spec.action_spec_sha256 is not None and policy.get("action_spec_sha256") != spec.action_spec_sha256:
            raise RuntimeUnavailable("network policy receipt is not bound to the action; refusing execution")
        try:
            verify_network_policy_receipt(policy)
        except ReceiptError as exc:
            raise RuntimeUnavailable("network policy receipt signature is invalid; refusing execution") from exc
        # A signed record names the network instance, but the executor must
        # also receive that same identifier from its protected network
        # controller.  Without this second source there is no evidence that
        # the container joined the instance named by the record.
        configured_instance = os.environ.get("PIXSEMBLY_NETWORK_INSTANCE_ID")
        if configured_instance != policy.get("network_instance_id"):
            raise RuntimeUnavailable("network instance binding is unavailable; refusing execution")
    argv = build_container_argv(runtime=runtime, spec=spec)
    if process_runner is not None:
        return process_runner(argv)
    try:
        return subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=spec.timeout_seconds,
            start_new_session=True,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RuntimeUnavailable("container runtime could not execute the isolated command") from exc


__all__ = ["IsolationSpec", "RuntimeUnavailable", "build_container_argv", "detect_runtime", "run_isolated"]
