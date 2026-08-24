import hashlib
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.test_renderer_bridge import _observation, _request, _response, _signed_receipt, _pem_keys
from skills.pixsembly.scripts.pixsembly import receipt_crypto
from skills.pixsembly.scripts.pixsembly.contracts import atomic_write_json, canonical_json, sha256_file
from skills.pixsembly.scripts.pixsembly.renderer_bridge import consume_renderer_response, persist_renderer_request
from skills.pixsembly.scripts.pixsembly.receipt_crypto import sign_runtime, sign_scene_renderer_receipt


def _key_pair() -> tuple[bytes, bytes]:
    private = Ed25519PrivateKey.generate()
    return (
        private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
        private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo),
    )


class ProductionSceneFixtureTests(unittest.TestCase):
    def test_strict_production_fixture_binds_request_execution_and_response(self) -> None:
        executor_private, executor_public = _key_pair()
        renderer_private, renderer_public = _pem_keys()
        request = _request()
        request["renderer"]["registration_sha256"] = "sha256:" + "f" * 64
        request["renderer"]["image_digest"] = "renderer@sha256:" + "e" * 64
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
        request_sha = "sha256:" + hashlib.sha256(canonical_json(request) + b"\n").hexdigest()
        response = _response(request, status="passed")
        now = datetime.now(timezone.utc).isoformat()
        runtime = {
            "execution_id": request["execution_id"],
            "request_id": request["request_id"],
            "run_id": request["run_id"],
            "case_id": request["case_id"],
            "request_sha256": request_sha,
            "project_copy_files_sha256": "sha256:" + "4" * 64,
            "renderer_registration_sha256": request["renderer"]["registration_sha256"],
            "runtime_sha256": request["renderer"]["runtime_sha256"],
            "entrypoint": request["renderer"]["entrypoint"],
            "network_mode": "offline",
            "network_enforced": True,
            "network_instance_id": "offline-instance-1",
            "actual_dependencies": [{"path": request["renderer"]["entrypoint"], "sha256": request["renderer"]["runtime_sha256"], "role": "entrypoint"}],
            "outputs": [],
            "started_at": now,
            "ended_at": now,
        }
        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory:
            project_root = Path(project_directory)
            handoff_root = Path(handoff_directory)
            persisted = persist_renderer_request(project_root, request)
            self.assertEqual(persisted["request_sha256"], sha256_file(project_root / persisted["request_path"]))
            with patch.object(receipt_crypto, "PUBLIC_KEY_PEM", executor_public), patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", renderer_public), patch.dict(
                os.environ,
                {
                    "PIXSEMBLY_EXECUTOR_PRIVATE_KEY": executor_private.decode("ascii"),
                    "PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": renderer_private.decode("ascii"),
                },
                clear=False,
            ):
                execution_receipt = {
                    "schema_version": "1.0",
                    "source": "pixsembly-executor",
                    "runtime": runtime,
                    **sign_runtime(runtime),
                }
                response["execution_receipt"] = execution_receipt
                renderer_payload = {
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
                    "image_digest": request["renderer"]["image_digest"],
                    "browser_runtime": {
                        "browser_version": "chromium-test",
                        "driver_sha256": "sha256:" + "a" * 64,
                        "image_digest": "browser@sha256:" + "b" * 64,
                        "context_id": "context-test",
                    },
                    "asset_sha256s": [],
                    "font_sha256s": [],
                    "scene_payload_sha256": request["input"]["scene_payload_sha256"],
                    "renderer_payload_sha256": request["input"]["renderer_payload_sha256"],
                    "criteria_sha256": request["input"]["criteria_sha256"],
                    "complex_input_sha256": request["input"]["complex_input_sha256"],
                    "frontend_artifact_sha256": request["input"]["frontend_artifact_sha256"],
                    "renderer_registration_sha256": request["input"]["renderer_registration_sha256"],
                    "request_id": request["request_id"],
                    "request_sha256": request_sha,
                    "runtime_dependencies": [],
                    "issued_at": now,
                    "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
                    "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
                    "metrics": {"fps": 60, "frame_ms": 16, "draw_calls": 1, "max_texture_size": 4096, "texture_memory_mb": 1, "initial_ready_ms": 10},
                }
                response["receipt"] = {**renderer_payload, **sign_scene_renderer_receipt(renderer_payload, response=response)}
            response_path = handoff_root / "response.json"
            atomic_write_json(response_path, response)
            with patch.object(receipt_crypto, "PUBLIC_KEY_PEM", executor_public), patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", renderer_public):
                consumed = consume_renderer_response(project_root, request, response_path, production=True)
            self.assertTrue(consumed["production_verified"])


if __name__ == "__main__":
    unittest.main()
