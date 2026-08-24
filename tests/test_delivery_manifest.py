import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.delivery import (
    DeliveryError,
    VerifiedCaseEvidence,
    _verify_browser_execution,
    _verify_scene_renderer_performance,
    build_manifest,
    derive_candidate_page_delivery,
    derive_page_delivery,
    evaluate_delivery,
    verify_manifest,
)
from skills.pixsembly.scripts.pixsembly.delivery import _VERIFIED_CASE_TOKEN


class DeliveryManifestTests(unittest.TestCase):
    def _inputs(self) -> dict:
        return {
            "project_id": "project-1",
            "required_requirements": ["req.page.home"],
            "design_requirements": ["req.page.home"],
            "required_cases": [{"case_id": "case-1", "requirement_id": "req.page.home", "check_kind": "route"}],
            "case_results": [{"case_id": "case-1", "status": "passed"}],
            "design_assets": ["hero"],
            "registered_assets": ["hero"],
            "frontend_requirements": ["req.page.home"],
            "conflicts": [],
            "install_status": "passed",
            "test_status": "passed",
            "build_status": "passed",
            "security_status": "passed",
            "isolation_status": "passed",
            "exceptions": [],
            "scope_confirmed": True,
            "design_confirmed": True,
            "frontend_complete": True,
            "verification_complete": True,
            "revision": 0,
        }

    def test_delivery_requires_every_current_case_and_manifest_rechecks_disk(self) -> None:
        report = evaluate_delivery(**self._inputs())
        self.assertEqual(report["status"], "passed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "index.html"
            file.write_text("ok", encoding="utf-8")
            report_path = root / ".pixsembly/verification/final-report.json"
            report_path.parent.mkdir(parents=True)
            report_path.write_text(__import__("json").dumps(report, sort_keys=True, separators=(",", ":")), encoding="utf-8")
            manifest = build_manifest(root, project_id="project-1", files=["index.html"], report=report)
            self.assertTrue(verify_manifest(root, manifest))
            file.write_text("changed", encoding="utf-8")
            with self.assertRaises(DeliveryError):
                verify_manifest(root, manifest)

    def test_page_delivery_does_not_call_a_webgl_page_ready_without_renderer_evidence(self) -> None:
        pages = {
            "pages": [{
                "id": "scene",
                "requirement_id": "req.page.scene",
                "route": "/scene",
                "required": True,
                "render_mode": "webgl_3d",
            }]
        }
        cases = [{"case_id": "case-scene", "requirement_id": "req.page.scene", "route": "/scene", "check_kind": "visual"}]
        results = [{"case_id": "case-scene", "status": "passed"}]
        record = derive_candidate_page_delivery(pages, cases, results)[0]
        self.assertEqual(record["required_level"], "3d_ready")
        self.assertEqual(record["status"], "runtime_unavailable")
        self.assertNotEqual(record["actual_level"], "3d_ready")

    def test_page_delivery_accepts_only_production_verified_external_response(self) -> None:
        pages = {
            "pages": [{
                "id": "scene",
                "requirement_id": "req.page.scene",
                "route": "/scene",
                "required": True,
                "render_mode": "webgl_3d",
            }]
        }
        cases = [{"case_id": "case-scene", "requirement_id": "req.page.scene", "route": "/scene", "check_kind": "visual"}]
        result = {
            "case_id": "case-scene",
            "status": "passed",
            "renderer_response": {"status": "passed", "production_verified": True, "response_path": ".pixsembly/scene-renders/receipts/scene-request-1.json"},
            "session_receipt": {"source": "playwright-container", "test_only": False},
            "evidence": [{"kind": "scene_binding", "path": ".pixsembly/verification/evidence/case-scene-renderer.binding.json"}],
        }
        record = derive_candidate_page_delivery(pages, cases, [result])[0]
        self.assertEqual(record["actual_level"], "3d_ready")
        self.assertEqual(record["status"], "passed")

    def test_production_page_delivery_rejects_raw_case_results(self) -> None:
        pages = {
            "pages": [{
                "id": "scene",
                "requirement_id": "req.page.scene",
                "route": "/scene",
                "required": True,
                "render_mode": "webgl_3d",
            }]
        }
        cases = [{"case_id": "case-scene", "requirement_id": "req.page.scene", "route": "/scene", "check_kind": "visual"}]
        with self.assertRaisesRegex(DeliveryError, "disk-revalidated"):
            derive_page_delivery(pages, cases, [{"case_id": "case-scene", "status": "passed"}])

    def test_production_page_delivery_requires_every_3d_case_to_have_renderer_evidence(self) -> None:
        pages = {
            "pages": [{
                "id": "scene",
                "requirement_id": "req.page.scene",
                "route": "/scene",
                "required": True,
                "render_mode": "webgl_3d",
            }]
        }
        cases = [
            {"case_id": "case-scene-visual", "requirement_id": "req.page.scene", "route": "/scene", "check_kind": "visual"},
            {"case_id": "case-scene-state", "requirement_id": "req.page.scene", "route": "/scene", "check_kind": "state"},
        ]
        verified = [
            VerifiedCaseEvidence(
                result={
                    "case_id": "case-scene-visual",
                    "status": "passed",
                    "renderer_response": {"status": "passed", "production_verified": True, "response_path": "response.json"},
                    "session_receipt": {"source": "playwright-container", "test_only": False},
                    "evidence": [{"kind": "scene_binding"}],
                },
                case=cases[0],
                _token=_VERIFIED_CASE_TOKEN,
            ),
            VerifiedCaseEvidence(
                result={"case_id": "case-scene-state", "status": "passed"},
                case=cases[1],
                _token=_VERIFIED_CASE_TOKEN,
            ),
        ]
        record = derive_page_delivery(pages, cases, verified)[0]
        self.assertEqual(record["status"], "runtime_unavailable")
        self.assertNotEqual(record["actual_level"], "3d_ready")

    def test_production_page_delivery_requires_current_renderer_admission(self) -> None:
        pages = {
            "pages": [{
                "id": "scene",
                "requirement_id": "req.page.scene",
                "route": "/scene",
                "required": True,
                "render_mode": "webgl_3d",
            }]
        }
        cases = [{"case_id": "case-scene", "requirement_id": "req.page.scene", "route": "/scene", "check_kind": "visual"}]
        evidence = VerifiedCaseEvidence(
            result={
                "case_id": "case-scene",
                "status": "passed",
                "renderer_response": {"status": "passed", "production_verified": True, "response_path": "response.json"},
                "session_receipt": {"source": "playwright-container", "test_only": False},
                "evidence": [{"kind": "scene_binding"}],
            },
            case=cases[0],
            _token=_VERIFIED_CASE_TOKEN,
        )
        record = derive_page_delivery(pages, cases, [evidence])[0]
        self.assertEqual(record["status"], "runtime_unavailable")
        self.assertNotEqual(record["actual_level"], "3d_ready")

    def test_verified_case_evidence_cannot_be_constructed_without_revalidation_token(self) -> None:
        with self.assertRaises(TypeError):
            VerifiedCaseEvidence(result={"case_id": "case"}, case={"case_id": "case"})

    def test_production_page_delivery_rejects_waived_3d_case(self) -> None:
        pages = {
            "pages": [{
                "id": "scene",
                "requirement_id": "req.page.scene",
                "route": "/scene",
                "required": True,
                "render_mode": "webgl_3d",
            }]
        }
        cases = [{"case_id": "case-scene", "requirement_id": "req.page.scene", "route": "/scene", "check_kind": "visual"}]
        evidence = VerifiedCaseEvidence(
            result={"case_id": "case-scene", "status": "waived"},
            case=cases[0],
            _token=_VERIFIED_CASE_TOKEN,
        )
        with self.assertRaisesRegex(DeliveryError, "cannot be waived"):
            derive_page_delivery(pages, cases, [evidence])

    def test_page_delivery_preserves_failed_case_status(self) -> None:
        pages = {
            "pages": [{
                "id": "home",
                "requirement_id": "req.page.home",
                "route": "/",
                "required": True,
                "render_mode": "dom",
            }]
        }
        cases = [{"case_id": "case-home", "requirement_id": "req.page.home", "route": "/", "check_kind": "visual"}]
        record = derive_candidate_page_delivery(pages, cases, [{"case_id": "case-home", "status": "failed"}])[0]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["actual_level"], "not_run")

    def test_required_business_failure_cannot_be_waived(self) -> None:
        inputs = self._inputs()
        inputs["case_results"] = [{"case_id": "case-1", "status": "waived", "exception_id": "ex-1"}]
        inputs["exceptions"] = ["ex-1"]
        report = evaluate_delivery(**inputs)
        self.assertEqual(report["status"], "failed")
        self.assertIn("waivable", " ".join(report["errors"]))

    def test_test_only_browser_receipt_cannot_enter_delivery(self) -> None:
        execution = {
            "actual_url": "http://127.0.0.1:4173/",
            "visible": {"checked": True, "value": True},
            "focus": "main",
            "console_errors": [],
            "browser_version": "1.0",
            "viewport": {"width": 1280, "height": 720},
            "dpr": 1,
            "runtime": "isolated-browser",
            "browser_id": "chromium",
            "locator": "main",
            "session_receipt": {
                "source": "playwright-container",
                "test_only": True,
                "session_id": "session-1",
                "receipt_sha256": "sha256:" + "a" * 64,
                "driver_sha256": "sha256:" + "b" * 64,
                "image_digest": "runner@sha256:" + "c" * 64,
                "execution_id": "exec-browser",
                "action_spec_sha256": "sha256:" + "d" * 64,
            },
        }
        case = {
            "case_id": "case-browser",
            "expected_url": "/",
            "expected_focus": "main",
            "browser_id": "chromium",
            "locator": "main",
        }
        with self.assertRaisesRegex(DeliveryError, "isolated driver receipt"):
            _verify_browser_execution(Path("/tmp/pixsembly-delivery"), execution, case, "case-browser")

    def test_delivery_rechecks_scene_receipt_metrics_and_binding(self) -> None:
        case = {
            "case_id": "case-scene",
            "check_kind": "performance",
            "scene_id": "scene-home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
        }
        observation = {
            "scene_id": "scene-home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "execution_id": "exec-1",
            "run_id": "run-1",
            "actual": {"fps": 60, "frame_ms": 16, "draw_calls": 1, "max_texture_size": 64, "texture_memory_mb": 1, "initial_ready_ms": 1},
            "renderer_receipt": {
                "source": "injected-scene-renderer",
                "test_only": True,
                "scene_id": "scene-home",
                "scene_input_sha256": "sha256:" + "a" * 64,
                "payload_sha256": "sha256:" + "b" * 64,
                "metrics": {"fps": 60, "frame_ms": 16, "draw_calls": 2, "max_texture_size": 64, "texture_memory_mb": 1, "initial_ready_ms": 1},
            },
        }
        result = {
            "case_id": "case-scene",
            "execution_id": "exec-1",
            "run_id": "run-1",
            "scene_id": "scene-home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "performance_observation": observation,
        }
        with self.assertRaisesRegex(DeliveryError, "does not match its receipt"):
            _verify_scene_renderer_performance(result, case)


if __name__ == "__main__":
    unittest.main()
