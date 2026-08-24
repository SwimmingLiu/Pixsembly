import json
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_renderer_bridge import _request as bridge_request
from tests.test_renderer_bridge import _response as bridge_response
from tests.test_renderer_bridge import _observation
from tests.test_renderer_bridge import _signed_receipt
from skills.pixsembly.scripts.pixsembly import receipt_crypto
from skills.pixsembly.scripts.pixsembly.contracts import atomic_write_json, sha256_file
from skills.pixsembly.scripts.pixsembly.delivery import _verify_scene_renderer_binding
from skills.pixsembly.scripts.pixsembly.renderer_bridge import consume_renderer_response, persist_renderer_request
from skills.pixsembly.scripts.pixsembly.scene_renderer import build_external_renderer_request
from skills.pixsembly.scripts.pixsembly.verification import latest_case_results
from skills.pixsembly.scripts.pixsembly.workflow import (
    WorkflowError,
    _authorized_page_server,
    _copy_renderer_evidence,
    _command_quality_statuses,
    _quality_statuses,
    _renderer_response_file,
    _run_external_renderer_case,
    _stale_previous_results,
    run_verification_cases,
    publish_frontend,
)
from skills.pixsembly.scripts.pixsembly.frontend import scene_data_sha256


class WorkflowEvidenceTests(unittest.TestCase):
    def test_external_renderer_is_bound_to_the_browser_case(self) -> None:
        payload = {
            "page_id": "scene-page",
            "scene": {
                "scene_id": "scene-home",
                "render_mode": "webgl_3d",
                "renderer": {
                    "type": "webgl_3d",
                    "contract_version": "1.0",
                    "implementation": "external",
                    "renderer_id": "renderer-1",
                    "version": "1.0.0",
                    "service_instance_id": "renderer-service-1",
                    "entrypoint": "renderers/scene.js",
                    "runtime_sha256": "sha256:" + "a" * 64,
                    "runtime_dependencies": [],
                    "canvas_id": "scene-canvas",
                    "alpha": True,
                    "color_space": "srgb",
                    "antialias": True,
                    "context_loss": {"on_loss": "fallback", "on_restore": "reload", "max_restore_attempts": 1},
                    "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
                    "capabilities": {"asset_types": ["static_image"], "fixed_clock": True, "fallback": True, "dom_mirror": True, "metrics": True},
                    "metrics": ["fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"],
                    "protocol_version": "1.0",
                    "request_schema": "scene-render-request.schema.json",
                    "response_schema": "scene-render-response.schema.json",
                    "transport": "stdio_jsonl",
                    "timeout_ms": 1000,
                    "cancellation": "signal",
                    "isolation": "isolated_executor",
                },
            },
            "entities": [],
            "timelines": [],
            "assets": {},
            "scene_input_sha256": "sha256:" + "b" * 64,
            "scene_payload_sha256": "sha256:" + "c" * 64,
            "renderer_payload_sha256": "sha256:" + "d" * 64,
        }

        class FakeBrowser:
            def __init__(self) -> None:
                self.called = False

            def run_case(self, case, *, url, evidence_root, scratch_root):
                self.called = True
                return {
                    "case_id": case["case_id"],
                    "status": "passed",
                    "evidence": [{"path": "browser.json", "sha256": "sha256:" + "1" * 64}],
                }

        case = {
            "case_id": "case-scene-render-combined",
            "scene_id": "scene-home",
            "steps": [{"action": "scene_seek", "sample_point": "start", "at_ms": 0}],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            browser = FakeBrowser()
            result = _run_external_renderer_case(
                root=root,
                project_copy=root,
                pages={"project_id": "project-1", "revision": 1},
                payload=payload,
                case=case,
                execution_id="exec-1",
                run_id="run-1",
                response_dir=None,
                renderer_wait_ms=0,
                browser_runner=browser,
                browser_url="http://127.0.0.1:4173/scene",
                evidence_root=root / "evidence",
                scratch_root=root,
            )
            self.assertTrue(browser.called)
            self.assertEqual(result["status"], "not_run")
            self.assertEqual(result["case_id"], case["case_id"])
            self.assertEqual(result["evidence"][0]["path"], "browser.json")

    def test_external_performance_response_becomes_a_bound_observation(self) -> None:
        payload = {
            "page_id": "scene-page",
            "scene": {
                "scene_id": "scene-home",
                "render_mode": "webgl_3d",
                "renderer": {
                    "type": "webgl_3d",
                    "contract_version": "1.0",
                    "implementation": "external",
                    "renderer_id": "renderer-1",
                    "version": "1.0.0",
                    "service_instance_id": "renderer-service-1",
                    "entrypoint": "renderers/scene.js",
                    "runtime_sha256": "sha256:" + "a" * 64,
                    "runtime_dependencies": [],
                    "canvas_id": "scene-canvas",
                    "alpha": True,
                    "color_space": "srgb",
                    "antialias": True,
                    "context_loss": {"on_loss": "fallback", "on_restore": "reload", "max_restore_attempts": 1},
                    "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
                    "capabilities": {"asset_types": ["static_image"], "fixed_clock": True, "fallback": True, "dom_mirror": True, "metrics": True},
                    "metrics": ["fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"],
                    "protocol_version": "1.0",
                    "request_schema": "scene-render-request.schema.json",
                    "response_schema": "scene-render-response.schema.json",
                    "transport": "stdio_jsonl",
                    "timeout_ms": 1000,
                    "cancellation": "signal",
                    "isolation": "isolated_executor",
                },
            },
            "entities": [],
            "timelines": [],
            "assets": {},
            "scene_input_sha256": "sha256:" + "b" * 64,
            "scene_payload_sha256": "sha256:" + "c" * 64,
            "renderer_payload_sha256": "sha256:" + "d" * 64,
        }
        case = {
            "case_id": "case-scene-performance",
            "scene_id": "scene-home",
            "check_kind": "performance",
            "assertions": ["performance"],
            "performance_budget": {
                "target_fps": 60,
                "max_draw_calls": 10,
                "max_texture_size": 4096,
                "max_frame_ms": 16.7,
                "max_texture_memory_mb": 10,
                "initial_ready_ms": 1000,
            },
            "steps": [{"action": "scene_ready"}],
        }
        performance = {
            "measurement_source": "scene-renderer/renderer-1",
            "sampled_at_ms": 1200,
            "warmup_ms": 500,
            "sample_window_ms": 1000,
            "metric_sample_window_ms": 1000,
            "sample_count": 30,
            "frame_samples_ms": [16.7] * 30,
            "frame_statistic": "p95",
        }
        request = build_external_renderer_request(
            payload,
            project_id="project-1",
            revision=1,
            execution_id="exec-1",
            run_id="run-1",
            case_id=case["case_id"],
            performance={
                "required": True,
                "warmup_ms": 500,
                "sample_window_ms": 1000,
                "metric_sample_window_ms": 1000,
                "min_sample_count": 30,
                "frame_statistic": "p95",
                "budget": case["performance_budget"],
            },
        )
        response = bridge_response(request, status="passed")
        receipt, _private_pem, public_pem = _signed_receipt(request, performance=performance, response=response)
        response["receipt"] = receipt

        class FakeBrowser:
            def __init__(self) -> None:
                self.case = None

            def run_case(self, browser_case, *, url, evidence_root, scratch_root):
                self.case = browser_case
                return {"case_id": browser_case["case_id"], "status": "passed", "evidence": []}

        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as handoff_directory:
            root = Path(directory)
            handoff = Path(handoff_directory)
            atomic_write_json(handoff / f"{request['request_id']}.json", response)
            browser = FakeBrowser()
            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem):
                result = _run_external_renderer_case(
                    root=root,
                    project_copy=root,
                    pages={"project_id": "project-1", "revision": 1},
                    payload=payload,
                    case=case,
                    execution_id="exec-1",
                    run_id="run-1",
                    response_dir=handoff,
                    renderer_wait_ms=0,
                    browser_runner=browser,
                    browser_url="http://127.0.0.1:4173/scene",
                    evidence_root=root / "evidence",
                    scratch_root=root,
                )
            self.assertTrue(browser.case["_defer_performance"])
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["performance_observation"]["sample_count"], 30)
            self.assertEqual(result["performance_observation"]["actual"]["frame_ms"], 16.7)

    def test_external_renderer_request_is_persisted_when_service_is_unavailable(self) -> None:
        payload = {
            "page_id": "scene-page",
            "scene": {
                "scene_id": "scene-home",
                "render_mode": "webgl_3d",
                "renderer": {
                    "type": "webgl_3d",
                    "contract_version": "1.0",
                    "implementation": "external",
                    "renderer_id": "renderer-1",
                    "version": "1.0.0",
                    "service_instance_id": "renderer-service-1",
                    "entrypoint": "renderers/scene.js",
                    "runtime_sha256": "sha256:" + "a" * 64,
                    "runtime_dependencies": [],
                    "canvas_id": "scene-canvas",
                    "alpha": True,
                    "color_space": "srgb",
                    "antialias": True,
                    "context_loss": {"on_loss": "fallback", "on_restore": "reload", "max_restore_attempts": 1},
                    "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
                    "capabilities": {"asset_types": ["static_image"], "fixed_clock": True, "fallback": True, "dom_mirror": True, "metrics": True},
                    "metrics": ["fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"],
                    "protocol_version": "1.0",
                    "request_schema": "scene-render-request.schema.json",
                    "response_schema": "scene-render-response.schema.json",
                    "transport": "stdio_jsonl",
                    "timeout_ms": 1000,
                    "cancellation": "signal",
                    "isolation": "isolated_executor",
                },
            },
            "entities": [],
            "timelines": [],
            "assets": {},
            "scene_input_sha256": "sha256:" + "b" * 64,
            "scene_payload_sha256": "sha256:" + "c" * 64,
            "renderer_payload_sha256": "sha256:" + "d" * 64,
        }
        case = {
            "case_id": "case-scene-render",
            "scene_id": "scene-home",
            "steps": [{"action": "scene_seek", "sample_point": "start", "at_ms": 0}],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = _run_external_renderer_case(
                root=root,
                project_copy=root,
                pages={"project_id": "project-1", "revision": 1},
                payload=payload,
                case=case,
                execution_id="exec-1",
                run_id="run-1",
                response_dir=None,
                renderer_wait_ms=0,
            )
            self.assertEqual(result["status"], "not_run")
            request_path = root / result["renderer_request"]["request_path"]
            self.assertTrue(request_path.is_file())
            self.assertEqual(json.loads(request_path.read_text())["renderer"]["service_instance_id"], "renderer-service-1")
            with self.assertRaisesRegex(WorkflowError, "cannot exceed request timeout"):
                _run_external_renderer_case(
                    root=root,
                    project_copy=root,
                    pages={"project_id": "project-1", "revision": 1},
                    payload=payload,
                    case=case,
                    execution_id="exec-1",
                    run_id="run-1",
                    response_dir=None,
                    renderer_wait_ms=1001,
                )

    def test_renderer_response_directory_and_evidence_case_id_are_safe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            unsafe = root / "unsafe"
            unsafe.mkdir()
            symlink = root / "response-link"
            try:
                symlink.symlink_to(unsafe, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"symbolic links unavailable: {exc}")
            with self.assertRaisesRegex(WorkflowError, "response directory"):
                _renderer_response_file(symlink, "scene-request-1", wait_ms=0)

            response = root / "response.json"
            output = root / "capture.png"
            output.write_bytes(b"capture")
            response.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(WorkflowError, "case ID"):
                _copy_renderer_evidence(
                    root,
                    response,
                    {"outputs": [{"path": "capture.png", "sha256": "sha256:" + hashlib.sha256(output.read_bytes()).hexdigest()}]},
                    case_id="../escape",
                )

    def test_renderer_evidence_copy_includes_response_and_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            response = root / "handoff-response.json"
            output = root / "capture.png"
            output.write_bytes(b"capture-bytes")
            response.write_text(
                json.dumps(
                    {
                        "outputs": [
                            {"path": output.name, "sha256": "sha256:" + hashlib.sha256(output.read_bytes()).hexdigest()}
                        ]
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )

            evidence = _copy_renderer_evidence(
                root,
                response,
                json.loads(response.read_text(encoding="utf-8")),
                case_id="case-scene-render",
            )

            evidence_root = root / ".pixsembly/verification/evidence"
            response_copy = evidence_root / "case-scene-render-renderer-response.json"
            output_copy = evidence_root / "case-scene-render-renderer-output-0.png"
            self.assertEqual(len(evidence), 2)
            self.assertEqual(response_copy.read_bytes(), response.read_bytes())
            self.assertEqual(output_copy.read_bytes(), output.read_bytes())
            self.assertEqual(evidence[0]["sha256"], "sha256:" + hashlib.sha256(response.read_bytes()).hexdigest())
            self.assertEqual(evidence[1]["sha256"], "sha256:" + hashlib.sha256(output.read_bytes()).hexdigest())

    def test_renderer_evidence_copy_writes_case_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            response = root / "handoff-response.json"
            response.write_text(
                json.dumps({"request_id": "scene-request-1", "status": "not_run", "actions": [], "outputs": []}),
                encoding="utf-8",
            )
            evidence = _copy_renderer_evidence(
                root,
                response,
                json.loads(response.read_text(encoding="utf-8")),
                case_id="case-scene-render",
                request={"request_id": "scene-request-1", "scene_id": "scene-home"},
                request_binding={
                    "request_id": "scene-request-1",
                    "request_path": ".pixsembly/scene-renders/requests/scene-request-1.json",
                    "request_sha256": "sha256:" + "a" * 64,
                },
                result_status="not_run",
                criteria_sha256="sha256:" + "b" * 64,
                execution_id="exec-1",
                run_id="run-1",
            )

            binding = root / ".pixsembly/verification/evidence/case-scene-render-renderer.binding.json"
            self.assertTrue(binding.is_file())
            self.assertIn({"kind": "scene_binding", "path": ".pixsembly/verification/evidence/" + binding.name, "sha256": "sha256:" + hashlib.sha256(binding.read_bytes()).hexdigest()}, evidence)
            payload = json.loads(binding.read_text(encoding="utf-8"))
            self.assertEqual(payload["binding_type"], "scene_renderer")
            self.assertEqual(payload["status"], "not_run")
            self.assertEqual(payload["renderer_status"], "not_run")

    def test_valid_external_response_and_receipt_reach_delivery_revalidation(self) -> None:
        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory:
            root = Path(project_directory).resolve()
            handoff = Path(handoff_directory)
            output = handoff / "capture.bin"
            output.write_bytes(b"signed-renderer-capture")
            output_sha256 = sha256_file(output)
            request = bridge_request(
                allowed_files=[{"path": "capture.bin", "sha256": output_sha256, "sha256_mode": "declared", "role": "capture"}]
            )
            request_binding = persist_renderer_request(root, request)
            response = bridge_response(
                request,
                status="passed",
                outputs=[{"path": "capture.bin", "sha256": output_sha256, "kind": "image"}],
            )
            receipt, private_pem, public_pem = _signed_receipt(request, response=response)
            response["receipt"] = receipt
            response_path = handoff / "response.json"
            atomic_write_json(response_path, response)

            with patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {"PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY": private_pem.decode("ascii")},
                clear=False,
            ):
                consumed = consume_renderer_response(root, request, response_path, production=True)
                evidence = _copy_renderer_evidence(
                    root,
                    response_path,
                    response,
                    case_id=request["case_id"],
                    request=request,
                    request_binding=request_binding,
                    result_status="passed",
                    criteria_sha256="sha256:" + "e" * 64,
                    complex_input_sha256="sha256:" + "f" * 64,
                    execution_id=request["execution_id"],
                    run_id=request["run_id"],
                )
                binding_path = root / ".pixsembly/verification/evidence/case-bridge-test-renderer.binding.json"
                binding = json.loads(binding_path.read_text(encoding="utf-8"))
                result = {
                    "case_id": request["case_id"],
                    "status": "passed",
                    "criteria_sha256": "sha256:" + "e" * 64,
                    "complex_input_sha256": "sha256:" + "f" * 64,
                    "execution_id": request["execution_id"],
                    "run_id": request["run_id"],
                    "renderer_response": {**request_binding, **consumed},
                }
                case = {
                    "case_id": request["case_id"],
                    "scene_id": request["scene_id"],
                    "criteria_sha256": "sha256:" + "e" * 64,
                    "complex_input_sha256": "sha256:" + "f" * 64,
                }
                _verify_scene_renderer_binding(
                    root,
                    binding,
                    result,
                    case,
                    [item for item in evidence if item.get("kind") == "scene_renderer"],
                )

    def test_run_cases_persists_a_signed_external_renderer_result(self) -> None:
        """Exercise the handoff from run-cases through the project run record."""

        from skills.pixsembly.scripts.pixsembly import scene_renderer, workflow

        criteria_sha = "sha256:" + "a" * 64
        complex_sha = "sha256:" + "b" * 64
        scene_input_sha = "sha256:" + "c" * 64
        scene_payload_sha = "sha256:" + "d" * 64
        renderer_payload_sha = "sha256:" + "e" * 64
        action_sha = "sha256:" + "f" * 64
        output_bytes = b"e2e-renderer-capture"
        output_sha = "sha256:" + hashlib.sha256(output_bytes).hexdigest()
        payload = {"scene": {"scene_id": "scene-home"}}
        pages = {
            "project_id": "project-1",
            "revision": 1,
            "pages": [{"id": "scene-page", "route": "/scene"}],
        }
        case = {
            "case_id": "case-e2e-render",
            "requirement_id": "req.scene",
            "requirement_type": "page",
            "check_kind": "visual",
            "browser_id": "chromium",
            "browser_version": "1",
            "viewport_id": "desktop",
            "viewport": {"width": 1280, "height": 720},
            "dpr": 1,
            "fixture_id": "fixed",
            "required": True,
            "route": "/scene",
            "steps": [
                {"action": "navigate", "url": "/scene"},
                {"action": "scene_seek", "scene_id": "scene-home", "sample_point": "start", "at_ms": 0},
            ],
            "locator": "main",
            "expected_visible": [],
            "expected_focus": "main",
            "expected_url": "/scene",
            "assertions": ["url"],
            "design_reference": "scene-page",
            "criteria_sha256": criteria_sha,
            "complex_input_sha256": complex_sha,
            "scene_id": "scene-home",
            "scene_input_sha256": scene_input_sha,
            "scene_payload_sha256": scene_payload_sha,
            "renderer_payload_sha256": renderer_payload_sha,
        }

        def build_request(_payload, *, project_id, revision, execution_id, run_id, case_id, **_kwargs):
            request = bridge_request(
                allowed_files=[{"path": "captures/e2e.png", "sha256": output_sha, "sha256_mode": "declared", "role": "capture"}]
            )
            request.update(
                {
                    "request_id": "scene-request-e2e-" + run_id.removeprefix("run-"),
                    "project_id": project_id,
                    "revision": revision,
                    "execution_id": execution_id,
                    "run_id": run_id,
                    "case_id": case_id,
                    "scene_id": "scene-home",
                }
            )
            request["input"] = {
                "page_id": "scene-page",
                "scene_input_sha256": scene_input_sha,
                "scene_payload_sha256": scene_payload_sha,
                "renderer_payload_sha256": renderer_payload_sha,
            }
            request["actions"] = [
                {"sequence": 0, "action": "prepare"},
                {
                    "sequence": 1,
                    "action": "capture",
                    "sample_point": "start",
                    "parameters": {"output_path": "captures/e2e.png"},
                },
                {"sequence": 2, "action": "teardown"},
            ]
            return request

        class FakeBrowser:
            def __init__(self, **_kwargs):
                pass

            def run_case(self, current_case, *, url, evidence_root, scratch_root):
                self.url = url
                self.evidence_root = evidence_root
                self.scratch_root = scratch_root
                return {"case_id": current_case["case_id"], "status": "passed", "evidence": []}

        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory:
            root = Path(project_directory)
            handoff = Path(handoff_directory)
            (root / ".pixsembly/verification").mkdir(parents=True)
            atomic_write_json(
                root / ".pixsembly/verification/cases.json",
                {"schema_version": "2.0", "project_id": "project-1", "revision": 1, "cases": [case]},
            )
            project_copy = root / ".pixsembly/actions/executions/exec-e2e/scratch/project"
            project_copy.mkdir(parents=True)
            (project_copy / "index.html").write_text("<main>scene</main>", encoding="utf-8")
            execution_path = root / ".pixsembly/actions/executions/exec-e2e/execution.json"
            execution_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(execution_path, {})

            real_persist = workflow.persist_renderer_request
            renderer_keys: dict[str, bytes] = {}

            def persist_and_reply(project_root, request):
                persisted = real_persist(project_root, request)
                output = handoff / "captures/e2e.png"
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(output_bytes)
                actions = []
                for item in request["actions"]:
                    observed = {
                        "sequence": item["sequence"],
                        "action": item["action"],
                        "status": "passed",
                        "observed_at_ms": item["sequence"],
                        "observation": _observation(item),
                    }
                    if "parameters" in item:
                        observed["parameters"] = dict(item["parameters"])
                    if "at_ms" in item:
                        observed["requested_at_ms"] = item["at_ms"]
                    if "sample_point" in item:
                        observed["sample_point"] = item["sample_point"]
                    if item["action"] == "capture":
                        observed["output_path"] = item["parameters"]["output_path"]
                    actions.append(observed)
                response = {
                    "schema_version": "1.0",
                    "protocol_version": "1.0",
                    "request_id": request["request_id"],
                    "status": "passed",
                    "actions": actions,
                    "outputs": [{"path": "captures/e2e.png", "sha256": output_sha, "kind": "image"}],
                    "error": None,
                }
                receipt, _private_pem, _public_pem = _signed_receipt(
                    request,
                    response=response,
                    private_pem=renderer_keys.get("private"),
                    public_pem=renderer_keys.get("public"),
                )
                response["receipt"] = receipt
                atomic_write_json(handoff / f"{request['request_id']}.json", response)
                return persisted

            preview_request = build_request(
                payload,
                project_id="project-1",
                revision=1,
                execution_id="exec-e2e",
                run_id="run-preview",
                case_id=case["case_id"],
            )
            _receipt, private_pem, public_pem = _signed_receipt(preview_request)
            renderer_keys.update({"private": private_pem, "public": public_pem})
            with patch.object(scene_renderer, "build_external_renderer_request", side_effect=build_request), \
                patch.object(workflow, "persist_renderer_request", side_effect=persist_and_reply), \
                patch.object(workflow, "_load_current_inputs", return_value=(pages, {}, {})), \
                patch.object(workflow, "_external_scene_payloads", return_value={"scene-home": payload}), \
                patch.object(workflow, "_browser_execution_context", return_value=(project_copy, action_sha)), \
                patch.object(workflow, "_executor_runtime_receipt", return_value={}), \
                patch.object(workflow, "load_authorization", return_value={"isolation": {"runtime": "docker", "image": "runner@sha256:" + "1" * 64}, "network": {"mode": "none", "destinations": []}}), \
                patch.object(workflow, "_authorized_page_server", return_value=None), \
                patch.object(workflow, "_load_browser_service_receipt", side_effect=WorkflowError("not configured")), \
                patch.object(workflow, "_copy_browser_evidence"), \
                patch.object(workflow, "BrowserRunner", FakeBrowser), \
                patch.object(receipt_crypto, "SCENE_RENDERER_PUBLIC_KEY_PEM", public_pem):
                result = run_verification_cases(
                    root,
                    case_id=case["case_id"],
                    execution_id="exec-e2e",
                    action_spec_sha256=action_sha,
                    renderer_response_dir=handoff,
                    renderer_wait_ms=0,
                )

            run_path = root / result["path"]
            run = json.loads(run_path.read_text(encoding="utf-8"))
            stored = run["results"][0]
            self.assertEqual(stored["status"], "passed")
            self.assertFalse(stored["renderer_response"]["production_verified"])
            binding_path = project_copy / ".pixsembly/verification/evidence/case-e2e-render-renderer.binding.json"
            self.assertTrue(binding_path.is_file())
            self.assertTrue((root / ".pixsembly/scene-renders/requests").is_dir())
    def test_publish_rejects_changed_scene_data_after_generation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".pixsembly/frontend").mkdir(parents=True)
            (root / ".pixsembly/scope").mkdir(parents=True)
            (root / ".pixsembly/design").mkdir(parents=True)
            (root / ".pixsembly/assets").mkdir(parents=True)
            (root / ".pixsembly/scope/pages.json").write_text(json.dumps({"project_id": "project-1"}), encoding="utf-8")
            (root / ".pixsembly/design/version.json").write_text(json.dumps({"project_id": "project-1"}), encoding="utf-8")
            (root / ".pixsembly/assets/registry.json").write_text(json.dumps({"project_id": "project-1"}), encoding="utf-8")
            (root / ".pixsembly/scope/authorization.json").write_text(json.dumps({"project_id": "project-1"}), encoding="utf-8")
            hashes = {
                "pages_sha256": "sha256:" + hashlib.sha256((root / ".pixsembly/scope/pages.json").read_bytes()).hexdigest(),
                "design_sha256": "sha256:" + hashlib.sha256((root / ".pixsembly/design/version.json").read_bytes()).hexdigest(),
                "assets_sha256": "sha256:" + hashlib.sha256((root / ".pixsembly/assets/registry.json").read_bytes()).hexdigest(),
                "authorization_sha256": "sha256:" + hashlib.sha256((root / ".pixsembly/scope/authorization.json").read_bytes()).hexdigest(),
            }
            snapshot = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "status": "candidate",
                "files": ["src/index.html"],
                "requirement_map": {"req.page.home": ["src/index.html"]},
                "route_map": {"home": "/"},
                "entrypoint_map": {"home": "src/index.html"},
                "design_version": None,
                "data_access": {},
                "scene_data_sha256": scene_data_sha256({"scene": "old"}),
                **hashes,
            }
            (root / ".pixsembly/frontend/generation.json").write_text(json.dumps(snapshot), encoding="utf-8")
            with patch("skills.pixsembly.scripts.pixsembly.workflow.load_authoritative_inputs", return_value={"scene_data": {"scene": "new"}}):
                with self.assertRaisesRegex(WorkflowError, "scene_data_sha256"):
                    publish_frontend(root)

    def test_invalid_execution_context_returns_failed_quality_statuses(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            history = root / ".pixsembly/actions/history"
            history.mkdir(parents=True)
            (history / "verification.result.json").write_text(
                json.dumps(
                    {
                        "kind": "execute",
                        "status": "completed",
                        "runtime": {
                            "execution_id": "exec-../other",
                            "project_copy": ".pixsembly/actions/executions/exec-../other/scratch/project",
                            "project_copy_files": {"index.html": "sha256:" + "a" * 64},
                            "exit_code": 0,
                        },
                    }
                ),
                encoding="utf-8",
            )

            statuses = _command_quality_statuses(root)

        self.assertEqual(set(statuses), {"install", "test", "build", "security", "isolation"})
        self.assertTrue(all(value == "failed" for value in statuses.values()))

    def test_page_server_rejects_fields_the_browser_driver_cannot_forward(self) -> None:
        with self.assertRaisesRegex(WorkflowError, "env_names"):
            _authorized_page_server(
                {
                    "network": {"mode": "none"},
                    "page_server": {
                        "argv": ["npm", "run", "dev"],
                        "cwd": ".",
                        "env_names": ["PORT"],
                        "secret_names": [],
                        "network": "none",
                    },
                }
            )
        with self.assertRaisesRegex(WorkflowError, "network"):
            _authorized_page_server(
                {
                    "network": {"mode": "none"},
                    "page_server": {
                        "argv": ["npm", "run", "dev"],
                        "cwd": ".",
                        "env_names": [],
                        "secret_names": [],
                        "network": "isolated",
                    },
                }
            )

    def test_public_verification_requires_an_execution_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(WorkflowError, "requires execution_id"):
                run_verification_cases(Path(directory))

    def test_latest_case_results_are_shared_by_reports_and_completion_checks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runs = root / ".pixsembly/verification/runs"
            runs.mkdir(parents=True)
            criteria_sha = "sha256:" + "a" * 64
            base = {
                "case_id": "case-1",
                "criteria_sha256": criteria_sha,
                "steps": ["navigate /"],
                "evidence": [{"path": ".pixsembly/verification/evidence/case-1.json", "sha256": criteria_sha}],
                "current": True,
                "stale": False,
            }
            (runs / "run-old.json").write_text(
                json.dumps({
                    "schema_version": "2.0",
                    "project_id": "project-1",
                    "revision": 1,
                    "run_id": "run-old",
                    "created_at": "2026-08-16T00:00:00+00:00",
                    "results": [{**base, "status": "failed"}],
                }),
                encoding="utf-8",
            )
            (runs / "run-new.json").write_text(
                json.dumps({
                    "schema_version": "2.0",
                    "project_id": "project-1",
                    "revision": 1,
                    "run_id": "run-new",
                    "created_at": "2026-08-16T00:00:01+00:00",
                    "results": [{**base, "status": "passed"}],
                }),
                encoding="utf-8",
            )

            selected = latest_case_results(root, project_id="project-1", revision=1)
            self.assertEqual(selected["case-1"]["status"], "passed")

    def test_injected_executor_result_is_not_reported_as_production_quality(self) -> None:
        runtime = {
            "execution_id": "exec-1",
            "action_spec_sha256": "sha256:" + "a" * 64,
            "argv": ["npm", "test"],
            "runtime": "docker",
            "image": "runner@sha256:" + "b" * 64,
            "project_copy": ".pixsembly/actions/executions/exec-1/scratch/project",
            "project_copy_files": {"package.json": "sha256:" + "c" * 64},
            "cwd": ".",
            "network": "none",
            "network_destinations": [],
            "env_names": [],
            "secret_names": [],
            "exit_code": 0,
            "started_at": "2026-08-16T00:00:00+00:00",
            "finished_at": "2026-08-16T00:00:01+00:00",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scratch = root / ".pixsembly/actions/executions/exec-1/scratch"
            history = root / ".pixsembly/actions/history"
            scratch.mkdir(parents=True)
            history.mkdir(parents=True)
            receipt = {
                "schema_version": "2.0",
                "kind": "isolated_execution_receipt",
                "source": "injected-executor",
                "test_only": True,
                "execution_id": "exec-1",
                "action_spec_sha256": runtime["action_spec_sha256"],
                "runtime": runtime,
            }
            receipt_path = scratch / "runtime-receipt.json"
            receipt_path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
            execution = {
                "execution_id": "exec-1",
                "action_spec_sha256": runtime["action_spec_sha256"],
                "runtime_receipt": {
                    "path": "runtime-receipt.json",
                    "sha256": "sha256:" + hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
                },
            }
            (scratch.parent / "execution.json").write_text(json.dumps(execution), encoding="utf-8")
            result = {"kind": "execute", "status": "completed", "runtime": runtime}
            (history / "frontend.result.json").write_text(json.dumps(result), encoding="utf-8")

            self.assertEqual(_quality_statuses(root, {}), ("not_run", "not_run", "not_run"))

    def test_rerunning_a_case_marks_the_previous_current_result_stale(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runs = root / ".pixsembly/verification/runs"
            runs.mkdir(parents=True)
            path = runs / "run-old.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": "2.0",
                        "project_id": "project-1",
                        "revision": 1,
                        "results": [{"case_id": "case-1", "current": True, "stale": False, "status": "failed"}],
                    }
                ),
                encoding="utf-8",
            )

            _stale_previous_results(root, "project-1", 1, {"case-1"})

            result = json.loads(path.read_text(encoding="utf-8"))
            self.assertFalse(result["results"][0]["current"])
            self.assertTrue(result["results"][0]["stale"])


if __name__ == "__main__":
    unittest.main()
