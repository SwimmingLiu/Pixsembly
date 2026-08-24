import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from skills.pixsembly.scripts.pixsembly import receipt_crypto
from skills.pixsembly.scripts.pixsembly.contracts import atomic_write_json, sha256_file
from skills.pixsembly.scripts.pixsembly.receipt_crypto import sign_scene_renderer_receipt, verify_scene_renderer_receipt
from skills.pixsembly.scripts.pixsembly.renderer_bridge import consume_renderer_response, persist_renderer_request
from skills.pixsembly.scripts.pixsembly.scene_renderer import build_external_renderer_request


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


class WebGLRendererSampleTests(unittest.TestCase):
    def test_real_chromium_webgl_sample_reaches_response_validation(self) -> None:
        probe = subprocess.run(
            ["node", "-e", "require('playwright')"],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
        )
        if probe.returncode != 0:
            self.skipTest("Node Playwright is unavailable")
        repository = Path(__file__).resolve().parents[1]
        worker = repository / "tests/fixtures/scene_renderer_webgl_worker.mjs"
        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory:
            root = Path(project_directory)
            handoff = Path(handoff_directory)
            html = root / "scene.html"
            html.write_text(
                """<!doctype html><canvas id=scene width=320 height=240></canvas><script>
                const canvas = document.querySelector('#scene');
                const gl = canvas.getContext('webgl');
                if (!gl) throw new Error('WebGL unavailable');
                const vertex = gl.createShader(gl.VERTEX_SHADER);
                gl.shaderSource(vertex, 'attribute vec2 p; void main(){gl_Position=vec4(p,0.0,1.0);}');
                gl.compileShader(vertex);
                const fragment = gl.createShader(gl.FRAGMENT_SHADER);
                gl.shaderSource(fragment, 'void main(){gl_FragColor=vec4(0.15,0.55,0.95,1.0);}');
                gl.compileShader(fragment);
                const program = gl.createProgram(); gl.attachShader(program, vertex); gl.attachShader(program, fragment); gl.linkProgram(program); gl.useProgram(program);
                const buffer = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
                gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-0.8,-0.7,0.8,-0.7,0.0,0.8]), gl.STATIC_DRAW);
                const attributeLocation = gl.getAttribLocation(program, 'p'); gl.enableVertexAttribArray(attributeLocation); gl.vertexAttribPointer(attributeLocation, 2, gl.FLOAT, false, 0, 0);
                function draw(){ gl.viewport(0,0,canvas.width,canvas.height); gl.clearColor(0.04,0.06,0.12,1); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.TRIANGLES,0,3); }
                window.__SCENE__ = { state: 'idle', setState(value){ this.state = value; draw(); }, seek(value){ this.time = value; draw(); } };
                window.__SCENE_READY__ = true; draw();
                </script>""",
                encoding="utf-8",
            )
            scene = {
                "scene_id": "scene-webgl-sample",
                "render_mode": "webgl_3d",
                "coordinate_system": "world",
                "renderer": {
                    "type": "webgl_3d",
                    "renderer_id": "pixsembly-test-webgl-renderer",
                    "contract_version": "1.0",
                    "implementation": "external",
                    "version": "0.1.0",
                    "canvas_id": "scene-canvas",
                    "alpha": True,
                    "color_space": "srgb",
                    "antialias": True,
                    "context_loss": {"on_loss": "fallback", "on_restore": "reload", "max_restore_attempts": 1},
                    "entrypoint": "scene.html",
                    "runtime_sha256": sha256_file(html),
                    "runtime_dependencies": [],
                    "service_instance_id": "test-webgl-service",
                    "protocol_version": "1.0",
                    "request_schema": "scene-render-request.schema.json",
                    "response_schema": "scene-render-response.schema.json",
                    "transport": "stdio_jsonl",
                    "timeout_ms": 30000,
                    "cancellation": "request_cancel",
                    "isolation": "browser_context",
                    "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
                    "capabilities": {"asset_types": ["static_image"], "fixed_clock": True, "fallback": True, "dom_mirror": True, "metrics": True},
                    "metrics": ["fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"],
                },
            }
            payload = {
                "scene": scene,
                "entities": [],
                "timelines": [],
                "assets": {},
                "page_id": "webgl-sample",
                "scene_input_sha256": "sha256:" + "a" * 64,
                "scene_payload_sha256": "sha256:" + "b" * 64,
                "renderer_payload_sha256": "sha256:" + "c" * 64,
            }
            request = build_external_renderer_request(
                payload,
                project_id="project-1",
                revision=1,
                execution_id="exec-webgl-sample",
                run_id="run-webgl-sample",
                case_id="case-webgl-sample",
                sample_points=[{"sample_point": "start", "at_ms": 0}],
            )
            persisted = persist_renderer_request(root, request)
            request_path = root / persisted["request_path"]
            worker_result = subprocess.run(
                ["node", str(worker), str(request_path), str(handoff), str(root)],
                cwd=repository,
                capture_output=True,
                text=True,
                timeout=45,
            )
            if worker_result.returncode != 0 and "Executable doesn't exist" in worker_result.stderr:
                self.skipTest(worker_result.stderr.strip())
            self.assertEqual(worker_result.returncode, 0, worker_result.stderr + "\nstdout=" + worker_result.stdout)
            response = json.loads(worker_result.stdout)
            self.assertEqual(response["status"], "passed")
            now = datetime.now(timezone.utc)
            receipt_payload = {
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
                "issued_at": now.isoformat(),
                "expires_at": (now + timedelta(minutes=10)).isoformat(),
                "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
                "metrics": {"fps": 60, "frame_ms": 16.7, "draw_calls": 1, "max_texture_size": 4096, "texture_memory_mb": 2, "initial_ready_ms": 120},
            }
            private_pem, public_pem = _pem_keys()
            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
                clear=False,
            ):
                receipt = {**receipt_payload, **sign_scene_renderer_receipt(receipt_payload, response=response)}
                verify_scene_renderer_receipt(receipt)
            response["receipt"] = receipt
            response_path = handoff / f"{request['request_id']}.json"
            atomic_write_json(response_path, response)
            consumed = consume_renderer_response(root, request, response_path, production=False)
            self.assertEqual(consumed["status"], "passed")
            self.assertFalse(consumed["production_verified"])
            outputs = response.get("outputs", [])
            self.assertEqual(len(outputs), 1)
            self.assertTrue((handoff / outputs[0]["path"]).read_bytes().startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
