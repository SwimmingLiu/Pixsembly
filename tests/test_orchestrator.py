import importlib.util
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from PIL import Image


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


def write_artifact(root, relative, contents=b"{}"):
    path = root / ".pixsembly" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)
    return "sha256:" + hashlib.sha256(contents).hexdigest()


def add_transparent_contract(root, *, asset_id="orb", validation="passed", mode="interactive", retry=False):
    path = _manifest_path(root, "assets")
    value = json.loads(path.read_text())
    value["mode"] = mode
    value["approval"]["approved_by"] = "automation" if mode == "automatic" else "user"
    prompt_path = f"assets/prompts/dashboard/{asset_id}.r1.md"
    prompt_checksum = write_artifact(root, prompt_path, f"prompt {asset_id}".encode())
    reference_path = f"assets/refs/dashboard/{asset_id}-crop.png"
    reference_checksum = write_artifact(root, reference_path, f"reference {asset_id}".encode())
    palette = ["#00ff00", "#ff00ff", "#00ffff", "#0000ff", "#ff0000", "#ffff00"]
    candidates = [{"color": color, "minimum_delta_e": 40.0, "edge_minimum_delta_e": 40.0,
                   "conflict_ratio": 0.0, "minimum_required_delta_e": 20.0,
                   "dominant_minimum_delta_e": 30.0, "protected_minimum_delta_e": 30.0,
                   "score": 80.0, "decision": "selected" if color == "#ff00ff" else "rejected",
                   "reason": "measured safe separation"} for color in palette]
    contract = {
        "schema_version": "1.0", "revision": 1, "screen_id": "dashboard", "asset_id": asset_id,
        "mode": "key_color", "selected_color": "#ff00ff", "threshold_delta_e": 18.0,
        "feather_delta_e": 8.0, "edge_contract": 1, "padding": 8, "despill": True,
        "material_risks": [], "candidates": candidates, "reference_crop": reference_path,
        "reference_checksum": reference_checksum, "prompt_path": prompt_path, "prompt_checksum": prompt_checksum,
    }
    contract_bytes = json.dumps(contract, sort_keys=True).encode()
    contract_path = f"assets/background-contracts/dashboard/{asset_id}.r1.json"
    contract_checksum = write_artifact(root, contract_path, contract_bytes)
    value["outputs"].append(output("asset_prompt", prompt_path, checksum=prompt_checksum,
                                   screen_id="dashboard", asset_id=asset_id))
    value["outputs"].append(output("background_contract", contract_path,
                                   checksum=contract_checksum, screen_id="dashboard", asset_id=asset_id, revision=1))
    if validation:
        raw_path = f"assets/raw/dashboard/{asset_id}.png"
        raw_checksum = write_artifact(root, raw_path, f"raw {asset_id}".encode())
        complete_measurements = {"border_coverage": 1.0, "minimum_border_delta_e": 0.0,
            "maximum_border_delta_e": 0.0, "connected_background_ratio": 0.75,
            "disconnected_key_pixels": 0, "foreground_pixels": 25, "largest_foreground_component": 25}
        failure_measurements = {key: complete_measurements[key] for key in
                                ("border_coverage", "minimum_border_delta_e", "maximum_border_delta_e")}
        validation_value = {"status": validation, "failure_code": None if validation == "passed" else "background_not_uniform",
                            "measurements": complete_measurements if validation == "passed" else failure_measurements, "raw_checksum": raw_checksum,
                            "prompt_checksum": prompt_checksum, "contract_checksum": contract_checksum}
        metadata = {"schema_version": "1.0", "state": "generated_raw", "attempts": 1,
                    "screen_id": "dashboard", "asset_id": asset_id, "prompt_path": prompt_path,
                    "prompt_checksum": prompt_checksum, "reference_crop": reference_path,
                    "reference_checksum": reference_checksum, "provider": "fake", "model": "fake",
                    "mime_type": "image/png", "background_contract_path": contract_path,
                    "background_contract_checksum": contract_checksum, "background_validation": validation_value,
                    "output_path": raw_path, "output_checksum": raw_checksum}
        metadata_path = raw_path + ".json"
        metadata_checksum = write_artifact(root, metadata_path, json.dumps(metadata).encode())
        value["outputs"].append(output("asset_raw", raw_path, checksum=raw_checksum,
                                      screen_id="dashboard", asset_id=asset_id, metadata_path=metadata_path,
                                      metadata_checksum=metadata_checksum))
    if retry:
        failure_path = f"assets/raw-failures/dashboard/{asset_id}.a1." + "1" * 32 + ".json"
        failure = {"schema_version": "1.0", "screen_id": "dashboard", "asset_id": asset_id,
                   "contract_path": contract_path, "contract_checksum": contract_checksum, "contract_revision": 1,
                   "candidate": "#ff00ff", "raw_attempt_count": 1, "failure_code": "background_not_uniform",
                   "raw_checksum": None, "details": "details redacted"}
        failure_checksum = write_artifact(root, failure_path, json.dumps(failure).encode())
        value["outputs"].append(output("raw_generation_failure", failure_path, checksum=failure_checksum,
                                      screen_id="dashboard", asset_id=asset_id))
        next_prompt_path = f"assets/prompts/dashboard/{asset_id}.r2.md"
        next_prompt_checksum = write_artifact(root, next_prompt_path, f"retry prompt {asset_id}".encode())
        next_contract = json.loads(json.dumps(contract)); next_contract.update(revision=2, selected_color="#00ffff",
            prompt_path=next_prompt_path, prompt_checksum=next_prompt_checksum)
        for candidate in next_contract["candidates"]:
            candidate["decision"] = "selected" if candidate["color"] == "#00ffff" else "rejected"
        next_contract_path = f"assets/background-contracts/dashboard/{asset_id}.r2.json"
        next_checksum = write_artifact(root, next_contract_path, json.dumps(next_contract, sort_keys=True).encode())
        value["outputs"].append({"kind": "background_retry_authorization", "status": "approved",
            "schema_version": "1.0", "screen_id": "dashboard", "asset_id": asset_id, "mode": mode,
            "actor": "automation" if mode == "automatic" else "user", "additional_attempt_budget": 1,
            "consumed_count": 0, "prior_attempt_count": 1, "prior_contract_checksum": contract_checksum,
            "prior_contract_revision": 1, "failure_path": failure_path, "failure_checksum": failure_checksum,
            "next_candidate": "#00ffff", "next_contract_path": next_contract_path,
            "next_contract_checksum": next_checksum, "next_contract_revision": 2})
    path.write_text(json.dumps(value))
    return contract_checksum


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

    def test_public_cli_routes_missing_or_stale_background_contract_to_prompt_writer(self):
        for stale in (False, True):
            with self.subTest(stale=stale), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); completed_pipeline(root, through="asset_prompt")
                assets = json.loads(_manifest_path(root, "assets").read_text())
                next(item for item in assets["outputs"] if item["kind"] == "asset_prompt")["transparency_required"] = True
                write_manifest(root, assets)
                if stale:
                    add_transparent_contract(root, validation=None)
                    (root / ".pixsembly/assets/background-contracts/dashboard/orb.r1.json").write_text("drift")
                result = subprocess.run([sys.executable, str(STATE_PATH), "next", str(root)], check=True,
                                        capture_output=True, text=True)
                self.assertEqual(json.loads(result.stdout), {"action": "run_specialist", "skill": "writing-asset-prompts"})

    def test_public_cli_blocks_preparation_and_requests_interactive_retry_for_invalid_raw_background(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); completed_pipeline(root, through="asset_prompt")
            assets = json.loads(_manifest_path(root, "assets").read_text())
            next(item for item in assets["outputs"] if item["kind"] == "asset_prompt")["transparency_required"] = True
            write_manifest(root, assets)
            add_transparent_contract(root, validation="failed")
            result = subprocess.run([sys.executable, str(STATE_PATH), "next", str(root)], check=True,
                                    capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout), {"action": "request_background_retry_approval",
                         "stage": "assets", "asset_id": "orb"})

    def test_public_cli_automatic_retry_requires_an_explicit_unspent_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); completed_pipeline(root, through="asset_prompt")
            assets = json.loads(_manifest_path(root, "assets").read_text())
            next(item for item in assets["outputs"] if item["kind"] == "asset_prompt")["transparency_required"] = True
            write_manifest(root, assets)
            add_transparent_contract(root, validation="failed", mode="automatic", retry=True)
            result = subprocess.run([sys.executable, str(STATE_PATH), "automatic", str(root)], check=True,
                                    capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout), {"action": "run_specialist", "skill": "generating-image-assets"})

    def test_public_cli_rejects_arbitrary_raw_entry_without_checksum_bound_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); completed_pipeline(root, through="asset_prompt")
            raw_checksum = write_artifact(root, "assets/raw/dashboard/orb.png", b"raw")
            assets = json.loads(_manifest_path(root, "assets").read_text())
            next(item for item in assets["outputs"] if item["kind"] == "asset_prompt")["transparency_required"] = True
            assets["outputs"].append(output("asset_raw", "assets/raw/dashboard/orb.png", checksum=raw_checksum))
            write_manifest(root, assets)
            result = subprocess.run([sys.executable, str(STATE_PATH), "next", str(root)], check=True,
                                    capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout), {"action": "run_specialist", "skill": "writing-asset-prompts"})

    def test_contract_checksum_drift_stales_asset_and_all_later_manifests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); completed_pipeline(root, through="frontend_source")
            add_transparent_contract(root, validation="passed")
            write_manifest(root, manifest("verification", "completed"))
            (root / ".pixsembly/assets/background-contracts/dashboard/orb.r1.json").write_text("drift")
            self.state.next_action(root)
            assets = json.loads(_manifest_path(root, "assets").read_text())
            self.assertEqual(next(item for item in assets["outputs"] if item["kind"] == "background_contract")["status"], "stale")
            for stage in ("ui-ir", "frontend", "verification"):
                self.assertEqual(json.loads(_manifest_path(root, stage).read_text())["status"], "stale")

    def test_two_transparent_assets_with_current_contracts_route_deterministically_to_preparation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); completed_pipeline(root, through="asset_prompt")
            assets = json.loads(_manifest_path(root, "assets").read_text())
            next(item for item in assets["outputs"] if item["kind"] == "asset_prompt")["transparency_required"] = True
            write_manifest(root, assets)
            add_transparent_contract(root, asset_id="alpha", validation="passed")
            add_transparent_contract(root, asset_id="beta", validation="passed")
            action = self.state.next_action(root)
        self.assertEqual(action, {"action": "run_specialist", "skill": "preparing-transparent-assets"})

    def test_duplicate_current_contract_for_one_asset_routes_to_prompt_correction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); completed_pipeline(root, through="asset_prompt")
            assets = json.loads(_manifest_path(root, "assets").read_text())
            next(item for item in assets["outputs"] if item["kind"] == "asset_prompt")["transparency_required"] = True
            write_manifest(root, assets); add_transparent_contract(root)
            assets = json.loads(_manifest_path(root, "assets").read_text())
            assets["outputs"].append(dict(next(item for item in assets["outputs"] if item["kind"] == "background_contract")))
            write_manifest(root, assets)
            action = self.state.next_action(root)
        self.assertEqual(action, {"action": "run_specialist", "skill": "writing-asset-prompts"})

    def test_prompt_or_reference_drift_stales_bound_asset_chain_and_downstream(self):
        for relative in ("assets/prompts/dashboard/orb.r1.md", "assets/refs/dashboard/orb-crop.png"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); completed_pipeline(root, through="frontend_source")
                assets = json.loads(_manifest_path(root, "assets").read_text())
                next(item for item in assets["outputs"] if item["kind"] == "asset_prompt")["transparency_required"] = True
                write_manifest(root, assets); add_transparent_contract(root)
                (root / ".pixsembly" / relative).write_text("drift")
                action = self.state.next_action(root)
                self.assertEqual(action, {"action": "run_specialist", "skill": "writing-asset-prompts"})
                assets = json.loads(_manifest_path(root, "assets").read_text())
                self.assertTrue(all(item["status"] == "stale" for item in assets["outputs"]
                                    if item.get("kind") in {"background_contract", "asset_raw", "raw_asset", "prepared_asset"}))
                self.assertEqual(json.loads(_manifest_path(root, "frontend").read_text())["status"], "stale")

    def test_strict_retry_authority_rejects_extra_nonfinite_bad_path_and_symlink_evidence(self):
        mutations = ("extra", "nonfinite", "bad_path", "symlink")
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); completed_pipeline(root, through="asset_prompt")
                assets = json.loads(_manifest_path(root, "assets").read_text())
                next(item for item in assets["outputs"] if item["kind"] == "asset_prompt")["transparency_required"] = True
                write_manifest(root, assets); add_transparent_contract(root, validation=None, mode="automatic", retry=True)
                assets = json.loads(_manifest_path(root, "assets").read_text()); auth = next(
                    item for item in assets["outputs"] if item.get("kind") == "background_retry_authorization")
                if mutation == "extra": auth["extra"] = True
                elif mutation == "nonfinite": auth["additional_attempt_budget"] = float("inf")
                elif mutation == "bad_path": auth["next_contract_path"] = "assets/background-contracts/dashboard/../escape.json"
                else:
                    failure = root / ".pixsembly" / auth["failure_path"]; failure.unlink(); failure.symlink_to(root / ".pixsembly/assets/assets-plan.json")
                write_manifest(root, assets)
                action = self.state.next_action(root)
            self.assertEqual(action["action"], "invalid_state")
            self.assertEqual(action["stage"], "assets")

    def test_closed_background_contract_rejects_extra_nonfinite_bad_path_and_symlink(self):
        for mutation in ("extra", "nonfinite", "bad_path", "symlink"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); completed_pipeline(root,through="asset_prompt")
                assets=json.loads(_manifest_path(root,"assets").read_text()); next(x for x in assets["outputs"] if x["kind"]=="asset_prompt")["transparency_required"]=True; write_manifest(root,assets)
                add_transparent_contract(root,validation=None); assets=json.loads(_manifest_path(root,"assets").read_text())
                record=next(x for x in assets["outputs"] if x["kind"]=="background_contract"); path=root/".pixsembly"/record["path"]
                if mutation=="symlink": path.unlink(); path.symlink_to(root/".pixsembly/assets/assets-plan.json")
                else:
                    contract=json.loads(path.read_text())
                    if mutation=="extra": contract["extra"]=True
                    elif mutation=="nonfinite": contract["threshold_delta_e"]=float("inf")
                    else: contract["prompt_path"]="assets/prompts/dashboard/../escape.md"
                    path.write_text(json.dumps(contract)); record["checksum"]="sha256:"+hashlib.sha256(path.read_bytes()).hexdigest(); write_manifest(root,assets)
                self.assertEqual(self.state.next_action(root),{"action":"run_specialist","skill":"writing-asset-prompts"})

    def test_closed_raw_validation_rejects_extra_nonfinite_bad_path_and_symlink(self):
        for mutation in ("extra", "nonfinite", "bad_path", "symlink"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); completed_pipeline(root,through="asset_prompt")
                assets=json.loads(_manifest_path(root,"assets").read_text()); next(x for x in assets["outputs"] if x["kind"]=="asset_prompt")["transparency_required"]=True; write_manifest(root,assets)
                add_transparent_contract(root); assets=json.loads(_manifest_path(root,"assets").read_text()); raw=next(x for x in assets["outputs"] if x.get("asset_id")=="orb" and x["kind"]=="asset_raw")
                path=root/".pixsembly"/raw["metadata_path"]
                if mutation=="symlink": path.unlink(); path.symlink_to(root/".pixsembly/assets/assets-plan.json")
                else:
                    metadata=json.loads(path.read_text())
                    if mutation=="extra": metadata["background_validation"]["extra"]=True
                    elif mutation=="nonfinite": metadata["background_validation"]["measurements"]["border_coverage"]=float("inf")
                    else: metadata["output_path"]="assets/raw/dashboard/../escape.png"
                    path.write_text(json.dumps(metadata)); raw["metadata_checksum"]="sha256:"+hashlib.sha256(path.read_bytes()).hexdigest(); write_manifest(root,assets)
                action=self.state.next_action(root); self.assertEqual(action["action"],"invalid_state"); self.assertEqual(action["stage"],"assets")

    def test_raw_validation_requires_status_specific_complete_typed_measurements(self):
        mutations = {
            "empty": lambda m: m.clear(),
            "subset": lambda m: m.pop("foreground_pixels"),
            "extra": lambda m: m.update(extra=1),
            "ratio_high": lambda m: m.update(border_coverage=1.01),
            "delta_high": lambda m: m.update(maximum_border_delta_e=300.1),
            "count_bool": lambda m: m.update(disconnected_key_pixels=True),
            "count_negative": lambda m: m.update(foreground_pixels=-1),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); completed_pipeline(root,through="asset_prompt")
                assets=json.loads(_manifest_path(root,"assets").read_text()); next(x for x in assets["outputs"] if x["kind"]=="asset_prompt")["transparency_required"]=True; write_manifest(root,assets)
                add_transparent_contract(root); assets=json.loads(_manifest_path(root,"assets").read_text()); raw=next(x for x in assets["outputs"] if x.get("asset_id")=="orb" and x["kind"]=="asset_raw")
                path=root/".pixsembly"/raw["metadata_path"]; metadata=json.loads(path.read_text()); mutate(metadata["background_validation"]["measurements"])
                path.write_text(json.dumps(metadata)); raw["metadata_checksum"]="sha256:"+hashlib.sha256(path.read_bytes()).hexdigest(); write_manifest(root,assets)
                action=self.state.next_action(root); self.assertEqual(action["action"],"invalid_state")

    def test_orchestrator_contract_candidate_metrics_match_public_bounds(self):
        for field, value in (("minimum_delta_e", -1), ("edge_minimum_delta_e", 201),
                             ("minimum_required_delta_e", 201), ("dominant_minimum_delta_e", -0.1),
                             ("protected_minimum_delta_e", 200.1)):
            with self.subTest(field=field,value=value), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); completed_pipeline(root,through="asset_prompt")
                assets=json.loads(_manifest_path(root,"assets").read_text()); next(x for x in assets["outputs"] if x["kind"]=="asset_prompt")["transparency_required"]=True; write_manifest(root,assets)
                add_transparent_contract(root,validation=None); assets=json.loads(_manifest_path(root,"assets").read_text()); record=next(x for x in assets["outputs"] if x["kind"]=="background_contract")
                path=root/".pixsembly"/record["path"]; contract=json.loads(path.read_text()); contract["candidates"][0][field]=value
                path.write_text(json.dumps(contract)); record["checksum"]="sha256:"+hashlib.sha256(path.read_bytes()).hexdigest(); write_manifest(root,assets)
                self.assertEqual(self.state.next_action(root),{"action":"run_specialist","skill":"writing-asset-prompts"})

    def test_candidate_bound_mutation_corpus_has_four_consumer_parity(self):
        paths = [ROOT / "skills/writing-asset-prompts/scripts/asset_prompts.py",
                 ROOT / "skills/generating-image-assets/scripts/plan_contract.py",
                 ROOT / "skills/preparing-transparent-assets/scripts/prepare_image_asset.py"]
        modules=[]
        for index,path in enumerate(paths):
            sys.path.insert(0,str(path.parent))
            try:
                spec=importlib.util.spec_from_file_location(f"contract_parity_{index}",path); module=importlib.util.module_from_spec(spec)
                assert spec.loader is not None; spec.loader.exec_module(module); modules.append(module)
            finally: sys.path.pop(0)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); completed_pipeline(root,through="asset_prompt"); assets=json.loads(_manifest_path(root,"assets").read_text()); next(x for x in assets["outputs"] if x["kind"]=="asset_prompt")["transparency_required"]=True; write_manifest(root,assets)
            add_transparent_contract(root,validation=None); assets=json.loads(_manifest_path(root,"assets").read_text()); record=next(x for x in assets["outputs"] if x["kind"]=="background_contract"); baseline=json.loads((root/".pixsembly"/record["path"]).read_text())
        corpus=[("minimum_delta_e",-1),("minimum_delta_e",201),("edge_minimum_delta_e",-0.1),
                ("minimum_required_delta_e",200.1),("dominant_minimum_delta_e",-1),
                ("protected_minimum_delta_e",201)]
        for field,value in corpus:
            candidate=json.loads(json.dumps(baseline)); candidate["candidates"][0][field]=value
            outcomes=[self.state._strict_contract(candidate,"dashboard","orb")]
            for module in modules:
                try:
                    if module is modules[0]: module.validate_background_contract(candidate)
                    else: module.validate_background_contract(candidate,screen_id="dashboard",asset_id="orb")
                    outcomes.append(True)
                except (ValueError,RuntimeError): outcomes.append(False)
            with self.subTest(field=field,value=value): self.assertEqual(outcomes,[False,False,False,False])

    def test_real_high_cie76_producer_output_routes_key_color_absent_to_retry_approval(self):
        path=ROOT/"skills/generating-image-assets/scripts/background_validation.py"
        spec=importlib.util.spec_from_file_location("orchestrator_raw_validation_producer",path); producer=importlib.util.module_from_spec(spec)
        assert spec.loader is not None; spec.loader.exec_module(producer)
        produced=producer.validate_raw_background(Image.new("RGB",(8,8),"#00ff00"),{"selected_color":"#ff00ff","threshold_delta_e":18.0})
        self.assertEqual(produced["failure_code"],"key_color_absent")
        self.assertGreater(produced["measurements"]["minimum_border_delta_e"],200.0)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); completed_pipeline(root,through="asset_prompt"); assets=json.loads(_manifest_path(root,"assets").read_text()); next(x for x in assets["outputs"] if x["kind"]=="asset_prompt")["transparency_required"]=True; write_manifest(root,assets)
            add_transparent_contract(root,validation="failed"); assets=json.loads(_manifest_path(root,"assets").read_text()); raw=next(x for x in assets["outputs"] if x.get("asset_id")=="orb" and x["kind"]=="asset_raw"); metadata_path=root/".pixsembly"/raw["metadata_path"]
            metadata=json.loads(metadata_path.read_text()); validation=metadata["background_validation"]; validation.update(produced); validation.update(raw_checksum=raw["checksum"],prompt_checksum=metadata["prompt_checksum"],contract_checksum=metadata["background_contract_checksum"])
            metadata_path.write_text(json.dumps(metadata)); raw["metadata_checksum"]="sha256:"+hashlib.sha256(metadata_path.read_bytes()).hexdigest(); write_manifest(root,assets)
            action=self.state.next_action(root)
        self.assertEqual(action,{"action":"request_background_retry_approval","stage":"assets","asset_id":"orb"})

    def test_raw_border_delta_e_rejects_above_srgb_ceiling_and_nonfinite(self):
        for value in (300.0001,float("nan")):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); completed_pipeline(root,through="asset_prompt"); assets=json.loads(_manifest_path(root,"assets").read_text()); next(x for x in assets["outputs"] if x["kind"]=="asset_prompt")["transparency_required"]=True; write_manifest(root,assets)
                add_transparent_contract(root); assets=json.loads(_manifest_path(root,"assets").read_text()); raw=next(x for x in assets["outputs"] if x.get("asset_id")=="orb" and x["kind"]=="asset_raw"); path=root/".pixsembly"/raw["metadata_path"]; metadata=json.loads(path.read_text()); metadata["background_validation"]["measurements"]["maximum_border_delta_e"]=value
                path.write_text(json.dumps(metadata)); raw["metadata_checksum"]="sha256:"+hashlib.sha256(path.read_bytes()).hexdigest(); write_manifest(root,assets)
                self.assertEqual(self.state.next_action(root)["action"],"invalid_state")


if __name__ == "__main__":
    unittest.main()
