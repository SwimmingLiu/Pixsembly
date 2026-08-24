import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.renderer_admission import evaluate_renderer_admission


class RendererAdmissionTests(unittest.TestCase):
    def _records(self) -> tuple[dict, dict, dict, dict]:
        request = {
            "request_id": "scene-request-admission",
            "execution_id": "exec-admission",
            "run_id": "run-admission",
            "case_id": "case-admission",
            "scene_id": "scene-admission",
            "renderer": {"entrypoint": "renderer.js", "runtime_sha256": "sha256:" + "a" * 64, "runtime_dependencies": [], "registration_sha256": "sha256:" + "b" * 64},
        }
        response = {"request_id": request["request_id"], "status": "failed"}
        execution = {"runtime": {"actual_dependencies": []}}
        manifest = {"schema_version": "1.0", "kind": "build_artifact_manifest", "project_id": "project-1", "page_id": "home", "files": []}
        registration = {"source": "test", "registration_id": "renderer-registration", "renderer_id": "renderer", "version": "1", "entrypoint": "renderer.js", "runtime_sha256": request["renderer"]["runtime_sha256"]}
        return request, response, execution, manifest, registration

    def test_admission_never_declares_production_without_a_build_root(self) -> None:
        request, response, execution, manifest, registration = self._records()
        with tempfile.TemporaryDirectory() as directory:
            report = evaluate_renderer_admission(
                request=request,
                registration=registration,
                response=response,
                execution_receipt=execution,
                build_manifest=manifest,
                build_root=None,
                browser_resources=[],
                allowed_origins=["http://127.0.0.1:4173"],
                browser_session_receipt=None,
                gpu_capabilities=None,
            )
        self.assertEqual(report["admission_status"], "failed")
        self.assertFalse(report["production_eligible"])
        self.assertTrue(report["checks"]["response"].startswith("failed:"))
        self.assertTrue(report["checks"]["network_origins"].startswith("failed:"))

    def test_test_only_success_is_not_production_eligible(self) -> None:
        request, response, execution, manifest, registration = self._records()
        with tempfile.TemporaryDirectory() as directory:
            report = evaluate_renderer_admission(
                request=request,
                registration=registration,
                response=response,
                execution_receipt=execution,
                build_manifest=manifest,
                build_root=Path(directory),
                browser_resources=[],
                allowed_origins=["http://127.0.0.1:4173"],
                browser_session_receipt=None,
                gpu_capabilities=None,
                test_only=True,
            )
        self.assertNotEqual(report["admission_status"], "passed")
        self.assertFalse(report["production_eligible"])


if __name__ == "__main__":
    unittest.main()
