from __future__ import annotations

import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/workflow"


def load(name: str, relative: str):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def output(kind: str, path: str | None = None, **extra) -> dict:
    return {"kind": kind, "status": "completed", "path": path or f"{kind}.json", **extra}


def manifest(stage: str, outputs: list[dict], *, status: str = "completed", mode: str = "interactive", approval: bool = False) -> dict:
    return {
        "schema_version": "1.0", "stage": stage, "status": status, "mode": mode,
        "revision": 0, "inputs": [], "outputs": outputs,
        "approval": {"required": approval, "status": "pending" if approval else "not_required", "approved_by": "automation" if mode == "automatic" and not approval else None},
        "errors": [], "created_by": "test-end-to-end",
    }


def write_manifest(root: Path, value: dict) -> Path:
    path = root / ".pixsembly" / value["stage"] / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def approved(value: dict, actor: str = "user") -> dict:
    value["status"] = "completed"
    value["mode"] = "automatic" if actor == "automation" else "interactive"
    value["approval"] = {"required": True, "status": "approved", "approved_by": actor}
    return value


def completed_through_frontend(root: Path, mode: str = "interactive") -> None:
    actor = "automation" if mode == "automatic" else "user"
    write_manifest(root, approved(manifest("design", [output("design_prompt"), output("ui_mockup")], approval=True), actor))
    write_manifest(root, approved(manifest("assets", [output("asset_plan"), output("asset_prompt"), output("raw_asset"), output("prepared_asset")], approval=True), actor))
    write_manifest(root, manifest("ui-ir", [output("ui_ir"), output("ui_ir_validation")], mode=mode))
    write_manifest(root, manifest("frontend", [output("frontend_source")], mode=mode))


class EndToEndWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = load("e2e_state", "skills/using-pixsembly/scripts/pixsembly_state.py")
        cls.contracts = load("e2e_contracts", "scripts/pixsembly_contracts.py")
        cls.assets = load("e2e_assets", "skills/generating-image-assets/scripts/generate_assets.py")
        cls.compare = load("e2e_compare", "skills/verifying-visual-fidelity/scripts/compare_mockup.py")
        cls.fake_provider = load("e2e_fake_provider", "tests/fakes/fake_image_provider.py")

    def test_interactive_run_pauses_at_both_approval_gates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design = manifest("design", [output("design_prompt"), output("ui_mockup")], status="awaiting_approval", approval=True)
            write_manifest(root, design)
            self.assertEqual(self.state.next_action(root)["action"], "request_mockup_approval")
            self.state.approve_stage(root, "design", "user")
            self.assertEqual(self.state.next_action(root)["skill"], "planning-image-assets")
            assets = manifest("assets", [output("asset_plan")], status="awaiting_approval", approval=True)
            write_manifest(root, assets)
            self.assertEqual(self.state.next_action(root)["action"], "request_asset_plan_approval")
            self.state.approve_stage(root, "assets", "user")
            self.assertEqual(self.state.next_action(root)["skill"], "writing-asset-prompts")

    def test_automatic_run_records_both_approvals_and_reaches_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for stage, outputs in (("design", [output("design_prompt"), output("ui_mockup")]), ("assets", [output("asset_plan")])):
                write_manifest(root, manifest(stage, outputs, status="awaiting_approval", approval=True))
                result = self.state._automatic(root)
                self.assertEqual(result["approved_by"], "automation")
                value = json.loads((root / ".pixsembly" / stage / "manifest.json").read_text())
                self.assertEqual(value["approval"]["approved_by"], "automation")
                if stage == "design":
                    continue
            completed_through_frontend(root, mode="automatic")
            self.assertEqual(self.state.next_action(root), {"action": "run_specialist", "skill": "verifying-visual-fidelity"})

    def test_interrupted_raw_generation_resumes_only_missing_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / ".pixsembly/assets/raw/home/hero-orb.png"
            raw.parent.mkdir(parents=True)
            shutil.copyfile(FIXTURES / "mockup.png", raw)
            plan = {"screens": [{"id": "home", "assets": [{"id": "hero-orb"}, {"id": "hero-backdrop"}]}]}
            manifest_value = {"outputs": [output(
                "raw_asset", "assets/raw/home/hero-orb.png", screen_id="home", asset_id="hero-orb",
                checksum=self.assets.checksum(raw),
            )]}
            missing = self.assets.missing_asset_ids(root, plan, manifest_value)
            self.assertEqual(missing, [("home", "hero-backdrop")])
            provider = self.fake_provider.FakeImageProvider(FIXTURES / "mockup.png")
            for _, asset_id in missing:
                provider.generate(asset_id)
            self.assertEqual(provider.calls, ["hero-backdrop"])

    def test_changed_mockup_checksum_marks_every_downstream_stage_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            completed_through_frontend(root)
            write_manifest(root, manifest("verification", [output("visual_report")]))
            mockup = root / ".pixsembly/design/mockups/home/1.png"
            mockup.parent.mkdir(parents=True)
            shutil.copyfile(FIXTURES / "mockup.png", mockup)
            before = self.contracts.sha256_file(mockup)
            Image.new("RGB", (80, 60), "black").save(mockup)
            self.assertNotEqual(self.contracts.sha256_file(mockup), before)
            changed = self.contracts.invalidate_downstream(root, "design")
            self.assertEqual(len(changed), 4)
            for stage in ("assets", "ui-ir", "frontend", "verification"):
                value = json.loads((root / ".pixsembly" / stage / "manifest.json").read_text())
                self.assertEqual(value["status"], "stale")
                self.assertEqual(value["revision"], 1)

    def test_confirmed_user_mockup_enters_at_asset_planning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            requirement = json.loads((FIXTURES / "requirement.json").read_text())
            candidates = json.loads((FIXTURES / "candidates.json").read_text())
            self.assertEqual(requirement["screens"][0]["id"], "home")
            self.assertEqual(candidates["screen_id"], "home")
            design = approved(manifest("design", [output("ui_mockup", "design/mockups/home/imported.png")], approval=True))
            write_manifest(root, design)
            self.assertEqual(self.state.next_action(root), {"action": "run_specialist", "skill": "planning-image-assets"})

    def test_prepared_asset_and_valid_ui_ir_enter_at_frontend_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ir = json.loads((FIXTURES / "ui-ir.json").read_text())
            self.assertEqual(ir["screen"]["id"], "home")
            write_manifest(root, approved(manifest("design", [output("ui_mockup")], approval=True)))
            write_manifest(root, approved(manifest("assets", [output("prepared_asset")], approval=True)))
            write_manifest(root, manifest("ui-ir", [output("ui_ir"), output("ui_ir_validation")]))
            self.assertEqual(self.state.next_action(root), {"action": "run_specialist", "skill": "generating-frontend"})

    def test_visual_verification_passes_match_and_returns_shift_corrections(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference = FIXTURES / "mockup.png"
            previous = Path.cwd()
            os.chdir(root)
            try:
                matching = self.compare.compare(reference, reference, root / ".pixsembly/verification/runs/match")
                shifted = self.compare.compare(reference, ROOT / "tests/fixtures/visual/shifted.png", root / ".pixsembly/verification/runs/shift")
            finally:
                os.chdir(previous)
            self.assertEqual(matching["score"], 1.0)
            self.assertEqual(matching["differences"], [])
            corrections = json.loads(Path(shifted["artifacts"]["corrections"]).read_text())
            self.assertLess(shifted["score"], 1.0)
            self.assertTrue(corrections["styles"])


if __name__ == "__main__":
    unittest.main()
