import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skills.pixsembly.scripts.pixsembly.contracts import canonical_json, sha256_file
from skills.pixsembly.scripts.pixsembly.frontend import FrontendError, frontend_artifact_binding
from skills.pixsembly.scripts.pixsembly.scene_execution import (
    ProtectedDirectoryHandoff,
    SceneExecutionError,
    SceneRunHandle,
    SceneRunAttemptLedger,
    build_run_input_binding,
    load_renderer_registration,
    validate_scene_request_input,
)


class SceneExecutionTests(unittest.TestCase):
    def _manifest(self, root: Path) -> dict:
        home = root / "dist/home.js"
        other = root / "dist/other.js"
        home.parent.mkdir(parents=True, exist_ok=True)
        home.write_text("home-v1", encoding="utf-8")
        other.write_text("other-v1", encoding="utf-8")
        return {
            "schema_version": "2.0",
            "project_id": "project-1",
            "status": "passed",
            "files": [
                {"path": "dist/home.js", "sha256": sha256_file(home), "requirement_ids": ["req.home"]},
                {"path": "dist/other.js", "sha256": sha256_file(other), "requirement_ids": ["req.other"]},
            ],
            "requirement_map": {"req.home": ["dist/home.js"], "req.other": ["dist/other.js"]},
            "route_map": {"home": "/", "other": "/other"},
            "entrypoint_map": {"home": "dist/home.js", "other": "dist/other.js"},
        }

    def test_frontend_artifact_is_page_scoped_and_rechecked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = self._manifest(root)
            first = frontend_artifact_binding(root, manifest, page_id="home", requirement_ids=("req.home",), revision=1)
            self.assertEqual([item["path"] for item in first["files"]], ["dist/home.js"])

            other = root / "dist/other.js"
            other.write_text("other-v2", encoding="utf-8")
            manifest["files"][1]["sha256"] = sha256_file(other)
            second = frontend_artifact_binding(root, manifest, page_id="home", requirement_ids=("req.home",), revision=1)
            self.assertEqual(first["sha256"], second["sha256"])

            home = root / "dist/home.js"
            home.write_text("home-v2", encoding="utf-8")
            with self.assertRaisesRegex(FrontendError, "changed"):
                frontend_artifact_binding(root, manifest, page_id="home", requirement_ids=("req.home",), revision=1)

    def test_partial_current_generation_request_binding_is_rejected(self) -> None:
        request = {"input": {"complex_input_sha256": "sha256:" + "a" * 64}}
        with self.assertRaisesRegex(SceneExecutionError, "incomplete"):
            validate_scene_request_input(request)

    def test_current_generation_request_binding_checksum_is_verified(self) -> None:
        binding = {
            "criteria_sha256": "sha256:" + "a" * 64,
            "complex_input_sha256": "sha256:" + "b" * 64,
            "scene_input_sha256": "sha256:" + "c" * 64,
            "scene_payload_sha256": "sha256:" + "d" * 64,
            "renderer_payload_sha256": "sha256:" + "e" * 64,
            "frontend_artifact_sha256": "sha256:" + "f" * 64,
            "frontend_artifact": [],
            "environment": {"browser_id": "chromium"},
        }
        request = {"input": {**binding, "run_input_binding_sha256": "sha256:" + hashlib.sha256(canonical_json(binding)).hexdigest()}}
        self.assertTrue(validate_scene_request_input(request))
        request["input"]["frontend_artifact_sha256"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(SceneExecutionError, "checksum"):
            validate_scene_request_input(request)

    def test_protected_handoff_reports_cancel_capability(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            handoff = ProtectedDirectoryHandoff(Path(directory))
            self.assertEqual(handoff.cancel("scene-request-1", "signal", 10), "cancel_unsupported")
            self.assertEqual(
                handoff.cancel(
                    "scene-request-1",
                    "request_cancel",
                    10,
                    request_sha256="sha256:" + "a" * 64,
                    execution_id="exec-1",
                    run_id="run-1",
                    attempt=1,
                ),
                "cancel_requested",
            )
            self.assertTrue((Path(directory) / "scene-request-1.cancel.json").is_file())

    def test_protected_handoff_rejects_group_writable_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o770)
            with self.assertRaisesRegex(SceneExecutionError, "writable"):
                ProtectedDirectoryHandoff(root)

    def test_attempt_ledger_is_append_only_and_bound_to_one_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = SceneRunAttemptLedger(root)
            common = {
                "request_id": "scene-request-ledger",
                "request_sha256": "sha256:" + "a" * 64,
                "execution_id": "exec-ledger",
                "run_id": "run-ledger",
                "attempt": 1,
            }
            ledger.append(**common, phase="prepared")
            ledger.append(**common, phase="cancel_requested", cancellation_id="cancel-ledger")
            events = ledger.events(common["request_id"], 1)
            self.assertEqual([item["phase"] for item in events], ["prepared", "cancel_requested"])
            with self.assertRaisesRegex(SceneExecutionError, "another run"):
                ledger.append(**{**common, "run_id": "run-other"}, phase="late_response")

    def test_attempt_ledger_enforces_transitions_and_digest_chain(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = SceneRunAttemptLedger(root)
            common = {
                "request_id": "scene-request-chain",
                "request_sha256": "sha256:" + "a" * 64,
                "execution_id": "exec-chain",
                "run_id": "run-chain",
                "attempt": 1,
            }
            ledger.append(**common, phase="queued")
            with self.assertRaisesRegex(SceneExecutionError, "transition"):
                ledger.append(**common, phase="published", outcome="passed", response_path="response.json")
            event_path = root / ".pixsembly/scene-renders/attempts/scene-request-chain.1.000000.json"
            event_path.write_text(event_path.read_text(encoding="utf-8").replace('"phase":"queued"', '"phase":"waiting"'), encoding="utf-8")
            with self.assertRaisesRegex(SceneExecutionError, "digest|phase"):
                ledger.events(common["request_id"], 1)

    def test_scene_run_handle_is_the_public_prepare_resume_seam(self) -> None:
        from skills.pixsembly.scripts.pixsembly.scene_execution import prepare_scene_run, resume_scene_run
        from tests.test_renderer_bridge import _request

        with tempfile.TemporaryDirectory() as directory:
            handle = prepare_scene_run({"project_root": directory, "request": _request()})
            self.assertIsInstance(handle, SceneRunHandle)
            result = resume_scene_run(handle, None)
            self.assertEqual(result["phase"], "queued")
            self.assertEqual(result["outcome"], "not_run")

    def test_restart_after_cancellation_keeps_response_in_old_attempt_diagnostics(self) -> None:
        from skills.pixsembly.scripts.pixsembly.renderer_bridge import persist_renderer_request
        from skills.pixsembly.scripts.pixsembly.scene_execution import execute_or_resume_scene_run
        from tests.test_renderer_bridge import _request

        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as handoff_directory:
            root = Path(project_directory)
            handoff_root = Path(handoff_directory)
            request = _request()
            persisted = persist_renderer_request(root, request)
            ledger = SceneRunAttemptLedger(root)
            common = {
                "request_id": request["request_id"],
                "request_sha256": persisted["request_sha256"],
                "execution_id": request["execution_id"],
                "run_id": request["run_id"],
                "attempt": request.get("attempt", 1),
            }
            ledger.append(**common, phase="queued")
            ledger.append(**common, phase="waiting")
            ledger.append(**common, phase="cancel_requested", cancellation_id="cancel-restart")
            spec = {"project_root": root, "request": request}
            handoff = ProtectedDirectoryHandoff(handoff_root)
            self.assertEqual(execute_or_resume_scene_run(spec, handoff)["phase"], "cancel_requested")
            (handoff_root / f"{request['request_id']}.json").write_text("{}", encoding="utf-8")
            result = execute_or_resume_scene_run(spec, handoff)
            self.assertEqual(result["phase"], "late_response")
            self.assertEqual([item["phase"] for item in ledger.events(request["request_id"], request.get("attempt", 1))][-1], "late_response")

    def test_run_input_binding_reads_authoritative_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = self._manifest(root)
            (root / ".pixsembly/verification").mkdir(parents=True)
            (root / ".pixsembly/verification/criteria.json").write_text(
                json.dumps({"project_id": "project-1", "requirements": ["req.home"]}),
                encoding="utf-8",
            )
            (root / ".pixsembly/frontend/manifest.json").parent.mkdir(parents=True)
            (root / ".pixsembly/frontend/manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            pages = {"project_id": "project-1", "revision": 1, "pages": [{"id": "home", "requirement_id": "req.home"}]}
            payload = {
                "page_id": "home",
                "scene": {"scene_id": "scene-home"},
                "assets": {},
                "scene_input_sha256": "sha256:" + "a" * 64,
                "scene_payload_sha256": "sha256:" + "b" * 64,
                "renderer_payload_sha256": "sha256:" + "c" * 64,
            }
            case = {"case_id": "case-home", "requirement_id": "req.home", "browser_id": "chromium"}
            with patch(
                "skills.pixsembly.scripts.pixsembly.scene_renderer.load_scene_records",
                return_value={"scene_specs": [], "entity_specs": [], "timelines": [], "measurements": [], "state_matrices": []},
            ):
                binding = build_run_input_binding(
                    root,
                    pages=pages,
                    design={},
                    assets={},
                    case=case,
                    payload=payload,
                )
            self.assertEqual(binding.values["page_id"], "home")
            self.assertTrue(binding.values["frontend_artifact_sha256"].startswith("sha256:"))
            self.assertEqual(binding.values["frontend_artifact_manifest"]["kind"], "build_artifact_manifest")

    def test_scene_binding_schema_requires_current_input_for_passed_result(self) -> None:
        digest = lambda value: "sha256:" + value * 64
        input_binding = {
            "project_id": "project-1",
            "revision": 1,
            "page_id": "home",
            "scene_id": "scene-home",
            "case_id": "case-home",
            "criteria_sha256": digest("a"),
            "complex_input_sha256": digest("b"),
            "scene_input_sha256": digest("c"),
            "scene_payload_sha256": digest("d"),
            "renderer_payload_sha256": digest("e"),
            "frontend_artifact_sha256": digest("f"),
            "frontend_artifact": [],
            "environment": {},
        }
        binding = {
            "schema_version": "1.0",
            "binding_type": "scene_renderer",
            "case_id": "case-home",
            "status": "passed",
            "renderer_status": "passed",
            "published_status": "published",
            "execution_id": "exec-1",
            "run_id": "run-1",
            "scene_id": "scene-home",
            "input_binding": input_binding,
            "request": {"request_id": "scene-request-1", "path": ".pixsembly/scene-renders/requests/scene-request-1.json", "sha256": digest("1")},
            "response": {"kind": "scene_renderer", "path": ".pixsembly/verification/evidence/response.json", "sha256": digest("2")},
            "outputs": [],
            "actions": [{"sequence": 0, "action": "prepare", "status": "passed"}],
            "receipt": {"source": "pixsembly-scene-renderer"},
        }
        from skills.pixsembly.scripts.pixsembly.scene_execution import validate_scene_run_binding

        self.assertEqual(validate_scene_run_binding(binding, production=True)["status"], "passed")

    def test_scene_evidence_rejects_absolute_and_traversal_paths(self) -> None:
        from skills.pixsembly.scripts.pixsembly.scene_execution import verify_scene_evidence

        evidence = {
            "schema_version": "1.0",
            "binding_type": "scene_renderer",
            "case_id": "case-home",
            "status": "failed",
            "renderer_status": "failed",
            "published_status": "diagnostic",
            "execution_id": "exec-1",
            "run_id": "run-1",
            "scene_id": "scene-home",
            "request": {"path": "/tmp/request.json", "sha256": "sha256:" + "a" * 64},
            "response": {"path": ".pixsembly/verification/response.json", "sha256": "sha256:" + "b" * 64},
            "outputs": [],
            "actions": [],
            "error": {"code": "failed", "message": "failed"},
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SceneExecutionError, "unsafe"):
                verify_scene_evidence(Path(directory), {}, evidence)

    def test_renderer_registration_is_read_from_protected_external_directory(self) -> None:
        with tempfile.TemporaryDirectory() as project_directory, tempfile.TemporaryDirectory() as registry_directory:
            root = Path(project_directory)
            (root / ".pixsembly").mkdir()
            (root / ".pixsembly/project.json").write_text("{}", encoding="utf-8")
            registration = {
                "schema_version": "1.0",
                "registration_id": "renderer-registration-1",
                "renderer_id": "renderer-1",
                "version": "1.0.0",
                "entrypoint": "renderer.js",
                "runtime_sha256": "sha256:" + "a" * 64,
                "dependencies": [],
                "transport": "stdio_jsonl",
                "isolation": "isolated_executor",
                "public_key_id": "pixsembly-v2-executor-ed25519",
                "issued_at": "2026-08-24T00:00:00+00:00",
                "expires_at": "2026-08-25T00:00:00+00:00",
            }
            registration_path = Path(registry_directory) / "renderer-registration-1.json"
            registration_path.write_text(json.dumps(registration, sort_keys=True, separators=(",", ":")), encoding="utf-8")
            renderer = {**registration, "registration_sha256": sha256_file(registration_path)}
            with patch.dict(os.environ, {"PIXSEMBLY_SCENE_RENDERER_REGISTRY_DIR": registry_directory}, clear=False):
                loaded = load_renderer_registration(root, renderer)
            self.assertEqual(loaded["sha256"], renderer["registration_sha256"])
            with patch.dict(os.environ, {"PIXSEMBLY_SCENE_RENDERER_REGISTRY_DIR": registry_directory}, clear=False):
                with self.assertRaisesRegex(SceneExecutionError, "signature fields"):
                    load_renderer_registration(root, renderer, require_signed=True)


if __name__ == "__main__":
    unittest.main()
