import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / "skills" / "using-pixsembly" / "scripts" / "pixsembly_state.py"


def load_state_module():
    spec = importlib.util.spec_from_file_location("pixsembly_state", STATE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def manifest(stage, status="completed", *, approval_required=False, approval_status=None, outputs=None):
    if approval_status is None:
        approval_status = "pending" if approval_required else "not_required"
    return {
        "schema_version": "1.0",
        "stage": stage,
        "status": status,
        "mode": "interactive",
        "revision": 0,
        "inputs": [],
        "outputs": outputs or [],
        "approval": {
            "required": approval_required,
            "status": approval_status,
            "approved_by": None,
        },
        "errors": [],
        "created_by": "test",
    }


def write_manifest(root, value):
    path = root / ".pixsembly" / value["stage"] / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


class OrchestratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = load_state_module()

    def test_empty_project_routes_to_design_prompts(self):
        with tempfile.TemporaryDirectory() as directory:
            action = self.state.next_action(Path(directory))
        self.assertEqual(action, {"action": "run_specialist", "skill": "writing-design-prompts"})

    def test_pending_mockups_route_to_approval_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_manifest(root, manifest("design", "awaiting_approval", approval_required=True))
            action = self.state.next_action(root)
        self.assertEqual(action, {"action": "request_mockup_approval", "stage": "design"})

    def test_explicit_user_approval_records_user_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_manifest(root, manifest("design", "awaiting_approval", approval_required=True))
            self.state.approve_stage(root, "design", "user")
            updated = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(updated["approval"], {"required": True, "status": "approved", "approved_by": "user"})
        self.assertEqual(updated["status"], "completed")
        self.assertEqual(updated["revision"], 1)

    def test_automatic_command_records_automation_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_manifest(root, manifest("design", "awaiting_approval", approval_required=True))
            result = subprocess.run(
                [sys.executable, str(STATE_PATH), "automatic", str(root)],
                check=True,
                capture_output=True,
                text=True,
            )
            updated = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(updated["mode"], "automatic")
        self.assertEqual(updated["approval"], {"required": True, "status": "approved", "approved_by": "automation"})
        self.assertEqual(json.loads(result.stdout)["approved_by"], "automation")

    def test_stale_assets_route_to_asset_planning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_manifest(root, manifest("design"))
            write_manifest(root, manifest("assets", "stale"))
            action = self.state.next_action(root)
        self.assertEqual(action, {"action": "run_specialist", "skill": "planning-image-assets"})

    def test_failed_verification_routes_corrections_to_frontend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for stage in ("design", "assets", "ui-ir", "frontend"):
                write_manifest(root, manifest(stage))
            write_manifest(
                root,
                manifest(
                    "verification",
                    "failed",
                    outputs=[{"path": ".pixsembly/verification/runs/3/corrections.json", "sha256": "sha256:abc"}],
                ),
            )
            action = self.state.next_action(root)
        self.assertEqual(
            action,
            {
                "action": "run_specialist",
                "skill": "generating-frontend",
                "correction_file": ".pixsembly/verification/runs/3/corrections.json",
            },
        )


if __name__ == "__main__":
    unittest.main()
