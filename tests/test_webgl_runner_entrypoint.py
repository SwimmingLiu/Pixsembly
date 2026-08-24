import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from unittest.mock import patch

from skills.pixsembly.scripts.pixsembly import receipt_crypto
from skills.pixsembly.scripts.pixsembly.receipt_crypto import verify_scene_renderer_receipt


class WebGLRunnerEntrypointTests(unittest.TestCase):
    def test_runner_startup_failure_writes_a_structured_handoff_response(self) -> None:
        repository = Path(__file__).resolve().parents[1]
        runner = repository / "skills/pixsembly/runner/webgl-runner.mjs"
        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory:
            root = Path(project_directory)
            request = {
                "request_id": "scene-request-runner-startup-failure",
                "project_id": "project-1",
                "revision": 1,
                "execution_id": "exec-runner-startup-failure",
                "run_id": "run-runner-startup-failure",
                "case_id": "case-runner-startup-failure",
                "scene_id": "scene-runner-startup-failure",
            }
            request_path = root / "request.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            missing_registration = root / "missing-registration.json"
            result = subprocess.run(
                [
                    "node",
                    str(runner),
                    "--request",
                    str(request_path),
                    "--project-copy",
                    str(root),
                    "--handoff",
                    str(handoff_directory),
                    "--registration",
                    str(missing_registration),
                ],
                cwd=repository,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)
            response_path = Path(handoff_directory) / f"{request['request_id']}.json"
            response = json.loads(response_path.read_text(encoding="utf-8"))
            self.assertEqual(response["status"], "runtime_unavailable")
            self.assertEqual(response["request_id"], request["request_id"])
            self.assertEqual(response["actions"][0]["status"], "failed")
            self.assertEqual(response["error"]["stage"], "executor")

    def test_runner_rejects_a_page_that_only_self_reports_webgl_ready(self) -> None:
        probe = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("Node Playwright is unavailable")
        repository = Path(__file__).resolve().parents[1]
        runner = repository / "skills/pixsembly/runner/webgl-runner.mjs"
        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory:
            root = Path(project_directory)
            html = root / "scene.html"
            html.write_text(
                "<!doctype html><canvas></canvas><script>window.__SCENE_READY__=true; window.__SCENE__={state:'ready',teardown(){}};</script>",
                encoding="utf-8",
            )
            digest = "sha256:" + hashlib.sha256(html.read_bytes()).hexdigest()
            request = {
                "request_id": "scene-request-runner-no-webgl",
                "project_id": "project-1",
                "revision": 1,
                "execution_id": "exec-runner-no-webgl",
                "run_id": "run-runner-no-webgl",
                "case_id": "case-runner-no-webgl",
                "scene_id": "scene-runner-no-webgl",
                "input": {"scene": {"render_mode": "webgl_3d"}},
                "renderer": {"registration_id": "registration-runner-no-webgl", "renderer_id": "renderer-runner-no-webgl", "version": "0.1.0", "entrypoint": "scene.html", "runtime_sha256": digest, "runtime_dependencies": []},
                "actions": [{"sequence": 0, "action": "prepare"}, {"sequence": 1, "action": "load"}, {"sequence": 2, "action": "ready"}, {"sequence": 3, "action": "teardown"}],
            }
            request_path = root / "request.json"
            registration_path = root / "registration.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            registration_path.write_text(json.dumps({**request["renderer"], "source": "test", "dependencies": []}), encoding="utf-8")
            result = subprocess.run(
                ["node", str(runner), "--request", str(request_path), "--project-copy", str(root), "--handoff", str(handoff_directory), "--registration", str(registration_path), "--test-only"],
                cwd=repository,
                capture_output=True,
                text=True,
                timeout=45,
            )
            if result.returncode != 0 and "Executable doesn't exist" in result.stderr:
                self.skipTest(result.stderr.strip())
            self.assertEqual(result.returncode, 0, result.stderr)
            response = json.loads((Path(handoff_directory) / f"{request['request_id']}.json").read_text(encoding="utf-8"))
            self.assertNotEqual(response["status"], "passed")

    def test_runner_without_a_signing_key_writes_runtime_unavailable(self) -> None:
        probe = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("Node Playwright is unavailable")
        repository = Path(__file__).resolve().parents[1]
        runner = repository / "skills/pixsembly/runner/webgl-runner.mjs"
        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory:
            root = Path(project_directory)
            handoff = Path(handoff_directory)
            html = root / "scene.html"
            html.write_text(
                "<!doctype html><canvas></canvas><script>window.__SCENE_READY__=true; window.__SCENE__={state:'ready',teardown(){}};</script>",
                encoding="utf-8",
            )
            digest = "sha256:" + hashlib.sha256(html.read_bytes()).hexdigest()
            request_id = "scene-request-runner-entry"
            request = {
                "request_id": request_id,
                "project_id": "project-1",
                "revision": 1,
                "execution_id": "exec-runner-entry",
                "run_id": "run-runner-entry",
                "case_id": "case-runner-entry",
                "scene_id": "scene-runner-entry",
                "input": {"environment": {"viewport": {"width": 320, "height": 240}, "dpr": 1}},
                "renderer": {
                    "registration_id": "registration-runner-entry",
                    "renderer_id": "renderer-runner-entry",
                    "version": "0.1.0",
                    "entrypoint": "scene.html",
                    "runtime_sha256": digest,
                    "runtime_dependencies": [],
                },
                "actions": [
                    {"sequence": 0, "action": "prepare"},
                    {"sequence": 1, "action": "load"},
                    {"sequence": 2, "action": "ready"},
                    {"sequence": 3, "action": "teardown"},
                ],
            }
            request_path = root / "request.json"
            registration_path = root / "registration.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            registration_path.write_text(json.dumps({**request["renderer"], "source": "test", "dependencies": []}), encoding="utf-8")
            result = subprocess.run(
                ["node", str(runner), "--request", str(request_path), "--project-copy", str(root), "--handoff", str(handoff), "--registration", str(registration_path), "--test-only"],
                cwd=repository,
                capture_output=True,
                text=True,
                timeout=45,
            )
            if result.returncode != 0 and "Executable doesn't exist" in result.stderr:
                self.skipTest(result.stderr.strip())
            self.assertEqual(result.returncode, 0, result.stderr)
            response = json.loads((handoff / f"{request_id}.json").read_text(encoding="utf-8"))
            self.assertEqual(response["status"], "runtime_unavailable")
            self.assertNotIn("receipt", response)

    def test_runner_signed_response_binds_to_python_receipt_verifier(self) -> None:
        probe = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("Node Playwright is unavailable")
        repository = Path(__file__).resolve().parents[1]
        runner = repository / "skills/pixsembly/runner/webgl-runner.mjs"
        private = Ed25519PrivateKey.generate()
        private_pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        public_pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory:
            root = Path(project_directory)
            handoff = Path(handoff_directory)
            html = root / "scene.html"
            html.write_text(
                """<!doctype html><canvas width=32 height=32></canvas><script>
                const canvas = document.querySelector('canvas');
                const gl = canvas.getContext('webgl');
                try {
                  const shader = (type, source) => { const value = gl.createShader(type); gl.shaderSource(value, source); gl.compileShader(value); return value; };
                  const program = gl.createProgram();
                  gl.attachShader(program, shader(gl.VERTEX_SHADER, 'attribute vec2 p; void main(){gl_Position=vec4(p,0.0,1.0);}'));
                  gl.attachShader(program, shader(gl.FRAGMENT_SHADER, 'void main(){gl_FragColor=vec4(1.0,0.0,0.0,1.0);}'));
                  gl.linkProgram(program); gl.useProgram(program);
                  const buffer = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
                  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, 0,1]), gl.STATIC_DRAW);
                  const location = gl.getAttribLocation(program, 'p'); gl.enableVertexAttribArray(location); gl.vertexAttribPointer(location, 2, gl.FLOAT, false, 0, 0); gl.drawArrays(gl.TRIANGLES, 0, 3);
                } finally { window.__SCENE_READY__=true; window.__SCENE__={state:'ready',teardown(){}}; }
                </script>""",
                encoding="utf-8",
            )
            digest = "sha256:" + hashlib.sha256(html.read_bytes()).hexdigest()
            request = {
                "request_id": "scene-request-runner-signed", "project_id": "project-1", "revision": 1,
                "execution_id": "exec-runner-signed", "run_id": "run-runner-signed", "case_id": "case-runner-signed", "scene_id": "scene-runner-signed",
                "input": {"scene_input_sha256": "sha256:" + "1" * 64, "scene_payload_sha256": "sha256:" + "2" * 64, "renderer_payload_sha256": "sha256:" + "3" * 64, "environment": {"viewport": {"width": 320, "height": 240}, "dpr": 1}, "performance": {"required": True, "warmup_ms": 500, "sample_window_ms": 1000, "metric_sample_window_ms": 1000, "min_sample_count": 30}},
                "renderer": {"registration_id": "registration-runner-signed", "renderer_id": "renderer-runner-signed", "version": "0.1.0", "service_instance_id": "runner-service", "entrypoint": "scene.html", "runtime_sha256": digest, "runtime_dependencies": []},
                "actions": [{"sequence": 0, "action": "prepare"}, {"sequence": 1, "action": "load"}, {"sequence": 2, "action": "ready"}, {"sequence": 3, "action": "teardown"}],
            }
            request_path = root / "request.json"
            registration_path = root / "registration.json"
            request_path.write_text(json.dumps(request, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
            registration_path.write_text(json.dumps({**request["renderer"], "source": "test", "dependencies": []}), encoding="utf-8")
            result = subprocess.run(
                ["node", str(runner), "--request", str(request_path), "--project-copy", str(root), "--handoff", str(handoff), "--registration", str(registration_path), "--test-only"],
                cwd=repository,
                env={**__import__("os").environ, "PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
                capture_output=True,
                text=True,
                timeout=45,
            )
            if result.returncode != 0 and "Executable doesn't exist" in result.stderr:
                self.skipTest(result.stderr.strip())
            self.assertEqual(result.returncode, 0, result.stderr)
            response = json.loads((handoff / f"{request['request_id']}.json").read_text(encoding="utf-8"))
            self.assertEqual(response["status"], "passed")
            self.assertIn("performance", response["receipt"])
            self.assertGreaterEqual(response["receipt"]["performance"]["sample_count"], 30)
            self.assertEqual(response["receipt"]["performance"]["measurement_source"], "scene-renderer/renderer-runner-signed")
            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem):
                verify_scene_renderer_receipt(
                    response["receipt"],
                    expected={
                        "project_id": request["project_id"], "revision": request["revision"], "execution_id": request["execution_id"], "run_id": request["run_id"], "case_id": request["case_id"], "scene_id": request["scene_id"], "renderer_id": request["renderer"]["renderer_id"], "renderer_version": request["renderer"]["version"], "service_instance_id": request["renderer"]["service_instance_id"], "scene_input_sha256": request["input"]["scene_input_sha256"], "scene_payload_sha256": request["input"]["scene_payload_sha256"], "renderer_payload_sha256": request["input"]["renderer_payload_sha256"],
                    },
                    response=response,
                )


if __name__ == "__main__":
    unittest.main()
