import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.contracts import (
    ContractError,
    atomic_write_json,
    read_json,
    sha256_file,
    validate_document,
)


class SchemaContractTests(unittest.TestCase):
    def test_project_schema_rejects_unknown_fields(self) -> None:
        valid = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "status": "not_started",
            "completion_outcome": None,
            "revision": 0,
            "current_action_id": None,
            "inputs": [],
            "authorization": {"path": ".pixsembly/scope/authorization.json", "sha256": None},
            "active_authorization": None,
            "authorization_confirmation": None,
        }
        validate_document(valid, "project.schema.json")

        with self.assertRaises(ContractError):
            validate_document({**valid, "unknown": True}, "project.schema.json")

    def test_atomic_json_write_and_sha256_are_observable_at_file_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "record.json"
            atomic_write_json(path, {"value": 1})
            self.assertEqual(read_json(path), {"value": 1})
            self.assertTrue(sha256_file(path).startswith("sha256:"))

    def test_invalid_schema_version_is_rejected(self) -> None:
        with self.assertRaises(ContractError):
            validate_document(
                {
                    "schema_version": "1.0",
                    "project_id": "project-1",
                    "status": "not_started",
                    "completion_outcome": None,
                },
                "project.schema.json",
            )

    def test_json_constants_are_rejected_at_the_file_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.json"
            path.write_text('{"value": NaN}', encoding="utf-8")
            with self.assertRaises(ContractError):
                read_json(path)

    def test_performance_case_cannot_replace_budget_with_generic_json(self) -> None:
        case = {
            "case_id": "case-performance",
            "requirement_id": "req.scene",
            "requirement_type": "page",
            "check_kind": "performance",
            "browser_id": "chromium",
            "viewport_id": "desktop",
            "fixture_id": "fixed",
            "required": True,
            "route": "/",
            "steps": ["navigate /"],
            "locator": "scene",
            "expected_visible": ["Scene"],
            "expected_focus": "main",
            "expected_url": "/",
            "assertions": ["performance"],
            "design_reference": "scene",
            "criteria_sha256": "sha256:" + "a" * 64,
            "performance_budget": "not-a-budget",
        }
        document = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "cases": [case],
        }
        with self.assertRaises(ContractError):
            validate_document(document, "verification.schema.json")

    def test_case_accepts_explicit_screenshot_scope_and_rejects_unknown_mode(self) -> None:
        case = {
            "case_id": "case-screenshot",
            "requirement_id": "req.page.home",
            "requirement_type": "page",
            "check_kind": "visual",
            "browser_id": "chromium",
            "viewport_id": "desktop",
            "fixture_id": "fixed",
            "required": True,
            "route": "/",
            "steps": ["navigate /"],
            "locator": "main",
            "expected_visible": ["Home"],
            "expected_focus": "main",
            "expected_url": "/",
            "assertions": ["visual"],
            "design_reference": "home.desktop",
            "criteria_sha256": "sha256:" + "a" * 64,
            "screenshot_mode": "element",
            "screenshot_locator": "main",
        }
        validate_document({"schema_version": "2.0", "project_id": "project-1", "revision": 1, "cases": [case]}, "verification.schema.json")
        with self.assertRaises(ContractError):
            validate_document(
                {"schema_version": "2.0", "project_id": "project-1", "revision": 1, "cases": [{**case, "screenshot_mode": "document"}]},
                "verification.schema.json",
            )

    def test_verification_result_accepts_browser_sampling_and_lifecycle_receipt_fields(self) -> None:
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
        lifecycle = {
            "schema_version": "1.0",
            "event": "route_leave",
            "observed": True,
            "source": "browser_instrumentation",
            "state": "released",
            "at_ms": 10,
            "before": snapshot,
            "after": snapshot,
            "stable": snapshot,
            "timestamps": {"started_at_ms": 1, "ended_at_ms": 2, "stable_at_ms": 3},
        }
        observation = {
            "actual": {"fps": 60, "frame_ms": 16, "draw_calls": 1, "max_texture_size": 1024, "texture_memory_mb": 1, "initial_ready_ms": 10},
            "budget": {"target_fps": 60, "max_draw_calls": 2, "max_texture_size": 2048, "max_frame_ms": 16.7, "max_texture_memory_mb": 2, "initial_ready_ms": 100},
            "passed": True,
            "failures": [],
            "measurement_source": "browser-driver-frame-sampling",
            "sampled_at_ms": 1000,
            "frame_statistic": "p95",
            "warmup_ms": 500,
            "sample_window_ms": 1000,
            "metric_sample_window_ms": 1000,
            "sample_count": 30,
            "frame_samples_ms": [16] * 30,
            "renderer_receipt": {
                "contract_version": "1.0",
                "renderer_id": "renderer-1",
                "renderer_version": "1.0.0",
                "scene_id": "scene-home",
                "payload_sha256": "sha256:" + "a" * 64,
                "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
                "lifecycle_observations": [lifecycle],
                "metrics": {"draw_calls": 1, "max_texture_size": 1024, "texture_memory_mb": 1, "initial_ready_ms": 10},
            },
        }
        document = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "results": [{
                "case_id": "case-performance",
                "status": "passed",
                "criteria_sha256": "sha256:" + "b" * 64,
                "steps": ["navigate /"],
                "evidence": [{"path": "evidence.json", "sha256": "sha256:" + "c" * 64}],
                "performance_observation": observation,
            }],
        }
        validate_document(document, "verification.schema.json")


if __name__ == "__main__":
    unittest.main()
