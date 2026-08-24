import os
import hashlib
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from skills.pixsembly.scripts.pixsembly import receipt_crypto
from skills.pixsembly.scripts.pixsembly.contracts import canonical_json
from skills.pixsembly.scripts.pixsembly.receipt_crypto import (
    ReceiptError,
    sign_scene_renderer_receipt,
    sign_network_policy,
    sign_browser_evidence_binding,
    sign_browser_gpu_capabilities,
    sign_measurement_service_receipt,
    sign_runtime,
    verify_browser_evidence_binding,
    verify_browser_gpu_capabilities,
    verify_measurement_service_receipt,
    verify_network_policy_receipt,
    scene_renderer_response_binding,
    verify_signed_receipt,
    verify_scene_execution_receipt,
    verify_scene_renderer_receipt,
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


class ReceiptCryptoTests(unittest.TestCase):
    def test_renderer_response_digest_excludes_independent_execution_receipt(self) -> None:
        response = {
            "request_id": "scene-request-1",
            "status": "passed",
            "actions": [],
            "outputs": [],
            "error": None,
            "execution_receipt": {"runtime": {"execution_id": "exec-1"}},
        }
        first = scene_renderer_response_binding(response)
        response["execution_receipt"]["runtime"]["execution_id"] = "exec-2"
        self.assertEqual(first["response_payload_sha256"], scene_renderer_response_binding(response)["response_payload_sha256"])
    def test_browser_gpu_capability_is_signed_to_a_session_identity(self) -> None:
        private_pem, public_pem = _pem_keys()
        record = {
            "source": "playwright-container",
            "request_id": "scene-request-1",
            "execution_id": "exec-1",
            "run_id": "run-1",
            "case_id": "case-1",
            "session_id": "session-1",
            "browser_version": "chromium-1",
            "driver_sha256": "sha256:" + "a" * 64,
            "image_digest": "runner@sha256:" + "b" * 64,
            "webgl": "webgl2",
            "context_id": "context-1",
            "max_texture_size": 4096,
        }
        with patch.object(receipt_crypto, "BROWSER_SESSION_PUBLIC_KEY_PEM", public_pem), patch.dict(
            os.environ,
            {"PIXSEMBLY_BROWSER_SESSION_PRIVATE_KEY": private_pem.decode("ascii")},
            clear=False,
        ):
            signed = {**record, **sign_browser_gpu_capabilities(record)}
            self.assertEqual(verify_browser_gpu_capabilities(signed)["context_id"], "context-1")
            tampered = {**signed, "max_texture_size": 1}
            with self.assertRaisesRegex(ReceiptError, "signature is invalid"):
                verify_browser_gpu_capabilities(tampered)

    def test_scene_execution_receipt_binds_request_and_offline_enforcement(self) -> None:
        private_pem, public_pem = _pem_keys()
        runtime = {
            "execution_id": "exec-1",
            "request_id": "scene-request-1",
            "run_id": "run-1",
            "case_id": "case-1",
            "request_sha256": "sha256:" + "a" * 64,
            "project_copy_files_sha256": "sha256:" + "b" * 64,
            "renderer_registration_sha256": "sha256:" + "c" * 64,
            "runtime_sha256": "sha256:" + "d" * 64,
            "entrypoint": "renderer/scene.js",
            "network_mode": "offline",
            "network_enforced": True,
            "network_instance_id": "offline-instance-1",
            "outputs": [{"path": "captures/start.png", "size": 4, "sha256": "sha256:" + "e" * 64}],
            "started_at": "2026-08-24T00:00:00+00:00",
            "ended_at": "2026-08-24T00:00:01+00:00",
        }
        with patch.object(receipt_crypto, "PUBLIC_KEY_PEM", public_pem), patch.dict(
            os.environ,
            {"PIXSEMBLY_EXECUTOR_PRIVATE_KEY": private_pem.decode("ascii")},
            clear=False,
        ):
            receipt = {"schema_version": "1.0", "source": "pixsembly-executor", "runtime": runtime, **sign_runtime(runtime)}
            verified = verify_scene_execution_receipt(
                receipt,
                expected={"request_id": "scene-request-1", "request_sha256": runtime["request_sha256"]},
            )
            self.assertEqual(verified["execution_id"], "exec-1")
            tampered = {**receipt, "runtime": {**runtime, "network_enforced": False}}
            with self.assertRaisesRegex(ReceiptError, "invalid"):
                verify_scene_execution_receipt(tampered)

    def test_measurement_service_receipt_requires_pinned_signature_and_bindings(self) -> None:
        private_pem, public_pem = _pem_keys()
        payload = {
            "source": "pixsembly-measurement-service",
            "service_instance_id": "measurements-1",
            "measurement_id": "hero-position",
            "input_sha256": "sha256:" + "a" * 64,
            "value_sha256": "sha256:" + "b" * 64,
            "tool": "pixel-measurer",
            "tool_version": "1.0",
        }
        with patch.object(receipt_crypto, "MEASUREMENT_SERVICE_PUBLIC_KEY_PEM", public_pem), patch.dict(
            os.environ,
            {"PIXSEMBLY_MEASUREMENT_SERVICE_PRIVATE_KEY": private_pem.decode("ascii")},
            clear=False,
        ):
            receipt = {**payload, **sign_measurement_service_receipt(payload)}
            self.assertEqual(verify_measurement_service_receipt(receipt)["measurement_id"], "hero-position")

            tampered = dict(receipt)
            tampered["value_sha256"] = "sha256:" + "c" * 64
            with self.assertRaisesRegex(ReceiptError, "signature is invalid"):
                verify_measurement_service_receipt(tampered)

            unsigned = dict(payload)
            with self.assertRaisesRegex(ReceiptError, "signature metadata"):
                verify_measurement_service_receipt(unsigned)

    def test_scene_renderer_receipt_requires_a_pinned_signature_and_bindings(self) -> None:
        private_pem, public_pem = _pem_keys()
        payload = {
            "source": "pixsembly-scene-renderer",
            "project_id": "project-1",
            "revision": 1,
            "execution_id": "exec-1",
            "run_id": "run-1",
            "scene_id": "scene-home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "renderer_id": "renderer-1",
            "renderer_version": "1.0",
            "runtime_sha256": "sha256:" + "b" * 64,
            "asset_sha256s": ["sha256:" + "c" * 64],
            "font_sha256s": [],
            "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
            "metrics": {
                "fps": 60,
                "frame_ms": 16.2,
                "draw_calls": 1,
                "max_texture_size": 1024,
                "texture_memory_mb": 2,
                "initial_ready_ms": 100,
            },
        }
        with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
            os.environ,
            {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
            clear=False,
        ):
            receipt = {**payload, **sign_scene_renderer_receipt(payload)}
            self.assertEqual(
                verify_scene_renderer_receipt(receipt, expected={"execution_id": "exec-1", "scene_id": "scene-home"})[
                    "scene_id"
                ],
                "scene-home",
            )
            tampered = dict(receipt)
            tampered["scene_input_sha256"] = "sha256:" + "d" * 64
            with self.assertRaisesRegex(ReceiptError, "signature is invalid|payload checksum"):
                verify_scene_renderer_receipt(tampered)
            unsigned = dict(payload)
            unsigned["payload_sha256"] = receipt["payload_sha256"]
            with self.assertRaisesRegex(ReceiptError, "signature metadata"):
                verify_scene_renderer_receipt(unsigned)

    def test_scene_renderer_receipt_payload_version_excludes_self(self) -> None:
        private_pem, public_pem = _pem_keys()
        payload = {
            "source": "pixsembly-scene-renderer",
            "project_id": "project-1",
            "revision": 1,
            "execution_id": "exec-1",
            "run_id": "run-1",
            "scene_id": "scene-home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "renderer_id": "renderer-1",
            "renderer_version": "1.0",
            "runtime_sha256": "sha256:" + "b" * 64,
            "asset_sha256s": ["sha256:" + "c" * 64],
            "font_sha256s": [],
            "scene_payload_sha256": "sha256:" + "d" * 64,
            "renderer_payload_sha256": "sha256:" + "e" * 64,
            "service_instance_id": "renderer-service-1",
            "issued_at": datetime.now(timezone.utc).isoformat(),
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
            "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
            "metrics": {
                "fps": 60,
                "frame_ms": 16.2,
                "draw_calls": 1,
                "max_texture_size": 1024,
                "texture_memory_mb": 2,
                "initial_ready_ms": 100,
            },
        }
        with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
            os.environ,
            {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
            clear=False,
        ):
            signed = sign_scene_renderer_receipt(payload)
            receipt = {**payload, **signed}
            self.assertEqual(receipt["receipt_payload_version"], "1.0")
            verify_scene_renderer_receipt(receipt)
            tampered = dict(receipt)
            tampered["receipt_payload_sha256"] = "sha256:" + "f" * 64
            with self.assertRaisesRegex(ReceiptError, "signature is invalid|payload checksum"):
                verify_scene_renderer_receipt(tampered)

    def test_scene_renderer_receipt_requires_current_window_and_service_instance(self) -> None:
        private_pem, public_pem = _pem_keys()
        now = datetime(2026, 8, 19, 12, tzinfo=timezone.utc)
        payload = {
            "source": "pixsembly-scene-renderer",
            "project_id": "project-1",
            "revision": 1,
            "execution_id": "exec-1",
            "run_id": "run-1",
            "scene_id": "scene-home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "renderer_id": "renderer-1",
            "renderer_version": "1.0",
            "service_instance_id": "renderer-service-1",
            "issued_at": (now - timedelta(minutes=1)).isoformat(),
            "expires_at": (now + timedelta(minutes=1)).isoformat(),
            "runtime_sha256": "sha256:" + "b" * 64,
            "asset_sha256s": [],
            "font_sha256s": [],
            "scene_payload_sha256": "sha256:" + "c" * 64,
            "renderer_payload_sha256": "sha256:" + "d" * 64,
            "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
            "metrics": {
                "fps": 60,
                "frame_ms": 16.2,
                "draw_calls": 1,
                "max_texture_size": 1024,
                "texture_memory_mb": 2,
                "initial_ready_ms": 100,
            },
        }
        with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
            os.environ,
            {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
            clear=False,
        ):
            receipt = {**payload, **sign_scene_renderer_receipt(payload)}
            verify_scene_renderer_receipt(receipt, now=now)
            with self.assertRaisesRegex(ReceiptError, "expired"):
                verify_scene_renderer_receipt(receipt, now=now + timedelta(minutes=2))
            with self.assertRaisesRegex(ReceiptError, "binding does not match service_instance_id"):
                verify_scene_renderer_receipt(
                    receipt,
                    expected={"service_instance_id": "another-renderer-service"},
                    now=now,
                )

    def test_matching_private_and_public_keys_verify(self) -> None:
        private_pem, public_pem = _pem_keys()
        runtime = {"execution_id": "exec-1", "exit_code": 0, "argv": ["npm", "test"]}
        with patch.object(receipt_crypto, "PUBLIC_KEY_PEM", public_pem), patch.dict(
            os.environ,
            {
                "PIXSEMBLY_EXECUTOR_PRIVATE_KEY": private_pem.decode("ascii"),
                "PIXSEMBLY_EXECUTOR_PUBLIC_KEY_FILE": "/path/controlled-by-caller.pem",
            },
            clear=False,
        ):
            receipt = {"source": "pixsembly-executor", "runtime": runtime, **sign_runtime(runtime)}
            self.assertEqual(verify_signed_receipt(receipt), runtime)

    def test_wrong_public_key_is_rejected(self) -> None:
        private_pem, _public_pem = _pem_keys()
        _other_private, other_public_pem = _pem_keys()
        with patch.object(receipt_crypto, "PUBLIC_KEY_PEM", other_public_pem), patch.dict(
                os.environ,
                {
                    "PIXSEMBLY_EXECUTOR_PRIVATE_KEY": private_pem.decode("ascii"),
                },
                clear=False,
        ):
            runtime = {"execution_id": "exec-1", "exit_code": 0}
            receipt = {"source": "pixsembly-executor", "runtime": runtime, **sign_runtime(runtime)}
            with self.assertRaisesRegex(ReceiptError, "signature is invalid"):
                verify_signed_receipt(receipt)

    def test_tampered_runtime_is_rejected(self) -> None:
        private_pem, public_pem = _pem_keys()
        with patch.object(receipt_crypto, "PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {
                    "PIXSEMBLY_EXECUTOR_PRIVATE_KEY": private_pem.decode("ascii"),
                },
                clear=False,
        ):
            runtime = {"execution_id": "exec-1", "exit_code": 0}
            receipt = {"source": "pixsembly-executor", "runtime": runtime, **sign_runtime(runtime)}
            receipt["runtime"] = {**runtime, "exit_code": 1}
            with self.assertRaisesRegex(ReceiptError, "signature is invalid"):
                verify_signed_receipt(receipt)

    def test_injected_source_is_not_a_production_receipt(self) -> None:
        private_pem, public_pem = _pem_keys()
        with patch.object(receipt_crypto, "PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {
                    "PIXSEMBLY_EXECUTOR_PRIVATE_KEY": private_pem.decode("ascii"),
                },
                clear=False,
        ):
            runtime = {"execution_id": "exec-1", "exit_code": 0}
            receipt = {"source": "injected-executor", "runtime": runtime, **sign_runtime(runtime)}
            with self.assertRaisesRegex(ReceiptError, "not from the production executor"):
                verify_signed_receipt(receipt)

    def test_network_policy_uses_its_own_pinned_key(self) -> None:
        private_pem, public_pem = _pem_keys()
        executor_private_pem, executor_public_pem = _pem_keys()
        policy = {
            "schema_version": "2.0",
            "kind": "network_policy_receipt",
            "source": "pixsembly-network-controller",
            "controller_id": "pixsembly-network-controller-v1",
            "execution_id": "exec-1",
            "action_spec_sha256": "sha256:" + "a" * 64,
            "mode": "proxy",
            "network_name": "pixsembly-test",
            "network_instance_id": "controller-instance-1",
            "destinations": ["https://example.com"],
            "enforced": True,
            "issued_at": "2026-08-17T00:00:00+00:00",
            "expires_at": "2026-08-18T00:00:00+00:00",
        }
        policy["rules_sha256"] = "sha256:" + hashlib.sha256(
            canonical_json(
                {
                    "mode": policy["mode"],
                    "network_name": policy["network_name"],
                    "destinations": policy["destinations"],
                }
            )
        ).hexdigest()
        with patch.object(receipt_crypto, "NETWORK_POLICY_PUBLIC_KEY_PEM", public_pem), patch.dict(
            os.environ,
            {
                "PIXSEMBLY_NETWORK_POLICY_PRIVATE_KEY": private_pem.decode("ascii"),
                "PIXSEMBLY_EXECUTOR_PRIVATE_KEY": executor_private_pem.decode("ascii"),
            },
            clear=False,
        ):
            receipt = {**policy, **sign_network_policy(policy)}
            verified = verify_network_policy_receipt(
                receipt,
                now=datetime(2026, 8, 17, tzinfo=timezone.utc),
            )
            self.assertEqual(verified["execution_id"], "exec-1")
            with patch.object(receipt_crypto, "NETWORK_POLICY_PUBLIC_KEY_PEM", executor_public_pem):
                with self.assertRaisesRegex(ReceiptError, "signature is invalid"):
                    verify_network_policy_receipt(
                        receipt,
                        now=datetime(2026, 8, 17, tzinfo=timezone.utc),
                    )

            incomplete = dict(policy)
            incomplete.pop("network_instance_id")
            incomplete.pop("rules_sha256")
            incomplete.update(sign_network_policy(incomplete))
            with self.assertRaisesRegex(ReceiptError, "instance binding"):
                verify_network_policy_receipt(
                    incomplete,
                    now=datetime(2026, 8, 17, tzinfo=timezone.utc),
                )

    def test_browser_evidence_binding_covers_case_copy_and_files(self) -> None:
        private_pem, public_pem = _pem_keys()
        receipt = {
            "source": "playwright-container",
            "execution_id": "exec-1",
            "action_spec_sha256": "sha256:" + "a" * 64,
            "run_id": "run-1",
            "session_id": "session-1",
            "case_id": "case-1",
            "project_copy_files_sha256": "sha256:" + "b" * 64,
            "evidence_binding": {
                "case_id": "case-1",
                "project_copy_files_sha256": "sha256:" + "b" * 64,
                "result_sha256": "sha256:" + "d" * 64,
                "evidence": [{"path": ".pixsembly/verification/evidence/case-1.json", "sha256": "sha256:" + "c" * 64}],
            },
        }
        with patch.object(receipt_crypto, "BROWSER_SESSION_PUBLIC_KEY_PEM", public_pem), patch.dict(
            os.environ,
            {"PIXSEMBLY_BROWSER_SESSION_PRIVATE_KEY": private_pem.decode("ascii")},
            clear=False,
        ):
            receipt["evidence_binding"].update(sign_browser_evidence_binding(receipt))
            verify_browser_evidence_binding(receipt)
            for field, value in (
                ("case_id", "case-2"),
                ("project_copy_files_sha256", "sha256:" + "d" * 64),
                ("result_sha256", "sha256:" + "e" * 64),
                (
                    "evidence",
                    [{"path": ".pixsembly/verification/evidence/case-1.json", "sha256": "sha256:" + "d" * 64}],
                ),
            ):
                tampered = deepcopy(receipt)
                tampered["evidence_binding"][field] = value
                with self.assertRaisesRegex(ReceiptError, "digest is invalid|signature is invalid"):
                    verify_browser_evidence_binding(tampered)


if __name__ == "__main__":
    unittest.main()
