import importlib.util
import hashlib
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


def _manifest_path(root, stage):
    return root / ".pixsembly" / stage / "manifest.json"


def output(kind, path=None, status="completed", **extra):
    return {
        "kind": kind,
        "status": status,
        "path": path or f".pixsembly/artifacts/{kind}.json",
        **extra,
    }


def completed_pipeline(root, *, through):
    """Write broad manifests with typed outputs through the named kind."""
    ordered = [
        ("design", "design_prompt"),
        ("design", "ui_mockup"),
        ("assets", "asset_plan"),
        ("assets", "asset_prompt"),
        ("assets", "raw_asset"),
        ("assets", "prepared_asset"),
        ("ui-ir", "ui_ir"),
        ("ui-ir", "ui_ir_validation"),
        ("frontend", "frontend_source"),
    ]
    by_stage = {}
    for stage, kind in ordered:
        if kind == "ui_ir":
            artifact_path = root / ".pixsembly/ui-ir/screens/home.json"
            artifact_path.parent.mkdir(parents=True, exist_ok=True)
            artifact_path.write_text("{}", encoding="utf-8")
            record = output(kind, "ui-ir/screens/home.json", checksum=f"sha256:{hashlib.sha256(artifact_path.read_bytes()).hexdigest()}")
        elif kind == "ui_ir_validation":
            source_path = root / ".pixsembly/ui-ir/screens/home.json"
            source_checksum = f"sha256:{hashlib.sha256(source_path.read_bytes()).hexdigest()}"
            artifact_path = root / ".pixsembly/ui-ir/validation/home.json"
            artifact_path.parent.mkdir(parents=True, exist_ok=True)
            artifact_path.write_text(json.dumps({"schema_version": "1.0", "valid": True, "source_checksum": source_checksum}), encoding="utf-8")
            record = output(kind, "ui-ir/validation/home.json", checksum=f"sha256:{hashlib.sha256(artifact_path.read_bytes()).hexdigest()}")
        else:
            record = output(kind)
        by_stage.setdefault(stage, []).append(record)
        value = manifest(stage, outputs=list(by_stage[stage]))
        if "ui_mockup" in {item["kind"] for item in by_stage.get("design", [])} and stage == "design":
            value["approval"] = {"required": True, "status": "approved", "approved_by": "user"}
        if "asset_plan" in {item["kind"] for item in by_stage.get("assets", [])} and stage == "assets":
            value["approval"] = {"required": True, "status": "approved", "approved_by": "user"}
        write_manifest(root, value)
        if kind == through:
            return


class OrchestratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = load_state_module()

    def test_empty_project_routes_to_design_prompts(self):
        with tempfile.TemporaryDirectory() as directory:
            action = self.state.next_action(Path(directory))
        self.assertEqual(action, {"action": "run_specialist", "skill": "writing-design-prompts"})

    def test_every_typed_output_transition_routes_one_ordered_specialist(self):
        cases = [
            (None, "writing-design-prompts"),
            ("design_prompt", "generating-ui-mockups"),
            ("asset_plan", "writing-asset-prompts"),
            ("asset_prompt", "generating-image-assets"),
            ("raw_asset", "preparing-transparent-assets"),
            ("prepared_asset", "extracting-ui-ir"),
            ("ui_ir", "validating-ui-ir"),
            ("ui_ir_validation", "generating-frontend"),
            ("frontend_source", "verifying-visual-fidelity"),
        ]
        for through, expected in cases:
            with self.subTest(through=through):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    if through is not None:
                        completed_pipeline(root, through=through)
                        if through == "ui_mockup":
                            self.fail("approval gate fixture must be explicit")
                    action = self.state.next_action(root)
                self.assertEqual(action, {"action": "run_specialist", "skill": expected})

    def test_completed_mockup_routes_to_asset_plan_only_after_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            completed_pipeline(root, through="ui_mockup")
            action = self.state.next_action(root)
        self.assertEqual(action, {"action": "run_specialist", "skill": "planning-image-assets"})

    def test_asset_plan_gate_then_user_approval_routes_to_asset_prompts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            completed_pipeline(root, through="asset_plan")
            assets_path = _manifest_path(root, "assets")
            assets = json.loads(assets_path.read_text())
            assets["status"] = "awaiting_approval"
            assets["approval"] = {"required": True, "status": "pending", "approved_by": None}
            write_manifest(root, assets)
            self.assertEqual(
                self.state.next_action(root),
                {"action": "request_asset_plan_approval", "stage": "assets"},
            )
            self.state.approve_stage(root, "assets", "user")
            action = self.state.next_action(root)
        self.assertEqual(action, {"action": "run_specialist", "skill": "writing-asset-prompts"})

    def test_both_gates_require_valid_recorded_approval_for_the_manifest_mode(self):
        cases = [
            ("design", "ui_mockup", "planning-image-assets"),
            ("assets", "asset_plan", "writing-asset-prompts"),
        ]
        for stage, through, expected_skill in cases:
            for mode, approver in (("interactive", "user"), ("automatic", "automation")):
                with self.subTest(stage=stage, mode=mode, validity="valid"):
                    with tempfile.TemporaryDirectory() as directory:
                        root = Path(directory)
                        completed_pipeline(root, through=through)
                        path = _manifest_path(root, stage)
                        value = json.loads(path.read_text())
                        value["mode"] = mode
                        value["approval"] = {"required": True, "status": "approved", "approved_by": approver}
                        write_manifest(root, value)
                        action = self.state.next_action(root)
                    self.assertEqual(action, {"action": "run_specialist", "skill": expected_skill})

    def test_both_gates_reject_bypass_approval_tuples_in_both_modes(self):
        cases = [("design", "ui_mockup"), ("assets", "asset_plan")]
        invalid = [
            ("interactive", {"required": False, "status": "not_required", "approved_by": None}),
            ("interactive", {"required": True, "status": "pending", "approved_by": None}),
            ("interactive", {"required": True, "status": "approved", "approved_by": "automation"}),
            ("interactive", {"required": True, "status": "approved", "approved_by": None}),
            ("automatic", {"required": False, "status": "not_required", "approved_by": None}),
            ("automatic", {"required": True, "status": "pending", "approved_by": None}),
            ("automatic", {"required": True, "status": "approved", "approved_by": "user"}),
            ("automatic", {"required": True, "status": "approved", "approved_by": None}),
        ]
        for stage, through in cases:
            for mode, approval in invalid:
                with self.subTest(stage=stage, mode=mode, approval=approval):
                    with tempfile.TemporaryDirectory() as directory:
                        root = Path(directory)
                        completed_pipeline(root, through=through)
                        path = _manifest_path(root, stage)
                        value = json.loads(path.read_text())
                        value["mode"] = mode
                        value["approval"] = approval
                        write_manifest(root, value)
                        action = self.state.next_action(root)
                    self.assertIn(action["action"], {"request_mockup_approval", "request_asset_plan_approval", "invalid_state"})
                    self.assertNotEqual(action.get("action"), "run_specialist")

    def test_failed_or_stale_typed_output_reruns_its_owner(self):
        cases = [
            ("design", "design_prompt", "writing-design-prompts"),
            ("design", "ui_mockup", "generating-ui-mockups"),
            ("assets", "asset_plan", "planning-image-assets"),
            ("assets", "asset_prompt", "writing-asset-prompts"),
            ("assets", "raw_asset", "generating-image-assets"),
            ("assets", "prepared_asset", "preparing-transparent-assets"),
            ("ui-ir", "ui_ir", "extracting-ui-ir"),
            ("ui-ir", "ui_ir_validation", "validating-ui-ir"),
            ("frontend", "frontend_source", "generating-frontend"),
        ]
        ordered_kinds = [
            "design_prompt", "ui_mockup", "asset_plan", "asset_prompt", "raw_asset",
            "prepared_asset", "ui_ir", "ui_ir_validation", "frontend_source",
        ]
        for stage, kind, expected in cases:
            for bad_status in ("failed", "stale"):
                with self.subTest(kind=kind, status=bad_status):
                    with tempfile.TemporaryDirectory() as directory:
                        root = Path(directory)
                        index = ordered_kinds.index(kind)
                        if index:
                            completed_pipeline(root, through=ordered_kinds[index - 1])
                        current = json.loads(_manifest_path(root, stage).read_text()) if _manifest_path(root, stage).exists() else manifest(stage)
                        current["outputs"] = [item for item in current["outputs"] if item["kind"] != kind]
                        current["outputs"].append(output(kind, status=bad_status))
                        write_manifest(root, current)
                        action = self.state.next_action(root)
                    self.assertEqual(action, {"action": "run_specialist", "skill": expected})

    def test_pending_mockups_route_to_approval_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_manifest(root, manifest("design", "awaiting_approval", approval_required=True, outputs=[output("design_prompt"), output("ui_mockup")]))
            action = self.state.next_action(root)
        self.assertEqual(action, {"action": "request_mockup_approval", "stage": "design"})

    def test_explicit_user_approval_records_user_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_manifest(root, manifest("design", "awaiting_approval", approval_required=True, outputs=[output("design_prompt"), output("ui_mockup")]))
            self.state.approve_stage(root, "design", "user")
            updated = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(updated["approval"], {"required": True, "status": "approved", "approved_by": "user"})
        self.assertEqual(updated["status"], "completed")
        self.assertEqual(updated["revision"], 1)

    def test_automatic_command_records_automation_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_manifest(root, manifest("design", "awaiting_approval", approval_required=True, outputs=[output("design_prompt"), output("ui_mockup")]))
            result = subprocess.run(
                [sys.executable, str(STATE_PATH), "automatic", str(root)],
                check=True,
                capture_output=True,
                text=True,
            )
            updated = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(updated["mode"], "automatic")
        self.assertEqual(updated["approval"], {"required": True, "status": "approved", "approved_by": "automation"})
        self.assertEqual(json.loads(result.stdout), {"action": "approval_recorded", "stage": "design", "approved_by": "automation"})

    def test_stale_assets_route_to_asset_planning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            completed_pipeline(root, through="ui_mockup")
            write_manifest(root, manifest("assets", "stale"))
            action = self.state.next_action(root)
        self.assertEqual(action, {"action": "run_specialist", "skill": "planning-image-assets"})

    def test_failed_verification_routes_corrections_to_frontend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            completed_pipeline(root, through="frontend_source")
            correction = root / ".pixsembly/verification/runs/3/corrections.json"
            correction.parent.mkdir(parents=True)
            correction.write_text('{"schema_version":"1.0"}', encoding="utf-8")
            digest = "sha256:" + hashlib.sha256(correction.read_bytes()).hexdigest()
            write_manifest(
                root,
                manifest(
                    "verification",
                    "failed",
                    outputs=[output("visual_corrections", ".pixsembly/verification/runs/3/corrections.json", schema_version="1.0", sha256=digest)],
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

    def test_correction_routing_rejects_untyped_unsafe_or_bad_checksum_outputs(self):
        invalid_outputs = [
            {"path": ".pixsembly/verification/runs/3/corrections.json", "schema_version": "1.0"},
            output("visual_corrections", "../../user-code.js", schema_version="1.0"),
            output("visual_corrections", ".pixsembly/verification/other/corrections.json", schema_version="1.0"),
            output("visual_corrections", ".pixsembly/verification/runs/3/corrections.json", schema_version="2.0"),
            output("visual_corrections", ".pixsembly/verification/runs/3/corrections.json", schema_version="1.0", sha256="sha256:bad"),
        ]
        for invalid in invalid_outputs:
            with self.subTest(output=invalid):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    completed_pipeline(root, through="frontend_source")
                    correction = root / ".pixsembly/verification/runs/3/corrections.json"
                    correction.parent.mkdir(parents=True, exist_ok=True)
                    correction.write_text("{}", encoding="utf-8")
                    write_manifest(root, manifest("verification", "failed", outputs=[invalid]))
                    action = self.state.next_action(root)
                self.assertEqual(action, {"action": "run_specialist", "skill": "verifying-visual-fidelity"})


if __name__ == "__main__":
    unittest.main()
