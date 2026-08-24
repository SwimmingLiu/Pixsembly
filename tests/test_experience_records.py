import os
import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from skills.pixsembly.scripts.pixsembly import receipt_crypto
from skills.pixsembly.scripts.pixsembly.contracts import validate_document
from skills.pixsembly.scripts.pixsembly.assets import AssetError, validate_model_3d_spec
from skills.pixsembly.scripts.pixsembly.design_records import DesignRecordError, validate_design_version
from skills.pixsembly.scripts.pixsembly.experience_records import (
    ExperienceRecordError,
    _scene_asset_dependencies,
    _validate_entity_details,
    validate_design_artifacts,
)
from skills.pixsembly.scripts.pixsembly.requirements import required_requirement_ids
from skills.pixsembly.scripts.pixsembly.receipt_crypto import sign_measurement_service_receipt
from tests.test_requirements import valid_pages


def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(root: Path, relative: str, value: dict) -> dict:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return {"id": Path(relative).stem, "path": relative, "sha256": _sha256(path), "page_id": "home"}


def _measurement_service_keys() -> tuple[bytes, bytes]:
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


class ExperienceRecordTests(unittest.TestCase):
    def _pages(self) -> dict:
        pages = valid_pages()
        pages["pages"][0]["render_mode"] = "webgl_3d"
        return pages

    def _records(self, root: Path) -> dict:
        design_document = root / "design-document.md"
        design_document.write_text("design", encoding="utf-8")
        font_path = root / "assets" / "fonts" / "ui.woff2"
        font_path.parent.mkdir(parents=True, exist_ok=True)
        font_path.write_bytes(b"font-fixture")
        tool_path = root / "tools" / "pixel-measurer.py"
        tool_path.parent.mkdir(parents=True, exist_ok=True)
        tool_path.write_bytes(b"fixed measurement tool")
        tool_sha256 = _sha256(tool_path)
        measurement_values = {
            "raw_value": {"x": 10, "y": 20},
            "sampling_region": {"x": 0, "y": 0, "width": 1440, "height": 900},
            "sampling_scale": 1,
            "color_sampling": {"method": "direct", "antialiasing": "included"},
            "unit_conversion": {"from_unit": "design_px", "to_unit": "css_px", "scale": 1, "offset": 0},
            "bounds": {"x": 10, "y": 20, "width": 400, "height": 400},
            "tolerance": {"x": 2, "y": 2},
        }
        value_sha256 = "sha256:" + hashlib.sha256(
            json.dumps(measurement_values, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        measurement_proof = {
            "mode": "fixed_tool",
            "value_sha256": value_sha256,
            "tool_path": "tools/pixel-measurer.py",
            "tool_sha256": tool_sha256,
        }
        evidence_path = root / "evidence" / "hero-position.json"
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_text(json.dumps({
            "measurement_id": "hero-position",
            "input_sha256": _sha256(design_document),
            "source": "design-document.md",
            "method": "programmatic",
            "tool": "pixel-measurer",
            "tool_version": "1.0",
            "color_space": "srgb",
            "confidence": 0.95,
            "review_status": "accepted",
            "measurement_proof": measurement_proof,
            "value_sha256": value_sha256,
            **measurement_values,
        }, sort_keys=True), encoding="utf-8")
        return {
            "scene_specs": [_write_json(
                root,
                "scenes.json",
                {
                    "schema_version": "2.0",
                    "project_id": "project-1",
                    "revision": 1,
                    "scenes": [{
                        "scene_id": "scene-home",
                        "page_id": "home",
                        "render_mode": "webgl_3d",
                        "coordinate_system": "world",
                        "reference_canvas": {"width": 1440, "height": 900, "dpr": 1, "scale_mode": "contain"},
                        "camera": {"projection": "perspective", "position": [0, 0, 5], "target": [0, 0, 0], "fov_degrees": 45, "near": 0.1, "far": 100},
                        "renderer": {
                            "type": "webgl_3d",
                            "renderer_id": "test-webgl",
                            "contract_version": "1.0",
                            "implementation": "external",
                            "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
                            "capabilities": {"asset_types": ["model_3d"], "fixed_clock": True, "fallback": True, "dom_mirror": True, "metrics": True},
                            "metrics": ["fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"],
                            "entrypoint": "renderers/scene.js",
                            "runtime_sha256": "sha256:" + "a" * 64,
                            "version": "webgl2",
                            "canvas_id": "scene-canvas",
                            "alpha": True,
                            "color_space": "srgb",
                            "antialias": True,
                            "context_loss": {"on_loss": "fallback", "on_restore": "reload", "max_restore_attempts": 1},
                        },
                        "coordinate_transform": {
                            "screen_to_canvas": "(client - rect.origin) * dpr / css_scale",
                            "canvas_to_world": "inverse(camera_projection) * canvas_point",
                            "letterbox": {"strategy": "center", "preserve_aspect_ratio": True},
                        },
                        "loading": {
                            "ready_barrier": "all_required_assets",
                            "timeout_ms": 1500,
                            "max_concurrency": 4,
                            "failure_mode": "fallback",
                            "retry": {"max_attempts": 1, "backoff_ms": 100},
                        },
                        "accessibility": {
                            "dom_mirror": "required",
                            "label": "Hero scene",
                            "keyboard_focus": "entities",
                            "reduced_motion": "no_animation",
                        },
                        "capability_requirements": {
                            "browser": "chromium",
                            "webgl": "webgl2",
                            "dpr": {"min": 1, "max": 2},
                            "color_space": "srgb",
                            "fonts": ["assets/fonts/ui.woff2"],
                            "device_class": ["desktop", "high_dpr"],
                        },
                        "resource_lifecycle": {
                            "preload": "first_frame",
                            "decode": "before_ready",
                            "cache": "release_on_route_leave",
                            "release_on_route_leave": True,
                            "release_on_context_loss": "reload",
                            "failure_mode": "fallback",
                        },
                        "layers": [{"layer_id": "main", "z_index": 0, "entity_ids": ["hero"], "blend_mode": "normal", "mask_id": None, "clip_id": None, "depth_test": True, "transparent_sort": "back_to_front"}],
                        "entity_ids": ["hero"],
                        "timeline_ids": ["hero-loop"],
                        "performance": {"target_fps": 60, "max_draw_calls": 100, "max_texture_size": 2048, "max_frame_ms": 16.7, "max_texture_memory_mb": 256, "initial_ready_ms": 1500},
                        "fallback": {"mode": "static_image", "trigger": "webgl unavailable", "asset_key": "hero-fallback"},
                    }],
                },
            )],
            "entity_specs": [_write_json(
                root,
                "entities.json",
                {
                    "schema_version": "2.0",
                    "project_id": "project-1",
                    "revision": 1,
                    "entities": [{
                        "entity_id": "hero",
                        "page_id": "home",
                        "parent_id": None,
                        "anchor": {"x": 0, "y": 0, "z": 0, "unit": "world", "origin": "center"},
                        "local_transform": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
                        "world_transform": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
                        "transform_order": ["scale", "rotate", "translate"],
                        "z_index": 1,
                        "asset_type": "model_3d",
                        "asset_key": "hero-model",
                        "initial_state_id": "idle",
                        "states": [{
                            "state_id": "idle",
                            "asset_key": "hero-idle",
                            "transparent_background": True,
                            "enter_when": "page ready",
                            "exit_when": "page leaves",
                            "return_state": "idle",
                            "animation_clip_ids": [],
                            "interruptions": ["user interaction"],
                            "transition": {"event": "page ready", "from_state": "idle", "to_state": "idle", "interruptible": True},
                        }],
                        "view_references": ["front", "left", "back"],
                        "timeline_id": "hero-loop",
                        "data_binding": {"status": "fixture.status"},
                        "interaction_orientation": "pointer",
                        "visual_bounds": {"x": -1, "y": -1, "width": 2, "height": 2, "unit": "world"},
                        "hit_area": {
                            "coordinate_space": "world",
                            "shape": "rect",
                            "bounds": {"x": -1, "y": -1, "width": 2, "height": 2, "unit": "world"},
                            "enabled": True,
                            "focusable": True,
                        },
                        "runtime": {"opacity": 1, "blend_mode": "normal", "visible": True},
                        "asset_contract": {
                            "asset_key": "hero-model",
                            "state_ids": ["idle"],
                            "load_policy": "eager",
                            "fallback_asset_key": "hero-fallback",
                        },
                    }],
                },
            )],
            "measurements": [_write_json(
                root,
                "measurements.json",
                {
                    "schema_version": "2.0",
                    "project_id": "project-1",
                    "revision": 1,
                    "measurements": [{
                        "measurement_id": "hero-position",
                        "page_id": "home",
                        "element_id": "hero",
                        "viewport_id": "desktop",
                        "source": "design-document.md",
                        "method": "programmatic",
                        "tool": "pixel-measurer",
                        "tool_version": "1.0",
                        "input_path": "design-document.md",
                        "input_sha256": _sha256(design_document),
                        "evidence_path": "evidence/hero-position.json",
                        "evidence_sha256": _sha256(evidence_path),
                        "color_space": "srgb",
                        "confidence": 0.95,
                        "raw_value": {"x": 10, "y": 20},
                        "sampling_region": {"x": 0, "y": 0, "width": 1440, "height": 900},
                        "sampling_scale": 1,
                        "color_sampling": {"method": "direct", "antialiasing": "included"},
                        "unit_conversion": {"from_unit": "design_px", "to_unit": "css_px", "scale": 1, "offset": 0},
                        "review_status": "accepted",
                        "measurement_proof": measurement_proof,
                        "bounds": {"x": 10, "y": 20, "width": 400, "height": 400},
                        "tolerance": {"x": 2, "y": 2},
                    }],
                },
            )],
            "timelines": [_write_json(
                root,
                "timelines.json",
                {
                    "schema_version": "2.0",
                    "project_id": "project-1",
                    "revision": 1,
                    "timelines": [{
                        "timeline_id": "hero-loop",
                        "page_id": "home",
                        "trigger": "page ready",
                        "delay_ms": 0,
                        "duration_ms": 1000,
                        "loop": True,
                        "end_state": "idle",
                        "clock": "fixed",
                        "start_condition": "page ready",
                        "pause_when_hidden": True,
                        "sample_points_ms": [0, 1, 500, 1000],
                        "sample_points": {
                            "start": 0,
                            "trigger": 1,
                            "mid": 500,
                            "end": 1000,
                            "reduced_motion": 0,
                        },
                        "motion_policy": {
                            "attention_priority": "primary",
                            "max_concurrent": 1,
                            "loop_condition": "while page is visible",
                            "interruptible": True,
                            "interruptions": ["user interaction", "reduced motion"],
                            "blocks_primary_interaction": False,
                        },
                        "tracks": [{"track_id": "hero-y", "target": "hero", "property": "position.y", "keyframes": [{"at_ms": 0, "value": 0}, {"at_ms": 1000, "value": 1}], "easing": "ease-in-out"}],
                        "reduced_motion": {"mode": "no_animation"},
                    }],
                },
            )],
        }

    def _design(self, root: Path, pages: dict, refs: dict) -> dict:
        return {
            "schema_version": "2.0",
            "project_id": "project-1",
            "design_version": "design-1",
            "page_specs": [{"id": "home", "path": "pages/home.json", "sha256": "sha256:" + "a" * 64, "page_id": "home"}],
            "prototypes": [{"id": "home.desktop", "path": "prototypes/home.png", "sha256": "sha256:" + "b" * 64, "page_id": "home"}],
            "design_document": {"id": "design-document", "path": "design-document.md", "sha256": _sha256(root / "design-document.md")},
            "requirement_ids": sorted(required_requirement_ids(pages)),
            **refs,
        }

    def _dynamic_assets(self, root: Path) -> dict:
        def file_reference(relative: str, content: bytes) -> dict:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            return {"path": relative, "sha256": _sha256(path)}

        model = file_reference("assets/hero.glb", b"glTF\x02\x00\x00\x00\x0c\x00\x00\x00")
        idle = file_reference("assets/hero-idle.png", b"idle")
        front = file_reference("assets/hero-front.png", b"front")
        left = file_reference("assets/hero-left.png", b"left")
        back = file_reference("assets/hero-back.png", b"back")
        fallback = file_reference("assets/hero-fallback.png", b"fallback")
        return {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "assets": [
                {
                    "element_id": "hero",
                    "asset_key": "hero-model",
                    "implementation": "model_3d",
                    "asset_type": "model_3d",
                    "source_files": [model],
                    "runtime": {
                        "format": "glb",
                        "version": "1.0",
                        "entrypoint": "assets/hero.glb",
                        "external_references": False,
                    },
                    "states": [{
                        "state_id": "idle",
                        "asset_key": "hero-idle",
                        "source_files": [idle],
                        "transparent_background": True,
                        "animation_clip_ids": [],
                        "checks": {"geometry": True},
                    }],
                    "views": [
                        {
                            "view": "front",
                            "source_file": front,
                            "reference_context": {
                                "canvas_size": {"width": 1024, "height": 1024},
                                "projection": "orthographic",
                                "scale": 1,
                                "anchor": [0.5, 1],
                                "pose_id": "neutral",
                                "background": "transparent",
                            },
                        },
                        {
                            "view": "left",
                            "source_file": left,
                            "reference_context": {
                                "canvas_size": {"width": 1024, "height": 1024},
                                "projection": "orthographic",
                                "scale": 1,
                                "anchor": [0.5, 1],
                                "pose_id": "neutral",
                                "background": "transparent",
                            },
                        },
                        {
                            "view": "back",
                            "source_file": back,
                            "reference_context": {
                                "canvas_size": {"width": 1024, "height": 1024},
                                "projection": "orthographic",
                                "scale": 1,
                                "anchor": [0.5, 1],
                                "pose_id": "neutral",
                                "background": "transparent",
                            },
                        },
                    ],
                    "model_spec": {
                        "coordinate_system": {
                            "handedness": "right",
                            "unit": "m",
                            "up_axis": "+Y",
                            "forward_axis": "+Z",
                            "origin_reference": "base",
                            "origin": [0, 0, 0],
                            "scale": [1, 1, 1],
                        },
                        "reference_context": {
                            "canvas_size": {"width": 1024, "height": 1024},
                            "projection": "orthographic",
                            "scale": 1,
                            "anchor": [0.5, 1],
                            "pose_id": "neutral",
                            "background": "transparent",
                        },
                        "geometry": {
                            "bounds": {"min": [-1, -1, -1], "max": [1, 1, 1]},
                            "normals": "present",
                            "uv": "absent",
                            "vertex_count": 8,
                            "triangle_count": 12,
                            "skinning": {"mode": "none", "bind_pose": "none", "bone_count": 0, "weights": "none"},
                        },
                        "materials": {
                            "color_space": "srgb",
                            "alpha_mode": "opaque",
                            "textures": [],
                            "max_texture_size": 2048,
                            "mipmap": "disabled",
                        },
                        "animations": {"clips": []},
                        "processing": {
                            "steps": [
                                {"step_id": "convert", "operation": "convert_model", "tool": "fixture-converter", "tool_version": "1.0", "parameters": {}, "inputs": [model], "outputs": [model]},
                                {"step_id": "validate", "operation": "validate", "tool": "fixture-validator", "tool_version": "1.0", "parameters": {}, "inputs": [model], "outputs": [model]},
                            ],
                        },
                        "checks": {"geometry": True, "materials": True, "textures": True, "animations": True, "processing": True, "fallback": True},
                    },
                    "fallback_asset_key": "hero-fallback",
                    "checks": {"geometry": True, "materials": True, "textures": True, "animations": True, "processing": True, "fallback": True},
                },
                {
                    "element_id": "hero-idle",
                    "asset_key": "hero-idle",
                    "implementation": "existing_image",
                    "source_kind": "existing_image",
                    "source_path": idle["path"],
                    "sha256": idle["sha256"],
                    "width": 1,
                    "height": 1,
                    "mode": "RGBA",
                    "has_alpha": True,
                    "used_in": ["home"],
                    "requirement_ids": ["req.page.home"],
                    "checks": {
                        "decoded": True,
                        "source_changed": False,
                        "dimensions": True,
                        "path": True,
                    },
                },
                {
                    "element_id": "hero-fallback",
                    "asset_key": "hero-fallback",
                    "implementation": "existing_image",
                    "source_kind": "existing_image",
                    "source_path": fallback["path"],
                    "sha256": fallback["sha256"],
                    "width": 1,
                    "height": 1,
                    "mode": "RGBA",
                    "has_alpha": True,
                    "used_in": ["home"],
                    "requirement_ids": ["req.page.home"],
                    "checks": {
                        "decoded": True,
                        "source_changed": False,
                        "dimensions": True,
                        "path": True,
                    },
                },
            ],
        }

    def _add_performance_observation(self, root: Path, refs: dict) -> None:
        scene_path = root / refs["scene_specs"][0]["path"]
        scene = json.loads(scene_path.read_text(encoding="utf-8"))
        scene_value = dict(scene["scenes"][0])
        scene_value.pop("performance_observation", None)
        scene_input_sha256 = "sha256:" + hashlib.sha256(
            json.dumps(scene_value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        actual = {
            "fps": 60,
            "frame_ms": 16.2,
            "draw_calls": 42,
            "max_texture_size": 1024,
            "texture_memory_mb": 128,
            "initial_ready_ms": 900,
        }
        receipt_path = root / "evidence" / "scene-renderer-receipt.json"
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        registry = self._dynamic_assets(root)
        asset_hashes = set()
        for asset in registry.get("assets", []):
            if not isinstance(asset, dict):
                continue
            if isinstance(asset.get("source_path"), str) and isinstance(asset.get("sha256"), str):
                asset_hashes.add(asset["sha256"])
            references = list(asset.get("source_files", []))
            for state in asset.get("states", []):
                if isinstance(state, dict):
                    references.extend(state.get("source_files", []))
            for view in asset.get("views", []):
                if isinstance(view, dict):
                    references.append(view.get("source_file"))
            for reference in references:
                if isinstance(reference, dict) and isinstance(reference.get("sha256"), str):
                    asset_hashes.add(reference["sha256"])
        receipt_path.write_text(json.dumps({
            "source": "injected-scene-renderer",
            "test_only": True,
            "project_id": "project-1",
            "revision": 1,
            "scene_id": "scene-home",
            "execution_id": "exec-test",
            "run_id": "run-test",
            "renderer_id": "test-1",
            "renderer_version": "1.0",
            "runtime_sha256": "sha256:" + "a" * 64,
            "scene_input_sha256": scene_input_sha256,
            "payload_sha256": "sha256:" + "p" * 64,
            "asset_sha256s": sorted(asset_hashes),
            "font_sha256s": [_sha256(root / "assets" / "fonts" / "ui.woff2")],
            "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
            "metrics": actual,
        }, sort_keys=True), encoding="utf-8")
        scene["scenes"][0]["performance_observation"] = {
            "actual": actual,
            "budget": scene["scenes"][0]["performance"],
            "passed": True,
            "measurement_source": "scene-renderer/test-1",
            "sampled_at_ms": 1200,
            "execution_id": "exec-test",
            "project_id": "project-1",
            "revision": 1,
            "scene_input_sha256": scene_input_sha256,
            "renderer_receipt_path": "evidence/scene-renderer-receipt.json",
            "renderer_receipt_sha256": _sha256(receipt_path),
        }
        scene_path.write_text(json.dumps(scene), encoding="utf-8")
        refs["scene_specs"][0]["sha256"] = _sha256(scene_path)

    def test_complex_design_requires_all_structured_records(self) -> None:
        pages = self._pages()
        version = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "design_version": "design-1",
            "page_specs": [{"id": "home", "path": "pages/home.json", "sha256": "sha256:" + "a" * 64, "page_id": "home"}],
            "prototypes": [{"id": "home.desktop", "path": "prototypes/home.png", "sha256": "sha256:" + "b" * 64, "page_id": "home"}],
            "requirement_ids": sorted(required_requirement_ids(pages)),
        }
        with self.assertRaisesRegex(DesignRecordError, "design_document"):
            validate_design_version(version, pages)

    def test_complex_design_records_validate_and_dynamic_2d_states_need_transparency(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "design_version": "design-1",
                "page_specs": [{"id": "home", "path": "pages/home.json", "sha256": "sha256:" + "a" * 64, "page_id": "home"}],
                "prototypes": [{"id": "home.desktop", "path": "prototypes/home.png", "sha256": "sha256:" + "b" * 64, "page_id": "home"}],
                "design_document": {"id": "design-document", "path": "design-document.md", "sha256": _sha256(root / "design-document.md")},
                "requirement_ids": sorted(required_requirement_ids(pages)),
                **refs,
            }
            for field, schema in (("scene_specs", "scene.schema.json"), ("entity_specs", "entity.schema.json"), ("measurements", "measurement.schema.json"), ("timelines", "timeline.schema.json")):
                reference = refs[field][0]
                validate_document(json.loads((root / reference["path"]).read_text(encoding="utf-8")), schema)
            self.assertEqual(validate_design_artifacts(root, design, pages)["entity_specs"], 1)

            entity_path = root / refs["entity_specs"][0]["path"]
            entity = json.loads(entity_path.read_text(encoding="utf-8"))
            entity["entities"][0]["asset_type"] = "state_images"
            entity["entities"][0]["timeline_id"] = "hero-loop"
            entity["entities"][0]["states"] = [
                {
                    "state_id": "idle",
                    "asset_key": "idle",
                    "transparent_background": True,
                    "enter_when": "page ready",
                    "exit_when": "run requested",
                    "return_state": "idle",
                    "interruptions": ["user interaction"],
                    "transition": {"event": "page ready", "from_state": "idle", "to_state": "idle", "interruptible": True},
                },
                {
                    "state_id": "run",
                    "asset_key": "run",
                    "transparent_background": False,
                    "enter_when": "run requested",
                    "exit_when": "run complete",
                    "return_state": "idle",
                    "interruptions": ["user interaction"],
                    "transition": {"event": "run requested", "from_state": "run", "to_state": "idle", "interruptible": True},
                },
            ]
            entity["entities"][0]["asset_contract"]["state_ids"] = ["idle", "run"]
            entity_path.write_text(json.dumps(entity), encoding="utf-8")
            refs["entity_specs"][0]["sha256"] = _sha256(entity_path)
            with self.assertRaisesRegex(ExperienceRecordError, "transparent"):
                validate_design_artifacts(root, design, pages)

    def test_complex_design_records_must_share_scene_entity_and_timeline_ids(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            scene_path = root / refs["scene_specs"][0]["path"]
            scene = json.loads(scene_path.read_text(encoding="utf-8"))
            scene["scenes"][0]["entity_ids"] = ["missing"]
            scene_path.write_text(json.dumps(scene), encoding="utf-8")
            refs["scene_specs"][0]["sha256"] = _sha256(scene_path)
            design = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "design_version": "design-1",
                "page_specs": [{"id": "home", "path": "pages/home.json", "sha256": "sha256:" + "a" * 64, "page_id": "home"}],
                "prototypes": [{"id": "home.desktop", "path": "prototypes/home.png", "sha256": "sha256:" + "b" * 64, "page_id": "home"}],
                "design_document": {"id": "design-document", "path": "design-document.md", "sha256": _sha256(root / "design-document.md")},
                "requirement_ids": sorted(required_requirement_ids(pages)),
                **refs,
            }
            with self.assertRaisesRegex(ExperienceRecordError, "missing entity"):
                validate_design_artifacts(root, design, pages)

    def test_complex_entity_keeps_visual_bounds_and_hit_area_separate(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            entity_path = root / refs["entity_specs"][0]["path"]
            entity = json.loads(entity_path.read_text(encoding="utf-8"))
            entity["entities"][0]["hit_area"]["enabled"] = False
            entity_path.write_text(json.dumps(entity), encoding="utf-8")
            refs["entity_specs"][0]["sha256"] = _sha256(entity_path)
            design = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "design_version": "design-1",
                "page_specs": [{"id": "home", "path": "pages/home.json", "sha256": "sha256:" + "a" * 64, "page_id": "home"}],
                "prototypes": [{"id": "home.desktop", "path": "prototypes/home.png", "sha256": "sha256:" + "b" * 64, "page_id": "home"}],
                "design_document": {"id": "design-document", "path": "design-document.md", "sha256": _sha256(root / "design-document.md")},
                "requirement_ids": sorted(required_requirement_ids(pages)),
                **refs,
            }
            with self.assertRaisesRegex(ExperienceRecordError, "enabled hit area"):
                validate_design_artifacts(root, design, pages)

    def test_sequence_state_requires_frame_metadata(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            entity_path = root / refs["entity_specs"][0]["path"]
            entity = json.loads(entity_path.read_text(encoding="utf-8"))
            entity["entities"][0]["asset_type"] = "sequence"
            entity["entities"][0]["states"] = [{
                "state_id": "run",
                "asset_key": "run",
                "transparent_background": True,
                "source_files": ["assets/run-000.png"],
                "enter_when": "run requested",
                "exit_when": "run complete",
                "return_state": "run",
                "interruptions": ["user interaction"],
                "transition": {"event": "run requested", "from_state": "run", "to_state": "run", "interruptible": True},
            }]
            entity["entities"][0]["initial_state_id"] = "run"
            entity["entities"][0]["asset_contract"]["state_ids"] = ["run"]
            entity_path.write_text(json.dumps(entity), encoding="utf-8")
            refs["entity_specs"][0]["sha256"] = _sha256(entity_path)
            design = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "design_version": "design-1",
                "page_specs": [{"id": "home", "path": "pages/home.json", "sha256": "sha256:" + "a" * 64, "page_id": "home"}],
                "prototypes": [{"id": "home.desktop", "path": "prototypes/home.png", "sha256": "sha256:" + "b" * 64, "page_id": "home"}],
                "design_document": {"id": "design-document", "path": "design-document.md", "sha256": _sha256(root / "design-document.md")},
                "requirement_ids": sorted(required_requirement_ids(pages)),
                **refs,
            }
            with self.assertRaisesRegex(ExperienceRecordError, "frame data"):
                validate_design_artifacts(root, design, pages)

    def test_sequence_frame_count_matches_registered_files(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            entity_path = root / refs["entity_specs"][0]["path"]
            entity = json.loads(entity_path.read_text(encoding="utf-8"))
            entity["entities"][0]["asset_type"] = "sequence"
            entity["entities"][0]["states"] = [{
                "state_id": "run",
                "asset_key": "run",
                "transparent_background": True,
                "frame_count": 2,
                "frame_rate": 12,
                "loop": True,
                "source_files": ["assets/run-000.png"],
                "enter_when": "run requested",
                "exit_when": "run complete",
                "return_state": "run",
                "interruptions": ["user interaction"],
                "transition": {"event": "run requested", "from_state": "run", "to_state": "run", "interruptible": True},
            }]
            entity["entities"][0]["initial_state_id"] = "run"
            entity["entities"][0]["asset_contract"]["state_ids"] = ["run"]
            entity_path.write_text(json.dumps(entity), encoding="utf-8")
            refs["entity_specs"][0]["sha256"] = _sha256(entity_path)
            design = self._design(root, pages, refs)
            with self.assertRaisesRegex(ExperienceRecordError, "frame count"):
                validate_design_artifacts(root, design, pages)

    def test_timeline_requires_reduced_motion_sample_and_duration_bound(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            refs = self._records(root)
            design = self._design(root, pages, refs)
            timeline_path = root / refs["timelines"][0]["path"]
            timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
            timeline["timelines"][0]["sample_points_ms"] = [0, 1, 500, 1000]
            timeline["timelines"][0]["sample_points"]["reduced_motion"] = 1200
            timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
            refs["timelines"][0]["sha256"] = _sha256(timeline_path)
            with self.assertRaisesRegex(ExperienceRecordError, "exceeds duration"):
                validate_design_artifacts(root, design, pages)

    def test_timeline_rejects_duplicate_ordered_sample_points(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            refs = self._records(root)
            design = self._design(root, pages, refs)
            timeline_path = root / refs["timelines"][0]["path"]
            timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
            timeline["timelines"][0]["sample_points"]["trigger"] = 0
            timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
            refs["timelines"][0]["sha256"] = _sha256(timeline_path)
            with self.assertRaisesRegex(ExperienceRecordError, "not ordered"):
                validate_design_artifacts(root, design, pages)

    def test_dynamic_state_requires_transition_contract(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = self._design(root, pages, refs)
            entity_path = root / refs["entity_specs"][0]["path"]
            entity = json.loads(entity_path.read_text(encoding="utf-8"))
            entity["entities"][0]["states"][0].pop("enter_when")
            entity_path.write_text(json.dumps(entity), encoding="utf-8")
            refs["entity_specs"][0]["sha256"] = _sha256(entity_path)
            with self.assertRaisesRegex(ExperienceRecordError, "enter_when"):
                validate_design_artifacts(root, design, pages)

    def test_scene_requires_capability_and_resource_lifecycle_records(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = self._design(root, pages, refs)
            scene_path = root / refs["scene_specs"][0]["path"]
            scene = json.loads(scene_path.read_text(encoding="utf-8"))
            scene["scenes"][0].pop("resource_lifecycle")
            scene_path.write_text(json.dumps(scene), encoding="utf-8")
            refs["scene_specs"][0]["sha256"] = _sha256(scene_path)
            with self.assertRaisesRegex(ExperienceRecordError, "experience record is invalid"):
                validate_design_artifacts(root, design, pages)

    def test_measurements_must_reference_page_element_and_viewport(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = self._design(root, pages, refs)
            measurement_path = root / refs["measurements"][0]["path"]
            measurement = json.loads(measurement_path.read_text(encoding="utf-8"))
            measurement["measurements"][0]["viewport_id"] = "tablet"
            measurement_path.write_text(json.dumps(measurement), encoding="utf-8")
            refs["measurements"][0]["sha256"] = _sha256(measurement_path)
            with self.assertRaisesRegex(ExperienceRecordError, "viewport"):
                validate_design_artifacts(root, design, pages)

    def test_measurements_must_bind_existing_input_and_evidence_bytes(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = self._design(root, pages, refs)
            evidence_path = root / "evidence" / "hero-position.json"
            evidence_path.write_text("replaced", encoding="utf-8")
            with self.assertRaisesRegex(ExperienceRecordError, "checksum does not match"):
                validate_design_artifacts(root, design, pages)

    def test_measurement_evidence_metadata_cannot_be_changed_independently(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = self._design(root, pages, refs)
            evidence_path = root / "evidence" / "hero-position.json"
            evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
            evidence["tool_version"] = "tampered"
            evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
            measurement_path = root / refs["measurements"][0]["path"]
            measurement = json.loads(measurement_path.read_text(encoding="utf-8"))
            measurement["measurements"][0]["evidence_sha256"] = _sha256(evidence_path)
            measurement_path.write_text(json.dumps(measurement), encoding="utf-8")
            refs["measurements"][0]["sha256"] = _sha256(measurement_path)
            with self.assertRaisesRegex(ExperienceRecordError, "bound to a different measurement"):
                validate_design_artifacts(root, self._design(root, pages, refs), pages)

    def test_reference_only_measurement_cannot_pass_production_validation(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            measurement_path = root / refs["measurements"][0]["path"]
            measurement = json.loads(measurement_path.read_text(encoding="utf-8"))
            proof = measurement["measurements"][0]["measurement_proof"]
            proof.pop("tool_path")
            proof.pop("tool_sha256")
            proof["mode"] = "reference_only"
            measurement_path.write_text(json.dumps(measurement), encoding="utf-8")
            evidence_path = root / "evidence" / "hero-position.json"
            evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
            evidence["measurement_proof"] = proof
            evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
            measurement["measurements"][0]["evidence_sha256"] = _sha256(evidence_path)
            measurement_path.write_text(json.dumps(measurement), encoding="utf-8")
            refs["measurements"][0]["sha256"] = _sha256(measurement_path)
            design = self._design(root, pages, refs)
            with self.assertRaisesRegex(ExperienceRecordError, "reference_only"):
                validate_design_artifacts(root, design, pages, require_production_measurements=True)

    def test_signed_service_measurement_requires_a_valid_service_signature(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            measurement_path = root / refs["measurements"][0]["path"]
            measurement = json.loads(measurement_path.read_text(encoding="utf-8"))
            original = measurement["measurements"][0]
            value_sha256 = original["measurement_proof"]["value_sha256"]
            private_pem, public_pem = _measurement_service_keys()
            receipt_payload = {
                "schema_version": "2.0",
                "kind": "measurement_service_receipt",
                "source": "pixsembly-measurement-service",
                "service_instance_id": "measurements-1",
                "measurement_id": original["measurement_id"],
                "input_sha256": original["input_sha256"],
                "value_sha256": value_sha256,
                "tool": original["tool"],
                "tool_version": original["tool_version"],
                "created_at": "2026-08-18T00:00:00+00:00",
            }
            with patch.object(receipt_crypto, "MEASUREMENT_SERVICE_PUBLIC_KEY_PEM", public_pem), patch.dict(
                os.environ,
                {"PIXSEMBLY_MEASUREMENT_SERVICE_PRIVATE_KEY": private_pem.decode("ascii")},
                clear=False,
            ):
                receipt = {**receipt_payload, **sign_measurement_service_receipt(receipt_payload)}
                receipt_path = root / "evidence" / "measurement-receipt.json"
                receipt_path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
                proof = {
                    "mode": "signed_service",
                    "value_sha256": value_sha256,
                    "receipt_path": "evidence/measurement-receipt.json",
                    "receipt_sha256": _sha256(receipt_path),
                    "key_id": receipt["key_id"],
                    "signature": receipt["signature"],
                }
                original["measurement_proof"] = proof
                evidence_path = root / original["evidence_path"]
                evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
                evidence["measurement_proof"] = proof
                evidence_path.write_text(json.dumps(evidence, sort_keys=True), encoding="utf-8")
                original["evidence_sha256"] = _sha256(evidence_path)
                measurement_path.write_text(json.dumps(measurement, sort_keys=True), encoding="utf-8")
                refs["measurements"][0]["sha256"] = _sha256(measurement_path)
                design = self._design(root, pages, refs)
                validate_design_artifacts(root, design, pages, require_production_measurements=True)

                tampered = dict(receipt)
                tampered["value_sha256"] = "sha256:" + "c" * 64
                receipt_path.write_text(json.dumps(tampered, sort_keys=True), encoding="utf-8")
                with self.assertRaisesRegex(ExperienceRecordError, "checksum does not match"):
                    validate_design_artifacts(root, design, pages, require_production_measurements=True)

    def test_scene_layers_cannot_duplicate_or_omit_entities(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            scene_path = root / refs["scene_specs"][0]["path"]
            scene = json.loads(scene_path.read_text(encoding="utf-8"))
            scene["scenes"][0]["layers"].append({"layer_id": "duplicate", "z_index": 1, "entity_ids": ["hero"], "blend_mode": "normal", "mask_id": None, "clip_id": None, "depth_test": True, "transparent_sort": "back_to_front"})
            scene_path.write_text(json.dumps(scene), encoding="utf-8")
            refs["scene_specs"][0]["sha256"] = _sha256(scene_path)
            with self.assertRaisesRegex(ExperienceRecordError, "multiple layers"):
                validate_design_artifacts(root, self._design(root, pages, refs), pages)

    def test_entity_anchor_and_parent_transform_are_consistent(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            entity_path = root / refs["entity_specs"][0]["path"]
            entity = json.loads(entity_path.read_text(encoding="utf-8"))
            entity["entities"][0]["parent_id"] = "hero"
            entity_path.write_text(json.dumps(entity), encoding="utf-8")
            refs["entity_specs"][0]["sha256"] = _sha256(entity_path)
            with self.assertRaisesRegex(ExperienceRecordError, "parent_id"):
                validate_design_artifacts(root, self._design(root, pages, refs), pages)

    def test_scene_camera_clipping_range_must_be_valid(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            scene_path = root / refs["scene_specs"][0]["path"]
            scene = json.loads(scene_path.read_text(encoding="utf-8"))
            scene["scenes"][0]["camera"]["near"] = 100
            scene_path.write_text(json.dumps(scene), encoding="utf-8")
            refs["scene_specs"][0]["sha256"] = _sha256(scene_path)
            with self.assertRaisesRegex(ExperienceRecordError, "clipping range"):
                validate_design_artifacts(root, self._design(root, pages, refs), pages)

    def test_measurement_typography_must_bind_a_real_font_file(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            font_path = root / "assets" / "ui.woff2"
            font_path.parent.mkdir(parents=True, exist_ok=True)
            font_path.write_bytes(b"font")
            measurement_path = root / refs["measurements"][0]["path"]
            measurement = json.loads(measurement_path.read_text(encoding="utf-8"))
            measurement["measurements"][0]["typography"] = {
                "font_family": "Test UI",
                "font_file": "assets/ui.woff2",
                "font_sha256": _sha256(font_path),
                "font_size_px": 16,
                "line_height_px": 24,
                "weight": 400,
                "letter_spacing_px": 0,
                "match_confidence": 0.8,
            }
            value_payload = {
                "raw_value": measurement["measurements"][0]["raw_value"],
                "sampling_region": measurement["measurements"][0]["sampling_region"],
                "sampling_scale": measurement["measurements"][0]["sampling_scale"],
                "color_sampling": measurement["measurements"][0]["color_sampling"],
                "unit_conversion": measurement["measurements"][0]["unit_conversion"],
                "bounds": measurement["measurements"][0]["bounds"],
                "tolerance": measurement["measurements"][0]["tolerance"],
                "typography": measurement["measurements"][0]["typography"],
            }
            value_sha256 = "sha256:" + hashlib.sha256(
                json.dumps(value_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            measurement["measurements"][0]["measurement_proof"]["value_sha256"] = value_sha256
            measurement_path.write_text(json.dumps(measurement), encoding="utf-8")
            evidence_path = root / "evidence" / "hero-position.json"
            evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
            evidence["typography"] = measurement["measurements"][0]["typography"]
            evidence["measurement_proof"] = measurement["measurements"][0]["measurement_proof"]
            evidence["value_sha256"] = value_sha256
            evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
            measurement["measurements"][0]["evidence_sha256"] = _sha256(evidence_path)
            measurement_path.write_text(json.dumps(measurement), encoding="utf-8")
            refs["measurements"][0]["sha256"] = _sha256(measurement_path)
            design = self._design(root, pages, refs)
            self.assertEqual(validate_design_artifacts(root, design, pages)["measurements"], 1)
            font_path.write_bytes(b"changed")
            with self.assertRaisesRegex(ExperienceRecordError, "font checksum"):
                validate_design_artifacts(root, design, pages)

    def test_complex_asset_keys_must_exist_in_the_registry(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = self._design(root, pages, refs)
            assets = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "revision": 1,
                "assets": [{"element_id": "hero-fallback"}],
            }
            with self.assertRaisesRegex(ExperienceRecordError, "asset key"):
                validate_design_artifacts(root, design, pages, assets=assets)

    def test_dynamic_registry_files_states_views_and_performance_are_bound(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            self._add_performance_observation(root, refs)
            design = self._design(root, pages, refs)
            self.assertEqual(
                validate_design_artifacts(root, design, pages, assets=self._dynamic_assets(root))["scene_specs"],
                1,
            )

    def test_dynamic_state_file_must_exist_and_match_sha256(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            self._add_performance_observation(root, refs)
            design = self._design(root, pages, refs)
            assets = self._dynamic_assets(root)
            (root / "assets/hero-idle.png").write_bytes(b"changed")
            with self.assertRaisesRegex(ExperienceRecordError, "checksum"):
                validate_design_artifacts(root, design, pages, assets=assets)

    def test_dynamic_view_file_must_exist_and_match_sha256(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            self._add_performance_observation(root, refs)
            design = self._design(root, pages, refs)
            assets = self._dynamic_assets(root)
            (root / "assets/hero-left.png").unlink()
            with self.assertRaisesRegex(ExperienceRecordError, "missing"):
                validate_design_artifacts(root, design, pages, assets=assets)

    def test_model_entity_requires_front_side_and_back_views(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = self._design(root, pages, refs)
            entity_path = root / refs["entity_specs"][0]["path"]
            entity = json.loads(entity_path.read_text(encoding="utf-8"))
            entity["entities"][0]["view_references"] = ["top", "bottom", "right"]
            entity_path.write_text(json.dumps(entity), encoding="utf-8")
            refs["entity_specs"][0]["sha256"] = _sha256(entity_path)
            with self.assertRaisesRegex(ExperienceRecordError, "experience record is invalid"):
                validate_design_artifacts(root, design, pages)

    def test_model_asset_requires_front_side_and_back_views(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            self._add_performance_observation(root, refs)
            design = self._design(root, pages, refs)
            assets = self._dynamic_assets(root)
            assets["assets"][0]["views"] = [
                {"view": "top", "source_file": assets["assets"][0]["views"][0]["source_file"]},
                {"view": "bottom", "source_file": assets["assets"][0]["views"][1]["source_file"]},
                {"view": "right", "source_file": assets["assets"][0]["views"][2]["source_file"]},
            ]
            with self.assertRaisesRegex(ExperienceRecordError, "front, side and back"):
                validate_design_artifacts(root, design, pages, assets=assets)

    def test_model_asset_requires_explicit_coordinate_and_processing_record(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            self._add_performance_observation(root, refs)
            design = self._design(root, pages, refs)
            assets = self._dynamic_assets(root)
            assets["assets"][0]["model_spec"]["coordinate_system"]["forward_axis"] = "+Y"
            with self.assertRaisesRegex(ExperienceRecordError, "axes are parallel"):
                validate_design_artifacts(root, design, pages, assets=assets)

            assets = self._dynamic_assets(root)
            assets["assets"][0]["model_spec"]["processing"]["steps"] = [
                assets["assets"][0]["model_spec"]["processing"]["steps"][0]
            ]
            with self.assertRaisesRegex(ExperienceRecordError, "missing operations"):
                validate_design_artifacts(root, design, pages, assets=assets)

    def test_model_asset_rejects_invalid_runtime_bytes_and_unknown_animation_clip(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            self._add_performance_observation(root, refs)
            design = self._design(root, pages, refs)
            assets = self._dynamic_assets(root)
            model_path = root / "assets/hero.glb"
            model_path.write_bytes(b"not-a-glb")
            assets["assets"][0]["source_files"][0]["sha256"] = _sha256(model_path)
            with self.assertRaisesRegex(AssetError, "not a GLB"):
                validate_model_3d_spec(assets["assets"][0], project_root=root)

            assets = self._dynamic_assets(root)
            assets["assets"][0]["states"][0]["animation_clip_ids"] = ["missing-clip"]
            with self.assertRaisesRegex(ExperienceRecordError, "unknown clip"):
                validate_design_artifacts(root, design, pages, assets=assets)

    def test_valid_glb_content_must_match_model_spec(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assets = self._dynamic_assets(root)
            document = {
                "asset": {"version": "2.0"},
                "accessors": [{"count": 3, "min": [0, 0, 0], "max": [1, 1, 1]}],
                "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]}],
            }
            json_chunk = json.dumps(document, separators=(",", ":")).encode("utf-8")
            json_chunk += b" " * ((4 - len(json_chunk) % 4) % 4)
            glb = b"glTF" + struct.pack("<II", 2, 12 + 8 + len(json_chunk))
            glb += struct.pack("<I4s", len(json_chunk), b"JSON") + json_chunk
            model_path = root / "assets" / "hero.glb"
            model_path.write_bytes(glb)
            model_sha256 = _sha256(model_path)
            model_asset = assets["assets"][0]
            for reference in model_asset["source_files"]:
                reference["sha256"] = model_sha256
            for step in model_asset["model_spec"]["processing"]["steps"]:
                for field in ("inputs", "outputs"):
                    for reference in step[field]:
                        reference["sha256"] = model_sha256
            with self.assertRaisesRegex(AssetError, "vertex_count"):
                validate_model_3d_spec(model_asset, project_root=root)

    def test_glb_with_fake_counts_or_external_buffers_is_not_validated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assets = self._dynamic_assets(root)
            document = {
                "asset": {"version": "2.0"},
                "buffers": [{"byteLength": 999999, "uri": "../outside.bin"}],
                "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 999999}],
                "accessors": [{
                    "bufferView": 0,
                    "componentType": 5126,
                    "count": 999999,
                    "type": "VEC3",
                    "min": [-1, -1, -1],
                    "max": [1, 1, 1],
                }],
                "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]}],
            }
            json_chunk = json.dumps(document, separators=(",", ":")).encode("utf-8")
            json_chunk += b" " * ((4 - len(json_chunk) % 4) % 4)
            glb_length = 12 + 8 + len(json_chunk)
            model_path = root / "assets" / "hero.glb"
            model_path.write_bytes(
                b"glTF" + struct.pack("<II", 2, glb_length)
                + struct.pack("<I4s", len(json_chunk), b"JSON") + json_chunk
            )
            model_sha256 = _sha256(model_path)
            model_asset = assets["assets"][0]
            for reference in model_asset["source_files"]:
                reference["sha256"] = model_sha256
            for step in model_asset["model_spec"]["processing"]["steps"]:
                for field in ("inputs", "outputs"):
                    for reference in step[field]:
                        reference["sha256"] = model_sha256
            with self.assertRaisesRegex(AssetError, "outside the project|external URI|buffers"):
                validate_model_3d_spec(model_asset, project_root=root)

    def test_model_asset_requires_an_explicit_model_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            assets = self._dynamic_assets(Path(directory))
            assets["assets"][0]["runtime"]["entrypoint"] = "hero-model"
            with self.assertRaisesRegex(AssetError, "not bound to the model asset"):
                validate_model_3d_spec(assets["assets"][0])

    def test_header_only_glb_is_registered_without_claiming_content_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assets = self._dynamic_assets(root)
            self.assertEqual(validate_model_3d_spec(assets["assets"][0], project_root=root), "registered_only")

    def test_model_processing_must_publish_the_runtime_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            assets = self._dynamic_assets(Path(directory))
            assets["assets"][0]["model_spec"]["processing"]["steps"][1]["outputs"][0] = {
                "path": "assets/other.glb",
                "sha256": "sha256:" + "b" * 64,
            }
            with self.assertRaisesRegex(AssetError, "outputs do not contain the runtime entrypoint"):
                validate_model_3d_spec(assets["assets"][0])

    def test_scene_renderer_dependencies_exclude_unreferenced_assets(self) -> None:
        checksum = "sha256:" + "a" * 64
        assets = {
            "assets": [
                {"asset_key": "hero", "source_files": [{"path": "assets/hero.png", "sha256": checksum}]},
                {"asset_key": "hero-fallback", "source_files": [{"path": "assets/fallback.png", "sha256": checksum}]},
                {"asset_key": "unused", "source_files": [{"path": "assets/unused.png", "sha256": checksum}]},
            ]
        }
        scene = {
            "scene_id": "scene-home",
            "entity_ids": ["hero"],
            "timeline_ids": [],
            "fallback": {"asset_key": "hero-fallback"},
        }
        entities = {
            "hero": {
                "asset_key": "hero",
                "states": [],
                "asset_contract": {"fallback_asset_key": "hero-fallback"},
            }
        }
        dependencies = _scene_asset_dependencies(
            scene,
            assets,
            entity_records=entities,
            timeline_records={},
        )
        self.assertEqual({item["asset_key"] for item in dependencies}, {"hero", "hero-fallback"})
        self.assertNotIn("assets/unused.png", {item["path"] for item in dependencies})

    def test_non_root_world_transform_must_match_parent_composition(self) -> None:
        root = {
            "entity_id": "root",
            "parent_id": None,
            "anchor": {"x": 10, "y": 0, "z": 0, "unit": "world", "origin": "center"},
            "local_transform": {"position": [10, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "world_transform": {"position": [10, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "transform_order": ["scale", "rotate", "translate"],
            "asset_type": "existing_image",
            "asset_key": "root-image",
            "states": [],
            "asset_contract": {"asset_key": "root-image", "state_ids": []},
            "visual_bounds": {"x": 0, "y": 0, "width": 1, "height": 1, "unit": "world"},
            "hit_area": {"coordinate_space": "world", "bounds": {"x": 0, "y": 0, "width": 1, "height": 1, "unit": "world"}, "enabled": False},
            "interaction_orientation": "none",
        }
        child = {
            **root,
            "entity_id": "child",
            "parent_id": "root",
            "anchor": {"x": 1, "y": 0, "z": 0, "unit": "world", "origin": "center"},
            "local_transform": {"position": [1, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "world_transform": {"position": [999, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
        }
        with self.assertRaisesRegex(ExperienceRecordError, "parent composition"):
            _validate_entity_details({"entities": [root, child]})

    def test_production_measurements_require_an_independent_receipt(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = self._design(root, pages, refs)
            with self.assertRaisesRegex(ExperienceRecordError, "fixed_tool.*independent signed receipt"):
                validate_design_artifacts(root, design, pages, require_production_measurements=True)

    def test_entity_asset_contract_states_must_match_registry_states(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            self._add_performance_observation(root, refs)
            design = self._design(root, pages, refs)
            assets = self._dynamic_assets(root)
            assets["assets"][0]["states"][0]["state_id"] = "run"
            with self.assertRaisesRegex(ExperienceRecordError, "state_ids"):
                validate_design_artifacts(root, design, pages, assets=assets)

    def test_dynamic_assets_need_runtime_performance_observation(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            design = self._design(root, pages, refs)
            with self.assertRaisesRegex(ExperienceRecordError, "runtime observation"):
                validate_design_artifacts(root, design, pages, assets=self._dynamic_assets(root))

    def test_performance_observation_requires_the_bound_renderer_receipt(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            self._add_performance_observation(root, refs)
            design = self._design(root, pages, refs)
            receipt_path = root / "evidence" / "scene-renderer-receipt.json"
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            receipt["metrics"]["draw_calls"] = 99
            receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
            with self.assertRaisesRegex(ExperienceRecordError, "checksum does not match"):
                validate_design_artifacts(root, design, pages, assets=self._dynamic_assets(root))

    def test_dynamic_fallback_must_resolve_to_a_static_asset(self) -> None:
        pages = self._pages()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design-document.md").write_text("design", encoding="utf-8")
            refs = self._records(root)
            self._add_performance_observation(root, refs)
            design = self._design(root, pages, refs)
            assets = self._dynamic_assets(root)
            assets["assets"][0]["fallback_asset_key"] = "hero-model"
            with self.assertRaisesRegex(ExperienceRecordError, "static image"):
                validate_design_artifacts(root, design, pages, assets=assets)


if __name__ == "__main__":
    unittest.main()
