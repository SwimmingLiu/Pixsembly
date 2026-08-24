"""Browser invocation boundary that fails closed when an executable is absent."""

from __future__ import annotations

import shutil
import re
import hashlib
import json
import math
import os
import select
import subprocess
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from PIL import Image, UnidentifiedImageError

from .contracts import canonical_json
from .isolated import IsolationSpec, build_container_argv, detect_runtime
from .receipt_crypto import (
    ReceiptError,
    verify_browser_evidence_binding,
    verify_browser_session_receipt,
    verify_network_policy_receipt,
    verify_scene_renderer_receipt,
)


class BrowserUnavailable(RuntimeError):
    """Raised when the requested isolated browser cannot be started."""


class BrowserEvidenceError(RuntimeError):
    """Raised when a browser case did not produce the requested evidence."""


BUNDLED_BROWSER_DRIVER_SHA256 = "sha256:235a87d0f8e00065a5128d5096fb9582baf7df50d288f4ecbe35146e0043a55f"


class ContainerBrowserSession:
    """Small synchronous proxy for the Playwright driver inside a container."""

    def __init__(
        self,
        *,
        runtime: str,
        image: str,
        project_copy: Path,
        driver_path: Path,
        browser: str = "chromium",
        network: str = "none",
        network_name: str | None = None,
        network_destinations: tuple[str, ...] = (),
        request_timeout: float = 10.0,
        page_server_command: dict[str, Any] | None = None,
        page_server_url: str | None = None,
        execution_id: str | None = None,
        action_spec_sha256: str | None = None,
        run_id: str | None = None,
        trusted_driver_sha256: str | None = None,
        network_policy_receipt: dict[str, Any] | None = None,
        session_receipt: dict[str, Any] | None = None,
        writable_evidence_root: Path | None = None,
    ) -> None:
        if runtime not in {"docker", "podman"} or not shutil.which(runtime):
            raise BrowserUnavailable("container runtime is unavailable")
        driver = Path(driver_path)
        if driver.is_symlink() or not driver.is_file():
            raise BrowserUnavailable("browser driver is missing")
        driver_sha256 = "sha256:" + hashlib.sha256(driver.read_bytes()).hexdigest()
        if trusted_driver_sha256 != BUNDLED_BROWSER_DRIVER_SHA256:
            raise BrowserUnavailable("trusted browser driver checksum is not configured")
        if driver_sha256 != trusted_driver_sha256:
            raise BrowserUnavailable("browser driver checksum is not trusted")
        if browser not in {"chromium", "firefox", "webkit"}:
            raise BrowserUnavailable(f"unsupported browser: {browser}")
        if request_timeout <= 0:
            raise BrowserUnavailable("browser request timeout must be positive")
        if network_destinations:
            if not isinstance(network_policy_receipt, dict):
                raise BrowserUnavailable("browser network destination enforcement is not configured")
            try:
                verify_network_policy_receipt(network_policy_receipt)
            except ReceiptError as exc:
                raise BrowserUnavailable("browser network policy receipt is invalid") from exc
            if (
                network_policy_receipt.get("network_name") != network_name
                or network_policy_receipt.get("destinations") != list(network_destinations)
            ):
                raise BrowserUnavailable("browser network policy receipt does not match the browser network")
        spec = IsolationSpec(
            image=image,
            command=["node", "/opt/pixsembly/browser-driver.mjs"],
            project_copy=Path(project_copy),
            network=network,
            network_name=network_name,
            network_destinations=network_destinations,
            network_policy_receipt=network_policy_receipt,
            project_copy_readonly=True,
            writable_evidence_root=writable_evidence_root,
        )
        try:
            command = build_container_argv(runtime=runtime, spec=spec)
        except (OSError, ValueError) as exc:
            raise BrowserUnavailable(str(exc)) from exc
        image_index = command.index(image)
        command[image_index:image_index] = [
            "--mount",
            f"type=bind,src={driver.resolve()},dst=/opt/pixsembly/browser-driver.mjs,readonly",
        ]
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except OSError as exc:
            raise BrowserUnavailable("isolated browser driver could not start") from exc
        self.project_copy = Path(project_copy).resolve(strict=True)
        self._request_timeout = request_timeout
        self._page_server_command = dict(page_server_command) if page_server_command is not None else None
        self._page_server_url = page_server_url
        self._driver_sha256 = driver_sha256
        self._execution_id = execution_id
        self._action_spec_sha256 = action_spec_sha256
        self._run_id = run_id
        self._sequence = 0
        try:
            start_request: dict[str, Any] = {"action": "start", "browser": browser}
            if self._page_server_command is not None:
                start_request["server_command"] = {
                    "argv": list(self._page_server_command["argv"]),
                    "cwd": self._page_server_command["cwd"],
                }
                start_request["server_url"] = self._page_server_url
            start_request["driver_sha256"] = driver_sha256
            start_request["expected_driver_sha256"] = trusted_driver_sha256
            start_request["image_digest"] = image
            if execution_id is not None:
                start_request["execution_id"] = execution_id
            if action_spec_sha256 is not None:
                start_request["action_spec_sha256"] = action_spec_sha256
            if isinstance(session_receipt, dict):
                start_request["session_receipt"] = dict(session_receipt)
            receipt = self._send(start_request)
            if not isinstance(receipt, dict):
                raise BrowserUnavailable("browser driver returned an invalid session receipt")
            if receipt.get("driver_sha256") != driver_sha256 or receipt.get("image_digest") != image:
                raise BrowserUnavailable("browser driver identity does not match the mounted driver or image")
            if execution_id is not None and receipt.get("execution_id") != execution_id:
                raise BrowserUnavailable("browser driver receipt is not bound to the execution")
            if action_spec_sha256 is not None and receipt.get("action_spec_sha256") != action_spec_sha256:
                raise BrowserUnavailable("browser driver receipt is not bound to the action")
            if run_id is not None and receipt.get("run_id") != run_id:
                raise BrowserUnavailable("browser driver receipt is not bound to the run")
            if isinstance(network_policy_receipt, dict):
                for field in ("network_name", "network_instance_id"):
                    if receipt.get(field) != network_policy_receipt.get(field):
                        raise BrowserUnavailable("browser driver receipt is not bound to the network instance")
            self._receipt = _verify_session_receipt(receipt, require_identity=True)
        except Exception:
            self.close()
            raise

    def _send(self, message: dict[str, Any]) -> Any:
        if self._process.poll() is not None or self._process.stdin is None or self._process.stdout is None:
            raise BrowserUnavailable("isolated browser driver exited")
        request = {"id": self._sequence, **message}
        self._sequence += 1
        try:
            self._process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            self._process.stdin.flush()
            ready, _, _ = select.select([self._process.stdout], [], [], self._request_timeout)
            if not ready:
                raise BrowserUnavailable("isolated browser driver response timed out")
            line = self._process.stdout.readline()
        except OSError as exc:
            raise BrowserUnavailable("isolated browser driver is not responding") from exc
        if not line:
            error = ""
            if self._process.stderr is not None:
                try:
                    error = self._process.stderr.read()[-400:]
                except OSError:
                    pass
            raise BrowserUnavailable("isolated browser driver returned no response" + (f": {error}" if error else ""))
        try:
            response = json.loads(line)
        except json.JSONDecodeError as exc:
            raise BrowserUnavailable("isolated browser driver returned invalid JSON") from exc
        if not response.get("ok"):
            message = str(response.get("error", "browser driver action failed"))
            if message.startswith("runtime_unavailable:"):
                raise BrowserUnavailable(message.removeprefix("runtime_unavailable:").strip())
            raise BrowserEvidenceError(message)
        return response.get("value")

    def _container_path(self, value: str) -> str:
        candidate = Path(value).resolve(strict=False)
        try:
            relative = candidate.relative_to(self.project_copy)
        except ValueError as exc:
            raise BrowserEvidenceError("browser evidence path must stay inside project_copy") from exc
        return "/workspace/" + relative.as_posix()

    def receipt(self) -> dict[str, Any]:
        return dict(self._receipt)

    def browser_version(self) -> str:
        return str(self._send({"action": "browser_version"}))

    def set_viewport(self, value: Any) -> Any:
        return self._send({"action": "set_viewport", "value": value})

    def set_device_scale_factor(self, value: Any) -> Any:
        return self._send({"action": "set_device_scale_factor", "value": value})

    def set_fixture(self, value: Any) -> Any:
        return self._send({"action": "set_fixture", "value": value})

    def navigate(self, value: str) -> Any:
        return self._send({"action": "navigate", "value": value})

    def click(self, value: str) -> Any:
        return self._send({"action": "click", "value": value})

    def visible(self, locator: str, expected: Any) -> Any:
        return self._send({"action": "visible", "locator": locator, "expected": expected})

    def fill(self, locator: str, value: str) -> Any:
        return self._send({"action": "fill", "locator": locator, "value": value})

    def press(self, value: str) -> Any:
        return self._send({"action": "press", "value": value})

    def focus(self, value: str | None = None) -> Any:
        return self._send({"action": "focus" if value else "focus_value", "value": value})

    def url(self) -> Any:
        return self._send({"action": "url"})

    def screenshot(self, value: str | Mapping[str, Any]) -> Any:
        if isinstance(value, Mapping):
            request = dict(value)
            path = request.get("path")
            if not isinstance(path, str) or not path:
                raise BrowserEvidenceError("screenshot request path is invalid")
            mode = request.get("mode", "full-page")
            if mode not in {"viewport", "element", "full-page"}:
                raise BrowserEvidenceError("screenshot request mode is invalid")
            if mode == "element" and (not isinstance(request.get("locator"), str) or not request["locator"]):
                raise BrowserEvidenceError("element screenshot request locator is missing")
            request["path"] = self._container_path(path)
        else:
            request = self._container_path(value)
        return self._send({"action": "screenshot", "value": request})

    def accessibility_snapshot(self) -> Any:
        return self._send({"action": "accessibility_snapshot"})

    def console_errors(self) -> Any:
        return self._send({"action": "console_errors"})

    def resource_closure(self) -> Any:
        return self._send({"action": "resource_closure"})

    def font_status(self, faces: list[dict[str, Any]], timeout_ms: int = 10000) -> Any:
        return self._send({"action": "font_status", "faces": faces, "timeout_ms": timeout_ms})

    def animation_trace(
        self,
        value: str,
        *,
        reduced_motion: bool = False,
        capture_points: list[str] | None = None,
        capture_point_times: Mapping[str, int] | None = None,
        duration_ms: int | float | None = None,
        delay_ms: int | float | None = None,
    ) -> Any:
        return self._send(
            {
                "action": "animation_trace",
                "value": value,
                "reduced_motion": reduced_motion,
                "capture_points": capture_points,
                "capture_point_times": capture_point_times,
                "duration_ms": duration_ms,
                "delay_ms": delay_ms,
            }
        )

    def performance_snapshot(self, value: str) -> Any:
        return self._send({"action": "performance_snapshot", "value": value})

    def scene_transition(self, scene_id: str, entity_id: str, event: str) -> Any:
        return self._send(
            {
                "action": "scene_transition",
                "scene_id": scene_id,
                "entity_id": entity_id,
                "event": event,
            }
        )

    def scene_state(self, scene_id: str, entity_id: str) -> Any:
        return self._send(
            {
                "action": "scene_state",
                "scene_id": scene_id,
                "entity_id": entity_id,
            }
        )

    def scene_timeline_trigger(self, scene_id: str, timeline_id: str, event: str) -> Any:
        return self._send(
            {
                "action": "scene_timeline_trigger",
                "scene_id": scene_id,
                "timeline_id": timeline_id,
                "event": event,
            }
        )

    def scene_timeline_mode(self, scene_id: str, timeline_id: str, mode: str) -> Any:
        return self._send(
            {
                "action": "scene_timeline_mode",
                "scene_id": scene_id,
                "timeline_id": timeline_id,
                "mode": mode,
            }
        )

    def scene_seek(self, scene_id: str, timeline_id: str, at_ms: int, sample_point: str | None = None) -> Any:
        return self._send(
            {
                "action": "scene_seek",
                "scene_id": scene_id,
                "timeline_id": timeline_id,
                "at_ms": at_ms,
                "sample_point": sample_point,
            }
        )

    def scene_assert_timeline(self, scene_id: str, timeline_id: str, at_ms: int, sample_point: str | None = None) -> Any:
        return self._send(
            {
                "action": "scene_assert_timeline",
                "scene_id": scene_id,
                "timeline_id": timeline_id,
                "at_ms": at_ms,
                "sample_point": sample_point,
            }
        )

    def inject_failure(self, failure_kind: str, parameters: Mapping[str, Any] | None = None) -> Any:
        return self._send(
            {
                "action": "inject_failure",
                "failure_kind": failure_kind,
                "parameters": dict(parameters or {}),
            }
        )

    def scene_assert_failure(self, scene_id: str, failure_kind: str, expected_state: str) -> Any:
        return self._send(
            {
                "action": "scene_assert_failure",
                "scene_id": scene_id,
                "failure_kind": failure_kind,
                "expected_state": expected_state,
            }
        )

    def scene_lifecycle(self, scene_id: str, event: str) -> Any:
        return self._send(
            {
                "action": "scene_lifecycle",
                "scene_id": scene_id,
                "event": event,
            }
        )

    def close(self) -> None:
        process = getattr(self, "_process", None)
        if process is None:
            return
        try:
            if process.poll() is None:
                try:
                    self._send({"action": "close"})
                except Exception:
                    pass
                process.terminate()
                process.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def __del__(self) -> None:
        self.close()


