import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from skills.pixsembly.scripts.pixsembly.renderer_admission import evaluate_renderer_admission
from skills.pixsembly.scripts.pixsembly import main as pixsembly_main
from skills.pixsembly.scripts.pixsembly import receipt_crypto
from skills.pixsembly.scripts.pixsembly.contracts import atomic_write_json, canonical_json
from skills.pixsembly.scripts.pixsembly.evidence_package import assemble_evidence_package, build_evidence_package_checksums
from skills.pixsembly.scripts.pixsembly.renderer_bridge import attach_execution_receipt
from skills.pixsembly.scripts.pixsembly.receipt_crypto import (
    sign_browser_evidence_binding,
    sign_browser_gpu_capabilities,
    sign_browser_session,
    sign_runtime,
    sign_scene_renderer_registration,
    scene_renderer_response_binding,
)


class PreReleaseEvidencePackageTests(unittest.TestCase):
    def _records(self) -> tuple[dict, dict, dict, dict, dict]:
        request = {
            "request_id": "scene-request-pre-release",
            "execution_id": "exec-pre-release",
            "run_id": "run-pre-release",
            "case_id": "case-pre-release",
            "scene_id": "scene-pre-release",
            "renderer": {"entrypoint": "scene.html", "runtime_sha256": "sha256:" + "a" * 64, "runtime_dependencies": [], "registration_sha256": "sha256:" + "b" * 64},
        }
        registration = {"source": "test", "registration_id": "registration-pre-release", "renderer_id": "renderer", "version": "1", "entrypoint": "scene.html", "runtime_sha256": request["renderer"]["runtime_sha256"], "dependencies": []}
        response = {"request_id": request["request_id"], "status": "failed"}
        execution = {"runtime": {"actual_dependencies": []}}
        build_manifest = {"schema_version": "1.0", "kind": "build_artifact_manifest", "project_id": "project-1", "page_id": "home", "files": []}
        return request, registration, response, execution, build_manifest

    def test_admission_reads_package_before_using_records(self) -> None:
        request, registration, response, execution, build_manifest = self._records()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, value in {
                "request.json": request,
                "registration.json": registration,
                "renderer-response.json": response,
                "execution-receipt.json": execution,
                "build-artifact-manifest.json": build_manifest,
                "browser-resources.json": [],
                "browser-session-receipt.json": {},
                "gpu-capabilities.json": {},
                "renderer-resources.json": [],
            }.items():
                (root / name).write_text(json.dumps(value), encoding="utf-8")
            build_evidence_package_checksums(root, execution_id=request["execution_id"], run_id=request["run_id"])
            report = evaluate_renderer_admission(
                request=request,
                registration=registration,
                response=response,
                execution_receipt=execution,
                build_manifest=build_manifest,
                build_root=root,
                browser_resources=[],
                allowed_origins=["http://127.0.0.1:4173"],
                browser_session_receipt=None,
                gpu_capabilities=None,
                evidence_root=root,
            )
        self.assertTrue(report["checks"]["evidence_package"].startswith("failed:"))
        self.assertFalse(report["production_eligible"])

    def test_complete_test_source_package_recomputes_but_cannot_be_production(self) -> None:
        probe = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("Node Playwright is unavailable")
        repository = Path(__file__).resolve().parents[1]
        runner = repository / "skills/pixsembly/runner/webgl-runner.mjs"

        def pem_keys() -> tuple[bytes, bytes]:
            private = Ed25519PrivateKey.generate()
            return (
                private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
                private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo),
            )

        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory, tempfile.TemporaryDirectory() as package_directory:
            root = Path(project_directory)
            handoff = Path(handoff_directory)
            package_root = Path(package_directory)
            html = root / "scene.html"
            html.write_text(
                """<!doctype html><canvas id=scene width=320 height=240></canvas><script>
                const canvas = document.querySelector('#scene');
                const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
                try {
                  const shader = (type, source) => { const value = gl.createShader(type); gl.shaderSource(value, source); gl.compileShader(value); return value; };
                  const program = gl.createProgram();
                  gl.attachShader(program, shader(gl.VERTEX_SHADER, 'attribute vec2 p; void main(){gl_Position=vec4(p,0.0,1.0);}'));
                  gl.attachShader(program, shader(gl.FRAGMENT_SHADER, 'void main(){gl_FragColor=vec4(0.1,0.2,0.3,1.0);}'));
                  gl.linkProgram(program); gl.useProgram(program);
                  const buffer = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
                  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, 0,1]), gl.STATIC_DRAW);
                  const location = gl.getAttribLocation(program, 'p'); gl.enableVertexAttribArray(location); gl.vertexAttribPointer(location, 2, gl.FLOAT, false, 0, 0); gl.drawArrays(gl.TRIANGLES, 0, 3);
                } finally {
                  window.__SCENE__ = { state: 'ready', getState(){ return this.state; }, seek(value){ this.time = value; }, teardown(){} };
                  window.__SCENE_READY__ = Boolean(gl);
                }
                </script>""",
                encoding="utf-8",
            )
            runtime_sha256 = "sha256:" + hashlib.sha256(html.read_bytes()).hexdigest()
            now = datetime.now(timezone.utc)
            registry_private, registry_public = pem_keys()
            renderer_private, renderer_public = pem_keys()
            executor_private, executor_public = pem_keys()
            browser_private, browser_public = pem_keys()
            base_registration = {
                "schema_version": "1.0",
                "registration_id": "registration-pre-release-complete",
                "renderer_id": "renderer-pre-release-complete",
                "version": "0.1.0",
                "entrypoint": "scene.html",
                "runtime_sha256": runtime_sha256,
                "dependencies": [],
                "transport": "stdio_jsonl",
                "isolation": "browser_context",
                "public_key_id": receipt_crypto.SCENE_RENDERER_KEY_ID,
                "service_instance_id": "renderer-service-test",
                "image_digest": "renderer@sha256:" + "d" * 64,
                "network_mode": "offline",
                "issued_at": now.isoformat(),
                "expires_at": (now + timedelta(minutes=10)).isoformat(),
                "test_only": True,
            }
            with patch.object(receipt_crypto, "SCENE_RENDERER_REGISTRATION_PUBLIC_KEY_PEM", registry_public), patch.dict(
                os.environ,
                {"PIXSEMBLY_SCENE_RENDERER_REGISTRY_PRIVATE_KEY": registry_private.decode("ascii")},
                clear=False,
            ):
                registration = {**base_registration, **sign_scene_renderer_registration(base_registration)}
            registration_path = root / "registration.json"
            atomic_write_json(registration_path, registration)
            registration_sha256 = "sha256:" + hashlib.sha256(registration_path.read_bytes()).hexdigest()
            request = {
                "schema_version": "1.0",
                "protocol_version": "1.0",
                "request_id": "scene-request-pre-release-complete",
                "project_id": "project-pre-release",
                "revision": 1,
                "execution_id": "exec-pre-release-complete",
                "run_id": "run-pre-release-complete",
                "attempt": 1,
                "case_id": "case-pre-release-complete",
                "scene_id": "scene-pre-release-complete",
                "renderer": {
                    "renderer_id": registration["renderer_id"],
                    "version": registration["version"],
                    "service_instance_id": registration["service_instance_id"],
                    "registration_id": registration["registration_id"],
                    "registration_sha256": registration_sha256,
                    "entrypoint": "scene.html",
                    "runtime_sha256": runtime_sha256,
                    "image_digest": registration["image_digest"],
                    "runtime_dependencies": [],
                },
                "input": {
                    "scene": {"render_mode": "webgl_3d"},
                    "scene_input_sha256": "sha256:" + "1" * 64,
                    "scene_payload_sha256": "sha256:" + "2" * 64,
                    "renderer_payload_sha256": "sha256:" + "3" * 64,
                    "environment": {"viewport": {"width": 320, "height": 240}, "dpr": 1},
                    "scene_steps": [],
                },
                "actions": [
                    {"sequence": 0, "action": "prepare"},
                    {"sequence": 1, "action": "load"},
                    {"sequence": 2, "action": "ready"},
                    {"sequence": 3, "action": "state"},
                    {"sequence": 4, "action": "seek", "at_ms": 0, "sample_point": "start", "parameters": {"at_ms": 0}},
                    {"sequence": 5, "action": "capture", "sample_point": "start", "parameters": {"output_path": "captures/scene.png"}},
                    {"sequence": 6, "action": "teardown"},
                ],
                "output_contract": {"allowed_files": [{"path": "captures/scene.png", "role": "capture", "sha256_mode": "generated"}], "require_signature": True},
                "timeout_ms": 30000,
                "cancellation": {"mode": "request_cancel", "grace_ms": 1000},
                "network_policy": {"mode": "offline", "policy_receipt_required": False},
            }
            request_path = root / "request.json"
            atomic_write_json(request_path, request)
            runner_result = subprocess.run(
                ["node", str(runner), "--request", str(request_path), "--project-copy", str(root), "--handoff", str(handoff), "--registration", str(registration_path), "--test-only"],
                cwd=repository,
                env={**os.environ, "PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": renderer_private.decode("ascii")},
                capture_output=True,
                text=True,
                timeout=45,
            )
            if runner_result.returncode != 0 and "Executable doesn't exist" in runner_result.stderr:
                self.skipTest(runner_result.stderr.strip())
            self.assertEqual(runner_result.returncode, 0, runner_result.stderr)
            response_path = handoff / f"{request['request_id']}.json"
            response = json.loads(response_path.read_text(encoding="utf-8"))
            self.assertEqual(response["status"], "passed")
            response_receipt = response["receipt"]
            resources = response_receipt["resource_log"]
            origin = urlsplit(resources[0]["url"]).scheme + "://" + urlsplit(resources[0]["url"]).netloc
            output = response["outputs"][0]
            output_source = handoff / output["path"]
            project_manifest = {"scene.html": runtime_sha256}
            project_copy_files_sha256 = "sha256:" + hashlib.sha256(canonical_json(project_manifest)).hexdigest()
            response_binding = scene_renderer_response_binding(response)
            execution_runtime = {
                "execution_id": request["execution_id"],
                "request_id": request["request_id"],
                "run_id": request["run_id"],
                "case_id": request["case_id"],
                "request_sha256": "sha256:" + hashlib.sha256(canonical_json(request) + b"\n").hexdigest(),
                "project_copy_files_sha256": project_copy_files_sha256,
                "renderer_registration_sha256": registration_sha256,
                "runtime_sha256": runtime_sha256,
                "entrypoint": "scene.html",
                "network_mode": "offline",
                "network_enforced": True,
                "network_instance_id": "offline-test",
                "actual_dependencies": [{"path": "scene.html", "sha256": runtime_sha256, "role": "entrypoint", "size": html.stat().st_size, "mode": html.stat().st_mode & 0o7777}],
                "renderer_response_sha256": response_binding["response_payload_sha256"],
                "renderer_action_observation_sha256s": response_binding["action_observation_sha256s"],
                "renderer_output_manifest_sha256": response_binding["output_manifest_sha256"],
                "outputs": [{"path": output["path"], "size": output["size"], "sha256": output["sha256"], "role": "capture", "source_action_sequence": output["source_action_sequence"]}],
                "started_at": now.isoformat(),
                "ended_at": (now + timedelta(seconds=1)).isoformat(),
            }
            with patch.object(receipt_crypto, "PUBLIC_KEY_PEM", executor_public), patch.dict(
                os.environ,
                {"PIXSEMBLY_EXECUTOR_PRIVATE_KEY": executor_private.decode("ascii")},
                clear=False,
            ):
                execution_receipt = {"schema_version": "1.0", "source": "pixsembly-executor", "runtime": execution_runtime, "test_only": True, **sign_runtime(execution_runtime)}
            # The independent executor attaches its signed record after the
            # renderer response is signed. The renderer response digest
            # deliberately excludes this field, so the two signatures form a
            # chain without a circular dependency.
            with patch.object(receipt_crypto, "PUBLIC_KEY_PEM", executor_public):
                attach_execution_receipt(response_path, execution_receipt)
            response = json.loads(response_path.read_text(encoding="utf-8"))
            self.assertEqual(
                response_binding,
                scene_renderer_response_binding(response),
            )
            build_body = {
                "schema_version": "1.0",
                "kind": "build_artifact_manifest",
                "project_id": request["project_id"],
                "revision": request["revision"],
                "page_id": "scene",
                "files": [{"url": "/scene.html", "path": "scene.html", "source": "build", "origin": "page", "role": "asset", "size": html.stat().st_size, "sha256": runtime_sha256, "page_ids": ["scene"]}],
            }
            build_manifest = {**build_body, "manifest_sha256": "sha256:" + hashlib.sha256(canonical_json(build_body)).hexdigest()}
            gpu = {
                "source": "playwright-container",
                "request_id": request["request_id"],
                "execution_id": request["execution_id"],
                "run_id": request["run_id"],
                "case_id": request["case_id"],
                "session_id": "browser-session-test",
                "browser_version": "chromium-test",
                "driver_sha256": "sha256:" + "a" * 64,
                "image_digest": "browser@sha256:" + "b" * 64,
                "webgl": "webgl2" if any(item.get("details", {}).get("webgl_version") == "webgl2" for item in response["actions"] if isinstance(item, dict)) else "webgl1",
                "context_id": "context-test",
                "max_texture_size": 4096,
                "test_only": True,
            }
            with patch.object(receipt_crypto, "BROWSER_SESSION_PUBLIC_KEY_PEM", browser_public), patch.dict(
                os.environ,
                {"PIXSEMBLY_BROWSER_SESSION_PRIVATE_KEY": browser_private.decode("ascii")},
                clear=False,
            ):
                gpu = {**gpu, **sign_browser_gpu_capabilities(gpu)}
                browser_resources_sha256 = "sha256:" + hashlib.sha256(canonical_json(resources)).hexdigest()
                browser_session = {
                    "source": "playwright-container",
                    "execution_id": request["execution_id"],
                    "action_spec_sha256": "sha256:" + "4" * 64,
                    "run_id": request["run_id"],
                    "session_id": gpu["session_id"],
                    "case_id": request["case_id"],
                    "browser_version": gpu["browser_version"],
                    "driver_sha256": gpu["driver_sha256"],
                    "image_digest": gpu["image_digest"],
                    "project_copy_files_sha256": project_copy_files_sha256,
                    "browser_resources_sha256": browser_resources_sha256,
                    "network_instance_id": "offline-test",
                    "test_only": True,
                    "evidence": [{"path": "browser-evidence/result.json", "sha256": "sha256:" + "c" * 64}],
                }
                browser_session.update(sign_browser_session(browser_session))
                browser_evidence_source = root / "browser-evidence-result.json"
                browser_evidence_source.write_text("{}", encoding="utf-8")
                browser_evidence_sha256 = "sha256:" + hashlib.sha256(browser_evidence_source.read_bytes()).hexdigest()
                browser_session["evidence"] = [{"path": "browser-evidence/result.json", "sha256": browser_evidence_sha256}]
                browser_session["evidence_binding"] = {
                    "case_id": request["case_id"],
                    "project_copy_files_sha256": project_copy_files_sha256,
                    "result_sha256": browser_evidence_sha256,
                    "evidence": [{"path": "browser-evidence/result.json", "sha256": browser_evidence_sha256}],
                }
                browser_session["evidence_binding"].update(sign_browser_evidence_binding(browser_session))
                browser_session["receipt_sha256"] = "sha256:" + hashlib.sha256(canonical_json(browser_session)).hexdigest()
            package_files = {
                "request.json": request_path,
                "registration.json": registration_path,
                "renderer-response.json": response_path,
                "execution-receipt.json": root / "execution-receipt.json",
                "build-artifact-manifest.json": root / "build-artifact-manifest.json",
                "browser-resources.json": root / "browser-resources.json",
                "browser-session-receipt.json": root / "browser-session-receipt.json",
                "gpu-capabilities.json": root / "gpu-capabilities.json",
                "renderer-resources.json": root / "renderer-resources.json",
                "browser-evidence/result.json": browser_evidence_source,
                f"outputs/{output['path']}": output_source,
            }
            for path, value in {
                "execution-receipt.json": execution_receipt,
                "build-artifact-manifest.json": build_manifest,
                "browser-resources.json": resources,
                "browser-session-receipt.json": browser_session,
                "gpu-capabilities.json": gpu,
                "renderer-resources.json": resources,
            }.items():
                source = root / path
                atomic_write_json(source, value)
            checksums = assemble_evidence_package(package_root, package_files, execution_id=request["execution_id"], run_id=request["run_id"])
            with patch.object(receipt_crypto, "SCENE_RENDERER_REGISTRATION_PUBLIC_KEY_PEM", registry_public), patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", renderer_public), patch.object(receipt_crypto, "PUBLIC_KEY_PEM", executor_public), patch.object(receipt_crypto, "BROWSER_SESSION_PUBLIC_KEY_PEM", browser_public):
                report = evaluate_renderer_admission(
                    request=request,
                    registration=registration,
                    response=response,
                    execution_receipt=execution_receipt,
                    build_manifest=build_manifest,
                    build_root=root,
                    runtime_root=root,
                    browser_resources=resources,
                    allowed_origins=[origin],
                    browser_session_receipt=browser_session,
                    gpu_capabilities=gpu,
                    test_only=True,
                    evidence_root=package_root,
                )
            self.assertEqual(report["admission_status"], "runtime_unavailable")
            self.assertFalse(report["production_eligible"])
            self.assertEqual(report["checks"]["evidence_package"], "passed")
            self.assertEqual(report["checks"]["response"], "passed")
            with patch.object(receipt_crypto, "SCENE_RENDERER_REGISTRATION_PUBLIC_KEY_PEM", registry_public), patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", renderer_public), patch.object(receipt_crypto, "PUBLIC_KEY_PEM", executor_public), patch.object(receipt_crypto, "BROWSER_SESSION_PUBLIC_KEY_PEM", browser_public):
                with redirect_stdout(StringIO()):
                    cli_status = pixsembly_main([
                        "renderer-admission",
                        "--project-root", str(root),
                        "--request", str(package_root / "request.json"),
                        "--registration", str(package_root / "registration.json"),
                        "--response", str(package_root / "renderer-response.json"),
                        "--execution-receipt", str(package_root / "execution-receipt.json"),
                        "--build-manifest", str(package_root / "build-artifact-manifest.json"),
                        "--browser-resources", str(package_root / "browser-resources.json"),
                        "--browser-session-receipt", str(package_root / "browser-session-receipt.json"),
                        "--gpu-capabilities", str(package_root / "gpu-capabilities.json"),
                        "--evidence-root", str(package_root),
                        "--runtime-root", str(root),
                        "--allowed-origin", origin,
                        "--test-only",
                        "--report-path", ".pixsembly/verification/admission/case-pre-release-complete.json",
                    ])
            self.assertEqual(cli_status, 0)
            self.assertTrue((root / ".pixsembly/verification/admission/case-pre-release-complete.json").is_file())
            from skills.pixsembly.scripts.pixsembly.delivery import _verify_renderer_admission_record
            from skills.pixsembly.scripts.pixsembly.delivery import DeliveryError
            with patch.object(receipt_crypto, "SCENE_RENDERER_REGISTRATION_PUBLIC_KEY_PEM", registry_public), patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", renderer_public), patch.object(receipt_crypto, "PUBLIC_KEY_PEM", executor_public), patch.object(receipt_crypto, "BROWSER_SESSION_PUBLIC_KEY_PEM", browser_public):
                admission_record = _verify_renderer_admission_record(
                    root,
                    {"case_id": request["case_id"], "execution_id": request["execution_id"], "run_id": request["run_id"], "project_copy": ".", "renderer_response": {"status": "passed"}},
                    {"case_id": request["case_id"], "scene_id": request["scene_id"]},
                )
            self.assertEqual(admission_record["admission_status"], "runtime_unavailable")
            admission_path = root / ".pixsembly/verification/admission/case-pre-release-complete.json"
            hand_edited_report = json.loads(admission_path.read_text(encoding="utf-8"))
            hand_edited_report["production_eligible"] = True
            atomic_write_json(admission_path, hand_edited_report)
            with self.assertRaises(DeliveryError):
                _verify_renderer_admission_record(
                    root,
                    {"case_id": request["case_id"], "execution_id": request["execution_id"], "run_id": request["run_id"], "project_copy": ".", "renderer_response": {"status": "passed"}},
                    {"case_id": request["case_id"], "scene_id": request["scene_id"]},
                )
            tampered = json.loads(response_path.read_text(encoding="utf-8"))
            tampered["actions"][0]["observation"]["state"] = "tampered"
            atomic_write_json(response_path, tampered)
            with patch.object(receipt_crypto, "SCENE_RENDERER_REGISTRATION_PUBLIC_KEY_PEM", registry_public), patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", renderer_public), patch.object(receipt_crypto, "PUBLIC_KEY_PEM", executor_public), patch.object(receipt_crypto, "BROWSER_SESSION_PUBLIC_KEY_PEM", browser_public):
                tampered_report = evaluate_renderer_admission(
                    request=request,
                    registration=registration,
                    response=tampered,
                    execution_receipt=execution_receipt,
                    build_manifest=build_manifest,
                    build_root=root,
                    runtime_root=root,
                    browser_resources=resources,
                    allowed_origins=[origin],
                    browser_session_receipt=browser_session,
                    gpu_capabilities=gpu,
                    test_only=True,
                    evidence_root=package_root,
                )
            self.assertNotEqual(tampered_report["checks"]["evidence_package"], "passed")


if __name__ == "__main__":
    unittest.main()
