import os
import hashlib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from skills.pixsembly.scripts.pixsembly import receipt_crypto
from skills.pixsembly.scripts.pixsembly.contracts import atomic_write_json, sha256_file
from skills.pixsembly.scripts.pixsembly.receipt_crypto import sign_scene_renderer_receipt
from skills.pixsembly.scripts.pixsembly.renderer_bridge import (
    RendererBridgeError,
    consume_renderer_response,
    persist_renderer_request,
)


def _pem_keys() -> tuple[bytes, bytes]:
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def _request(*, allowed_files: list[dict[str, str]] | None = None) -> dict:
    return {
        "schema_version": "1.0",
        "protocol_version": "1.0",
        "request_id": "scene-request-bridge-test",
        "project_id": "project-1",
        "revision": 3,
        "execution_id": "exec-bridge-test",
        "run_id": "run-bridge-test",
        "case_id": "case-bridge-test",
        "scene_id": "scene-home",
        "renderer": {
            "renderer_id": "renderer-1",
            "version": "1.2.0",
            "service_instance_id": "renderer-service-1",
            "entrypoint": "renderer/scene.js",
            "runtime_sha256": "sha256:" + "a" * 64,
            "runtime_dependencies": [],
        },
        "input": {
            "page_id": "home",
            "scene_input_sha256": "sha256:" + "b" * 64,
            "scene_payload_sha256": "sha256:" + "c" * 64,
            "renderer_payload_sha256": "sha256:" + "d" * 64,
        },
        "actions": [
            {"sequence": 0, "action": "prepare"},
            {"sequence": 1, "action": "teardown"},
        ],
        "output_contract": {
            "allowed_files": allowed_files or [],
            "require_signature": True,
        },
        "timeout_ms": 5000,
        "cancellation": {"mode": "signal", "grace_ms": 1000},
        "network_policy": {"mode": "offline", "policy_receipt_required": False},
    }


def _snapshot() -> dict:
    def count(value: int, unit: str, scope: str) -> dict:
        return {"value": value, "unit": unit, "scope": scope, "source": "external_service", "complete": True}

    return {
        "state": "stable",
        "resource_counts": {
            "images": count(0, "items", "scene"),
            "fonts": count(0, "items", "scene"),
            "buffers": count(0, "items", "scene"),
            "canvases": count(1, "items", "scene"),
        },
        "listeners": count(0, "listeners", "page"),
        "timers": count(0, "active_handles", "page"),
        "textures": {"count": count(0, "items", "scene"), "memory_mb": count(0, "MiB", "scene")},
    }


def _observation(item: dict) -> dict:
    now = float(item["sequence"])
    return {
        "schema_version": "1.0",
        "event": item["action"],
        "observed": True,
        "source": "external_service",
        "state": "stable",
        "before": _snapshot(),
        "after": _snapshot(),
        "stable": _snapshot(),
        "details": dict(item.get("parameters", {})),
        "timestamps": {"started_at_ms": now, "ended_at_ms": now, "stable_at_ms": now},
    }


def _response(request: dict, *, status: str = "runtime_unavailable", receipt: dict | None = None, outputs: list[dict] | None = None) -> dict:
    actions = []
    for item in request["actions"]:
        observed = {
            "sequence": item["sequence"],
            "action": item["action"],
            "status": "passed",
            "observed_at_ms": item["sequence"],
            "observation": _observation(item),
        }
        if "at_ms" in item:
            observed["requested_at_ms"] = item["at_ms"]
        if "sample_point" in item:
            observed["sample_point"] = item["sample_point"]
        if "parameters" in item:
            observed["parameters"] = dict(item["parameters"])
        if item["action"] == "capture":
            observed["output_path"] = item["parameters"]["output_path"]
        actions.append(observed)
    return {
        "schema_version": "1.0",
        "protocol_version": "1.0",
        "request_id": request["request_id"],
        "status": status,
        "actions": actions,
        "outputs": outputs or [],
        "error": None
        if status == "passed"
        else {
            "stage": "runtime",
            "code": "renderer_unavailable",
            "message": "renderer was not available",
            "retryable": True,
        },
        **({"receipt": receipt} if receipt is not None else {}),
    }