def _check_evidence_path(value: Any) -> Path:
    if not isinstance(value, str) or not value or "\\" in value:
        raise BrowserEvidenceError("screenshot path must be a non-empty safe path")
    path = Path(value)
    if path.is_absolute() and path == Path("/"):
        raise BrowserEvidenceError("screenshot path must identify a file")
    if ".." in path.parts:
        raise BrowserEvidenceError("screenshot path must not contain parent segments")
    if path.is_symlink():
        raise BrowserEvidenceError("screenshot path must not be a symbolic link")
    parent = path.parent
    while parent != parent.parent:
        if parent.is_symlink():
            raise BrowserEvidenceError("screenshot path contains a symbolic-link directory")
        parent = parent.parent
    return path


def _safe_evidence_root(value: Path) -> Path:
    root = Path(value)
    if not root.is_absolute() or root == Path("/"):
        raise BrowserEvidenceError("evidence_root must be a specific absolute directory")
    root.mkdir(parents=True, exist_ok=True)
    current = root
    while current != current.parent:
        system_alias = current.is_symlink() and current.parent == current.parent.parent and current.name in {"var", "tmp"}
        if (current.is_symlink() and not system_alias) or not current.is_dir():
            raise BrowserEvidenceError("evidence_root contains an unsafe directory")
        current = current.parent
    return root


def _path_inside_root(path: Path, root: Path) -> Path:
    try:
        resolved = path.resolve(strict=False)
        resolved.relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise BrowserEvidenceError("screenshot evidence must stay inside evidence_root") from exc
    return resolved


def _screenshot_target_path(value: Path, evidence_root: Path, scratch_root: Path | None) -> Path:
    """Resolve a logical project evidence path to the mounted file path."""

    if value.is_absolute():
        root = Path(scratch_root) if scratch_root is not None else _safe_evidence_root(evidence_root)
        return _path_inside_root(value, root)
    if value.parts[:2] == (".pixsembly", "verification"):
        if scratch_root is not None:
            project_root = Path(scratch_root)
        elif evidence_root.name == "evidence" and evidence_root.parent.name == "verification" and evidence_root.parent.parent.name == ".pixsembly":
            project_root = evidence_root.parent.parent.parent
        else:
            project_root = evidence_root
        return _path_inside_root(project_root / value, project_root)
    return _path_inside_root(evidence_root / value, _safe_evidence_root(evidence_root))


def _screenshot_request(
    case: Mapping[str, Any],
    step: Mapping[str, Any] | None,
    path: Path,
) -> tuple[str | dict[str, Any], str, str | None]:
    """Build an explicit screenshot request and its evidence metadata."""

    step = step or {}
    mode = step.get("screenshot_mode", step.get("mode", case.get("screenshot_mode", "full-page")))
    if not isinstance(mode, str) or mode not in {"viewport", "element", "full-page"}:
        raise BrowserEvidenceError("screenshot mode must be viewport, element, or full-page")
    locator = step.get("screenshot_locator")
    if locator is None and mode == "element":
        locator = step.get("locator")
    if locator is None:
        locator = case.get("screenshot_locator")
    if mode == "element" and (not isinstance(locator, str) or not locator):
        raise BrowserEvidenceError("element screenshot must declare a locator")
    if mode != "element" and locator is not None:
        raise BrowserEvidenceError("screenshot locator is only valid for an element screenshot")
    if mode == "full-page" and not any(
        key in step for key in ("screenshot_mode", "mode", "screenshot_locator")
    ) and "screenshot_mode" not in case and "screenshot_locator" not in case:
        return str(path), mode, None
    request: dict[str, Any] = {"path": str(path), "mode": mode}
    if locator is not None:
        request["locator"] = locator
    return request, mode, locator


def _parse_step(raw_step: Any, index: int) -> dict[str, Any]:
    if isinstance(raw_step, dict):
        step = dict(raw_step)
        action = step.get("action", step.get("type"))
        if not isinstance(action, str) or not action.strip():
            raise BrowserEvidenceError(f"steps[{index}] is missing action")
        step["action"] = action.strip()
        return step
    if not isinstance(raw_step, str) or not raw_step.strip():
        raise BrowserEvidenceError(f"steps[{index}] must be a string or object")
    parts = raw_step.strip().split(maxsplit=1)
    action = parts[0].lower()
    rest = parts[1] if len(parts) == 2 else ""
    step: dict[str, Any] = {"action": action}
    if action in {"navigate", "goto"}:
        step["url"] = rest
    elif action in {"click", "check", "focus"}:
        step["locator"] = rest
    elif action in {"fill", "type"}:
        locator, _, value = rest.partition(" ")
        step["locator"] = locator
        step["value"] = value
    elif action in {"press", "keyboard"}:
        step["key"] = rest
    elif action in {"assert_url", "url", "assert_focus", "focus_assertion"}:
        step["expected"] = rest
    elif action in {"screenshot", "capture"}:
        step["path"] = rest
    elif action == "observe":
        step["action"] = "check"
        step["locator"] = rest
    return step


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return repr(value)


