import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skills.pixsembly.scripts.pixsembly.scene_renderer import (
    SceneRendererError,
    _asset_key_closure,
    _asset_payload,
    _validate_reference_scene,
    build_scene_payload,
    build_external_renderer_request,
    validate_external_renderer_response,
    validate_lifecycle_observation,
    scene_page_markup,
    scene_runtime_source,
    validate_renderer_contract,
)
from skills.pixsembly.scripts.pixsembly.scene_execution import validate_scene_request_input


def _scene(implementation="reference_canvas_2d", render_mode="canvas_2d"):
    renderer = {
        "type": render_mode,
        "renderer_id": "pixsembly-reference-canvas-2d" if implementation == "reference_canvas_2d" else "external-scene",
        "contract_version": "1.0",
        "implementation": implementation,
        "version": "1.0.0",
        "canvas_id": "scene-canvas",
        "alpha": True,
        "color_space": "srgb",
        "antialias": True,
        "context_loss": {"on_loss": "fallback", "on_restore": "reload", "max_restore_attempts": 1},
        "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
        "capabilities": {"asset_types": ["static_image", "state_images", "sequence"], "fixed_clock": True, "fallback": True, "dom_mirror": True, "metrics": True},
        "metrics": ["fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"],
    }
    if implementation == "external":
        renderer["entrypoint"] = "renderers/scene.js"
        renderer["runtime_sha256"] = "sha256:" + "a" * 64
        renderer["browser_entrypoint"] = "src/pixsembly-scene-runtime.js"
        renderer["browser_runtime_sha256"] = "sha256:" + "b" * 64
        renderer["image_digest"] = "renderer@sha256:" + "c" * 64
        renderer["service_instance_id"] = "renderer-service-1"
    return {"scene_id": "scene-home", "render_mode": render_mode, "renderer": renderer}