def _signed_receipt(
    request: dict,
    *,
    performance: dict | None = None,
    response: dict | None = None,
    private_pem: bytes | None = None,
    public_pem: bytes | None = None,
) -> tuple[dict, bytes, bytes]:
    if private_pem is None or public_pem is None:
        private_pem, public_pem = _pem_keys()
    payload = {
        "source": "pixsembly-scene-renderer",
        "contract_version": "1.0",
        "project_id": request["project_id"],
        "revision": request["revision"],
        "execution_id": request["execution_id"],
        "run_id": request["run_id"],
        "case_id": request["case_id"],
        "scene_id": request["scene_id"],
        "scene_input_sha256": request["input"]["scene_input_sha256"],
        "renderer_id": request["renderer"]["renderer_id"],
        "renderer_version": request["renderer"]["version"],
        "service_instance_id": request["renderer"]["service_instance_id"],
        "runtime_sha256": request["renderer"]["runtime_sha256"],
        "asset_sha256s": [],
        "font_sha256s": [],
        "scene_payload_sha256": request["input"]["scene_payload_sha256"],
        "renderer_payload_sha256": request["input"]["renderer_payload_sha256"],
        **{
            field: request["input"][field]
            for field in ("criteria_sha256", "complex_input_sha256", "frontend_artifact_sha256", "renderer_registration_sha256")
            if field in request.get("input", {})
        },
        "issued_at": datetime.now(timezone.utc).isoformat(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
        "metrics": {
            "fps": 60,
            "frame_ms": 16.7,
            "draw_calls": 1,
            "max_texture_size": 4096,
            "texture_memory_mb": 2,
            "initial_ready_ms": 100,
        },
        **({"performance": performance} if performance is not None else {}),
    }
    with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
        os.environ,
        {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
        clear=False,
    ):
        receipt = {**payload, **sign_scene_renderer_receipt(payload, response=response)}
    return receipt, private_pem, public_pem


class RendererBridgeTests(unittest.TestCase):
    def test_request_is_idempotent_and_rejects_rebinding(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            request = _request()
            first = persist_renderer_request(root, request)
            second = persist_renderer_request(root, dict(request))
            self.assertEqual(first, second)
            changed = {**request, "input": {**request["input"], "page_id": "other"}}
            with self.assertRaisesRegex(RendererBridgeError, "already bound"):
                persist_renderer_request(root, changed)

    def test_test_response_is_copied_and_does_not_claim_production_verification(self) -> None:
        with TemporaryDirectory() as project_directory, TemporaryDirectory() as handoff_directory:
            project_root = Path(project_directory)
            response_path = Path(handoff_directory) / "response.json"
            request = _request()
            response = _response(request)
            atomic_write_json(response_path, response)
            result = consume_renderer_response(project_root, request, response_path, production=False)
            self.assertEqual(result["status"], "runtime_unavailable")
            self.assertFalse(result["production_verified"])
            evidence = project_root / result["response_path"]
            self.assertEqual(evidence.read_text(encoding="utf-8").strip(), response_path.read_text(encoding="utf-8").strip())

    def test_production_response_requires_external_handoff_and_signed_receipt(self) -> None:
        with TemporaryDirectory() as project_directory, TemporaryDirectory() as handoff_directory:
            project_root = Path(project_directory)
            handoff_root = Path(handoff_directory)
            request = _request()
            response = _response(request, status="passed")
            receipt, private_pem, public_pem = _signed_receipt(request, response=response)
            response["receipt"] = receipt
            response_path = handoff_root / "response.json"
            atomic_write_json(response_path, response)
            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
                clear=False,
            ):
                result = consume_renderer_response(project_root, request, response_path, production=True)
            # This legacy request lacks the current input binding and
            # independent execution receipt, so it remains diagnostic only.
            self.assertFalse(result["production_verified"])

            inside_project = project_root / "response.json"
            atomic_write_json(inside_project, response)
            with self.assertRaisesRegex(RendererBridgeError, "outside the project"):
                consume_renderer_response(project_root, request, inside_project, production=True)

    def test_production_passed_response_cannot_use_a_test_only_receipt(self) -> None:
        with TemporaryDirectory() as project_directory, TemporaryDirectory() as handoff_directory:
            project_root = Path(project_directory)
            response_path = Path(handoff_directory) / "response.json"
            request = _request()
            response = _response(
                request,
                status="passed",
                receipt={
                    "project_id": request["project_id"],
                    "revision": request["revision"],
                    "execution_id": request["execution_id"],
                    "run_id": request["run_id"],
                    "case_id": request["case_id"],
                    "scene_id": request["scene_id"],
                },
            )
            atomic_write_json(response_path, response)
            with self.assertRaisesRegex(RendererBridgeError, "trusted or bound"):
                consume_renderer_response(project_root, request, response_path, production=True)

    def test_current_generation_production_response_requires_independent_execution_receipt(self) -> None:
        from skills.pixsembly.scripts.pixsembly.contracts import canonical_json

        with TemporaryDirectory() as project_directory, TemporaryDirectory() as handoff_directory:
            project_root = Path(project_directory)
            handoff_root = Path(handoff_directory)
            request = _request()
            request["renderer"]["registration_sha256"] = "sha256:" + "f" * 64
            binding = {
                "criteria_sha256": "sha256:" + "1" * 64,
                "complex_input_sha256": "sha256:" + "2" * 64,
                "scene_input_sha256": request["input"]["scene_input_sha256"],
                "scene_payload_sha256": request["input"]["scene_payload_sha256"],
                "renderer_payload_sha256": request["input"]["renderer_payload_sha256"],
                "frontend_artifact_sha256": "sha256:" + "3" * 64,
                "frontend_artifact": [],
                "environment": {},
                "renderer_registration_sha256": request["renderer"]["registration_sha256"],
            }
            request["input"].update(binding)
            request["input"]["run_input_binding_sha256"] = "sha256:" + hashlib.sha256(canonical_json(binding)).hexdigest()
            response = _response(request, status="passed")
            receipt, private_pem, public_pem = _signed_receipt(request, response=response)
            response["receipt"] = receipt
            response_path = handoff_root / "response.json"
            atomic_write_json(response_path, response)
            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
                clear=False,
            ):
                with self.assertRaisesRegex(RendererBridgeError, "execution receipt"):
                    consume_renderer_response(project_root, request, response_path, production=True)

    def test_production_outputs_are_bound_to_allowed_paths_and_checksums(self) -> None:
        with TemporaryDirectory() as project_directory, TemporaryDirectory() as handoff_directory:
            project_root = Path(project_directory)
            handoff_root = Path(handoff_directory)
            output = handoff_root / "capture.bin"
            output.write_bytes(b"capture")
            allowed = [{"path": "capture.bin", "sha256": sha256_file(output), "sha256_mode": "declared", "role": "capture"}]
            request = _request(allowed_files=allowed)
            response = _response(
                request,
                status="passed",
                outputs=[{"path": "capture.bin", "sha256": sha256_file(output), "kind": "image"}],
            )
            receipt, private_pem, public_pem = _signed_receipt(request, response=response)
            response["receipt"] = receipt
            response_path = handoff_root / "response.json"
            atomic_write_json(response_path, response)
            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
                clear=False,
            ):
                result = consume_renderer_response(project_root, request, response_path, production=True)
            self.assertEqual(result["status"], "passed")

            tampered = dict(response)
            tampered["outputs"] = [{"path": "capture.bin", "sha256": "sha256:" + "f" * 64, "kind": "image"}]
            tampered_path = handoff_root / "tampered.json"
            atomic_write_json(tampered_path, tampered)
            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem):
                with self.assertRaisesRegex(RendererBridgeError, "checksum does not match|trusted or bound"):
                    consume_renderer_response(project_root, request, tampered_path, production=True)

    def test_production_output_must_match_checksum_declared_by_request(self) -> None:
        with TemporaryDirectory() as project_directory, TemporaryDirectory() as handoff_directory:
            project_root = Path(project_directory)
            handoff_root = Path(handoff_directory)
            output = handoff_root / "capture.bin"
            output.write_bytes(b"capture")
            actual_sha256 = sha256_file(output)
            request = _request(
                allowed_files=[
                    {"path": "capture.bin", "sha256": "sha256:" + "0" * 64, "sha256_mode": "declared", "role": "capture"}
                ]
            )
            response = _response(
                request,
                status="passed",
                outputs=[{"path": "capture.bin", "sha256": actual_sha256, "kind": "image"}],
            )
            receipt, private_pem, public_pem = _signed_receipt(request, response=response)
            response["receipt"] = receipt
            response_path = handoff_root / "response.json"
            atomic_write_json(response_path, response)
            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
                clear=False,
            ):
                with self.assertRaisesRegex(RendererBridgeError, "does not match the request"):
                    consume_renderer_response(project_root, request, response_path, production=True)

    def test_output_symlink_ancestor_is_rejected(self) -> None:
        with TemporaryDirectory() as project_directory, TemporaryDirectory() as handoff_directory:
            project_root = Path(project_directory)
            handoff_root = Path(handoff_directory)
            target = handoff_root / "target.bin"
            target.write_bytes(b"target")
            nested = handoff_root / "nested"
            try:
                nested.symlink_to(handoff_root)
            except OSError as exc:
                self.skipTest(f"symbolic links unavailable: {exc}")
            allowed = [{"path": "nested/target.bin", "sha256": sha256_file(target), "sha256_mode": "declared", "role": "capture"}]
            request = _request(allowed_files=allowed)
            response = _response(
                request,
                status="passed",
                outputs=[{"path": "nested/target.bin", "sha256": sha256_file(target), "kind": "image"}],
            )
            receipt, private_pem, public_pem = _signed_receipt(request, response=response)
            response["receipt"] = receipt
            response_path = handoff_root / "response.json"
            atomic_write_json(response_path, response)
            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
                clear=False,
            ):
                with self.assertRaisesRegex(RendererBridgeError, "symbolic link"):
                    consume_renderer_response(project_root, request, response_path, production=True)


if __name__ == "__main__":
    unittest.main()
