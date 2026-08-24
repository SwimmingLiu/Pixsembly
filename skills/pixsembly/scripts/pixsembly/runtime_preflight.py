"""Check deployment facts required before a production scene run."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import canonical_json, read_json, validate_document
from .receipt_crypto import (
    BROWSER_SESSION_PUBLIC_KEY_PEM,
    NETWORK_POLICY_PUBLIC_KEY_PEM,
    PUBLIC_KEY_PEM,
    ReceiptError,
    SCENE_RENDERER_PUBLIC_KEY_PEM,
    verify_browser_gpu_capabilities,
    verify_network_policy_receipt,
    verify_scene_renderer_registration,
)


class RuntimePreflightError(RuntimeError):
    """Raised when a preflight input cannot be inspected safely."""


def _protected_path_components(path: Path) -> tuple[Path, ...] | None:
    """Return absolute path components after rejecting lexical traversal and links."""

    if not path.is_absolute() or ".." in path.parts:
        return None
    components: list[Path] = []
    current = Path(path.anchor)
    components.append(current)
    for part in path.parts[1:]:
        current = current / part
        components.append(current)
    return tuple(components)


def _protected_file(path: Path, *, private: bool = False) -> bool:
    """Check a handoff or secret file without following links or writable parents."""

    components = _protected_path_components(path)
    if components is None:
        return False
    try:
        for component in components[:-1]:
            metadata = os.lstat(component)
            if stat.S_ISLNK(metadata.st_mode):
                # macOS exposes temporary directories through a root-owned
                # /var alias. It is safe to follow that system alias only
                # when its target is a protected directory; caller-owned
                # links remain rejected.
                if metadata.st_uid != 0:
                    return False
                target = os.stat(component)
                if not stat.S_ISDIR(target.st_mode) or target.st_mode & 0o022:
                    return False
            elif not stat.S_ISDIR(metadata.st_mode) or metadata.st_mode & 0o022:
                return False
        metadata = os.lstat(components[-1])
    except OSError:
        return False
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        return False
    if metadata.st_mode & 0o022:
        return False
    if private and metadata.st_mode & 0o077:
        return False
    return True


def _protected_directory(path: Path) -> bool:
    """Check a directory and every parent used to reach it."""

    components = _protected_path_components(path)
    if components is None:
        return False
    try:
        for component in components:
            metadata = os.lstat(component)
            if stat.S_ISLNK(metadata.st_mode):
                if component == components[-1] or metadata.st_uid != 0:
                    return False
                target = os.stat(component)
                if not stat.S_ISDIR(target.st_mode) or target.st_mode & 0o022:
                    return False
            elif not stat.S_ISDIR(metadata.st_mode) or metadata.st_mode & 0o022:
                return False
    except OSError:
        return False
    return True


def _regular_file(path: Path) -> bool:
    """Return whether a path is a protected, non-symbolic regular file."""

    return _protected_file(path)


def _safe_directory(path: Path) -> bool:
    return _protected_directory(path)


def _private_key_matches(value: bytes, public_pem: bytes) -> bool:
    """Require a parseable Ed25519 key whose public half is pinned here."""

    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

        private = serialization.load_pem_private_key(value, password=None)
        public = serialization.load_pem_public_key(public_pem)
        if not isinstance(private, Ed25519PrivateKey) or not isinstance(public, Ed25519PublicKey):
            return False
        return private.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        ) == public.public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
    except Exception:
        return False


def _secret_configured(names: tuple[str, ...], public_pem: bytes) -> bool:
    """Accept only a valid pinned key, supplied directly or via a protected file."""

    for name in names:
        if name.endswith("_FILE"):
            continue
        value = os.environ.get(name)
        if value and _private_key_matches(value.encode("utf-8"), public_pem):
            return True
    for name in names:
        if not name.endswith("_FILE"):
            continue
        value = os.environ.get(name)
        if not value or not _protected_file(Path(value), private=True):
            continue
        try:
            if _private_key_matches(Path(value).read_bytes(), public_pem):
                return True
        except OSError:
            continue
    return False


def _check(checks: dict[str, dict[str, str]], missing: list[str], name: str, status: str, message: str) -> None:
    checks[name] = {"status": status, "message": message}
    if status != "passed":
        missing.append(name)


def evaluate_runtime_preflight(
    project_root: Path,
    *,
    registration_path: Path | None = None,
    network_policy_receipt_path: Path | None = None,
    gpu_capabilities_path: Path | None = None,
) -> dict[str, Any]:
    raw_root = Path(project_root)
    checks: dict[str, dict[str, str]] = {}
    missing: list[str] = []
    root = raw_root.absolute()
    if raw_root.is_symlink():
        _check(checks, missing, "project_root", "failed", "project root is symbolic")
    else:
        try:
            root = raw_root.resolve(strict=True)
        except OSError:
            root = raw_root.absolute()
        if root == Path("/") or not root.is_dir() or root.is_symlink():
            _check(checks, missing, "project_root", "failed", "project root is unavailable or symbolic")
        else:
            _check(checks, missing, "project_root", "passed", "project root is a regular directory")

    skill_root = Path(__file__).resolve().parents[2]
    runner_root = skill_root / "runner"
    for relative in ("webgl-runner.mjs", "package.json", "package-lock.json"):
        path = runner_root / relative
        if _regular_file(path):
            _check(checks, missing, f"runner_{relative}", "passed", "runner file is present")
        else:
            _check(checks, missing, f"runner_{relative}", "failed", "runner file is missing or symbolic")

    node = shutil.which("node")
    if not node:
        _check(checks, missing, "node", "runtime_unavailable", "node is not installed")
    else:
        try:
            result = subprocess.run([node, "--check", str(runner_root / "webgl-runner.mjs")], cwd=runner_root, capture_output=True, text=True, timeout=10)
            _check(checks, missing, "node_syntax", "passed" if result.returncode == 0 else "failed", "node runner syntax is valid" if result.returncode == 0 else result.stderr.strip() or "node syntax check failed")
            playwright = subprocess.run([node, "-e", "import('playwright').then(()=>process.exit(0)).catch(()=>process.exit(1))"], cwd=runner_root, capture_output=True, text=True, timeout=15)
            _check(checks, missing, "playwright", "passed" if playwright.returncode == 0 else "runtime_unavailable", "playwright can be imported" if playwright.returncode == 0 else "playwright cannot be imported")
        except (OSError, subprocess.TimeoutExpired) as exc:
            _check(checks, missing, "node_runtime", "runtime_unavailable", str(exc))

    container = shutil.which("docker") or shutil.which("podman")
    _check(checks, missing, "container_runtime", "passed" if container else "runtime_unavailable", f"container runtime: {container}" if container else "docker or podman is not installed")

    driver_identity = os.environ.get("PIXSEMBLY_BROWSER_DRIVER_SHA256", "")
    image_identity = os.environ.get("PIXSEMBLY_BROWSER_IMAGE_DIGEST", "")
    driver_identity_ok = re.fullmatch(r"sha256:[0-9a-f]{64}", driver_identity) is not None
    image_identity_ok = re.fullmatch(r"[^@\s]+@sha256:[0-9a-f]{64}", image_identity) is not None
    _check(checks, missing, "browser_driver_identity", "passed" if driver_identity_ok else "runtime_unavailable", "fixed browser driver digest is configured" if driver_identity_ok else "fixed browser driver digest is missing")
    _check(checks, missing, "browser_image_identity", "passed" if image_identity_ok else "runtime_unavailable", "fixed browser image digest is configured" if image_identity_ok else "fixed browser image digest is missing")
    renderer_image_identity = os.environ.get("PIXSEMBLY_RENDERER_IMAGE_DIGEST", "")
    renderer_image_identity_ok = re.fullmatch(r"[^@\s]+@sha256:[0-9a-f]{64}", renderer_image_identity) is not None
    _check(checks, missing, "renderer_image_identity", "passed" if renderer_image_identity_ok else "runtime_unavailable", "fixed renderer image digest is configured" if renderer_image_identity_ok else "fixed renderer image digest is missing")

    executor_root = os.environ.get("PIXSEMBLY_EXECUTOR_PROJECT_ROOT")
    executor_matches = False
    if executor_root and checks.get("project_root", {}).get("status") == "passed":
        try:
            executor_path = Path(executor_root)
            executor_matches = not executor_path.is_symlink() and executor_path.resolve(strict=True) == root
        except OSError:
            executor_matches = False
    _check(checks, missing, "executor_project_root", "passed" if executor_matches else "runtime_unavailable", "executor project root matches the project" if executor_matches else "executor project root is not configured for this project")

    for name, (env_names, public_key) in {
        "executor_key": (("PIXSEMBLY_EXECUTOR_PRIVATE_KEY", "PIXSEMBLY_EXECUTOR_PRIVATE_KEY_FILE"), PUBLIC_KEY_PEM),
        "renderer_key": (("PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY", "PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY_FILE"), SCENE_RENDERER_PUBLIC_KEY_PEM),
        "browser_key": (("PIXSEMBLY_BROWSER_SESSION_PRIVATE_KEY", "PIXSEMBLY_BROWSER_SESSION_PRIVATE_KEY_FILE"), BROWSER_SESSION_PUBLIC_KEY_PEM),
        "network_key": (("PIXSEMBLY_NETWORK_POLICY_PRIVATE_KEY", "PIXSEMBLY_NETWORK_POLICY_PRIVATE_KEY_FILE"), NETWORK_POLICY_PUBLIC_KEY_PEM),
    }.items():
        configured = _secret_configured(env_names, public_key)
        _check(checks, missing, name, "passed" if configured else "runtime_unavailable", "pinned private key configuration is present" if configured else "a valid pinned private key configuration is missing")

    registry_dir = os.environ.get("PIXSEMBLY_SCENE_RENDERER_REGISTRY_DIR")
    registry_safe = bool(registry_dir and _safe_directory(Path(registry_dir)))
    _check(checks, missing, "registry_directory", "passed" if registry_safe else "runtime_unavailable", "renderer registry directory is protected" if registry_safe else "renderer registry directory is missing or writable")
    network_dir = os.environ.get("PIXSEMBLY_NETWORK_POLICY_RECEIPT_DIR")
    network_safe = bool(network_dir and _safe_directory(Path(network_dir)))
    _check(checks, missing, "network_policy_directory", "passed" if network_safe else "runtime_unavailable", "network policy directory is protected" if network_safe else "network policy directory is missing or writable")
    for name, value in (("registry_directory_external", registry_dir), ("network_policy_directory_external", network_dir)):
        outside_project = False
        if value and checks.get("project_root", {}).get("status") == "passed":
            try:
                candidate = Path(value).resolve(strict=True)
                candidate.relative_to(root)
            except (OSError, ValueError):
                outside_project = True
        _check(
            checks,
            missing,
            name,
            "passed" if outside_project else "runtime_unavailable",
            "protected handoff directory is outside the project" if outside_project else "handoff directory must be protected and outside the project",
        )

    registration: Mapping[str, Any] | None = None
    if registration_path is None or not _regular_file(Path(registration_path)):
        _check(checks, missing, "registration", "runtime_unavailable", "a production renderer registration file is required")
    else:
        try:
            registration = read_json(Path(registration_path))
            validate_document(registration, "scene-renderer-registration.schema.json")
            verify_scene_renderer_registration(registration)
            if registration.get("test_only") is True:
                raise RuntimePreflightError("renderer registration is test-only")
            _check(checks, missing, "registration", "passed", "renderer registration is signed and current")
        except (OSError, ReceiptError, RuntimePreflightError, ValueError) as exc:
            _check(checks, missing, "registration", "failed", str(exc))

    if network_policy_receipt_path is None or not _regular_file(Path(network_policy_receipt_path)):
        _check(checks, missing, "network_policy_receipt", "runtime_unavailable", "a production network policy receipt is required")
    else:
        try:
            policy = read_json(Path(network_policy_receipt_path))
            verify_network_policy_receipt(policy)
            if policy.get("test_only") is True:
                raise RuntimePreflightError("network policy receipt is test-only")
            _check(checks, missing, "network_policy_receipt", "passed", "network policy receipt is signed and current")
        except (OSError, ReceiptError, RuntimePreflightError, ValueError) as exc:
            _check(checks, missing, "network_policy_receipt", "failed", str(exc))

    gpu: Mapping[str, Any] | None = None
    if gpu_capabilities_path is None or not _regular_file(Path(gpu_capabilities_path)):
        _check(checks, missing, "gpu_capabilities", "runtime_unavailable", "a signed browser GPU observation is required")
    else:
        try:
            gpu = read_json(Path(gpu_capabilities_path))
            verify_browser_gpu_capabilities(gpu)
            if gpu.get("test_only") is True:
                raise RuntimePreflightError("GPU observation is test-only")
            _check(checks, missing, "gpu_capabilities", "passed", "GPU observation is signed and current")
        except (OSError, ReceiptError, RuntimePreflightError, ValueError) as exc:
            _check(checks, missing, "gpu_capabilities", "failed", str(exc))

    if isinstance(registration, Mapping) and renderer_image_identity_ok:
        registered_image = registration.get("image_digest")
        _check(
            checks,
            missing,
            "renderer_image_binding",
            "passed" if registered_image == renderer_image_identity else "failed",
            "renderer image digest matches its registration" if registered_image == renderer_image_identity else "renderer image digest does not match its registration",
        )
    else:
        _check(checks, missing, "renderer_image_binding", "runtime_unavailable", "renderer registration and image identity are required for binding")

    if isinstance(gpu, Mapping) and driver_identity_ok and image_identity_ok:
        browser_identity_matches = (
            gpu.get("driver_sha256") == driver_identity
            and gpu.get("image_digest") == image_identity
        )
        _check(
            checks,
            missing,
            "browser_gpu_binding",
            "passed" if browser_identity_matches else "failed",
            "browser and GPU identities match" if browser_identity_matches else "browser and GPU identities do not match",
        )
    else:
        _check(checks, missing, "browser_gpu_binding", "runtime_unavailable", "browser and GPU identity records are required for binding")

    status = "passed" if all(value["status"] == "passed" for value in checks.values()) else "runtime_unavailable" if any(value["status"] == "runtime_unavailable" for value in checks.values()) else "failed"
    body = {
        "schema_version": "1.0",
        "kind": "runtime_preflight",
        "status": status,
        "production_ready": status == "passed",
        "project_root": str(root),
        "checks": checks,
        "missing": sorted(set(missing)),
    }
    report = {**body, "input_sha256": "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest()}
    validate_document(report, "runtime-preflight.schema.json")
    return report


__all__ = ["RuntimePreflightError", "evaluate_runtime_preflight"]