class SceneRendererTests(unittest.TestCase):
    def _run_runtime_module(self, source: str, script: str) -> str:
        """Execute generated browser code in Node without pretending it is a browser."""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module_path = root / "scene-renderer.mjs"
            harness_path = root / "harness.mjs"
            module_path.write_text(source, encoding="utf-8")
            harness_path.write_text(script, encoding="utf-8")
            result = subprocess.run(
                ["node", str(harness_path)],
                capture_output=True,
                text=True,
                cwd=root,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()

    def test_reference_renderer_rejects_unimplemented_scene_composition(self) -> None:
        scene = _scene()
        scene["layers"] = [{"blend_mode": "normal", "mask_id": None, "clip_id": None, "depth_test": False}]
        entity = {
            "entity_id": "hero",
            "parent_id": "root",
            "local_transform": {"rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "world_transform": {"rotation": [0, 0, 0], "scale": [1, 1, 1]},
        }
        with self.assertRaisesRegex(SceneRendererError, "parent transforms"):
            _validate_reference_scene(scene, {"hero": entity})

        entity["parent_id"] = None
        entity["local_transform"]["rotation"] = [0, 0, 15]
        entity["world_transform"]["rotation"] = [0, 0, 15]
        with self.assertRaisesRegex(SceneRendererError, "rotation or scale"):
            _validate_reference_scene(scene, {"hero": entity})

    def test_reference_contract_is_bounded_to_canvas_2d(self):
        self.assertEqual(validate_renderer_contract(_scene())["implementation"], "reference_canvas_2d")
        with self.assertRaisesRegex(SceneRendererError, "cannot render webgl_3d"):
            validate_renderer_contract(_scene(render_mode="webgl_3d"))

    def test_external_contract_requires_entrypoint_and_checksum(self):
        renderer = _scene("external", "webgl_3d")["renderer"]
        renderer.pop("runtime_sha256")
        with self.assertRaisesRegex(SceneRendererError, "runtime checksum"):
            validate_renderer_contract({"scene_id": "scene-home", "render_mode": "webgl_3d", "renderer": renderer})

    def test_external_registration_is_compatible_but_execution_requires_protocol(self) -> None:
        scene = _scene("external", "webgl_3d")
        self.assertEqual(validate_renderer_contract(scene)["implementation"], "external")
        payload = {
            "scene": scene,
            "entities": [],
            "timelines": [],
            "assets": {},
            "page_id": "home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "renderer_payload_sha256": "sha256:" + "c" * 64,
        }
        with self.assertRaisesRegex(SceneRendererError, "protocol_version"):
            build_external_renderer_request(
                payload,
                project_id="project-1",
                revision=1,
                execution_id="exec-1",
                run_id="run-1",
                case_id="case-1",
            )

    def test_external_renderer_request_is_versioned_and_bound(self) -> None:
        scene = _scene("external", "webgl_3d")
        scene["renderer"].update({
            "protocol_version": "1.0",
            "request_schema": "scene-render-request.schema.json",
            "response_schema": "scene-render-response.schema.json",
            "transport": "stdio_jsonl",
            "timeout_ms": 5000,
            "cancellation": "signal",
            "isolation": "isolated_executor",
        })
        payload = {
            "scene": {**scene, "scene_id": "scene-home"},
            "entities": [],
            "timelines": [{"timeline_id": "hero", "tracks": []}],
            "assets": {},
            "page_id": "home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "renderer_payload_sha256": "sha256:" + "c" * 64,
        }
        request = build_external_renderer_request(
            payload,
            project_id="project-1",
            revision=2,
            execution_id="exec-1",
            run_id="run-1",
            case_id="case-1",
            sample_points=[{"sample_point": "start", "at_ms": 0}],
            allowed_origins=["HTTP://127.0.0.1:4173/"],
        )
        self.assertEqual(request["protocol_version"], "1.0")
        self.assertEqual(request["actions"][0]["action"], "prepare")
        self.assertEqual(request["actions"][-1]["action"], "teardown")
        self.assertEqual(request["output_contract"]["allowed_files"][0]["role"], "capture")
        self.assertTrue(request["actions"][5]["parameters"]["output_path"].startswith("captures/"))
        self.assertEqual(request["input"]["scene_payload_sha256"], payload["scene_payload_sha256"])
        self.assertEqual(request["network_policy"]["allowed_origins"], ["http://127.0.0.1:4173"])
        response = {
            "schema_version": "1.0",
            "protocol_version": "1.0",
            "request_id": request["request_id"],
            "status": "passed",
            "actions": [
                {
                    "sequence": item["sequence"],
                    "action": item["action"],
                    "status": "passed",
                    "observed_at_ms": item["sequence"],
                    "observation": {},
                    **({"requested_at_ms": item["at_ms"]} if "at_ms" in item else {}),
                    **({"sample_point": item["sample_point"]} if "sample_point" in item else {}),
                    **(
                        {"output_path": item["parameters"]["output_path"]}
                        if item["action"] == "capture"
                        and isinstance(item.get("parameters"), dict)
                        and isinstance(item["parameters"].get("output_path"), str)
                        else {}
                    ),
                }
                for item in request["actions"]
            ],
            "outputs": [],
            "error": None,
            "receipt": {
                "project_id": "project-1",
                "revision": 2,
                "execution_id": "exec-1",
                "run_id": "run-1",
                "case_id": "case-1",
                "scene_id": "scene-home",
            },
        }
        self.assertEqual(validate_external_renderer_response(response, request)["status"], "passed")
        wrong_action = {**response, "actions": [
            {**item, "action": "capture"} if item["sequence"] == 0 else item
            for item in response["actions"]
        ]}
        with self.assertRaisesRegex(SceneRendererError, "action does not match"):
            validate_external_renderer_response(wrong_action, request)
        reordered_request = {**request, "actions": [request["actions"][0], request["actions"][-1], *request["actions"][1:-1]]}
        with self.assertRaisesRegex(SceneRendererError, "lifecycle order|end with teardown"):
            validate_external_renderer_response(response, reordered_request)
        failed_action = {**response, "actions": [
            {**item, "status": "failed", "error": {"code": "failed", "message": "failed"}} if item["sequence"] == 0 else item
            for item in response["actions"]
        ]}
        with self.assertRaisesRegex(SceneRendererError, "failed action"):
            validate_external_renderer_response(failed_action, request)
        response["request_id"] = "scene-request-other"
        with self.assertRaisesRegex(SceneRendererError, "another request"):
            validate_external_renderer_response(response, request)

    def test_external_renderer_request_projects_scene_targets_and_events(self) -> None:
        scene = _scene("external", "webgl_3d")
        scene["renderer"].update({
            "protocol_version": "1.0",
            "request_schema": "scene-render-request.schema.json",
            "response_schema": "scene-render-response.schema.json",
            "transport": "stdio_jsonl",
            "timeout_ms": 5000,
            "cancellation": "signal",
            "isolation": "isolated_executor",
        })
        payload = {
            "scene": scene,
            "entities": [],
            "timelines": [],
            "assets": {},
            "page_id": "home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "renderer_payload_sha256": "sha256:" + "c" * 64,
        }
        request = build_external_renderer_request(
            payload,
            project_id="project-1",
            revision=1,
            execution_id="exec-1",
            run_id="run-1",
            case_id="case-targets",
            scene_steps=[
                {"action": "scene_transition", "scene_id": "scene-home", "entity_id": "hero", "event": "celebrate"},
                {"action": "scene_assert_state", "scene_id": "scene-home", "entity_id": "hero", "expected_state": "celebrating"},
                {"action": "scene_timeline_trigger", "scene_id": "scene-home", "timeline_id": "hero-motion", "event": "enter"},
                {"action": "scene_timeline_mode", "scene_id": "scene-home", "timeline_id": "hero-motion", "mode": "reduced_motion"},
                {"action": "scene_seek", "scene_id": "scene-home", "timeline_id": "hero-motion", "sample_point": "end", "at_ms": 800},
            ],
        )
        target_actions = [
            item for item in request["actions"]
            if item["action"] in {"scene_transition", "scene_assert_state", "scene_timeline_trigger", "scene_timeline_mode", "seek"}
        ]
        self.assertEqual(target_actions[0]["parameters"]["entity_id"], "hero")
        self.assertEqual(target_actions[1]["parameters"]["expected_state"], "celebrating")
        self.assertEqual(target_actions[2]["parameters"]["timeline_id"], "hero-motion")
        self.assertEqual(target_actions[-1]["parameters"]["sample_point"], "end")

    def test_scene_payload_rejects_missing_timeline_instead_of_dropping_it(self) -> None:
        scene = {
            **_scene(),
            "page_id": "home",
            "coordinate_system": "screen",
            "entity_ids": [],
            "timeline_ids": ["missing-timeline"],
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "skills.pixsembly.scripts.pixsembly.scene_renderer.load_scene_records",
                return_value={"scene_specs": [scene], "entity_specs": [], "timelines": [], "measurements": []},
            ):
                with self.assertRaisesRegex(SceneRendererError, "missing timeline"):
                    build_scene_payload(
                        Path(directory),
                        {"pages": [{"id": "home", "required": True, "render_mode": "canvas_2d"}]},
                        {},
                        {"assets": []},
                    )
    def test_external_response_binds_sample_and_capture_actions(self) -> None:
        payload = {
            "scene": {
                "scene_id": "scene-home",
                "render_mode": "webgl_3d",
                "renderer": {
                    "implementation": "external",
                    "contract_version": "1.0",
                    "renderer_id": "renderer-1",
                    "version": "1.0",
                    "service_instance_id": "service-1",
                    "entrypoint": "renderers/scene.js",
                    "runtime_sha256": "sha256:" + "1" * 64,
                    "runtime_dependencies": [],
                    "type": "webgl_3d",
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
                    "canvas_id": "scene-canvas",
                    "alpha": True,
                    "color_space": "srgb",
                    "antialias": True,
                    "context_loss": {"on_loss": "fallback", "on_restore": "reload", "max_restore_attempts": 1},
                },
            },
            "entities": [],
            "timelines": [],
            "assets": {},
            "page_id": "home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "renderer_payload_sha256": "sha256:" + "c" * 64,
        }
        request = build_external_renderer_request(
            payload,
            project_id="project-1",
            revision=1,
            execution_id="exec-1",
            run_id="run-1",
            case_id="case-1",
            sample_points=[{"sample_point": "start", "at_ms": 20}],
        )
        observed = []
        for item in request["actions"]:
            value = {"sequence": item["sequence"], "action": item["action"], "status": "passed", "observed_at_ms": 1, "observation": {}}
            if "sample_point" in item:
                value["sample_point"] = item["sample_point"]
            if "at_ms" in item:
                value["requested_at_ms"] = item["at_ms"]
            if item["action"] == "capture":
                value["output_path"] = item["parameters"]["output_path"]
            observed.append(value)
        response = {
            "schema_version": "1.0",
            "protocol_version": "1.0",
            "request_id": request["request_id"],
            "status": "passed",
            "actions": observed,
            "outputs": [],
            "error": None,
            "receipt": {"project_id": "project-1", "revision": 1, "execution_id": "exec-1", "run_id": "run-1", "case_id": "case-1", "scene_id": "scene-home"},
        }
        self.assertEqual(validate_external_renderer_response(response, request)["status"], "passed")
        broken = {**response, "actions": [{**item, "sample_point": "end"} if item["action"] == "seek" else item for item in observed]}
        with self.assertRaisesRegex(SceneRendererError, "sample_point"):
            validate_external_renderer_response(broken, request)

    def test_external_performance_response_requires_window_samples_and_p95(self) -> None:
        scene = _scene("external", "webgl_3d")
        scene["renderer"].update({
            "protocol_version": "1.0",
            "request_schema": "scene-render-request.schema.json",
            "response_schema": "scene-render-response.schema.json",
            "transport": "stdio_jsonl",
            "timeout_ms": 5000,
            "cancellation": "signal",
            "isolation": "isolated_executor",
        })
        payload = {
            "scene": scene,
            "entities": [],
            "timelines": [],
            "assets": {},
            "page_id": "home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "renderer_payload_sha256": "sha256:" + "c" * 64,
        }
        budget = {
            "target_fps": 60,
            "max_draw_calls": 10,
            "max_texture_size": 4096,
            "max_frame_ms": 16.7,
            "max_texture_memory_mb": 10,
            "initial_ready_ms": 1000,
        }
        request = build_external_renderer_request(
            payload,
            project_id="project-1",
            revision=1,
            execution_id="exec-1",
            run_id="run-1",
            case_id="case-performance",
            performance={
                "required": True,
                "warmup_ms": 500,
                "sample_window_ms": 1000,
                "metric_sample_window_ms": 1000,
                "min_sample_count": 30,
                "frame_statistic": "p95",
                "budget": budget,
            },
        )
        actions = [
            {
                "sequence": item["sequence"],
                "action": item["action"],
                "status": "passed",
                "observed_at_ms": item["sequence"],
                "observation": {},
            }
            for item in request["actions"]
        ]
        samples = [16.0] * 30
        receipt = {
            "contract_version": "1.0",
            "renderer_id": "external-scene",
            "renderer_version": "1.0.0",
            "project_id": "project-1",
            "revision": 1,
            "execution_id": "exec-1",
            "run_id": "run-1",
            "case_id": "case-performance",
            "scene_id": "scene-home",
            "renderer_id": "external-scene",
            "metrics": {
                "fps": 60,
                "frame_ms": 16.0,
                "draw_calls": 1,
                "max_texture_size": 1024,
                "texture_memory_mb": 1,
                "initial_ready_ms": 100,
            },
            "performance": {
                "measurement_source": "scene-renderer/external-scene",
                "sampled_at_ms": 1200,
                "warmup_ms": 500,
                "sample_window_ms": 1000,
                "metric_sample_window_ms": 1000,
                "sample_count": len(samples),
                "frame_samples_ms": samples,
                "frame_statistic": "p95",
            },
        }
        response = {
            "schema_version": "1.0",
            "protocol_version": "1.0",
            "request_id": request["request_id"],
            "status": "passed",
            "actions": actions,
            "outputs": [],
            "error": None,
            "receipt": receipt,
        }
        self.assertEqual(validate_external_renderer_response(response, request)["status"], "passed")
        broken = {**response, "receipt": {**receipt, "performance": {**receipt["performance"], "frame_samples_ms": [16.0]}}}
        with self.assertRaisesRegex(SceneRendererError, "request or response is invalid"):
            validate_external_renderer_response(broken, request)

    def test_external_request_and_response_bind_failure_observation(self) -> None:
        payload = {
            "scene": {
                "scene_id": "scene-home",
                "render_mode": "webgl_3d",
                "renderer": {
                    "implementation": "external",
                    "contract_version": "1.0",
                    "renderer_id": "renderer-1",
                    "version": "1.0",
                    "service_instance_id": "service-1",
                    "entrypoint": "renderers/scene.js",
                    "runtime_sha256": "sha256:" + "1" * 64,
                    "runtime_dependencies": [],
                    "type": "webgl_3d",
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
                    "canvas_id": "scene-canvas",
                    "alpha": True,
                    "color_space": "srgb",
                    "antialias": True,
                    "context_loss": {"on_loss": "fallback", "on_restore": "reload", "max_restore_attempts": 1},
                },
            },
            "entities": [],
            "timelines": [],
            "assets": {},
            "page_id": "home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "renderer_payload_sha256": "sha256:" + "c" * 64,
        }
        request = build_external_renderer_request(
            payload,
            project_id="project-1",
            revision=1,
            execution_id="exec-1",
            run_id="run-1",
            case_id="case-failure",
            failure={
                "kind": "page_hidden",
                "parameters": {"scene_id": "scene-home"},
                "expected_state": "paused",
            },
        )
        lifecycle = next(item for item in request["actions"] if item["action"] == "lifecycle")
        self.assertEqual(lifecycle["parameters"]["event"], "page_hidden")
        observed = []
        for item in request["actions"]:
            observation = {"event": "page_hidden"} if item["action"] == "lifecycle" else {}
            observed.append({
                "sequence": item["sequence"],
                "action": item["action"],
                "status": "passed",
                "observed_at_ms": item["sequence"],
                "observation": observation,
            })
        response = {
            "schema_version": "1.0",
            "protocol_version": "1.0",
            "request_id": request["request_id"],
            "status": "passed",
            "actions": observed,
            "outputs": [],
            "error": None,
            "failure": {"kind": "page_hidden", "observed": True, "state": "paused"},
            "receipt": {
                "project_id": "project-1",
                "revision": 1,
                "execution_id": "exec-1",
                "run_id": "run-1",
                "case_id": "case-failure",
                "scene_id": "scene-home",
            },
        }
        self.assertEqual(validate_external_renderer_response(response, request)["status"], "passed")
        broken = {**response, "failure": {**response["failure"], "state": "released"}}
        with self.assertRaisesRegex(SceneRendererError, "failure state"):
            validate_external_renderer_response(broken, request)

    def test_signed_failure_response_requires_observation_for_terminal_action(self) -> None:
        scene = _scene("external", "webgl_3d")
        scene["renderer"].update({
            "protocol_version": "1.0",
            "request_schema": "scene-render-request.schema.json",
            "response_schema": "scene-render-response.schema.json",
            "transport": "stdio_jsonl",
            "timeout_ms": 5000,
            "cancellation": "signal",
            "isolation": "isolated_executor",
        })
        payload = {
            "scene": scene,
            "entities": [],
            "timelines": [],
            "assets": {},
            "page_id": "home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "renderer_payload_sha256": "sha256:" + "c" * 64,
        }
        request = build_external_renderer_request(
            payload,
            project_id="project-1",
            revision=1,
            execution_id="exec-1",
            run_id="run-1",
            case_id="case-failure-observation",
        )
        actions = []
        for item in request["actions"]:
            status = "failed" if item["sequence"] == 0 else "not_run"
            action = {
                "sequence": item["sequence"],
                "action": item["action"],
                "status": status,
                "observed_at_ms": item["sequence"],
                "error": {"code": "renderer_unavailable", "message": "renderer unavailable"},
            }
            if status == "failed":
                action["observation"] = {}
            actions.append(action)
        response = {
            "schema_version": "1.0",
            "protocol_version": "1.0",
            "request_id": request["request_id"],
            "status": "failed",
            "actions": actions,
            "outputs": [],
            "error": {"stage": "prepare", "code": "renderer_unavailable", "message": "renderer unavailable"},
        }
        with self.assertRaisesRegex(SceneRendererError, "invalid"):
            validate_external_renderer_response(response, request, require_signed_receipt=True)

    def test_lifecycle_observation_accepts_runtime_state_and_timestamp(self) -> None:
        count = lambda value, unit, scope, source: {
            "value": value,
            "unit": unit,
            "scope": scope,
            "source": source,
            "complete": True,
        }
        snapshot = {
            "state": "released",
            "resource_counts": {
                "images": count(0, "items", "scene", "scene-renderer"),
                "fonts": count(0, "items", "scene", "scene-renderer"),
                "buffers": count(0, "items", "scene", "scene-renderer"),
                "canvases": count(1, "items", "scene", "scene-renderer"),
            },
            "listeners": count(0, "listeners", "page", "browser_instrumentation"),
            "timers": count(0, "active_handles", "page", "browser_instrumentation"),
            "textures": {
                "count": count(0, "items", "scene", "scene-renderer"),
                "memory_mb": count(0, "MiB", "scene", "scene-renderer"),
            },
        }
        observation = {
            "schema_version": "1.0",
            "event": "route_leave",
            "observed": True,
            "source": "browser_instrumentation",
            "state": "released",
            "at_ms": 123.5,
            "before": snapshot,
            "after": snapshot,
            "stable": snapshot,
            "timestamps": {"started_at_ms": 100, "ended_at_ms": 120, "stable_at_ms": 123.5},
        }
        self.assertEqual(validate_lifecycle_observation(observation)["state"], "released")

        with self.assertRaises(SceneRendererError):
            validate_lifecycle_observation({**observation, "at_ms": -1})

    def test_runtime_has_lifecycle_and_real_canvas_markup(self):
        payload = {
            "schema_version": "1.0",
            "pages": {
                "home": {
                    "page_id": "home",
                    "scene": _scene(),
                    "entities": [],
                    "timelines": [],
                    "assets": {},
                    "payload_sha256": "sha256:" + "b" * 64,
                }
            },
        }
        markup = scene_page_markup(payload["pages"]["home"], "home", "html")
        self.assertIn("<canvas", markup)
        self.assertIn("data-scene-mirror", markup)
        source = scene_runtime_source(payload)
        self.assertIn("prepare", source)
        self.assertIn("pixsembly:scene-ready", source)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scene-renderer.js"
            path.write_text(source, encoding="utf-8")
            result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_external_runtime_does_not_use_canvas_or_emit_ready(self):
        source = scene_runtime_source({
            "schema_version": "1.0",
            "pages": {
                "home": {
                    "page_id": "home",
                    "scene": {
                        "scene_id": "scene-home",
                        "renderer": {
                            "implementation": "external",
                            "renderer_id": "external-scene",
                            "version": "1.0.0",
                        },
                    },
                    "entities": [],
                    "timelines": [],
                    "assets": {},
                }
            },
        })
        script = """
const { pixsemblyInitScenes } = await import('./scene-renderer.mjs');
let canvasRequested = false;
let sceneReady = false;
const host = {
  dataset: { pageId: 'home' },
  querySelector(selector) {
    if (selector === 'canvas') { canvasRequested = true; throw new Error('external scene requested a 2D canvas'); }
    return selector.includes('scene-status') ? { textContent: '' } : null;
  },
  dispatchEvent(event) { if (event?.type === 'pixsembly:scene-ready') sceneReady = true; },
};
globalThis.document = { querySelectorAll: () => [host] };
globalThis.CustomEvent = class CustomEvent {
  constructor(type, init = {}) { this.type = type; this.detail = init.detail; }
};
await pixsemblyInitScenes();
if (canvasRequested) throw new Error('external scene requested a 2D canvas');
if (sceneReady) throw new Error('external scene emitted scene-ready');
if (host.dataset.sceneState !== 'runtime_unavailable') throw new Error('external scene did not report runtime_unavailable');
console.log(host.dataset.sceneState);
"""
        self.assertEqual(self._run_runtime_module(source, script), "runtime_unavailable")

    def test_sequence_assets_expose_all_frames_and_runtime_selects_them(self):
        asset = {
            "element_id": "hero-run",
            "asset_key": "hero-run",
            "implementation": "sequence",
            "source_files": [
                {"path": "public/assets/hero-run-000.png", "sha256": "sha256:" + "a" * 64},
                {"path": "public/assets/hero-run-001.png", "sha256": "sha256:" + "b" * 64},
            ],
            "states": [],
            "frame_rate": 12,
            "loop": True,
        }
        payload = _asset_payload({"assets": [asset]})
        self.assertEqual(
            payload["hero-run"]["frames"],
            ["/assets/hero-run-000.png", "/assets/hero-run-001.png"],
        )
        self.assertTrue(payload["hero-run"]["version_sha256"].startswith("sha256:"))
        source = scene_runtime_source(
            {
                "schema_version": "1.0",
                "pages": {"home": {"page_id": "home", "scene": _scene(), "entities": [], "timelines": [], "assets": payload}},
            }
        )
        self.assertIn("function pixsemblyFrame", source)
        self.assertIn("frameRate", source)
        self.assertIn("cache_key", source)
        self.assertIn("version_sha256", source)
        changed = dict(asset)
        changed["source_files"] = [*asset["source_files"][:-1], {"path": "public/assets/hero-run-001.png", "sha256": "sha256:" + "c" * 64}]
        self.assertNotEqual(
            payload["hero-run"]["version_sha256"],
            _asset_payload({"assets": [changed]})["hero-run"]["version_sha256"],
        )

    def test_runtime_uses_explicit_initial_state_even_when_state_is_not_first(self) -> None:
        source = scene_runtime_source({"schema_version": "1.0", "pages": {}})
        script = """
globalThis.performance = { now: () => 0 };
globalThis.requestAnimationFrame = () => 1;
globalThis.cancelAnimationFrame = () => {};
globalThis.window = { addEventListener() {}, removeEventListener() {}, matchMedia: () => ({ matches: false }) };
globalThis.document = { createElement: () => ({ style: {}, dataset: {}, setAttribute() {}, addEventListener() {} }) };
globalThis.CustomEvent = class CustomEvent {};
const { pixsemblyRenderer } = await import('./scene-renderer.mjs');
const context = { clearRect() {}, save() {}, restore() {}, translate() {}, rotate() {}, fillRect() {} };
const canvas = {
  clientWidth: 320,
  clientHeight: 180,
  width: 320,
  height: 180,
  getContext: () => context,
  getBoundingClientRect: () => ({ width: 320, height: 180 }),
};
const mirror = { replaceChildren() {}, querySelectorAll: () => [] };
const host = {
  dataset: {},
  querySelector: (selector) => selector === 'canvas' ? canvas : selector.includes('scene-status') ? { textContent: '' } : mirror,
  dispatchEvent() {},
};
const payload = {
  scene: { reference_canvas: { width: 320, height: 180, dpr: 1, scale_mode: 'stretch' }, layers: [] },
  entities: [{
    entity_id: 'hero',
    initial_state_id: 'idle',
    states: [{ state_id: 'running' }, { state_id: 'idle' }],
    interaction_orientation: 'none',
    anchor: { x: 0, y: 0 },
    visual_bounds: { x: 0, y: 0, width: 1, height: 1 },
  }],
  assets: {},
  timelines: [],
};
const renderer = pixsemblyRenderer(host, payload);
await renderer.prepare();
const state = renderer.state();
if (state.hero !== 'idle') throw new Error(`unexpected initial state: ${state.hero}`);
console.log(state.hero);
"""
        self.assertEqual(self._run_runtime_module(source, script), "idle")

    def test_runtime_records_page_hidden_lifecycle_when_document_supports_events(self) -> None:
        source = scene_runtime_source({"schema_version": "1.0", "pages": {}})
        script = """
globalThis.performance = { now: () => 0 };
globalThis.requestAnimationFrame = () => 1;
globalThis.cancelAnimationFrame = () => {};
const documentListeners = new Map();
globalThis.window = { addEventListener() {}, removeEventListener() {}, matchMedia: () => ({ matches: false }) };
globalThis.document = {
  visibilityState: 'visible',
  addEventListener(name, callback) { documentListeners.set(name, callback); },
  removeEventListener(name) { documentListeners.delete(name); },
  dispatchEvent(event) { documentListeners.get(event.type)?.(event); },
  createElement: () => ({ style: {}, dataset: {}, setAttribute() {}, addEventListener() {} }),
};
globalThis.CustomEvent = class CustomEvent {};
const { pixsemblyRenderer } = await import('./scene-renderer.mjs');
const context = { clearRect() {}, save() {}, restore() {}, translate() {}, rotate() {}, fillRect() {} };
const canvas = {
  clientWidth: 320,
  clientHeight: 180,
  width: 320,
  height: 180,
  getContext: () => context,
  getBoundingClientRect: () => ({ width: 320, height: 180 }),
};
const mirror = { replaceChildren() {}, querySelectorAll: () => [] };
const host = {
  dataset: {},
  querySelector: (selector) => selector === 'canvas' ? canvas : selector.includes('scene-status') ? { textContent: '' } : mirror,
  dispatchEvent() {},
};
const payload = {
  scene: { reference_canvas: { width: 320, height: 180, dpr: 1, scale_mode: 'stretch' }, layers: [] },
  entities: [],
  assets: {},
  timelines: [],
};
const renderer = pixsemblyRenderer(host, payload);
await renderer.prepare();
document.visibilityState = 'hidden';
document.dispatchEvent({ type: 'visibilitychange' });
if (host.dataset.sceneLifecycle !== 'page_hidden') throw new Error('page hidden event was not recorded');
if (host.dataset.sceneLifecycleObserved !== 'true') throw new Error('page hidden event was not observed');
const hidden = renderer.lifecycleEvents().find((item) => item?.event === 'page_hidden');
if (hidden?.state !== 'paused') throw new Error('page hidden event did not pause the scene');
if (hidden?.schema_version !== '1.0') throw new Error('lifecycle observation has no schema version');
if (!hidden?.before?.resource_counts || !hidden?.after?.textures || !hidden?.stable?.textures) throw new Error('lifecycle observation has no resource snapshots');
console.log(host.dataset.sceneLifecycle);
"""
        self.assertEqual(self._run_runtime_module(source, script), "page_hidden")

    def test_runtime_releases_listeners_and_resources_on_route_leave(self) -> None:
        source = scene_runtime_source({"schema_version": "1.0", "pages": {}})
        script = """
globalThis.performance = { now: (() => { let value = 0; return () => value += 1; })() };
globalThis.requestAnimationFrame = () => 1;
globalThis.cancelAnimationFrame = () => {};
const listenerKeys = new Set();
const add = (prefix) => (name, callback) => listenerKeys.add(`${prefix}:${name}:${callback}`);
const remove = (prefix) => (name, callback) => listenerKeys.delete(`${prefix}:${name}:${callback}`);
globalThis.window = {
  addEventListener: add('window'),
  removeEventListener: remove('window'),
  matchMedia: () => ({ matches: false }),
};
globalThis.document = {
  visibilityState: 'visible',
  addEventListener: add('document'),
  removeEventListener: remove('document'),
  createElement: () => ({ style: {}, dataset: {}, setAttribute() {}, addEventListener() {} }),
};
globalThis.__PIXSEMBLY_INSTRUMENTATION__ = {
  snapshot: () => ({ listeners: listenerKeys.size, timers: 0, source: 'browser_instrumentation', complete: true }),
};
globalThis.CustomEvent = class CustomEvent {};
const { pixsemblyRenderer } = await import('./scene-renderer.mjs');
const context = { clearRect() {}, save() {}, restore() {}, translate() {}, rotate() {}, fillRect() {} };
const canvas = {
  clientWidth: 320,
  clientHeight: 180,
  width: 320,
  height: 180,
  getContext: () => context,
  getBoundingClientRect: () => ({ width: 320, height: 180 }),
};
const mirror = { replaceChildren() {}, querySelectorAll: () => [] };
const host = {
  dataset: {},
  querySelector: (selector) => selector === 'canvas' ? canvas : selector.includes('scene-status') ? { textContent: '' } : mirror,
  dispatchEvent() {},
};
const payload = {
  scene: { reference_canvas: { width: 320, height: 180, dpr: 1, scale_mode: 'stretch' }, layers: [] },
  entities: [],
  assets: {},
  timelines: [],
};
const renderer = pixsemblyRenderer(host, payload);
await renderer.prepare();
const result = renderer.lifecycle('route_leave');
const observation = result.observation;
if (!result.observed || result.state !== 'released') throw new Error('route leave was not observed');
if (observation.before.listeners.value <= 0) throw new Error('prepare did not register lifecycle listeners');
if (observation.after.listeners.value !== 0 || observation.stable.listeners.value !== 0) throw new Error('listeners remained after teardown');
if (observation.after.timers.value !== 0 || observation.stable.timers.value !== 0) throw new Error('timers remained after teardown');
if (observation.after.textures.count.value !== 0 || observation.stable.textures.memory_mb.value !== 0) throw new Error('textures remained after teardown');
console.log(JSON.stringify({ event: result.event, before: observation.before.listeners.value, after: observation.stable.listeners.value }));
"""
        self.assertEqual(
            self._run_runtime_module(source, script),
            '{"event":"route_leave","before":3,"after":0}',
        )

    def test_runtime_interpolates_delayed_timeline_values(self) -> None:
        source = scene_runtime_source({"schema_version": "1.0", "pages": {}})
        script = """
const payload = {
  timelines: [{
    timeline_id: 'hero-loop',
    delay_ms: 100,
    tracks: [
      { track_id: 'x', target: 'hero', property: 'x', easing: 'linear', keyframes: [{ at_ms: 0, value: 0 }, { at_ms: 1000, value: 10 }] },
      { track_id: 'position', target: 'hero', property: 'position', easing: 'ease-in-out', keyframes: [{ at_ms: 0, value: [0, 1] }, { at_ms: 1000, value: [10, 3] }] },
    ],
  }],
};
const { pixsemblyTimelineValues } = await import('./scene-renderer.mjs');
const values = pixsemblyTimelineValues(payload, 'hero-loop', 600).map((item) => item.value);
if (values[0] !== 5) throw new Error(`linear interpolation failed: ${values[0]}`);
if (JSON.stringify(values[1]) !== JSON.stringify([5, 2])) throw new Error(`array interpolation failed: ${JSON.stringify(values[1])}`);
console.log(JSON.stringify(values));
"""
        self.assertEqual(self._run_runtime_module(source, script), "[5,[5,2]]")

    def test_runtime_viewport_transform_preserves_declared_scale_mode(self) -> None:
        source = scene_runtime_source({"schema_version": "1.0", "pages": {}})
        script = """
const canvas = { clientWidth: 1000, clientHeight: 1000, width: 2000, height: 2000 };
const { pixsemblyViewportTransform } = await import('./scene-renderer.mjs');
const contain = pixsemblyViewportTransform({ reference_canvas: { width: 1440, height: 900, dpr: 2, scale_mode: 'contain' } }, canvas);
const cover = pixsemblyViewportTransform({ reference_canvas: { width: 1440, height: 900, dpr: 2, scale_mode: 'cover' } }, canvas);
const fixed = pixsemblyViewportTransform({ reference_canvas: { width: 1440, height: 900, dpr: 2, scale_mode: 'fixed' } }, canvas);
const result = {
  contain: [contain.x(0), contain.y(0), contain.width(1440), contain.height(900)],
  cover: [cover.x(0), cover.y(0), cover.width(1440), cover.height(900)],
  fixed: [fixed.x(0), fixed.y(0), fixed.width(1440), fixed.height(900)],
};
const expected = {
  contain: [0, 375, 2000, 1250],
  cover: [-600, 0, 3200, 2000],
  fixed: [-440, 100, 2880, 1800],
};
for (const mode of Object.keys(expected)) {
  result[mode].forEach((value, index) => {
    if (Math.abs(value - expected[mode][index]) > 0.000001) throw new Error(`${mode}[${index}] = ${value}`);
  });
}
console.log(JSON.stringify(result));
"""
        result = self._run_runtime_module(source, script)
        self.assertIn('"contain":[0,375,2000,1250]', result)
        self.assertIn('"cover":[-600,0,3200,2000]', result)
        self.assertIn('"fixed":[-440,100,2880,1800]', result)

    def test_scene_payload_only_contains_reachable_assets(self) -> None:
        assets = {
            "assets": [
                {"asset_key": "hero", "implementation": "existing_image", "public_path": "public/hero.png"},
                {"asset_key": "hero-fallback", "implementation": "existing_image", "public_path": "public/fallback.png"},
                {"asset_key": "unused", "implementation": "existing_image", "public_path": "public/unused.png"},
            ]
        }
        self.assertEqual(
            set(_asset_payload(assets, _asset_key_closure(assets, {"hero", "hero-fallback"}))),
            {"hero", "hero-fallback"},
        )
        scene = {
            **_scene(),
            "page_id": "home",
            "coordinate_system": "screen",
            "entity_ids": ["hero"],
            "timeline_ids": [],
            "fallback": {"asset_key": "hero-fallback"},
        }
        entity = {"entity_id": "hero", "asset_type": "static_image", "asset_key": "hero", "states": []}
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "skills.pixsembly.scripts.pixsembly.scene_renderer.load_scene_records",
                return_value={"scene_specs": [scene], "entity_specs": [entity], "timelines": [], "measurements": []},
            ):
                payload = build_scene_payload(
                    Path(directory),
                    {"pages": [{"id": "home", "required": True, "render_mode": "canvas_2d"}]},
                    {},
                    assets,
                )
        self.assertEqual(set(payload["pages"]["home"]["assets"]), {"hero", "hero-fallback"})
        self.assertNotIn("unused", payload["pages"]["home"]["assets"])

    def test_scene_payload_ignores_runtime_observations_when_hashing_input(self) -> None:
        scene = {
            **_scene(),
            "page_id": "home",
            "coordinate_system": "screen",
            "entity_ids": ["hero"],
            "timeline_ids": [],
            "fallback": {"asset_key": "hero-fallback"},
            "performance_observation": {"actual": {"fps": 60}},
        }
        entity = {"entity_id": "hero", "asset_type": "static_image", "asset_key": "hero", "states": []}
        assets = {
            "assets": [
                {"asset_key": "hero", "implementation": "existing_image", "public_path": "public/hero.png"},
                {"asset_key": "hero-fallback", "implementation": "existing_image", "public_path": "public/fallback.png"},
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "skills.pixsembly.scripts.pixsembly.scene_renderer.load_scene_records",
                return_value={"scene_specs": [scene], "entity_specs": [entity], "timelines": [], "measurements": []},
            ):
                first = build_scene_payload(
                    Path(directory),
                    {"pages": [{"id": "home", "required": True, "render_mode": "canvas_2d"}]},
                    {},
                    assets,
                )["pages"]["home"]
            changed = {**scene, "performance_observation": {"actual": {"fps": 12}, "sampled_at_ms": 900}}
            with patch(
                "skills.pixsembly.scripts.pixsembly.scene_renderer.load_scene_records",
                return_value={"scene_specs": [changed], "entity_specs": [entity], "timelines": [], "measurements": []},
            ):
                second = build_scene_payload(
                    Path(directory),
                    {"pages": [{"id": "home", "required": True, "render_mode": "canvas_2d"}]},
                    {},
                    assets,
                )["pages"]["home"]
        self.assertEqual(first["scene_input_sha256"], second["scene_input_sha256"])
        self.assertEqual(first["scene_payload_sha256"], second["scene_payload_sha256"])
        self.assertNotIn("performance_observation", first["scene"])

    def test_external_request_carries_current_run_input_binding(self) -> None:
        scene = _scene("external", "webgl_3d")
        scene["renderer"].update({
            "protocol_version": "1.0",
            "request_schema": "scene-render-request.schema.json",
            "response_schema": "scene-render-response.schema.json",
            "transport": "stdio_jsonl",
            "timeout_ms": 5000,
            "cancellation": "request_cancel",
            "isolation": "isolated_executor",
        })
        payload = {
            "scene": scene,
            "entities": [],
            "timelines": [],
            "assets": {},
            "page_id": "home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "renderer_payload_sha256": "sha256:" + "c" * 64,
        }
        binding = {
            "project_id": "project-1",
            "revision": 1,
            "page_id": "home",
            "scene_id": "scene-home",
            "case_id": "case-home",
            "criteria_sha256": "sha256:" + "d" * 64,
            "complex_input_sha256": "sha256:" + "e" * 64,
            "scene_input_sha256": payload["scene_input_sha256"],
            "scene_payload_sha256": payload["scene_payload_sha256"],
            "renderer_payload_sha256": payload["renderer_payload_sha256"],
            "frontend_artifact_sha256": "sha256:" + "f" * 64,
            "frontend_artifact": [],
            "environment": {"browser_id": "chromium"},
        }
        request = build_external_renderer_request(
            payload,
            project_id="project-1",
            revision=1,
            execution_id="exec-home",
            run_id="run-home",
            case_id="case-home",
            sample_points=[{"sample_point": "start", "at_ms": 0}],
            input_binding=binding,
        )
        self.assertEqual(request["input"]["criteria_sha256"], binding["criteria_sha256"])
        self.assertTrue(validate_scene_request_input(request))


if __name__ == "__main__":
    unittest.main()
