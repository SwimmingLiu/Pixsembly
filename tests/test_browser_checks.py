import unittest
import tempfile
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from skills.pixsembly.scripts.pixsembly.browser_runner import BrowserEvidenceError, BrowserRunner, BrowserUnavailable, build_browser_command
from skills.pixsembly.scripts.pixsembly.contracts import canonical_json


class BrowserChecksTests(unittest.TestCase):
    def test_container_session_receives_requested_browser(self) -> None:
        from skills.pixsembly.scripts.pixsembly import browser_runner as browser_module

        with tempfile.TemporaryDirectory() as directory:
            project_copy = Path(directory)
            with patch.object(browser_module, "ContainerBrowserSession") as session_class:
                session_class.return_value = object()
                BrowserRunner(
                    container_runtime="docker",
                    container_image="runner@sha256:" + "a" * 64,
                    project_copy=project_copy,
                    page_server_command={
                        "argv": ["python3", "-m", "http.server", "4173"],
                        "cwd": ".",
                    },
                    page_server_url="http://127.0.0.1:4173/",
                ).run("http://127.0.0.1:3000", browser="firefox")
                self.assertEqual(session_class.call_args.kwargs["browser"], "firefox")
                self.assertEqual(
                    session_class.call_args.kwargs["page_server_command"]["argv"],
                    ["python3", "-m", "http.server", "4173"],
                )
                self.assertEqual(session_class.call_args.kwargs["page_server_url"], "http://127.0.0.1:4173/")

    def test_container_session_is_closed_when_case_fails(self) -> None:
        class Session:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        session = Session()
        runner = BrowserRunner(runner=lambda _command: session)
        case = {
            "case_id": "case-close",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["url"],
            "expected_url": "/",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with self.assertRaisesRegex(BrowserEvidenceError, "evidence_root"):
            runner.run_case(case, url="http://127.0.0.1:3000/")
        self.assertTrue(session.closed)

    def test_browser_command_never_disables_sandbox(self) -> None:
        command = build_browser_command("chromium", url="http://127.0.0.1:3000")
        self.assertNotIn("--no-sandbox", command)

    def test_missing_browser_is_fail_closed(self) -> None:
        with self.assertRaises(BrowserUnavailable):
            from skills.pixsembly.scripts.pixsembly.browser_runner import BrowserRunner
            BrowserRunner(executable="/path/that/does/not/exist").run("http://127.0.0.1:3000")

    def test_failure_path_without_controlled_injection_is_not_run(self) -> None:
        session = {
            "navigate": lambda _url: (_ for _ in ()).throw(AssertionError("normal navigation must not run")),
        }
        case = {
            "case_id": "case-resource-failure",
            "failure_path": "resource_failure",
            "failure_contract": {"declared": "asset load failed"},
            "steps": ["navigate /", "observe failure resource_failure"],
            "locator": "scene",
            "assertions": ["console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
        self.assertEqual(result["status"], "not_run")
        self.assertIn("controlled browser injection", result["error"])

    def test_failure_path_requires_and_records_the_controlled_protocol(self) -> None:
        calls = []
        session = {
            "inject_failure": lambda kind, parameters: calls.append((kind, parameters)) or {
                "protocol_version": "1.0",
                "type": kind,
                "parameters": parameters,
                "applied": True,
                "test_only": True,
            },
            "navigate": lambda _url: None,
            "scene_assert_failure": lambda scene_id, kind, expected: {
                "scene_id": scene_id,
                "failure_kind": kind,
                "state": expected,
            },
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
        }
        case = {
            "case_id": "case-controlled-failure",
            "check_kind": "resource_failure",
            "failure_path": "resource_failure",
            "failure_contract": {
                "injection": {
                    "protocol_version": "1.0",
                    "type": "resource_failure",
                    "parameters": {"scene_id": "scene-home"},
                },
                "expected_state": "fallback",
            },
            "steps": [
                {"action": "inject_failure", "failure_kind": "resource_failure", "parameters": {"scene_id": "scene-home"}},
                {"action": "navigate", "url": "/"},
                {"action": "scene_assert_failure", "scene_id": "scene-home", "failure_kind": "resource_failure", "expected_state": "fallback"},
            ],
            "locator": '[data-scene-id="scene-home"]',
            "assertions": ["console"],
            "expected_focus": "main",
            "expected_url": "http://127.0.0.1:3000/",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
        self.assertEqual(result["status"], "passed")
        self.assertEqual(calls, [("resource_failure", {"scene_id": "scene-home"})])

    def test_case_without_locator_or_observable_assertion_is_rejected(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
        }
        runner = BrowserRunner(runner=lambda _command: session)
        base = {"case_id": "case-1", "steps": ["navigate /"], "criteria_sha256": "sha256:" + "a" * 64}
        with self.assertRaisesRegex(BrowserEvidenceError, "observable assertions"):
            runner.run_case(base, url="http://127.0.0.1:3000/")

        with self.assertRaisesRegex(BrowserEvidenceError, "locator"):
            runner.run_case({**base, "assertions": ["url"]}, url="http://127.0.0.1:3000/")

    def test_successful_case_writes_a_hashed_evidence_artifact(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "visible": lambda _locator, _expected: True,
            "console_errors": lambda: [],
        }
        case = {
            "case_id": "case-1",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["url", "visible", "console"],
            "expected_url": "http://127.0.0.1:3000/",
            "expected_visible": ["Home"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["criteria_sha256"], case["criteria_sha256"])
            self.assertEqual(result["execution"]["session_receipt"]["source"], "injected-runner")
            artifact = Path(directory) / "case-1.json"
            self.assertTrue(artifact.is_file())
            self.assertEqual(result["evidence"][0]["path"], ".pixsembly/verification/evidence/case-1.json")

    def test_production_browser_without_final_evidence_binding_fails_closed(self) -> None:
        from skills.pixsembly.scripts.pixsembly import browser_runner as browser_module

        criteria_sha = "sha256:" + "a" * 64
        receipt = {
            "source": "playwright-container",
            "browser_id": "chromium",
            "browser_version": "1",
            "driver_sha256": "sha256:" + "b" * 64,
            "image_digest": "runner@sha256:" + "c" * 64,
            "execution_id": "exec-1",
            "action_spec_sha256": criteria_sha,
            "run_id": "run-1",
            "session_id": "session-1",
        }

        class ProductionSession:
            def receipt(self):
                return receipt

            def navigate(self, _url):
                return None

            def url(self):
                return "http://127.0.0.1:3000/"

            def focus(self):
                return "main"

            def console_errors(self):
                return []

            def close(self):
                return None

        case = {
            "case_id": "case-production-no-binding",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["url", "console"],
            "expected_url": "http://127.0.0.1:3000/",
            "expected_focus": "main",
            "criteria_sha256": criteria_sha,
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(browser_module, "_verify_session_receipt", return_value=receipt):
                result = BrowserRunner(runner=lambda _command: ProductionSession()).run_case(
                    case,
                    url="http://127.0.0.1:3000/",
                    evidence_root=Path(directory),
                )
        self.assertEqual(result["status"], "failed")
        self.assertIn("final evidence binding is missing", result["error"])

    def test_container_session_receipt_checksum_is_recomputed(self) -> None:
        receipt = {
            "source": "playwright-container",
            "driver": "playwright",
            "session_id": "session-1",
            "browser_id": "chromium",
            "browser_version": "1",
            "runtime": "container",
            "receipt_sha256": "sha256:" + "0" * 64,
        }
        session = {
            "receipt": lambda: receipt,
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
        }
        case = {
            "case_id": "case-receipt",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(BrowserEvidenceError, "receipt checksum"):
                BrowserRunner(runner=lambda _command: session).run_case(
                    case,
                    url="http://127.0.0.1:3000/",
                    evidence_root=Path(directory),
                )

        receipt_payload = dict(receipt)
        receipt_payload.pop("receipt_sha256")
        receipt["receipt_sha256"] = "sha256:" + hashlib.sha256(canonical_json(receipt_payload)).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["execution"]["session_receipt"]["source"], "playwright-container")

    def test_formal_execution_can_return_a_scratch_relative_evidence_source(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "visible": lambda _locator, _expected: True,
            "console_errors": lambda: [],
        }
        case = {
            "case_id": "case-2",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["visible", "console"],
            "expected_visible": ["Home"],
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            evidence_root = scratch / ".pixsembly" / "verification" / "evidence"
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=evidence_root,
                scratch_root=scratch,
            )
            self.assertEqual(result["evidence"][0]["source_path"], ".pixsembly/verification/evidence/case-2.json")

    def test_route_case_accepts_local_server_origin_for_a_path_route(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "visible": lambda _locator, _expected: True,
            "console_errors": lambda: [],
        }
        case = {
            "case_id": "case-route",
            "check_kind": "route",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["url", "console"],
            "expected_url": "/",
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
            self.assertEqual(result["status"], "passed")

    def test_visual_case_requires_a_non_empty_screenshot(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "visible": lambda _locator, _expected: True,
            "console_errors": lambda: [],
        }
        case = {
            "case_id": "case-visual",
            "check_kind": "visual",
            "requires_screenshot": True,
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["visible", "console"],
            "expected_visible": ["Home"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(BrowserEvidenceError, "screenshot"):
                BrowserRunner(runner=lambda _command: session).run_case(
                    case,
                    url="http://127.0.0.1:3000/",
                    evidence_root=Path(directory),
                )

    def test_environment_ids_are_applied_before_steps(self) -> None:
        calls = []
        session = {
            "set_viewport": lambda value: calls.append(("viewport", value)),
            "set_fixture": lambda value: calls.append(("fixture", value)),
            "navigate": lambda _url: calls.append(("navigate", "/")),
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
        }
        case = {
            "case_id": "case-environment",
            "viewport_id": "mobile",
            "fixture_id": "fixed",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
            self.assertEqual(result["status"], "passed")
            self.assertEqual([name for name, _value in calls], ["viewport", "fixture", "navigate"])

    def test_null_fixture_is_recorded_as_null_instead_of_falling_back(self) -> None:
        session = {
            "set_fixture": lambda value: value,
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
        }
        case = {
            "case_id": "case-null-fixture",
            "fixture_id": "empty",
            "fixture": None,
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )

        fixture_evidence = next(item for item in result["environment"] if item["kind"] == "fixture")
        self.assertIsNone(fixture_evidence["value"])

    def test_empty_accessibility_snapshot_is_rejected(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "accessibility_snapshot": lambda: {},
        }
        case = {
            "case_id": "case-a11y",
            "check_kind": "accessibility",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["accessibility"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(BrowserEvidenceError, "accessibility"):
                BrowserRunner(runner=lambda _command: session).run_case(
                    case,
                    url="http://127.0.0.1:3000/",
                    evidence_root=Path(directory),
                )

    def test_visual_case_publishes_screenshot_as_separate_evidence(self) -> None:
        def screenshot(path: str) -> None:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (2, 2), (20, 30, 40)).save(target, format="PNG")

        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "visible": lambda _locator, _expected: True,
            "console_errors": lambda: [],
            "screenshot": screenshot,
        }
        case = {
            "case_id": "case-visual-published",
            "check_kind": "visual",
            "requires_screenshot": True,
            "screenshot_path": ".pixsembly/verification/screenshots/case-visual-published.png",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["visible", "console"],
            "expected_visible": ["Home"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
                scratch_root=Path(directory),
            )
            self.assertEqual(result["status"], "passed")
            self.assertEqual(len(result["evidence"]), 2)
            self.assertEqual(result["evidence"][1]["kind"], "screenshot")
            self.assertTrue((Path(directory) / ".pixsembly/verification/screenshots/case-visual-published.png").is_file())

    def test_element_screenshot_records_capture_contract(self) -> None:
        calls = []

        def screenshot(value):
            calls.append(value)
            path = Path(value["path"] if isinstance(value, dict) else value)
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGBA", (12, 8), (12, 34, 56, 255)).save(path, format="PNG")

        session = {
            "navigate": lambda _url: None,
            "screenshot": screenshot,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
        }
        case = {
            "case_id": "case-element-screenshot",
            "steps": [{
                "action": "screenshot",
                "path": "screenshots/element.png",
                "mode": "element",
                "locator": "[data-scene-id=scene-home]",
            }],
            "locator": "main",
            "assertions": ["console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
                scratch_root=Path(directory),
            )
        self.assertEqual(result["status"], "passed")
        self.assertEqual(calls[0]["mode"], "element")
        self.assertEqual(calls[0]["locator"], "[data-scene-id=scene-home]")
        screenshot_evidence = next(item for item in result["evidence"] if item.get("kind") == "screenshot")
        self.assertEqual(screenshot_evidence["capture_mode"], "element")
        self.assertEqual(screenshot_evidence["capture_locator"], "[data-scene-id=scene-home]")

    def test_declared_font_must_load_before_visual_evidence_and_is_bound_to_result(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            font_path = root / "assets" / "ui.woff2"
            font_path.parent.mkdir(parents=True, exist_ok=True)
            font_path.write_bytes(b"font-fixture")
            font_sha256 = "sha256:" + hashlib.sha256(font_path.read_bytes()).hexdigest()
            observed_requests = []

            def font_status(faces, _timeout=10000):
                observed_requests.append(faces)
                return {
                    "status": "loaded",
                    "sampled_at_ms": 42,
                    "document_status": "loaded",
                    "faces": [{**face, "status": "loaded"} for face in faces],
                }

            def screenshot(path: str) -> None:
                target = Path(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (2, 2), (20, 30, 40)).save(target, format="PNG")

            session = {
                "navigate": lambda _url: None,
                "url": lambda: "http://127.0.0.1:3000/",
                "focus": lambda: "main",
                "console_errors": lambda: [],
                "screenshot": screenshot,
                "font_status": font_status,
            }
            case = {
                "case_id": "case-font-loaded",
                "check_kind": "visual",
                "requires_screenshot": True,
                "screenshot_path": ".pixsembly/verification/screenshots/case-font-loaded.png",
                "steps": ["navigate /"],
                "locator": "main",
                "assertions": ["console"],
                "expected_focus": "main",
                "criteria_sha256": "sha256:" + "a" * 64,
                "typography": {
                    "font_family": "Measured UI",
                    "font_file": "assets/ui.woff2",
                    "font_sha256": font_sha256,
                    "font_size_px": 16,
                    "line_height_px": 24,
                    "weight": 400,
                    "letter_spacing_px": 0,
                },
            }
            result = BrowserRunner(runner=lambda _command: session, project_copy=root).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=root / ".pixsembly" / "verification" / "evidence",
                scratch_root=root,
            )

            self.assertEqual(result["status"], "passed")
            self.assertEqual(observed_requests[0][0]["weight"], "400")
            self.assertTrue(any(item["path"].endswith("case-font-loaded.json") for item in result["evidence"]))
            artifact = json.loads((root / ".pixsembly" / "verification" / "evidence" / "case-font-loaded.json").read_text())
            fonts = next(item for item in artifact["evidence"] if item.get("kind") == "fonts")
            self.assertEqual(fonts["faces"][0]["sha256"], font_sha256)

    def test_declared_font_failure_blocks_visual_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            font_path = root / "assets" / "ui.woff2"
            font_path.parent.mkdir(parents=True, exist_ok=True)
            font_path.write_bytes(b"font-fixture")
            font_sha256 = "sha256:" + hashlib.sha256(font_path.read_bytes()).hexdigest()

            def screenshot(path: str) -> None:
                target = Path(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (2, 2), (20, 30, 40)).save(target, format="PNG")

            session = {
                "navigate": lambda _url: None,
                "url": lambda: "http://127.0.0.1:3000/",
                "focus": lambda: "main",
                "console_errors": lambda: [],
                "screenshot": screenshot,
                "font_status": lambda _faces, _timeout=10000: {
                    "status": "failed",
                    "sampled_at_ms": 42,
                    "faces": [],
                },
            }
            case = {
                "case_id": "case-font-failed",
                "check_kind": "visual",
                "requires_screenshot": True,
                "screenshot_path": ".pixsembly/verification/screenshots/case-font-failed.png",
                "steps": ["navigate /"],
                "locator": "main",
                "assertions": ["console"],
                "expected_focus": "main",
                "criteria_sha256": "sha256:" + "a" * 64,
                "typography": {
                    "font_family": "Measured UI",
                    "font_file": "assets/ui.woff2",
                    "font_sha256": font_sha256,
                    "font_size_px": 16,
                    "line_height_px": 24,
                    "weight": 400,
                    "letter_spacing_px": 0,
                },
            }
            with self.assertRaisesRegex(BrowserEvidenceError, "declared fonts did not load"):
                BrowserRunner(runner=lambda _command: session, project_copy=root).run_case(
                    case,
                    url="http://127.0.0.1:3000/",
                    evidence_root=root / ".pixsembly" / "verification" / "evidence",
                    scratch_root=root,
                )

    def test_visual_case_rejects_bytes_that_are_not_a_png(self) -> None:
        def screenshot(path: str) -> None:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"PNG")

        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "visible": lambda _locator, _expected: True,
            "console_errors": lambda: [],
            "screenshot": screenshot,
        }
        case = {
            "case_id": "case-visual-invalid",
            "check_kind": "visual",
            "requires_screenshot": True,
            "screenshot_path": ".pixsembly/verification/screenshots/case-visual-invalid.png",
            "steps": ["navigate /"],
            "locator": "main",
            "assertions": ["visible", "console"],
            "expected_visible": ["Home"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(BrowserEvidenceError, "valid image"):
                BrowserRunner(runner=lambda _command: session).run_case(
                    case,
                    url="http://127.0.0.1:3000/",
                    evidence_root=Path(directory),
                    scratch_root=Path(directory),
                )

    def test_motion_case_requires_a_structured_animation_result(self) -> None:
        motion_options = {}

        def animation_trace(_target, **kwargs):
            motion_options.update(kwargs)
            return {
                "duration_ms": 180,
                "render_surface": "dom",
                "changed": True,
                "samples": [
                    {
                        "point": point,
                        "sampled_at_ms": index * 60,
                        "elapsed_ms": index * 60,
                        "content_sha256": "sha256:" + format(index + 1, "064x"),
                        "resource_state": {"document_ready": "complete"},
                        "transform": f"translateX({index}px)",
                    }
                    for index, point in enumerate(("start", "trigger", "mid", "end"))
                ],
            }

        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "visible": lambda _locator, _expected: True,
            "console_errors": lambda: [],
            "animation_trace": animation_trace,
        }
        case = {
            "case_id": "case-motion",
            "check_kind": "motion",
            "target": "hero",
            "steps": ["navigate /", "observe hero"],
            "locator": "hero",
            "assertions": ["motion", "console"],
            "expected_focus": "main",
            "duration_ms": 240,
            "delay_ms": 40,
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
            self.assertEqual(result["status"], "passed")
            self.assertEqual(motion_options["duration_ms"], 240)
            self.assertEqual(motion_options["delay_ms"], 40)

    def test_performance_case_records_actual_metrics_and_compares_budget(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
            "performance_snapshot": lambda _target: {
                "fps": 60,
                "frame_ms": 16.2,
                "draw_calls": 42,
                "max_texture_size": 1024,
                "texture_memory_mb": 128,
                "initial_ready_ms": 900,
                "sampled_at_ms": 1200,
                "measurement_source": "browser-driver-frame-sampling",
            },
        }
        case = {
            "case_id": "case-performance",
            "check_kind": "performance",
            "steps": ["navigate /"],
            "locator": "scene",
            "assertions": ["performance", "console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
            "performance_budget": {
                "target_fps": 60,
                "max_draw_calls": 50,
                "max_texture_size": 2048,
                "max_frame_ms": 16.7,
                "max_texture_memory_mb": 256,
                "initial_ready_ms": 1500,
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
            self.assertEqual(result["status"], "passed")
            self.assertTrue(result["performance_observation"]["passed"])
            self.assertEqual(result["performance_observation"]["actual"]["draw_calls"], 42.0)

    def test_performance_case_keeps_scene_renderer_receipt(self) -> None:
        receipt = {
            "contract_version": "1.0",
            "renderer_id": "pixsembly-reference-canvas-2d",
            "renderer_version": "1.0.0",
            "scene_id": "scene-home",
            "payload_sha256": "sha256:" + "b" * 64,
            "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
            "metrics": {"draw_calls": 1, "max_texture_size": 64, "texture_memory_mb": 0.01, "initial_ready_ms": 1},
        }
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
            "performance_snapshot": lambda _target: {
                "fps": 60,
                "frame_ms": 16.2,
                "draw_calls": 1,
                "max_texture_size": 64,
                "texture_memory_mb": 0.01,
                "initial_ready_ms": 1,
                "sampled_at_ms": 1200,
                "measurement_source": "browser-driver-frame-sampling",
                "renderer_receipt": receipt,
            },
        }
        case = {
            "case_id": "case-performance-receipt",
            "check_kind": "performance",
            "steps": ["navigate /"],
            "locator": "scene",
            "assertions": ["performance", "console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
            "performance_budget": {
                "target_fps": 60,
                "max_draw_calls": 50,
                "max_texture_size": 2048,
                "max_frame_ms": 16.7,
                "max_texture_memory_mb": 256,
                "initial_ready_ms": 1500,
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
            self.assertEqual(result["performance_observation"]["renderer_receipt"], receipt)

    def test_performance_case_rejects_page_metric_that_differs_from_renderer_receipt(self) -> None:
        receipt = {
            "contract_version": "1.0",
            "renderer_id": "pixsembly-reference-canvas-2d",
            "renderer_version": "1.0.0",
            "scene_id": "scene-home",
            "payload_sha256": "sha256:" + "b" * 64,
            "lifecycle": ["prepare", "load", "ready", "state", "seek", "capture", "teardown"],
            "metrics": {"draw_calls": 1, "max_texture_size": 64, "texture_memory_mb": 0.01, "initial_ready_ms": 1},
        }
        snapshot = {
            "fps": 60,
            "frame_ms": 16.2,
            "draw_calls": 2,
            "max_texture_size": 64,
            "texture_memory_mb": 0.01,
            "initial_ready_ms": 1,
            "sampled_at_ms": 1200,
            "measurement_source": "browser-driver-frame-sampling",
            "renderer_receipt": receipt,
        }
        from skills.pixsembly.scripts.pixsembly.browser_runner import BrowserEvidenceError, _performance_observation

        with self.assertRaisesRegex(BrowserEvidenceError, "page-reported draw_calls"):
            _performance_observation(
                snapshot,
                {
                    "target_fps": 60,
                    "max_draw_calls": 50,
                    "max_texture_size": 2048,
                    "max_frame_ms": 16.7,
                    "max_texture_memory_mb": 256,
                    "initial_ready_ms": 1500,
                },
            )

    def test_performance_case_fails_when_metric_exceeds_budget(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
            "performance_snapshot": lambda _target: {
                "fps": 30,
                "frame_ms": 33.3,
                "draw_calls": 120,
                "max_texture_size": 4096,
                "texture_memory_mb": 512,
                "initial_ready_ms": 3000,
                "sampled_at_ms": 1400,
                "measurement_source": "scene-renderer/test-1",
            },
        }
        case = {
            "case_id": "case-performance-failed",
            "check_kind": "performance",
            "steps": ["navigate /"],
            "locator": "scene",
            "assertions": ["performance", "console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
            "performance_budget": {
                "target_fps": 60,
                "max_draw_calls": 50,
                "max_texture_size": 2048,
                "max_frame_ms": 16.7,
                "max_texture_memory_mb": 256,
                "initial_ready_ms": 1500,
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            result = BrowserRunner(runner=lambda _command: session).run_case(
                case,
                url="http://127.0.0.1:3000/",
                evidence_root=Path(directory),
            )
            self.assertEqual(result["status"], "failed")
            self.assertFalse(result["performance_observation"]["passed"])
            self.assertIn("fps below target_fps", result["error"])

    def test_motion_case_rejects_samples_without_timestamps(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
            "animation_trace": lambda _target, **_kwargs: {
                "changed": True,
                "samples": [
                    {
                        "point": point,
                        "resource_state": {"document_ready": "complete"},
                        "transform": "none",
                    }
                    for point in ("start", "trigger", "mid", "end")
                ],
            },
        }
        case = {
            "case_id": "case-motion-no-time",
            "check_kind": "motion",
            "steps": ["navigate /"],
            "locator": "hero",
            "assertions": ["motion", "console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(BrowserEvidenceError, "timestamp"):
                BrowserRunner(runner=lambda _command: session).run_case(
                    case,
                    url="http://127.0.0.1:3000/",
                    evidence_root=Path(directory),
                )

    def test_motion_case_rejects_non_monotonic_sample_times(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
            "animation_trace": lambda _target, **_kwargs: {
                "changed": True,
                "samples": [
                    {
                        "point": point,
                        "sampled_at_ms": timestamp,
                        "elapsed_ms": timestamp,
                        "content_sha256": "sha256:" + format(index + 1, "064x"),
                        "resource_state": {"document_ready": "complete"},
                        "transform": f"translateX({index}px)",
                    }
                    for index, (point, timestamp) in enumerate(
                        zip(("start", "trigger", "mid", "end"), (0, 20, 10, 30))
                    )
                ],
            },
        }
        case = {
            "case_id": "case-motion-non-monotonic",
            "check_kind": "motion",
            "steps": ["navigate /"],
            "locator": "hero",
            "assertions": ["motion", "console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(BrowserEvidenceError, "not monotonic"):
                BrowserRunner(runner=lambda _command: session).run_case(
                    case,
                    url="http://127.0.0.1:3000/",
                    evidence_root=Path(directory),
                )

    def test_production_performance_rejects_page_renderer_measurements(self) -> None:
        criteria_sha = "sha256:" + "a" * 64

        class ProductionSession:
            def receipt(self):
                return {
                    "source": "playwright-container",
                    "browser_id": "chromium",
                    "browser_version": "1",
                    "driver_sha256": "sha256:" + "b" * 64,
                    "image_digest": "runner@sha256:" + "c" * 64,
                    "execution_id": "exec-1",
                    "action_spec_sha256": criteria_sha,
                    "run_id": "run-1",
                    "session_id": "session-1",
                }

            def navigate(self, _url):
                return None

            def url(self):
                return "http://127.0.0.1:3000/"

            def focus(self):
                return "main"

            def console_errors(self):
                return []

            def performance_snapshot(self, _target):
                return {
                    "fps": 60,
                    "frame_ms": 16.2,
                    "draw_calls": 42,
                    "max_texture_size": 1024,
                    "texture_memory_mb": 128,
                    "initial_ready_ms": 900,
                    "sampled_at_ms": 1200,
                    "measurement_source": "scene-renderer/test-1",
                }

            def close(self):
                return None

        case = {
            "case_id": "case-production-performance-source",
            "check_kind": "performance",
            "steps": ["navigate /"],
            "locator": "scene",
            "assertions": ["performance", "console"],
            "expected_focus": "main",
            "criteria_sha256": criteria_sha,
            "performance_budget": {
                "target_fps": 60,
                "max_draw_calls": 50,
                "max_texture_size": 2048,
                "max_frame_ms": 16.7,
                "max_texture_memory_mb": 256,
                "initial_ready_ms": 1500,
            },
        }
        from skills.pixsembly.scripts.pixsembly import browser_runner as browser_module

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(browser_module, "_verify_session_receipt", return_value=ProductionSession().receipt()):
                with self.assertRaisesRegex(BrowserEvidenceError, "not measured by the browser driver"):
                    BrowserRunner(runner=lambda _command: ProductionSession()).run_case(
                        case,
                        url="http://127.0.0.1:3000/",
                        evidence_root=Path(directory),
                    )

    def test_performance_case_requires_measurement_timestamp(self) -> None:
        session = {
            "navigate": lambda _url: None,
            "url": lambda: "http://127.0.0.1:3000/",
            "focus": lambda: "main",
            "console_errors": lambda: [],
            "performance_snapshot": lambda _target: {
                "fps": 60,
                "frame_ms": 16.2,
                "draw_calls": 42,
                "max_texture_size": 1024,
                "texture_memory_mb": 128,
                "initial_ready_ms": 900,
                "measurement_source": "scene-renderer/test-1",
            },
        }
        case = {
            "case_id": "case-performance-no-time",
            "check_kind": "performance",
            "steps": ["navigate /"],
            "locator": "scene",
            "assertions": ["performance", "console"],
            "expected_focus": "main",
            "criteria_sha256": "sha256:" + "a" * 64,
            "performance_budget": {
                "target_fps": 60,
                "max_draw_calls": 50,
                "max_texture_size": 2048,
                "max_frame_ms": 16.7,
                "max_texture_memory_mb": 256,
                "initial_ready_ms": 1500,
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(BrowserEvidenceError, "sampling timestamp"):
                BrowserRunner(runner=lambda _command: session).run_case(
                    case,
                    url="http://127.0.0.1:3000/",
                    evidence_root=Path(directory),
                )
