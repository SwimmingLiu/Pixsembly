import json
import hashlib
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.completion import mark_completed
from skills.pixsembly.scripts.pixsembly.delivery import DeliveryError
from skills.pixsembly.scripts.pixsembly.confirmations import confirm_project, create_confirmation_request
from skills.pixsembly.scripts.pixsembly.contracts import canonical_json, sha256_file
from skills.pixsembly.scripts.pixsembly.scope import build_authorization
from skills.pixsembly.scripts.pixsembly.state import init_project


class CompletionTests(unittest.TestCase):
    def test_project_cannot_be_completed_from_an_empty_in_memory_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "product.md"
            source.write_text("product", encoding="utf-8")
            descriptor = root / "input.json"
            descriptor.write_text(json.dumps({"project_id": "project-1", "inputs": [{"path": str(source), "kind": "product"}]}), encoding="utf-8")
            init_project(root, descriptor)
            manifest = {"schema_version": "2.0", "project_id": "project-1", "files": []}
            with self.assertRaises(DeliveryError):
                mark_completed(root, manifest, outcome="passed")

    def test_project_is_completed_only_from_a_verified_disk_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "product.md"
            source.write_text("product", encoding="utf-8")
            descriptor = root / "input.json"
            descriptor.write_text(json.dumps({"project_id": "project-1", "inputs": [{"path": str(source), "kind": "product"}]}), encoding="utf-8")
            init_project(root, descriptor)
            output = root / "index.html"
            output.write_text("ok", encoding="utf-8")
            report = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "revision": 0,
                "status": "passed",
                "errors": [],
                "scope_confirmed": True,
                "design_confirmed": True,
                "frontend_complete": True,
                "verification_complete": True,
                "install_status": "passed",
                "test_status": "passed",
                "build_status": "passed",
                "security_status": "passed",
                "isolation_status": "passed",
            }
            report_path = root / ".pixsembly/verification/final-report.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, separators=(",", ":")), encoding="utf-8")
            from skills.pixsembly.scripts.pixsembly.delivery import build_manifest

            manifest = build_manifest(root, project_id="project-1", files=["index.html"], report=report, revision=0)
            delivery_path = root / ".pixsembly/delivery/manifest.json"
            delivery_path.parent.mkdir(parents=True, exist_ok=True)
            delivery_path.write_text(json.dumps(manifest, separators=(",", ":")), encoding="utf-8")
            with self.assertRaises(DeliveryError):
                mark_completed(root)

    def test_complete_project_requires_all_current_records_and_results(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "product.md"
            source.write_text("product", encoding="utf-8")
            descriptor = root / "input.json"
            descriptor.write_text(json.dumps({"project_id": "project-1", "inputs": [{"path": str(source), "kind": "product"}]}), encoding="utf-8")
            init_project(root, descriptor)

            pages = {
                "schema_version": "2.0", "project_id": "project-1", "revision": 0,
                "target_viewports": ["desktop"],
                "pages": [{"id": "home", "requirement_id": "req.page.home", "name": "Home", "route": "/", "entry": {"url": "/"}, "required": True, "viewports": ["desktop"], "states": [], "interactions": [], "motion": []}],
            }
            pages_path = root / ".pixsembly/scope/pages.json"
            pages_path.write_text(json.dumps(pages, separators=(",", ":")), encoding="utf-8")
            build_authorization(
                root,
                pages_path,
                commands=[],
                allowed_write_paths=["src"],
                allowed_create_paths=["src"],
                isolation={"runtime": "docker", "image": "runner@sha256:" + "a" * 64},
                network={"mode": "none", "destinations": []},
                env_names=[],
                secret_names=[],
                assurance="declared_user_response",
            )
            auth_path = root / ".pixsembly/scope/authorization.json"
            request = create_confirmation_request(
                root,
                action_id="project-1:scope",
                confirmation_type="scope",
                content={"authorization_sha256": sha256_file(auth_path)},
                files={".pixsembly/scope/authorization.json": sha256_file(auth_path)},
            )
            event = root / "scope-event.json"
            event.write_text(json.dumps({"event_id": "scope-event", "action_id": request["action_id"], "nonce": request["nonce"], "assurance": "declared_user_response", "content_sha256": request["content_sha256"], "response_text": "确认范围。", "host_message_id": "scope-event"}), encoding="utf-8")
            confirm_project(root, request["action_id"], event)

            revision = json.loads((root / ".pixsembly/project.json").read_text(encoding="utf-8"))["revision"]
            page_spec = root / ".pixsembly/design/specification/pages/home.json"
            prototype = root / ".pixsembly/design/prototypes/home.desktop.png"
            page_spec.parent.mkdir(parents=True, exist_ok=True)
            prototype.parent.mkdir(parents=True, exist_ok=True)
            page_spec.write_text("{}", encoding="utf-8")
            prototype.write_bytes(b"prototype")
            design = {
                "schema_version": "2.0", "project_id": "project-1", "design_version": "design-1", "confirmed": True,
                "page_specs": [{"id": "home", "path": str(page_spec.relative_to(root)), "sha256": sha256_file(page_spec)}],
                "prototypes": [{"id": "home.desktop", "path": str(prototype.relative_to(root)), "sha256": sha256_file(prototype)}],
                "requirement_ids": ["req.page.home"],
            }
            design_path = root / ".pixsembly/design/version.json"
            design_path.write_text(json.dumps(design, separators=(",", ":")), encoding="utf-8")
            design_confirmation = {
                "schema_version": "2.0", "project_id": "project-1", "action_id": "project-1:design", "confirmation_type": "design", "event_id": "design-event", "nonce": "design-nonce", "assurance": "declared_user_response", "content_sha256": "sha256:" + "c" * 64, "request_sha256": "sha256:" + "d" * 64, "files": {".pixsembly/design/version.json": sha256_file(design_path), ".pixsembly/scope/pages.json": sha256_file(pages_path)}, "limitations": {"not_cryptographic_proof": True}, "status": "confirmed",
            }
            (root / ".pixsembly/confirmations/project-1:design.confirmation.json").write_text(json.dumps(design_confirmation), encoding="utf-8")

            assets_path = root / ".pixsembly/assets/registry.json"
            assets_path.write_text(json.dumps({"schema_version": "2.0", "project_id": "project-1", "revision": revision, "confirmed": True, "assets": []}, separators=(",", ":")), encoding="utf-8")
            output = root / "index.html"
            output.write_text("<!doctype html>", encoding="utf-8")
            frontend = {"schema_version": "2.0", "project_id": "project-1", "status": "passed", "files": [{"path": "index.html", "sha256": sha256_file(output), "requirement_ids": ["req.page.home"]}], "requirement_map": {"req.page.home": ["index.html"]}, "route_map": {"req.page.home": "/"}, "entrypoint_map": {"req.page.home": "route:/"}}
            frontend_path = root / ".pixsembly/frontend/manifest.json"
            frontend_path.write_text(json.dumps(frontend, separators=(",", ":")), encoding="utf-8")
            criteria = {"schema_version": "2.0", "project_id": "project-1", "revision": revision, "browsers": ["chromium"], "viewports": ["desktop"], "fixtures": ["fixed"], "requirements": ["req.page.home"]}
            criteria_sha = "sha256:" + hashlib.sha256(canonical_json(criteria)).hexdigest()
            entrypoints = {"schema_version": "2.0", "project_id": "project-1", "revision": revision, "entries": [{"requirement_id": "req.page.home", "url": "/", "fixture_id": "fixed", "steps": ["navigate /"], "locator": "main"}]}
            from skills.pixsembly.scripts.pixsembly.cases import expand_cases

            generated_cases = expand_cases(pages, criteria)
            cases = {"schema_version": "2.0", "project_id": "project-1", "revision": revision, "cases": generated_cases}
            verification_dir = root / ".pixsembly/verification"
            (verification_dir / "criteria.json").write_text(json.dumps(criteria, separators=(",", ":")), encoding="utf-8")
            (verification_dir / "entrypoints.json").write_text(json.dumps(entrypoints, separators=(",", ":")), encoding="utf-8")
            (verification_dir / "cases.json").write_text(json.dumps(cases, separators=(",", ":")), encoding="utf-8")
            runs = verification_dir / "runs"
            runs.mkdir(parents=True, exist_ok=True)
            evidence_dir = verification_dir / "evidence"
            evidence_dir.mkdir(parents=True, exist_ok=True)
            results = []
            for case in generated_cases:
                evidence_path = evidence_dir / f"home-{case['check_kind']}.json"
                evidence_path.write_text(case["case_id"], encoding="utf-8")
                results.append({"case_id": case["case_id"], "status": "passed", "current": True, "stale": False, "criteria_sha256": criteria_sha, "steps": case["steps"], "evidence": [{"path": str(evidence_path.relative_to(root)), "sha256": sha256_file(evidence_path)}]})
            (runs / "run-1.json").write_text(json.dumps({"schema_version": "2.0", "project_id": "project-1", "revision": revision, "results": results}, separators=(",", ":")), encoding="utf-8")
            report = {"schema_version": "2.0", "project_id": "project-1", "revision": revision, "status": "passed", "errors": [], "scope_confirmed": True, "design_confirmed": True, "frontend_complete": True, "verification_complete": True, "install_status": "passed", "test_status": "passed", "build_status": "passed", "security_status": "passed", "isolation_status": "passed", "required_requirements": ["req.page.home"], "required_cases": [case["case_id"] for case in generated_cases]}
            report_path = verification_dir / "final-report.json"
            report_path.write_text(json.dumps(report, separators=(",", ":")), encoding="utf-8")
            from skills.pixsembly.scripts.pixsembly.delivery import build_manifest

            manifest = build_manifest(root, project_id="project-1", files=["index.html"], report=report, revision=revision)
            delivery_path = root / ".pixsembly/delivery/manifest.json"
            delivery_path.parent.mkdir(parents=True, exist_ok=True)
            delivery_path.write_text(json.dumps(manifest, separators=(",", ":")), encoding="utf-8")

            # A self-authored cases.json must not be able to shrink the
            # required matrix and still make completion pass.
            (verification_dir / "cases.json").write_text(json.dumps({**cases, "cases": generated_cases[:1]}, separators=(",", ":")), encoding="utf-8")
            with self.assertRaises(DeliveryError):
                mark_completed(root)
            (verification_dir / "cases.json").write_text(json.dumps(cases, separators=(",", ":")), encoding="utf-8")
            tampered_evidence = next(evidence_dir.glob("*.json"))
            original_evidence = tampered_evidence.read_bytes()
            tampered_evidence.write_text("tampered", encoding="utf-8")
            with self.assertRaises(DeliveryError):
                mark_completed(root)
            tampered_evidence.write_bytes(original_evidence)
            # Writing the records and the final report is not enough.  The
            # action queue must contain the completed design, assets,
            # frontend, verification and delivery work as well.
            with self.assertRaisesRegex(DeliveryError, "frontend source does not contain"):
                mark_completed(root)
            self.assertNotEqual(
                json.loads((root / ".pixsembly/project.json").read_text(encoding="utf-8"))["status"],
                "completed",
            )


if __name__ == "__main__":
    unittest.main()