def _validate_resource_closure(value: Any, *, production: bool) -> dict[str, Any]:
    """Validate the bytes the browser actually received for a page run."""

    if not isinstance(value, Mapping):
        raise BrowserEvidenceError("browser resource closure is missing")
    resources = value.get("resources")
    failures = value.get("failures")
    if not isinstance(resources, list) or not isinstance(failures, list):
        raise BrowserEvidenceError("browser resource closure is incomplete")
    normalized: list[dict[str, Any]] = []
    for item in resources:
        if not isinstance(item, Mapping) or not isinstance(item.get("url"), str) or not item["url"]:
            raise BrowserEvidenceError("browser resource entry is invalid")
        status = item.get("status")
        if not isinstance(status, int) or isinstance(status, bool):
            raise BrowserEvidenceError("browser resource status is invalid")
        if status >= 400 or item.get("failed") is True:
            raise BrowserEvidenceError("browser resource request failed")
        size = item.get("size")
        checksum = item.get("sha256")
        if not isinstance(size, int) or size < 0 or not isinstance(checksum, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", checksum) is None:
            raise BrowserEvidenceError("browser resource bytes are not measured")
        normalized.append(
            {
                "url": item["url"],
                "method": item.get("method"),
                "status": status,
                "content_type": item.get("content_type", ""),
                "size": size,
                "sha256": checksum,
                "failed": False,
            }
        )
    for item in failures:
        if not isinstance(item, Mapping) or not isinstance(item.get("url"), str) or not item["url"]:
            raise BrowserEvidenceError("browser failed resource entry is invalid")
        if production:
            raise BrowserEvidenceError("browser resource closure contains failed requests")
    normalized.sort(key=lambda item: item["url"])
    digest = "sha256:" + hashlib.sha256(canonical_json({"resources": normalized, "failures": failures})).hexdigest()
    if value.get("resource_closure_sha256") != digest:
        raise BrowserEvidenceError("browser resource closure checksum is invalid")
    return {
        "kind": "resource_closure",
        "schema_version": "1.0",
        "source": value.get("source"),
        "resources": normalized,
        "failures": _json_safe(failures),
        "resource_closure_sha256": digest,
        "sampled_at_ms": value.get("sampled_at_ms"),
    }


def _font_requirements(case: Mapping[str, Any], project_copy: Path | None) -> list[dict[str, Any]]:
    """Resolve measured font records into browser-load assertions."""

    typography = case.get("typography")
    if not isinstance(typography, Mapping):
        return []
    raw_faces = typography.get("faces", typography.get("font_faces"))
    if raw_faces is None:
        raw_faces = [typography]
    if not isinstance(raw_faces, list) or not raw_faces:
        raise BrowserEvidenceError("typography must declare at least one font face")
    result: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_faces):
        if not isinstance(raw, Mapping):
            raise BrowserEvidenceError(f"typography.faces[{index}] is invalid")
        family = raw.get("font_family", raw.get("family"))
        font_file = raw.get("font_file")
        font_sha256 = raw.get("font_sha256", raw.get("sha256"))
        if not isinstance(family, str) or not family.strip():
            raise BrowserEvidenceError(f"typography.faces[{index}] has no font family")
        if not isinstance(font_file, str) or not font_file.strip():
            raise BrowserEvidenceError(f"typography.faces[{index}] has no font file")
        if not isinstance(font_sha256, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", font_sha256) is None:
            raise BrowserEvidenceError(f"typography.faces[{index}] has no valid font checksum")
        target = raw.get("target", raw.get("locator"))
        if target is not None and (not isinstance(target, str) or not target.strip()):
            raise BrowserEvidenceError(f"typography.faces[{index}] target is invalid")
        for numeric_field in ("font_size_px", "line_height_px", "letter_spacing_px"):
            if numeric_field in raw and (
                not isinstance(raw[numeric_field], (int, float))
                or isinstance(raw[numeric_field], bool)
                or (numeric_field != "letter_spacing_px" and raw[numeric_field] <= 0)
            ):
                raise BrowserEvidenceError(f"typography.faces[{index}] {numeric_field} is invalid")
        normalized = font_file.replace("\\", "/")
        relative = Path(normalized)
        if relative.is_absolute() or "." in relative.parts or ".." in relative.parts or "://" in normalized:
            raise BrowserEvidenceError(f"typography.faces[{index}] font path is unsafe")
        if project_copy is not None:
            path = project_copy / relative
            if path.is_symlink() or not path.is_file():
                raise BrowserEvidenceError(f"typography.faces[{index}] font file is missing")
            actual = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
            if actual != font_sha256:
                raise BrowserEvidenceError(f"typography.faces[{index}] font checksum does not match")
        public_path = normalized[7:] if normalized.startswith("public/") else normalized
        result.append(
            {
                "family": family.strip(),
                # The browser FontFace API exposes weight as a descriptor
                # string (for example, "400" or "600"). Keep the expected
                # value in the same representation so the evidence comparison
                # checks the browser result instead of a Python type detail.
                "weight": str(raw.get("weight", 400)),
                "style": str(raw.get("style", "normal")),
                "font_file": normalized,
                "url": "/" + public_path.lstrip("/"),
                "sha256": font_sha256,
                **{
                    key: raw[key]
                    for key in ("font_size_px", "line_height_px", "letter_spacing_px")
                    if key in raw
                },
                **({"target": target} if target is not None else {}),
            }
        )
    return result


def _performance_observation(
    snapshot: Any,
    budget: Any,
    *,
    capture_points: list[str] | None = None,
    require_browser_measurement: bool = False,
    expected_renderer_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare measured scene metrics with the declared performance budget."""

    if not isinstance(snapshot, Mapping):
        raise BrowserEvidenceError("performance snapshot is missing")
    if not isinstance(budget, Mapping):
        raise BrowserEvidenceError("performance budget is missing")
    measurement_source = snapshot.get("measurement_source")
    if not isinstance(measurement_source, str) or not re.fullmatch(
        r"(?:browser-driver-frame-sampling|scene-renderer/[A-Za-z0-9._-]+)", measurement_source
    ):
        raise BrowserEvidenceError("performance snapshot has no trusted measurement source")
    if require_browser_measurement and measurement_source != "browser-driver-frame-sampling":
        raise BrowserEvidenceError("production performance snapshot is not measured by the browser driver")
    sampled_at_ms = snapshot.get("sampled_at_ms")
    if (
        not isinstance(sampled_at_ms, (int, float))
        or isinstance(sampled_at_ms, bool)
        or not math.isfinite(float(sampled_at_ms))
        or sampled_at_ms < 0
    ):
        raise BrowserEvidenceError("performance snapshot has no sampling timestamp")
    sample_count = snapshot.get("sample_count")
    frame_samples = snapshot.get("frame_samples_ms")
    if require_browser_measurement:
        if not isinstance(sample_count, int) or isinstance(sample_count, bool) or sample_count <= 0:
            raise BrowserEvidenceError("browser performance snapshot has no frame sample count")
        if sample_count < 30:
            raise BrowserEvidenceError("browser performance snapshot has fewer than 30 frames")
        if (
            not isinstance(frame_samples, list)
            or len(frame_samples) != sample_count
            or any(
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(float(value))
                or value <= 0
                for value in frame_samples
            )
        ):
            raise BrowserEvidenceError("browser performance snapshot has invalid frame samples")
        if snapshot.get("frame_statistic") != "p95":
            raise BrowserEvidenceError("browser performance snapshot frame_ms is not P95")
        for field, minimum in (("warmup_ms", 500), ("sample_window_ms", 1000), ("metric_sample_window_ms", 1000)):
            value = snapshot.get(field)
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(float(value))
                or value < minimum
            ):
                raise BrowserEvidenceError(f"browser performance snapshot has an invalid {field}")
    frame_ms = snapshot.get("frame_ms")
    fps = snapshot.get("fps")
    if fps is None and isinstance(frame_ms, (int, float)) and frame_ms > 0:
        fps = 1000 / frame_ms
    metric_names = (
        "fps",
        "frame_ms",
        "draw_calls",
        "max_texture_size",
        "texture_memory_mb",
        "initial_ready_ms",
    )
    actual: dict[str, float] = {}
    for name in metric_names:
        value = fps if name == "fps" else snapshot.get(name)
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
            or value < 0
        ):
            raise BrowserEvidenceError(f"performance snapshot is missing {name}")
        if name in {"fps", "frame_ms"} and value <= 0:
            raise BrowserEvidenceError(f"performance snapshot has invalid {name}")
        actual[name] = float(value)
    renderer_receipt = snapshot.get("renderer_receipt")
    renderer_metrics: Mapping[str, Any] | None = None
    renderer_binding_fields: dict[str, str] = {}
    if require_browser_measurement and renderer_receipt is None:
        raise BrowserEvidenceError("production performance snapshot has no scene renderer receipt")
    if require_browser_measurement and expected_renderer_binding is not None:
        for field in ("scene_id", "scene_input_sha256"):
            if not isinstance(expected_renderer_binding.get(field), str) or not expected_renderer_binding[field]:
                raise BrowserEvidenceError(f"production performance case has no {field}")
    if renderer_receipt is not None:
        if not isinstance(renderer_receipt, Mapping):
            raise BrowserEvidenceError("scene renderer receipt is invalid")
        for field in ("contract_version", "renderer_id", "renderer_version", "scene_id"):
            if not isinstance(renderer_receipt.get(field), str) or not renderer_receipt[field]:
                raise BrowserEvidenceError(f"scene renderer receipt is missing {field}")
        renderer_payload_field = "renderer_payload_sha256" if renderer_receipt.get("renderer_payload_sha256") is not None else "payload_sha256"
        if not isinstance(renderer_receipt.get(renderer_payload_field), str) or re.fullmatch(r"sha256:[0-9a-f]{64}", renderer_receipt[renderer_payload_field]) is None:
            raise BrowserEvidenceError("scene renderer receipt renderer payload checksum is invalid")
        if renderer_receipt.get("scene_payload_sha256") is not None and re.fullmatch(
            r"sha256:[0-9a-f]{64}", str(renderer_receipt["scene_payload_sha256"])
        ) is None:
            raise BrowserEvidenceError("scene renderer receipt scene payload checksum is invalid")
        if renderer_receipt.get("lifecycle") != ["prepare", "load", "ready", "state", "seek", "capture", "teardown"]:
            raise BrowserEvidenceError("scene renderer receipt lifecycle is incomplete")
        renderer_metrics = renderer_receipt.get("metrics")
        if not isinstance(renderer_metrics, Mapping):
            raise BrowserEvidenceError("scene renderer receipt has no metrics")
        for binding_field, expected_value in (expected_renderer_binding or {}).items():
            receipt_field = binding_field
            if binding_field == "scene_payload_sha256" and renderer_receipt.get("scene_payload_sha256") is None:
                # Legacy injected receipts used the generic name for the
                # scene payload. Production receipts must use the explicit
                # field and are checked by the signed receipt verifier.
                receipt_field = "payload_sha256"
            if expected_value is not None and renderer_receipt.get(receipt_field) != expected_value:
                raise BrowserEvidenceError(f"scene renderer receipt does not match {binding_field}")
        if require_browser_measurement:
            try:
                verify_scene_renderer_receipt(renderer_receipt, expected=dict(expected_renderer_binding or {}))
            except ReceiptError as exc:
                raise BrowserEvidenceError("production scene renderer receipt is not trusted or bound") from exc
        for source_field, observation_field in (
            ("scene_id", "scene_id"),
            ("scene_input_sha256", "scene_input_sha256"),
            ("scene_payload_sha256", "scene_payload_sha256"),
            ("renderer_payload_sha256", "renderer_payload_sha256"),
            ("receipt_payload_sha256", "renderer_receipt_payload_sha256"),
            ("payload_sha256", "scene_payload_sha256"),
            ("execution_id", "execution_id"),
            ("run_id", "run_id"),
        ):
            value = renderer_receipt.get(source_field)
            if isinstance(value, str) and value:
                renderer_binding_fields[observation_field] = value
        for name in ("draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"):
            value = renderer_metrics.get(name)
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(float(value))
                or value < 0
            ):
                if require_browser_measurement:
                    raise BrowserEvidenceError(f"scene renderer receipt is missing {name}")
                continue
            reported = snapshot.get(name)
            if reported is not None and (
                not isinstance(reported, (int, float))
                or isinstance(reported, bool)
                or float(reported) != float(value)
            ):
                raise BrowserEvidenceError(f"page-reported {name} does not match the scene renderer receipt")
            actual[name] = float(value)
    required_budget = (
        "target_fps",
        "max_draw_calls",
        "max_texture_size",
        "max_frame_ms",
        "max_texture_memory_mb",
        "initial_ready_ms",
    )
    normalized_budget: dict[str, float] = {}
    for name in required_budget:
        value = budget.get(name)
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
            or value < 0
        ):
            raise BrowserEvidenceError(f"performance budget has invalid {name}")
        if name in {"target_fps", "max_frame_ms", "max_texture_memory_mb"} and value <= 0:
            raise BrowserEvidenceError(f"performance budget has invalid {name}")
        normalized_budget[name] = float(value)
    failures: list[str] = []
    comparisons = (
        ("fps", actual["fps"] >= normalized_budget["target_fps"], "fps below target_fps"),
        ("frame_ms", actual["frame_ms"] <= normalized_budget["max_frame_ms"], "frame_ms above max_frame_ms"),
        ("draw_calls", actual["draw_calls"] <= normalized_budget["max_draw_calls"], "draw_calls above max_draw_calls"),
        ("max_texture_size", actual["max_texture_size"] <= normalized_budget["max_texture_size"], "max_texture_size above budget"),
        (
            "texture_memory_mb",
            actual["texture_memory_mb"] <= normalized_budget["max_texture_memory_mb"],
            "texture_memory_mb above max_texture_memory_mb",
        ),
        (
            "initial_ready_ms",
            actual["initial_ready_ms"] <= normalized_budget["initial_ready_ms"],
            "initial_ready_ms above budget",
        ),
    )
    for _name, passed, message in comparisons:
        if not passed:
            failures.append(message)
    observation: dict[str, Any] = {
        "actual": actual,
        "budget": normalized_budget,
        "passed": not failures,
        "failures": failures,
    }
    observation.update(renderer_binding_fields)
    if capture_points:
        observation["capture_points"] = list(capture_points)
    observation["measurement_source"] = measurement_source
    observation["sampled_at_ms"] = float(sampled_at_ms)
    for field in ("warmup_ms", "sample_window_ms", "metric_sample_window_ms"):
        value = snapshot.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            observation[field] = float(value)
    if isinstance(sample_count, int) and not isinstance(sample_count, bool):
        observation["sample_count"] = sample_count
    if isinstance(frame_samples, list):
        observation["frame_samples_ms"] = [float(value) for value in frame_samples]
    if renderer_receipt is not None:
        observation["renderer_receipt"] = dict(renderer_receipt)
    return observation


def _validate_animation_trace(
    trace: Any,
    *,
    reduced_motion: bool,
    capture_points: list[str] | None,
) -> dict[str, Any]:
    """Require timestamped, structured samples for every animation assertion."""

    if not isinstance(trace, Mapping):
        raise BrowserEvidenceError("animation result must be a structured object")
    samples = trace.get("samples")
    if not isinstance(samples, list) or not samples:
        raise BrowserEvidenceError("animation result has no structured samples")
    if isinstance(capture_points, list) and capture_points:
        required_points = {item for item in capture_points if isinstance(item, str) and item.strip()}
    else:
        required_points = {"reduced_motion"} if reduced_motion else {"start", "trigger", "mid", "end"}
    labels: set[str] = set()
    previous_sampled_at_ms: float | None = None
    previous_elapsed_ms: float | None = None
    for index, sample in enumerate(samples):
        if not isinstance(sample, Mapping):
            raise BrowserEvidenceError(f"animation sample {index} is not an object")
        point = sample.get("point")
        if not isinstance(point, str) or not point.strip():
            raise BrowserEvidenceError(f"animation sample {index} has no point")
        labels.add(point)
        sampled_at_ms = sample.get("sampled_at_ms")
        elapsed_ms = sample.get("elapsed_ms")
        if (
            not isinstance(sampled_at_ms, (int, float))
            or isinstance(sampled_at_ms, bool)
            or not math.isfinite(float(sampled_at_ms))
            or sampled_at_ms < 0
        ):
            raise BrowserEvidenceError(f"animation sample {point} has no timestamp")
        if (
            not isinstance(elapsed_ms, (int, float))
            or isinstance(elapsed_ms, bool)
            or not math.isfinite(float(elapsed_ms))
            or elapsed_ms < 0
        ):
            raise BrowserEvidenceError(f"animation sample {point} has no elapsed timestamp")
        if previous_sampled_at_ms is not None and sampled_at_ms < previous_sampled_at_ms:
            raise BrowserEvidenceError("animation sample timestamps are not monotonic")
        if previous_elapsed_ms is not None and elapsed_ms < previous_elapsed_ms:
            raise BrowserEvidenceError("animation sample elapsed times are not monotonic")
        previous_sampled_at_ms = float(sampled_at_ms)
        previous_elapsed_ms = float(elapsed_ms)
        content_sha256 = sample.get("content_sha256")
        if not isinstance(content_sha256, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", content_sha256) is None:
            raise BrowserEvidenceError(f"animation sample {point} has no content digest")
        resource_state = sample.get("resource_state")
        if not isinstance(resource_state, Mapping) or not resource_state:
            raise BrowserEvidenceError(f"animation sample {point} has no resource state")
        state_fields = (
            "opacity",
            "transform",
            "x",
            "y",
            "width",
            "height",
            "canvas",
            "dom",
            "entity_state",
            "camera_state",
        )
        if not any(field in sample for field in state_fields):
            raise BrowserEvidenceError(f"animation sample {point} has no render state")
    if len(labels) != len(samples):
        raise BrowserEvidenceError("animation result contains duplicate capture points")
    missing_points = sorted(required_points - labels)
    if missing_points:
        raise BrowserEvidenceError(f"animation result is missing capture points: {', '.join(missing_points)}")
    if capture_points:
        expected_points = {item for item in capture_points if isinstance(item, str) and item.strip()}
        if labels != expected_points:
            extra_points = sorted(labels - expected_points)
            missing_points = sorted(expected_points - labels)
            detail = ", ".join([f"extra={item}" for item in extra_points] + [f"missing={item}" for item in missing_points])
            raise BrowserEvidenceError(f"animation capture points do not match the case: {detail}")
    elif labels != required_points:
        extra_points = sorted(labels - required_points)
        detail = ", ".join(f"extra={item}" for item in extra_points)
        raise BrowserEvidenceError(f"animation result contains unexpected capture points: {detail}")
    if not reduced_motion and trace.get("changed") is not True:
        raise BrowserEvidenceError("animation result did not change the rendered state")
    return dict(trace)


def _url_matches(actual: Any, expected: Any) -> bool:
    """Compare an absolute browser URL with a route or an absolute URL."""

    if not isinstance(actual, str) or not isinstance(expected, str) or not expected:
        return False
    actual_url = urlparse(actual)
    expected_url = urlparse(expected)
    actual_path = actual_url.path or "/"
    expected_path = expected_url.path or "/"
    if expected_url.scheme in {"http", "https"}:
        return actual == expected
    if actual_path != expected_path:
        return False
    # A route without a query is intentionally independent of the local test
    # server's origin, but a fixture-selecting query must match exactly.
    return not expected_url.query or actual_url.query == expected_url.query


def _valid_accessibility_snapshot(value: Any) -> bool:
    """Require a complete, structured accessibility result."""

    if isinstance(value, dict):
        if not value or value.get("complete") is not True:
            return False
        if not isinstance(value.get("tree_node_count"), int) or value["tree_node_count"] <= 0:
            return False
        missing = value.get("missing_name_count")
        if not isinstance(missing, int) or missing != 0:
            return False
        if value.get("focus_path_complete") is not True or not isinstance(value.get("focus_order"), list):
            return False
        relationships = value.get("relationship_errors")
        return isinstance(relationships, list) and not relationships
    if isinstance(value, list):
        return bool(value) and all(isinstance(item, (dict, str)) for item in value)
    return False


def _valid_lifecycle_observation(value: Any) -> bool:
    """Require before/after/stable resource observations, not only a state label."""

    if not isinstance(value, Mapping):
        return False
    if value.get("schema_version") != "1.0" or not isinstance(value.get("event"), str):
        return False
    if value.get("observed") is not True or value.get("source") not in {
        "renderer",
        "browser_instrumentation",
        "external_service",
    }:
        return False
    timestamps = value.get("timestamps")
    if not isinstance(timestamps, Mapping) or any(
        not isinstance(timestamps.get(field), (int, float))
        or isinstance(timestamps.get(field), bool)
        or timestamps.get(field) < 0
        for field in ("started_at_ms", "ended_at_ms", "stable_at_ms")
    ):
        return False
    if (
        timestamps["ended_at_ms"] < timestamps["started_at_ms"]
        or timestamps["stable_at_ms"] < timestamps["ended_at_ms"]
    ):
        return False

    def valid_count(item: Any, *, units: set[str] | None = None) -> bool:
        if not isinstance(item, Mapping):
            return False
        if not isinstance(item.get("value"), (int, float)) or isinstance(item.get("value"), bool) or item["value"] < 0:
            return False
        if not isinstance(item.get("unit"), str) or not item["unit"] or not isinstance(item.get("scope"), str) or not item["scope"]:
            return False
        if not isinstance(item.get("source"), str) or not item["source"] or item.get("complete") is not True:
            return False
        return units is None or item["unit"] in units

    def valid_snapshot(item: Any) -> bool:
        if not isinstance(item, Mapping) or not isinstance(item.get("resource_counts"), Mapping):
            return False
        resources = item["resource_counts"]
        if any(not valid_count(resources.get(field), units={"items"}) for field in ("images", "fonts", "buffers", "canvases")):
            return False
        if not valid_count(item.get("listeners"), units={"listeners"}) or item["listeners"].get("source") != "browser_instrumentation":
            return False
        if not valid_count(item.get("timers"), units={"active_handles"}) or item["timers"].get("source") != "browser_instrumentation":
            return False
        textures = item.get("textures")
        return (
            isinstance(textures, Mapping)
            and valid_count(textures.get("count"), units={"items"})
            and valid_count(textures.get("memory_mb"), units={"MiB"})
        )

    return all(valid_snapshot(value.get(field)) for field in ("before", "after", "stable"))


def _verify_session_receipt(value: Any, *, require_identity: bool = True, allow_test: bool = False) -> dict[str, Any]:
    """Verify a production service signature, or a clearly test-only seam."""

    if not isinstance(value, dict) or not value:
        raise BrowserEvidenceError("browser session receipt is invalid")
    if value.get("source") == "injected-runner":
        return value
    if not allow_test:
        try:
            signed = verify_browser_session_receipt(value)
        except ReceiptError as exc:
            raise BrowserEvidenceError("browser session receipt signature is invalid") from exc
        if require_identity and (
            not isinstance(signed.get("driver_sha256"), str)
            or signed.get("driver_sha256") == ""
            or not isinstance(signed.get("image_digest"), str)
            or signed.get("image_digest") == ""
        ):
            raise BrowserEvidenceError("browser session identity is invalid")
        return signed
    required = {
        "source",
        "driver",
        "session_id",
        "browser_id",
        "browser_version",
        "runtime",
        "receipt_sha256",
    }
    if require_identity:
        required.update({"driver_sha256", "image_digest"})
    if not required.issubset(value) or value.get("source") != "playwright-container":
        raise BrowserEvidenceError("browser session receipt is incomplete")
    checksum = value.get("receipt_sha256")
    if require_identity and (not isinstance(value.get("driver_sha256"), str) or re.fullmatch(r"sha256:[0-9a-f]{64}", value["driver_sha256"]) is None):
        raise BrowserEvidenceError("browser session driver identity is invalid")
    if require_identity and (not isinstance(value.get("image_digest"), str) or re.fullmatch(r"[^@\s]+@sha256:[0-9a-f]{64}", value["image_digest"]) is None):
        raise BrowserEvidenceError("browser session image identity is invalid")
    payload = dict(value)
    payload.pop("receipt_sha256", None)
    expected = "sha256:" + hashlib.sha256(canonical_json(payload)).hexdigest()
    if checksum != expected:
        raise BrowserEvidenceError("browser session receipt checksum is invalid")
    return value


def _bind_session_receipt(
    receipt: dict[str, Any],
    *,
    case_id: str,
    evidence: list[dict[str, Any]],
    execution_id: str | None,
    action_spec_sha256: str | None,
    run_id: str | None,
    project_copy_files_sha256: str | None = None,
    browser_resources_sha256: str | None = None,
    binding_evidence: list[dict[str, Any]] | None = None,
    result_sha256: str | None = None,
) -> dict[str, Any]:
    """Bind the browser receipt to the case and evidence file checksums."""

    if receipt.get("source") == "injected-runner":
        return receipt
    payload = dict(receipt)
    if execution_id is not None:
        payload["execution_id"] = execution_id
    if action_spec_sha256 is not None:
        payload["action_spec_sha256"] = action_spec_sha256
    if run_id is not None:
        payload["run_id"] = run_id
    if project_copy_files_sha256 is not None:
        payload["project_copy_files_sha256"] = project_copy_files_sha256
    if browser_resources_sha256 is not None:
        payload["browser_resources_sha256"] = browser_resources_sha256
    payload["case_id"] = case_id
    payload["evidence"] = [
        {"path": item.get("path"), "sha256": item.get("sha256")}
        for item in evidence
        if isinstance(item, dict) and item.get("kind") in {"screenshot", "browser_run"}
    ]
    binding = payload.get("evidence_binding")
    if isinstance(binding, Mapping):
        try:
            verify_browser_evidence_binding(payload)
        except ReceiptError as exc:
            raise BrowserEvidenceError("browser service evidence binding is invalid") from exc
        expected_binding_evidence = binding_evidence if binding_evidence is not None else payload["evidence"]
        if (
            binding.get("case_id") != case_id
            or binding.get("project_copy_files_sha256") != project_copy_files_sha256
            or canonical_json(binding.get("evidence")) != canonical_json(expected_binding_evidence)
        ):
            raise BrowserEvidenceError("browser service evidence binding does not match this case")
        if result_sha256 is None or binding.get("result_sha256") != result_sha256:
            raise BrowserEvidenceError("browser service evidence binding does not match the binding result")
    elif result_sha256 is not None:
        raise BrowserEvidenceError("browser service evidence binding is missing")
    payload.pop("receipt_sha256", None)
    payload["receipt_sha256"] = "sha256:" + hashlib.sha256(canonical_json(payload)).hexdigest()
    return payload


def _file_bindings(items: Any) -> list[dict[str, str]]:
    """Extract the file paths that a browser evidence record actually names."""

    bindings: list[dict[str, str]] = []
    if not isinstance(items, list):
        return bindings
    for item in items:
        if not isinstance(item, Mapping):
            continue
        path = item.get("path")
        checksum = item.get("sha256")
        if isinstance(path, str) and path and isinstance(checksum, str) and re.fullmatch(
            r"sha256:[0-9a-f]{64}", checksum
        ):
            bindings.append({"path": path, "sha256": checksum})
    return bindings


def _write_evidence_artifact(root: Path, logical_path: str, payload: dict[str, Any]) -> tuple[str, Path]:
    path = _check_evidence_path(logical_path)
    if path.is_absolute() or path.parts[:2] != (".pixsembly", "verification"):
        raise BrowserEvidenceError("evidence artifact path must stay under .pixsembly/verification")
    artifact_root = _safe_evidence_root(root)
    filename = Path(path).name
    if not filename.endswith(".json") or filename in {".", ".."}:
        raise BrowserEvidenceError("evidence artifact must be a JSON file")
    artifact = artifact_root / filename
    if artifact.is_symlink() or artifact.exists():
        raise BrowserEvidenceError("evidence artifact already exists")
    data = json.dumps(_json_safe(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(artifact, flags, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    checksum = "sha256:" + hashlib.sha256(data).hexdigest()
    return checksum, artifact


def _screenshot_record(
    screenshot: Path,
    requested: Path,
    evidence_root: Path,
    *,
    capture_mode: str = "full-page",
    capture_locator: str | None = None,
) -> dict[str, Any]:
    """Describe a screenshot by its project path and its actual scratch file."""

    if requested.is_absolute():
        logical = screenshot.relative_to(evidence_root).as_posix()
    else:
        logical = requested.as_posix()
    if not logical.startswith(".pixsembly/verification/"):
        logical = f".pixsembly/verification/screenshots/{screenshot.name}"
    with Image.open(screenshot) as image:
        width, height = image.size
    return {
        "kind": "screenshot",
        "path": logical,
        "sha256": "sha256:" + hashlib.sha256(screenshot.read_bytes()).hexdigest(),
        "dimensions": {"width": width, "height": height},
        "capture_mode": capture_mode,
        "capture_locator": capture_locator,
        "_actual_path": str(screenshot),
    }


def _validate_screenshot(path: Path) -> None:
    """Require a decodable, non-empty PNG rather than arbitrary bytes."""

    if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise BrowserEvidenceError("screenshot evidence is missing")
    try:
        with Image.open(path) as image:
            image_format = image.format
            width, height = image.size
            image.verify()
        # Reopen after verify; Pillow invalidates the image object and loading
        # the pixels catches truncated data that metadata alone would accept.
        with Image.open(path) as image:
            image.load()
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError) as exc:
        raise BrowserEvidenceError("screenshot evidence is not a valid image") from exc
    if image_format != "PNG" or width <= 0 or height <= 0:
        raise BrowserEvidenceError("screenshot evidence must be a non-empty PNG")


def build_browser_command(browser: str, *, url: str) -> list[str]:
    if browser not in {"chromium", "firefox", "webkit"}:
        raise BrowserUnavailable(f"unsupported browser: {browser}")
    if not isinstance(url, str) or not url or urlparse(url).scheme not in {"http", "https"}:
        raise BrowserUnavailable("url is required")
    # The command is a description for an already isolated browser image.  In
    # particular, it never adds --no-sandbox to make a host browser appear safe.
    return [browser, "--headless", "--disable-gpu", url]


class BrowserRunner:
    def __init__(
        self,
        *,
        executable: str = "chromium",
        runner: Callable[[list[str]], Any] | None = None,
        container_runtime: str | None = None,
        container_image: str | None = None,
        project_copy: Path | None = None,
        driver_path: Path | None = None,
        network: str = "none",
        network_name: str | None = None,
        network_destinations: tuple[str, ...] = (),
        request_timeout: float = 10.0,
        page_server_command: dict[str, Any] | None = None,
        page_server_url: str | None = None,
        execution_id: str | None = None,
        action_spec_sha256: str | None = None,
        run_id: str | None = None,
        trusted_driver_sha256: str | None = None,
        network_policy_receipt: dict[str, Any] | None = None,
        session_receipt: dict[str, Any] | None = None,
        project_copy_files_sha256: str | None = None,
        writable_evidence_root: Path | None = None,
        evidence_binding_loader: Callable[[str, str], Mapping[str, Any]] | None = None,
    ) -> None:
        self.executable = executable
        self._runner = runner
        self._container_runtime = container_runtime
        self._container_image = container_image
        self._project_copy = Path(project_copy) if project_copy is not None else None
        self._driver_path = Path(driver_path) if driver_path is not None else Path(__file__).resolve().parents[2] / "browser-driver.mjs"
        self._network = network
        self._network_name = network_name
        self._network_destinations = tuple(network_destinations)
        self._request_timeout = request_timeout
        self._page_server_command = dict(page_server_command) if page_server_command is not None else None
        self._page_server_url = page_server_url
        self._execution_id = execution_id
        self._action_spec_sha256 = action_spec_sha256
        self._run_id = run_id
        if trusted_driver_sha256 is not None and trusted_driver_sha256 != BUNDLED_BROWSER_DRIVER_SHA256:
            raise BrowserUnavailable("browser driver checksum does not match the bundled driver")
        self._trusted_driver_sha256 = BUNDLED_BROWSER_DRIVER_SHA256
        self._network_policy_receipt = dict(network_policy_receipt) if isinstance(network_policy_receipt, dict) else None
        self._session_receipt = dict(session_receipt) if isinstance(session_receipt, dict) else None
        self._project_copy_files_sha256 = project_copy_files_sha256
        self._writable_evidence_root = Path(writable_evidence_root) if writable_evidence_root is not None else None
        self._evidence_binding_loader = evidence_binding_loader

    def run(self, url: str, *, browser: str = "chromium") -> Any:
        command = build_browser_command(browser, url=url)
        if self._runner is not None:
            # The injected runner represents an already isolated browser
            # boundary.  It does not require a host executable lookup.
            return self._runner(command)
        if self._container_runtime or self._container_image or self._project_copy is not None:
            if not self._container_runtime or not self._container_image or self._project_copy is None:
                raise BrowserUnavailable("container browser configuration is incomplete")
            session = ContainerBrowserSession(
                runtime=self._container_runtime,
                image=self._container_image,
                project_copy=self._project_copy,
                driver_path=self._driver_path,
                browser=browser,
                network=self._network,
                network_name=self._network_name,
                network_destinations=self._network_destinations,
                request_timeout=self._request_timeout,
                page_server_command=self._page_server_command,
                page_server_url=self._page_server_url,
                execution_id=self._execution_id,
                action_spec_sha256=self._action_spec_sha256,
                run_id=self._run_id,
                trusted_driver_sha256=self._trusted_driver_sha256,
                network_policy_receipt=self._network_policy_receipt,
                session_receipt=self._session_receipt,
                writable_evidence_root=self._writable_evidence_root,
            )
            return session
        executable = self.executable if Path(self.executable).is_absolute() else shutil.which(self.executable)
        if not executable:
            raise BrowserUnavailable("browser runtime is unavailable")
        command[0] = executable
        raise BrowserUnavailable("isolated browser runner is not configured; refusing host execution")

    def _run_case(
        self,
        case: dict[str, Any],
        *,
        url: str,
        evidence_root: Path | None = None,
        evidence_path: str | None = None,
        scratch_root: Path | None = None,
        _session_holder: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(case, dict):
            raise BrowserEvidenceError("browser case must be an object")
        steps = case.get("steps")
        if not isinstance(steps, list) or not steps:
            raise BrowserEvidenceError("browser case must contain steps")
        assertions = case.get("assertions")
        if not isinstance(assertions, list) or not assertions or any(not isinstance(item, str) or not item for item in assertions):
            raise BrowserEvidenceError("browser case must contain observable assertions")
        criteria_sha256 = case.get("criteria_sha256")
        if not isinstance(criteria_sha256, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", criteria_sha256) is None:
            raise BrowserEvidenceError("browser case must contain the current criteria checksum")
        scene_request_sha256 = case.get("_scene_request_sha256")
        if scene_request_sha256 is not None and (
            not isinstance(scene_request_sha256, str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", scene_request_sha256) is None
        ):
            raise BrowserEvidenceError("browser case scene request checksum is invalid")
        scene_input_binding = case.get("_scene_input_binding")
        if scene_input_binding is not None and not isinstance(scene_input_binding, Mapping):
            raise BrowserEvidenceError("browser case scene input binding is invalid")
        if not isinstance(case.get("locator"), str) or not case["locator"]:
            raise BrowserEvidenceError("browser case must contain a locator")
        if not isinstance(case.get("case_id"), str) or not case["case_id"]:
            raise BrowserEvidenceError("browser case must contain case_id")
        browser_id = case.get("browser_id", "chromium")
        if not isinstance(browser_id, str) or not browser_id:
            raise BrowserEvidenceError("browser case must contain browser_id")
        for field in ("viewport_id", "fixture_id"):
            if field in case and (not isinstance(case[field], str) or not case[field]):
                raise BrowserEvidenceError(f"browser case contains an invalid {field}")
        if case.get("failure_path") is not None:
            contract = case.get("failure_contract")
            injection = contract.get("injection") if isinstance(contract, Mapping) else None
            expected_failure_state = contract.get("expected_state") if isinstance(contract, Mapping) else None
            if (
                not isinstance(contract, Mapping)
                or not isinstance(injection, Mapping)
                or injection.get("protocol_version") != "1.0"
                or injection.get("type") != case.get("failure_path")
                or not isinstance(injection.get("parameters", {}), Mapping)
                or not isinstance(expected_failure_state, str)
                or not expected_failure_state
            ):
                return {
                    "case_id": case.get("case_id"),
                    "status": "not_run",
                    "error": (
                        f"failure path {case['failure_path']} has no controlled browser injection "
                        "and cannot be observed safely"
                    ),
                }
        try:
            session = self.run(url, browser=browser_id)
        except BrowserUnavailable as exc:
            return {"case_id": case.get("case_id"), "status": "not_run", "error": str(exc)}
        if session is None:
            raise BrowserEvidenceError("browser runner returned no session")
        if _session_holder is not None:
            _session_holder["session"] = session
        if evidence_root is None:
            raise BrowserEvidenceError("evidence_root is required for a browser result")

        receipt_callback = session.get("receipt") if isinstance(session, dict) else getattr(session, "receipt", None)
        if callable(receipt_callback):
            raw_receipt = receipt_callback()
            session_receipt = _verify_session_receipt(
                raw_receipt,
                require_identity=not isinstance(session, dict),
                allow_test=isinstance(session, dict),
            )
            if isinstance(session, dict):
                # A callback-injected session is a unit-test seam, even when
                # it returns a production-shaped object.  Keep the shape for
                # tests, but mark it so delivery cannot treat it as evidence.
                session_receipt = {**session_receipt, "test_only": True}
        else:
            # Unit-test adapters may inject a session object, but their
            # evidence is deliberately marked as such.  Delivery checks
            # require a receipt from the isolated browser driver and will not
            # accept this marker as production evidence.
            session_receipt = {"source": "injected-runner"}
        is_production_session = not isinstance(session, dict) and session_receipt.get("source") != "injected-runner"

        evidence: list[dict[str, Any]] = []
        case_status = "passed"
        case_error: str | None = None
        performance_observation: dict[str, Any] | None = None
        resource_closure_evidence: dict[str, Any] | None = None
        resource_closure_error: str | None = None

        def invoke(method: str, *args: Any, **kwargs: Any) -> Any:
            if isinstance(session, dict):
                callback = session.get(method)
            else:
                callback = getattr(session, method, None)
            if not callable(callback):
                raise BrowserEvidenceError(f"browser session cannot perform {method}")
            return callback(*args, **kwargs)

        if case.get("failure_path") is not None and case.get("failure_path") not in {
            "page_hidden",
            "route_leave",
            "release",
            "context_loss",
        }:
            injection_callback = session.get("inject_failure") if isinstance(session, dict) else getattr(session, "inject_failure", None)
            if not callable(injection_callback):
                return {
                    "case_id": case.get("case_id"),
                    "status": "not_run",
                    "error": f"failure path {case['failure_path']} has no executable controlled injection",
                }

        environment_evidence: list[dict[str, Any]] = []
        visible_evidence: Any = {"checked": False}
        console_errors: list[Any] = []
        actual_focus: Any = None
        font_requirements = _font_requirements(case, self._project_copy or scratch_root)
        font_evidence: dict[str, Any] | None = None

        def ensure_fonts() -> None:
            nonlocal font_evidence
            if not font_requirements or font_evidence is not None:
                return
            callback = session.get("font_status") if isinstance(session, dict) else getattr(session, "font_status", None)
            if not callable(callback):
                raise BrowserEvidenceError("browser session cannot verify declared fonts")
            try:
                status = callback(font_requirements, 10000)
            except TypeError:
                status = callback(font_requirements)
            if not isinstance(status, Mapping) or status.get("status") != "loaded":
                raise BrowserEvidenceError("declared fonts did not load")
            sampled_at_ms = status.get("sampled_at_ms")
            if not isinstance(sampled_at_ms, (int, float)) or isinstance(sampled_at_ms, bool) or sampled_at_ms < 0:
                raise BrowserEvidenceError("font evidence has no sampling timestamp")
            observed_faces = status.get("faces")
            if not isinstance(observed_faces, list) or len(observed_faces) != len(font_requirements):
                raise BrowserEvidenceError("font evidence does not cover every declared face")
            for expected, observed in zip(font_requirements, observed_faces, strict=True):
                if not isinstance(observed, Mapping) or observed.get("status") != "loaded":
                    raise BrowserEvidenceError("a declared font face did not load")
                for field in ("family", "weight", "style", "font_file", "url", "sha256"):
                    if observed.get(field) != expected.get(field):
                        raise BrowserEvidenceError(f"font evidence does not match {field}")
                target = expected.get("target")
                if target is not None:
                    if observed.get("target") != target or observed.get("target_status") != "matched":
                        raise BrowserEvidenceError(f"font evidence does not match target element: {target}")
                    computed = observed.get("computed")
                    if not isinstance(computed, Mapping):
                        raise BrowserEvidenceError(f"font evidence has no computed style for target: {target}")
                    expected_family = str(expected.get("family", "")).strip().strip('"').lower()
                    observed_family = str(computed.get("font_family", "")).split(",", 1)[0].strip().strip('"').lower()
                    if observed_family != expected_family:
                        raise BrowserEvidenceError(f"font evidence family does not match target: {target}")
                    if str(computed.get("font_weight")) != str(expected.get("weight")):
                        raise BrowserEvidenceError(f"font evidence weight does not match target: {target}")
                    for expected_key, observed_key in (
                        ("font_size_px", "font_size"),
                        ("line_height_px", "line_height"),
                        ("letter_spacing_px", "letter_spacing"),
                    ):
                        if expected_key not in expected:
                            continue
                        raw_observed = computed.get(observed_key)
                        try:
                            observed_value = 0.0 if raw_observed == "normal" and expected_key == "letter_spacing_px" else float(str(raw_observed).removesuffix("px"))
                            expected_value = float(expected[expected_key])
                        except (TypeError, ValueError):
                            raise BrowserEvidenceError(f"font evidence has invalid {observed_key} for target: {target}") from None
                        if abs(observed_value - expected_value) > 0.01:
                            raise BrowserEvidenceError(f"font evidence {observed_key} does not match target: {target}")
            font_evidence = {
                "kind": "fonts",
                "status": "loaded",
                "sampled_at_ms": float(sampled_at_ms),
                "document_status": status.get("document_status"),
                "faces": [dict(face) for face in observed_faces],
            }
            evidence.append(font_evidence)

        # A generated case carries ids even when the criteria file stores the
        # detailed viewport or fixture separately.  The isolated browser
        # driver must still receive both ids, so a result cannot silently use
        # the last browser window or the last test data.
        if "viewport_id" in case:
            viewport = case.get("viewport", case["viewport_id"])
            callback = session.get("set_viewport") if isinstance(session, dict) else getattr(session, "set_viewport", None)
            if not callable(callback):
                raise BrowserEvidenceError("browser session cannot set the requested viewport")
            viewport_result = callback(viewport)
            environment_evidence.append({"kind": "viewport", "id": case["viewport_id"], "value": viewport_result or viewport})
            dpr = case.get("dpr")
            if dpr is not None:
                dpr_callback = session.get("set_device_scale_factor") if isinstance(session, dict) else getattr(session, "set_device_scale_factor", None)
                if not callable(dpr_callback):
                    raise BrowserEvidenceError("browser session cannot set the requested DPR")
                dpr_result = dpr_callback(dpr)
                environment_evidence.append({"kind": "dpr", "value": dpr_result or dpr})
        if "fixture_id" in case:
            fixture = case.get("fixture", case["fixture_id"])
            callback = session.get("set_fixture") if isinstance(session, dict) else getattr(session, "set_fixture", None)
            if not callable(callback):
                callback = session.get("load_fixture") if isinstance(session, dict) else getattr(session, "load_fixture", None)
            if not callable(callback):
                raise BrowserEvidenceError("browser session cannot load the requested fixture")
            fixture_result = callback(fixture)
            environment_evidence.append(
                {
                    "kind": "fixture",
                    "id": case["fixture_id"],
                    "value": fixture_result if fixture_result is not None else fixture,
                }
            )
        browser_version_callback = session.get("browser_version") if isinstance(session, dict) else getattr(session, "browser_version", None)
        if case.get("browser_version") is not None:
            if not callable(browser_version_callback):
                raise BrowserEvidenceError("browser session cannot report browser version")
            actual_version = browser_version_callback()
            if actual_version != case["browser_version"]:
                raise BrowserEvidenceError("browser version does not match the case")
            environment_evidence.append({"kind": "browser_version", "value": actual_version})
        elif callable(browser_version_callback):
            actual_version = browser_version_callback()
            if not isinstance(actual_version, str) or not actual_version:
                raise BrowserEvidenceError("browser version evidence is invalid")
            environment_evidence.append({"kind": "browser_version", "value": actual_version})
        else:
            # Test adapters may expose only a shaped receipt.  Real browser
            # sessions always implement browser_version(), so this fallback
            # cannot be used for production evidence.
            receipt_version = session_receipt.get("browser_version")
            if session_receipt.get("source") != "injected-runner" and isinstance(receipt_version, str) and receipt_version:
                actual_version = receipt_version
            else:
                actual_version = "unspecified"
            environment_evidence.append({"kind": "browser_version", "value": actual_version})
        if session_receipt.get("source") != "injected-runner":
            if session_receipt.get("browser_id") != browser_id:
                raise BrowserEvidenceError("browser session receipt browser does not match the case")
            if session_receipt.get("browser_version") != actual_version:
                raise BrowserEvidenceError("browser session receipt version does not match the browser")

        normalized_steps: list[dict[str, Any]] = []
        screenshot_paths: list[dict[str, Any]] = []
        for index, raw_step in enumerate(steps):
            step = _parse_step(raw_step, index)
            normalized_steps.append(step)
            action = step["action"]
            locator = step.get("locator")
            value = step.get("value")
            if action in {"navigate", "goto"}:
                result = invoke("navigate", str(value or step.get("url") or url))
            elif action == "click":
                if not isinstance(locator, str) or not locator:
                    raise BrowserEvidenceError(f"steps[{index}] click is missing locator")
                result = invoke("click", locator)
            elif action == "check":
                if not isinstance(locator, str) or not locator:
                    raise BrowserEvidenceError(f"steps[{index}] check is missing locator")
                result = invoke("visible", locator, case.get("expected_visible", []))
                if result is False:
                    raise BrowserEvidenceError(f"steps[{index}] visibility check failed")
            elif action in {"fill", "type"}:
                if not isinstance(locator, str) or not locator:
                    raise BrowserEvidenceError(f"steps[{index}] fill is missing locator")
                result = invoke("fill", locator, str(value or ""))
            elif action in {"press", "keyboard"}:
                result = invoke("press", str(value or step.get("key") or ""))
            elif action == "focus":
                if not isinstance(locator, str) or not locator:
                    raise BrowserEvidenceError(f"steps[{index}] focus is missing locator")
                result = invoke("focus", locator)
            elif action in {"assert_url", "url"}:
                actual_url = invoke("url")
                expected_url = str(step.get("expected") or value or "")
                if not _url_matches(actual_url, expected_url):
                    raise BrowserEvidenceError(f"steps[{index}] URL does not match expected value")
                result = actual_url
            elif action in {"screenshot", "capture"}:
                ensure_fonts()
                path = step.get("path") or value
                try:
                    screenshot = _check_evidence_path(path)
                except BrowserEvidenceError as exc:
                    raise BrowserEvidenceError(f"steps[{index}] {exc}") from exc
                evidence_dir = _safe_evidence_root(Path(evidence_root))
                screenshot = _screenshot_target_path(screenshot, evidence_dir, scratch_root)
                screenshot_request, capture_mode, capture_locator = _screenshot_request(case, step, screenshot)
                result = invoke("screenshot", screenshot_request)
                try:
                    _validate_screenshot(screenshot)
                except BrowserEvidenceError as exc:
                    raise BrowserEvidenceError(f"steps[{index}] {exc}") from exc
                screenshot_record = _screenshot_record(
                    screenshot,
                    _check_evidence_path(path),
                    Path(evidence_root),
                    capture_mode=capture_mode,
                    capture_locator=capture_locator,
                )
                screenshot_paths.append(screenshot_record)
                result = {key: value for key, value in screenshot_record.items() if not key.startswith("_")}
            elif action in {"assert_focus", "focus_assertion"}:
                actual_focus = invoke("focus")
                expected_focus = str(step.get("expected") or value or "")
                if actual_focus != expected_focus:
                    raise BrowserEvidenceError(f"steps[{index}] focus does not match expected value")
                result = actual_focus
            elif action in {"assert_accessibility", "accessibility"}:
                result = invoke("accessibility_snapshot")
                if not _valid_accessibility_snapshot(result):
                    raise BrowserEvidenceError(f"steps[{index}] accessibility evidence is missing")
            elif action in {"assert_console", "console"}:
                result = invoke("console_errors")
                if result:
                    raise BrowserEvidenceError(f"steps[{index}] browser console contains errors")
            elif action == "scene_transition":
                scene_id = step.get("scene_id")
                entity_id = step.get("entity_id")
                event = step.get("event", step.get("value"))
                if not all(isinstance(value, str) and value for value in (scene_id, entity_id, event)):
                    raise BrowserEvidenceError(f"steps[{index}] scene_transition is incomplete")
                result = invoke("scene_transition", scene_id, entity_id, event)
                if result is False:
                    raise BrowserEvidenceError(f"steps[{index}] scene transition was rejected")
            elif action in {"scene_assert_state", "scene_state"}:
                scene_id = step.get("scene_id")
                entity_id = step.get("entity_id")
                expected_state = step.get("expected_state", step.get("expected"))
                if not all(isinstance(value, str) and value for value in (scene_id, entity_id, expected_state)):
                    raise BrowserEvidenceError(f"steps[{index}] scene_assert_state is incomplete")
                result = invoke("scene_state", scene_id, entity_id)
                observed_state = result.get("state_id") if isinstance(result, Mapping) else result
                if observed_state != expected_state:
                    raise BrowserEvidenceError(f"steps[{index}] scene state does not match expected state")
            elif action == "scene_timeline_trigger":
                scene_id = step.get("scene_id")
                timeline_id = step.get("timeline_id")
                event = step.get("event", step.get("value"))
                if not all(isinstance(value, str) and value for value in (scene_id, timeline_id, event)):
                    raise BrowserEvidenceError(f"steps[{index}] scene_timeline_trigger is incomplete")
                result = invoke("scene_timeline_trigger", scene_id, timeline_id, event)
            elif action == "scene_timeline_mode":
                scene_id = step.get("scene_id")
                timeline_id = step.get("timeline_id")
                mode = step.get("mode", step.get("value"))
                if not all(isinstance(value, str) and value for value in (scene_id, timeline_id, mode)):
                    raise BrowserEvidenceError(f"steps[{index}] scene_timeline_mode is incomplete")
                result = invoke("scene_timeline_mode", scene_id, timeline_id, mode)
            elif action == "scene_seek":
                scene_id = step.get("scene_id")
                timeline_id = step.get("timeline_id")
                at_ms = step.get("at_ms")
                sample_point = step.get("sample_point")
                if (
                    not all(isinstance(value, str) and value for value in (scene_id, timeline_id))
                    or not isinstance(at_ms, int)
                    or isinstance(at_ms, bool)
                    or at_ms < 0
                    or (sample_point is not None and (not isinstance(sample_point, str) or not sample_point))
                ):
                    raise BrowserEvidenceError(f"steps[{index}] scene_seek is incomplete")
                result = invoke("scene_seek", scene_id, timeline_id, at_ms, sample_point)
                if not isinstance(result, Mapping) or result.get("at_ms") != at_ms:
                    raise BrowserEvidenceError(f"steps[{index}] scene seek did not return the requested time")
            elif action == "scene_assert_timeline":
                scene_id = step.get("scene_id")
                timeline_id = step.get("timeline_id")
                at_ms = step.get("at_ms")
                sample_point = step.get("sample_point")
                if (
                    not all(isinstance(value, str) and value for value in (scene_id, timeline_id))
                    or not isinstance(at_ms, int)
                    or isinstance(at_ms, bool)
                    or at_ms < 0
                ):
                    raise BrowserEvidenceError(f"steps[{index}] scene_assert_timeline is incomplete")
                try:
                    result = invoke("scene_assert_timeline", scene_id, timeline_id, at_ms, sample_point)
                except BrowserEvidenceError:
                    result = invoke("scene_seek", scene_id, timeline_id, at_ms, sample_point)
                if not isinstance(result, Mapping) or result.get("at_ms") != at_ms:
                    raise BrowserEvidenceError(f"steps[{index}] timeline sample does not match the requested time")
                if sample_point is not None and result.get("sample_point") != sample_point:
                    raise BrowserEvidenceError(f"steps[{index}] timeline sample point does not match the request")
                content_sha256 = result.get("content_sha256")
                if not isinstance(content_sha256, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", content_sha256) is None:
                    raise BrowserEvidenceError(f"steps[{index}] timeline sample has no content checksum")
                canvas = result.get("canvas")
                if not isinstance(canvas, Mapping) or any(
                    not isinstance(canvas.get(field), (int, float))
                    or isinstance(canvas.get(field), bool)
                    or canvas.get(field) <= 0
                    for field in ("width", "height", "dpr")
                ):
                    raise BrowserEvidenceError(f"steps[{index}] timeline sample has no canvas dimensions")
                timeline_values = result.get("timeline_values")
                if not isinstance(timeline_values, list):
                    raise BrowserEvidenceError(f"steps[{index}] timeline sample has no track values")
                contract = step.get("timeline_contract")
                if isinstance(contract, Mapping):
                    samples = contract.get("sample_points")
                    expected_sample = next(
                        (
                            item
                            for item in samples
                            if isinstance(item, Mapping) and item.get("sample_point") == sample_point
                        ),
                        None,
                    ) if isinstance(samples, list) else None
                    if not isinstance(expected_sample, Mapping):
                        raise BrowserEvidenceError(f"steps[{index}] timeline contract has no sample point")
                    expected_values = expected_sample.get("expected_values", [])
                    actual_by_track = {
                        item.get("track_id"): item
                        for item in timeline_values
                        if isinstance(item, Mapping) and isinstance(item.get("track_id"), str)
                    }
                    for expected in expected_values if isinstance(expected_values, list) else []:
                        if not isinstance(expected, Mapping) or not isinstance(expected.get("track_id"), str):
                            raise BrowserEvidenceError(f"steps[{index}] timeline contract has invalid track value")
                        actual = actual_by_track.get(expected["track_id"])
                        if not isinstance(actual, Mapping):
                            raise BrowserEvidenceError(f"steps[{index}] timeline track value is missing")
                        expected_value = expected.get("value")
                        actual_value = actual.get("value")
                        if isinstance(expected_value, (int, float)) and isinstance(actual_value, (int, float)):
                            if not math.isclose(float(expected_value), float(actual_value), rel_tol=1e-5, abs_tol=1e-4):
                                raise BrowserEvidenceError(f"steps[{index}] timeline track value does not match the contract")
                        elif actual_value != expected_value:
                            raise BrowserEvidenceError(f"steps[{index}] timeline track value does not match the contract")
                evidence.append({"kind": "timeline_sample", "value": _json_safe(result)})
            elif action == "inject_failure":
                failure_kind = step.get("failure_kind", step.get("value"))
                parameters = step.get("parameters", {})
                if not isinstance(failure_kind, str) or not failure_kind:
                    raise BrowserEvidenceError(f"steps[{index}] inject_failure is incomplete")
                if not isinstance(parameters, Mapping):
                    raise BrowserEvidenceError(f"steps[{index}] inject_failure parameters are invalid")
                if case.get("failure_path") != failure_kind:
                    raise BrowserEvidenceError(f"steps[{index}] failure injection does not match the case")
                result = invoke("inject_failure", failure_kind, parameters)
                if (
                    not isinstance(result, Mapping)
                    or result.get("protocol_version") != "1.0"
                    or result.get("type") != failure_kind
                    or not isinstance(result.get("parameters"), Mapping)
                    or result.get("applied") is not True
                ):
                    raise BrowserEvidenceError(f"steps[{index}] failure injection did not return the controlled protocol")
            elif action == "scene_assert_failure":
                scene_id = step.get("scene_id")
                failure_kind = step.get("failure_kind")
                expected_state = step.get("expected_state", step.get("expected"))
                if not all(isinstance(value, str) and value for value in (scene_id, failure_kind, expected_state)):
                    raise BrowserEvidenceError(f"steps[{index}] scene_assert_failure is incomplete")
                if failure_kind != case.get("failure_path"):
                    raise BrowserEvidenceError(f"steps[{index}] failure assertion does not match the case")
                contract = case.get("failure_contract")
                if isinstance(contract, Mapping) and expected_state != contract.get("expected_state"):
                    raise BrowserEvidenceError(f"steps[{index}] failure assertion does not match the contract")
                result = invoke("scene_assert_failure", scene_id, failure_kind, expected_state)
                observed_state = result.get("state") if isinstance(result, Mapping) else None
                if observed_state != expected_state:
                    raise BrowserEvidenceError(f"steps[{index}] failure state does not match expected state")
            elif action == "scene_lifecycle":
                scene_id = step.get("scene_id")
                event = step.get("event")
                if not all(isinstance(value, str) and value for value in (scene_id, event)):
                    raise BrowserEvidenceError(f"steps[{index}] scene_lifecycle is incomplete")
                result = invoke("scene_lifecycle", scene_id, event)
                if not isinstance(result, Mapping) or result.get("event") != event:
                    raise BrowserEvidenceError(f"steps[{index}] scene lifecycle did not return the requested event")
                if result.get("supported") is False:
                    raise BrowserUnavailable(
                        f"scene lifecycle event is unavailable: {event}"
                    )
                if result.get("observed") is not True:
                    raise BrowserEvidenceError(f"steps[{index}] scene lifecycle event was not observed")
                if not _valid_lifecycle_observation(result.get("observation")):
                    raise BrowserEvidenceError(f"steps[{index}] scene lifecycle observation is incomplete")
                if event == "context_loss":
                    if result.get("restore_supported") is not True:
                        raise BrowserUnavailable("scene context restore is unavailable")
                    if result.get("restore_observed") is not True:
                        raise BrowserEvidenceError("scene context restore was not observed")
                    if not _valid_lifecycle_observation(result.get("restore_observation")):
                        raise BrowserEvidenceError("scene context restore observation is incomplete")
            else:
                raise BrowserEvidenceError(f"unsupported browser step: {action}")
            evidence.append({"index": index, "action": action, "locator": locator, "result": result})
        if "url" in assertions and case.get("expected_url") is None:
            raise BrowserEvidenceError("url assertion has no expected_url")
        if "visible" in assertions:
            expected_visible = case.get("expected_visible", [])
            if not isinstance(expected_visible, list) or not expected_visible:
                raise BrowserEvidenceError("visible assertion has no expected_visible values")
            visible = invoke("visible", case["locator"], expected_visible)
            if visible is False:
                raise BrowserEvidenceError("visible assertion failed")
            visible_evidence = {"checked": True, "locator": case["locator"], "expected": expected_visible, "value": _json_safe(visible)}
            evidence.append({"kind": "visible", "locator": case["locator"], "expected": expected_visible, "value": visible})
        if "url" in assertions and case.get("expected_url") is not None:
            actual_url = invoke("url")
            if not _url_matches(actual_url, case.get("expected_url")):
                raise BrowserEvidenceError("final URL does not match expected_url")
            evidence.append({"kind": "url", "value": actual_url})
        if case.get("expected_focus") is not None:
            actual_focus = invoke("focus")
            if actual_focus != case.get("expected_focus"):
                raise BrowserEvidenceError("final focus does not match expected_focus")
            evidence.append({"kind": "focus", "value": actual_focus})
        else:
            actual_focus = invoke("focus")
        if not isinstance(actual_focus, str) or not actual_focus:
            raise BrowserEvidenceError("focus evidence is invalid")
        if "scene_state" in assertions:
            scene_id = case.get("scene_id")
            entity_id = case.get("entity_id")
            expected_state = case.get("state_id")
            if not all(isinstance(value, str) and value for value in (scene_id, entity_id, expected_state)):
                raise BrowserEvidenceError("scene_state assertion is incomplete")
            result = invoke("scene_state", scene_id, entity_id)
            observed_state = result.get("state_id") if isinstance(result, Mapping) else result
            if observed_state != expected_state:
                raise BrowserEvidenceError("scene_state assertion failed")
            evidence.append(
                {
                    "kind": "scene_state",
                    "scene_id": scene_id,
                    "entity_id": entity_id,
                    "expected": expected_state,
                    "value": _json_safe(result),
                }
            )
        screenshot_path = case.get("screenshot_path")
        if screenshot_path is not None:
            ensure_fonts()
            screenshot = _check_evidence_path(screenshot_path)
            evidence_dir = _safe_evidence_root(Path(evidence_root))
            screenshot = _screenshot_target_path(screenshot, evidence_dir, scratch_root)
            screenshot_request, capture_mode, capture_locator = _screenshot_request(case, None, screenshot)
            invoke("screenshot", screenshot_request)
            _validate_screenshot(screenshot)
            screenshot_record = _screenshot_record(
                screenshot,
                _check_evidence_path(screenshot_path),
                Path(evidence_root),
                capture_mode=capture_mode,
                capture_locator=capture_locator,
            )
            evidence.append(screenshot_record)
            screenshot_paths.append(screenshot_record)
        if "accessibility" in assertions or case.get("require_accessibility"):
            snapshot = invoke("accessibility_snapshot")
            if not _valid_accessibility_snapshot(snapshot):
                raise BrowserEvidenceError("accessibility evidence is missing")
            evidence.append({"kind": "accessibility", "snapshot": snapshot})
        if "console" in assertions or case.get("fail_on_console_errors"):
            errors = invoke("console_errors")
            if errors:
                raise BrowserEvidenceError("browser console contains errors")
            if not isinstance(errors, list):
                raise BrowserEvidenceError("console evidence must be an array")
            console_errors = list(errors)
            evidence.append({"kind": "console", "errors": console_errors})
        else:
            errors_callback = session.get("console_errors") if isinstance(session, dict) else getattr(session, "console_errors", None)
            if callable(errors_callback):
                errors = errors_callback()
                if not isinstance(errors, list):
                    raise BrowserEvidenceError("console evidence must be an array")
                if errors:
                    raise BrowserEvidenceError("browser console contains errors")
                console_errors = list(errors)
        check_kind = case.get("check_kind")
        if check_kind in {"motion", "reduced_motion"} or "motion" in assertions or "reduced_motion" in assertions:
            ensure_fonts()
            reduced = check_kind == "reduced_motion" or "reduced_motion" in assertions
            motion_callback = session.get("animation_trace") if isinstance(session, dict) else getattr(session, "animation_trace", None)
            if not callable(motion_callback):
                motion_callback = session.get("motion") if isinstance(session, dict) else getattr(session, "motion", None)
            if not callable(motion_callback):
                raise BrowserEvidenceError("browser session cannot report animation results")
            target = case.get("target", case.get("locator"))
            capture_points = case.get("capture_points")
            if capture_points is not None and (
                not isinstance(capture_points, list)
                or any(not isinstance(item, str) or not item.strip() for item in capture_points)
            ):
                raise BrowserEvidenceError("capture_points must contain non-empty strings")
            timeline = case.get("timeline_contract")
            capture_point_times = case.get("capture_point_times")
            if capture_point_times is not None and (
                not isinstance(capture_point_times, Mapping)
                or any(
                    not isinstance(point, str)
                    or not point.strip()
                    or not isinstance(at_ms, int)
                    or isinstance(at_ms, bool)
                    or at_ms < 0
                    for point, at_ms in capture_point_times.items()
                )
            ):
                raise BrowserEvidenceError("capture_point_times must map sample ids to non-negative integers")
            duration_ms = case.get("duration_ms")
            delay_ms = case.get("delay_ms")
            if isinstance(timeline, Mapping):
                duration_ms = timeline.get("duration_ms", duration_ms)
                delay_ms = timeline.get("delay_ms", delay_ms)
            for name, value in (("duration_ms", duration_ms), ("delay_ms", delay_ms)):
                if value is not None and (
                    not isinstance(value, (int, float))
                    or isinstance(value, bool)
                    or not math.isfinite(float(value))
                    or value < 0
                ):
                    raise BrowserEvidenceError(f"{name} must be a non-negative number")
            try:
                trace = motion_callback(
                    target,
                    reduced_motion=reduced,
                    capture_points=capture_points,
                    capture_point_times=capture_point_times,
                    duration_ms=duration_ms,
                    delay_ms=delay_ms,
                )
            except TypeError:
                try:
                    trace = motion_callback(
                        target,
                        reduced_motion=reduced,
                        capture_points=capture_points,
                        duration_ms=duration_ms,
                        delay_ms=delay_ms,
                    )
                except TypeError:
                    try:
                        trace = motion_callback(
                            target,
                            reduced_motion=reduced,
                            capture_points=capture_points,
                        )
                    except TypeError:
                        try:
                            trace = motion_callback(target, reduced_motion=reduced)
                        except TypeError:
                            trace = motion_callback(target)
            trace = _validate_animation_trace(
                trace,
                reduced_motion=reduced,
                capture_points=capture_points if isinstance(capture_points, list) else None,
            )
            if trace.get("render_surface") == "canvas":
                samples = trace["samples"]
                if any(
                    isinstance(sample.get("canvas"), Mapping)
                    and sample["canvas"].get("readable") is not True
                    for sample in samples
                ):
                    raise BrowserEvidenceError("canvas motion result is not readable")
            evidence.append({"kind": "reduced_motion" if reduced else "motion", "target": target, "value": trace})
        if (check_kind == "performance" or "performance" in assertions) and case.get("_defer_performance") is not True:
            performance_callback = session.get("performance_snapshot") if isinstance(session, dict) else getattr(session, "performance_snapshot", None)
            if not callable(performance_callback):
                raise BrowserEvidenceError("browser session cannot report performance results")
            performance_snapshot = performance_callback(case["locator"])
            renderer_binding: dict[str, Any] = {}
            for field in ("execution_id", "run_id"):
                value = session_receipt.get(field)
                if isinstance(value, str) and value:
                    renderer_binding[field] = value
            for field in ("scene_id", "scene_input_sha256", "scene_payload_sha256"):
                value = case.get(field)
                if isinstance(value, str) and value:
                    renderer_binding[field] = value
            performance_observation = _performance_observation(
                performance_snapshot,
                case.get("performance_budget"),
                capture_points=case.get("capture_points") if isinstance(case.get("capture_points"), list) else None,
                require_browser_measurement=is_production_session,
                expected_renderer_binding=renderer_binding,
            )
            for field in ("execution_id", "run_id"):
                value = session_receipt.get(field)
                if isinstance(value, str) and value:
                    performance_observation.setdefault(field, value)
            evidence.append(
                {
                    "kind": "performance",
                    "target": case["locator"],
                    "value": performance_observation,
                }
            )
            if not performance_observation["passed"]:
                case_status = "failed"
                case_error = "performance budget exceeded: " + ", ".join(performance_observation["failures"])
        resource_callback = session.get("resource_closure") if isinstance(session, dict) else getattr(session, "resource_closure", None)
        if callable(resource_callback):
            resource_closure_evidence = _validate_resource_closure(resource_callback(), production=is_production_session)
            evidence.append(resource_closure_evidence)
            environment_evidence.append(
                {
                    "kind": "resource_closure",
                    "sha256": resource_closure_evidence["resource_closure_sha256"],
                    "resource_count": len(resource_closure_evidence["resources"]),
                }
            )
        elif is_production_session:
            resource_closure_error = "production browser session cannot report its resource closure"
        if case.get("requires_screenshot") is True or check_kind == "visual":
            if not screenshot_paths:
                raise BrowserEvidenceError("visual case must produce a screenshot")
        if check_kind == "accessibility" and not any(item.get("kind") == "accessibility" for item in evidence if isinstance(item, dict)):
            raise BrowserEvidenceError("accessibility case must produce a structured accessibility result")
        logical = evidence_path or f".pixsembly/verification/evidence/{case['case_id']}.json"
        for screenshot in screenshot_paths:
            screenshot["dpr"] = case.get("dpr", 1)
            screenshot["browser_version"] = actual_version
            screenshot["design_reference"] = case.get("design_reference")
            screenshot["design_path"] = case.get("design_path")
            screenshot["design_sha256"] = case.get("design_sha256")
            screenshot["compare"] = _json_safe(case.get("visual_compare", case.get("compare", {})))
            screenshot["diff_path"] = case.get(
                "diff_path",
                f".pixsembly/verification/diffs/{case['case_id']}.png",
            )
        artifact_evidence = [
            {key: value for key, value in item.items() if not key.startswith("_")}
            for item in evidence
        ]
        known_screenshot_paths = {
            item.get("path") for item in artifact_evidence if isinstance(item, dict) and item.get("kind") == "screenshot"
        }
        # The screenshot was already appended during the step/final capture;
        # replace that entry with its complete visual contract.
        for screenshot in screenshot_paths:
            clean = {key: value for key, value in screenshot.items() if not key.startswith("_")}
            for index, item in enumerate(artifact_evidence):
                if isinstance(item, dict) and item.get("kind") == "screenshot" and item.get("path") == clean.get("path"):
                    artifact_evidence[index] = clean
                    break
            else:
                artifact_evidence.append(clean)
        if self._execution_id is not None and session_receipt.get("source") != "injected-runner":
            if session_receipt.get("execution_id") != self._execution_id:
                raise BrowserEvidenceError("browser session receipt is not bound to the execution")
        if self._action_spec_sha256 is not None and session_receipt.get("source") != "injected-runner":
            if session_receipt.get("action_spec_sha256") != self._action_spec_sha256:
                raise BrowserEvidenceError("browser session receipt is not bound to the action")
        if self._run_id is not None and session_receipt.get("source") != "injected-runner":
            if session_receipt.get("run_id") != self._run_id:
                raise BrowserEvidenceError("browser session receipt is not bound to the run")
        session_receipt = _bind_session_receipt(
            session_receipt,
            case_id=str(case["case_id"]),
            evidence=artifact_evidence,
            execution_id=self._execution_id or case.get("execution_id"),
            action_spec_sha256=self._action_spec_sha256 or case.get("action_spec_sha256"),
            run_id=self._run_id or case.get("run_id"),
            project_copy_files_sha256=self._project_copy_files_sha256,
            browser_resources_sha256=(
                "sha256:" + hashlib.sha256(canonical_json(resource_closure_evidence["resources"])).hexdigest()
                if isinstance(resource_closure_evidence, Mapping)
                and isinstance(resource_closure_evidence.get("resources"), list)
                else None
            ),
        )
        artifact_execution = {
            "actual_url": _json_safe(invoke("url")),
            "visible": visible_evidence,
            "focus": actual_focus,
            "console_errors": console_errors,
            "browser_version": actual_version,
            "viewport": next((item.get("value") for item in environment_evidence if item.get("kind") == "viewport"), case.get("viewport", case.get("viewport_id", "unspecified"))),
            "viewport_id": case.get("viewport_id"),
            "dpr": case.get("dpr", 1),
            "fixture_id": case.get("fixture_id"),
            "runtime": "isolated-browser",
            "browser_id": browser_id,
            "locator": case["locator"],
            "session_receipt": session_receipt,
            **(
                {"resource_closure_sha256": resource_closure_evidence["resource_closure_sha256"]}
                if resource_closure_evidence is not None
                else {}
            ),
        }
        binding_payload = {
            "schema_version": "2.0",
            "binding_type": "browser_evidence",
            "case_id": case["case_id"],
            "status": case_status,
            "criteria_sha256": criteria_sha256,
            **(
                {"complex_input_sha256": case["complex_input_sha256"]}
                if isinstance(case.get("complex_input_sha256"), str)
                else {}
            ),
            **(
                {"experience_records_sha256": case["experience_records_sha256"]}
                if isinstance(case.get("experience_records_sha256"), str)
                else {}
            ),
            "steps": normalized_steps,
            "assertions": assertions,
            "environment": environment_evidence,
            "execution": {
                **artifact_execution,
                "session_receipt": {
                    key: value for key, value in session_receipt.items() if key != "evidence_binding"
                },
            },
            "evidence": artifact_evidence,
        }
        if isinstance(scene_request_sha256, str):
            binding_payload["scene_request_sha256"] = scene_request_sha256
        if isinstance(scene_input_binding, Mapping):
            binding_payload["scene_input_binding"] = dict(scene_input_binding)
        if performance_observation is not None:
            binding_payload["performance_observation"] = performance_observation
        if resource_closure_evidence is not None:
            binding_payload["resource_closure_sha256"] = resource_closure_evidence["resource_closure_sha256"]
        binding_logical = f".pixsembly/verification/evidence/{case['case_id']}.binding.json"
        binding_checksum, _binding_path = _write_evidence_artifact(
            Path(evidence_root), binding_logical, binding_payload
        )
        if is_production_session and self._evidence_binding_loader is not None and case_status == "passed":
            try:
                final_receipt = self._evidence_binding_loader(str(case["case_id"]), binding_logical)
                if not isinstance(final_receipt, Mapping):
                    raise BrowserEvidenceError("browser service returned an invalid final evidence binding")
                final_binding = final_receipt.get("evidence_binding")
                if not isinstance(final_binding, Mapping) or not isinstance(final_binding.get("evidence"), list):
                    raise BrowserEvidenceError("browser service final evidence binding is missing")
                binding_items = [
                    {"path": item.get("path"), "sha256": item.get("sha256")}
                    for item in final_binding["evidence"]
                    if isinstance(item, Mapping)
                ]
                expected_binding_items = [
                    {"path": binding_logical, "sha256": binding_checksum},
                    *_file_bindings(artifact_evidence),
                ]
                if sorted(binding_items, key=lambda item: (str(item.get("path")), str(item.get("sha256")))) != sorted(
                    expected_binding_items,
                    key=lambda item: (str(item.get("path")), str(item.get("sha256"))),
                ):
                    raise BrowserEvidenceError("browser service final evidence binding does not match the evidence files")
                session_receipt = _bind_session_receipt(
                    dict(final_receipt),
                    case_id=str(case["case_id"]),
                    evidence=artifact_evidence,
                    execution_id=self._execution_id or case.get("execution_id"),
                    action_spec_sha256=self._action_spec_sha256 or case.get("action_spec_sha256"),
                    run_id=self._run_id or case.get("run_id"),
                    project_copy_files_sha256=self._project_copy_files_sha256,
                    browser_resources_sha256=(
                        "sha256:" + hashlib.sha256(canonical_json(resource_closure_evidence["resources"])).hexdigest()
                        if isinstance(resource_closure_evidence, Mapping)
                        and isinstance(resource_closure_evidence.get("resources"), list)
                        else None
                    ),
                    binding_evidence=binding_items,
                    result_sha256=binding_checksum,
                )
            except Exception as exc:
                case_status = "failed"
                case_error = str(exc) or "browser service final evidence binding is invalid"
        elif is_production_session and case_status == "passed":
            case_status = "failed"
            case_error = "browser service final evidence binding is missing"
        if resource_closure_error is not None and case_status == "passed":
            case_status = "failed"
            case_error = resource_closure_error
        artifact_execution["session_receipt"] = session_receipt
        artifact_payload = {
            "schema_version": "2.0",
            "case_id": case["case_id"],
            "status": case_status,
            "criteria_sha256": criteria_sha256,
            **(
                {"complex_input_sha256": case["complex_input_sha256"]}
                if isinstance(case.get("complex_input_sha256"), str)
                else {}
            ),
            **(
                {"experience_records_sha256": case["experience_records_sha256"]}
                if isinstance(case.get("experience_records_sha256"), str)
                else {}
            ),
            "steps": normalized_steps,
            "assertions": assertions,
            "environment": environment_evidence,
            "execution": artifact_execution,
            "evidence": artifact_evidence,
        }
        if isinstance(scene_request_sha256, str):
            artifact_payload["scene_request_sha256"] = scene_request_sha256
        if isinstance(scene_input_binding, Mapping):
            artifact_payload["scene_input_binding"] = dict(scene_input_binding)
        if performance_observation is not None:
            artifact_payload["performance_observation"] = performance_observation
        if resource_closure_evidence is not None:
            artifact_payload["resource_closure_sha256"] = resource_closure_evidence["resource_closure_sha256"]
        checksum, artifact_path = _write_evidence_artifact(Path(evidence_root), logical, artifact_payload)
        evidence_record: dict[str, Any] = {"kind": "browser_run", "path": logical, "sha256": checksum}
        published_evidence: list[dict[str, Any]] = [evidence_record]
        if is_production_session and case_status == "passed":
            binding_record: dict[str, Any] = {
                "kind": "browser_binding",
                "path": binding_logical,
                "sha256": binding_checksum,
            }
            published_evidence.append(binding_record)
        if scratch_root is not None:
            try:
                # Resolve both sides before comparing.  On macOS, temporary
                # directories may be reachable through `/var` and
                # `/private/var`; comparing one unresolved path with one
                # resolved path would reject an artifact that is inside the
                # requested scratch directory.
                evidence_record["source_path"] = artifact_path.resolve(strict=True).relative_to(
                    Path(scratch_root).resolve(strict=True)
                ).as_posix()
                if is_production_session and case_status == "passed":
                    published_evidence[1]["source_path"] = _binding_path.resolve(strict=True).relative_to(
                        Path(scratch_root).resolve(strict=True)
                    ).as_posix()
                for screenshot in screenshot_paths:
                    actual_path = Path(str(screenshot["_actual_path"]))
                    screenshot_output = {
                        key: value for key, value in screenshot.items() if not key.startswith("_")
                    }
                    screenshot_output["source_path"] = actual_path.resolve(strict=True).relative_to(
                        Path(scratch_root).resolve(strict=True)
                    ).as_posix()
                    published_evidence.append(screenshot_output)
            except (OSError, ValueError) as exc:
                raise BrowserEvidenceError("evidence artifact must stay inside scratch_root") from exc
        result = {
            "case_id": case.get("case_id"),
            "status": case_status,
            "criteria_sha256": criteria_sha256,
            **(
                {"complex_input_sha256": case["complex_input_sha256"]}
                if isinstance(case.get("complex_input_sha256"), str)
                else {}
            ),
            **(
                {"experience_records_sha256": case["experience_records_sha256"]}
                if isinstance(case.get("experience_records_sha256"), str)
                else {}
            ),
            "steps": normalized_steps,
            "environment": environment_evidence,
            "execution": artifact_payload["execution"],
            "evidence": published_evidence,
        }
        if isinstance(scene_request_sha256, str):
            result["scene_request_sha256"] = scene_request_sha256
        if isinstance(scene_input_binding, Mapping):
            result["scene_input_binding"] = dict(scene_input_binding)
        for field in (
            "scene_id",
            "scene_input_sha256",
            "scene_payload_sha256",
            "renderer_payload_sha256",
            "receipt_payload_sha256",
        ):
            if isinstance(case.get(field), str) and case[field]:
                result[field] = case[field]
        if performance_observation is not None:
            result["performance_observation"] = performance_observation
        if resource_closure_evidence is not None:
            result["resource_closure_sha256"] = resource_closure_evidence["resource_closure_sha256"]
        if case_error is not None:
            result["error"] = case_error
        return result

    def run_case(
        self,
        case: dict[str, Any],
        *,
        url: str,
        evidence_root: Path | None = None,
        evidence_path: str | None = None,
        scratch_root: Path | None = None,
    ) -> dict[str, Any]:
        """Run one case and always close a container-backed browser session."""

        holder: dict[str, Any] = {}
        try:
            return self._run_case(
                case,
                url=url,
                evidence_root=evidence_root,
                evidence_path=evidence_path,
                scratch_root=scratch_root,
                _session_holder=holder,
            )
        finally:
            session = holder.get("session")
            close = getattr(session, "close", None)
            if callable(close):
                close()


__all__ = ["BrowserEvidenceError", "BrowserRunner", "BrowserUnavailable", "ContainerBrowserSession", "build_browser_command"]
