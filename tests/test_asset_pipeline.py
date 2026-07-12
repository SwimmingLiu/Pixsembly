from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
import subprocess
import threading
import io
import struct
import zlib
from pathlib import Path
from unittest import mock

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "skills/planning-image-assets/scripts/asset_plan.py"
PROMPT_MODULE_PATH = ROOT / "skills/writing-asset-prompts/scripts/asset_prompts.py"
BACKGROUND_MODULE_PATH = ROOT / "skills/writing-asset-prompts/scripts/background_contract.py"
GENERATION_MODULE_PATH = ROOT / "skills/generating-image-assets/scripts/generate_assets.py"
RAW_VALIDATION_MODULE_PATH = ROOT / "skills/generating-image-assets/scripts/background_validation.py"
GENERATOR_PLAN_CONTRACT_PATH = ROOT / "skills/generating-image-assets/scripts/plan_contract.py"
PREPARATION_MODULE_PATH = ROOT / "skills/preparing-transparent-assets/scripts/prepare_image_asset.py"
ASSET_FIXTURES = ROOT / "tests/fixtures/assets"


def load_module():
    spec = importlib.util.spec_from_file_location("planning_image_assets_asset_plan", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class AssetPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.asset_plan = load_module()

    def init_project(self, root: Path) -> Path:
        source = root / "dashboard.png"
        Image.new("RGB", (120, 90), "#345678").save(source)
        self.assertEqual(self.asset_plan.cli_main([
            "init", "--project-root", str(root), "--project-name", "acme",
            "--screen", f"dashboard={source}",
        ]), 0)
        return source

    def candidates(self, root: Path) -> Path:
        path = root / "candidates.json"
        path.write_text(json.dumps({
            "screen_id": "dashboard",
            "assets": [
                {"id": "sidebar-background", "label": "Sidebar", "category": "ordinary_ui", "rationale": "AI suggested it."},
                {"id": "stat-card-shell", "label": "Card", "category": "ordinary_ui", "rationale": "AI suggested it."},
                {"id": "acme-logo", "label": "Logo", "category": "logo", "rationale": "Brand mark.", "source_bbox": {"x": 5, "y": 6, "width": 20, "height": 15}},
                {"id": "glass-hero", "label": "Glass hero", "category": "complex_visual", "rationale": "Complex translucent object.", "source_bbox": {"x": 30, "y": 10, "width": 40, "height": 50}},
                {"id": "analytics-chart", "label": "Chart", "category": "complex_visual", "rationale": "AI suggested it."},
            ],
        }), encoding="utf-8")
        return path

    def test_user_include_and_exclude_override_ai_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.init_project(root)
            candidates = self.candidates(root)
            self.assertEqual(self.asset_plan.cli_main([
                "propose", "--project-root", str(root), "--candidates", str(candidates),
                "--include", "acme-logo", "--exclude", "analytics-chart",
            ]), 0)
            plan = json.loads((root / ".pixsembly/assets/assets-plan.json").read_text())
            self.assertEqual(set(plan), {"schema_version", "stage", "status", "review_round", "project_name", "screens"})
            by_id = {asset["id"]: asset for asset in plan["screens"][0]["assets"]}
            self.assertEqual(set(by_id), {"acme-logo", "glass-hero"})
            self.assertEqual(by_id["acme-logo"]["directive"], "user_required")
            decisions = {item["id"]: item for item in plan["screens"][0]["candidate_decisions"]}
            self.assertEqual(decisions["analytics-chart"]["decision"], "excluded_by_user")
            self.assertEqual(decisions["sidebar-background"]["decision"], "excluded_ordinary_ui")

    def test_planner_carries_transparency_intent_and_material_risks_and_publishes_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.init_project(root)
            candidates = json.loads(self.candidates(root).read_text())
            candidates["assets"][2].update(needs_transparency=True, material_risks=["glow"])
            path = root / "candidates.json"; path.write_text(json.dumps(candidates))
            self.assertEqual(self.asset_plan.cli_main(["propose", "--project-root", str(root), "--candidates", str(path), "--include", "acme-logo"]), 0)
            self.assertEqual(self.asset_plan.cli_main(["review", "--project-root", str(root), "--confirm", "acme-logo"]), 0)
            plan = json.loads((root / ".pixsembly/assets/assets-plan.json").read_text())
            asset = next(item for item in plan["screens"][0]["assets"] if item["id"] == "acme-logo")
            self.assertEqual(asset["material_risks"], ["glow"])
            self.assertTrue(asset["needs_transparency"])
            manifest = json.loads((root / ".pixsembly/assets/manifest.json").read_text())
            self.assertEqual(manifest["status"], "awaiting_approval")
            self.assertEqual(manifest["approval"]["status"], "pending")
            self.assertEqual(manifest["outputs"][0]["checksum"], self.asset_plan.sha256_file(root / ".pixsembly/assets/assets-plan.json"))

    def test_import_alias_preserves_explicit_directives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.init_project(root)
            self.assertEqual(self.asset_plan.cli_main([
                "import", "--project-root", str(root), "--candidates", str(self.candidates(root)),
                "--include", "acme-logo", "--exclude", "analytics-chart",
            ]), 0)

    def test_directive_only_exclude_is_preserved_as_non_asset_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.init_project(root)
            self.assertEqual(self.asset_plan.cli_main([
                "propose", "--project-root", str(root), "--candidates", str(self.candidates(root)),
                "--exclude", "legal-watermark",
            ]), 0)
            plan = json.loads((root / ".pixsembly/assets/assets-plan.json").read_text())
            screen = plan["screens"][0]
            self.assertNotIn("legal-watermark", {asset["id"] for asset in screen["assets"]})
            decision = next(item for item in screen["candidate_decisions"] if item["id"] == "legal-watermark")
            self.assertEqual(decision["decision"], "excluded_by_user")
            self.assertEqual(decision["directive"], "user_forbidden")
            self.assertEqual(decision["history"][0]["action"], "excluded_by_user")

    def test_crop_refs_only_crops_confirmed_assets_and_is_not_final_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.init_project(root)
            self.assertEqual(self.asset_plan.cli_main([
                "propose", "--project-root", str(root), "--candidates", str(self.candidates(root)),
                "--include", "acme-logo", "--exclude", "analytics-chart",
            ]), 0)
            self.assertEqual(self.asset_plan.cli_main(["crop-refs", "--project-root", str(root)]), 0)
            self.assertFalse((root / ".pixsembly/assets/refs/dashboard/acme-logo-crop.png").exists())
            self.assertEqual(self.asset_plan.cli_main([
                "review", "--project-root", str(root), "--confirm", "acme-logo",
            ]), 0)
            self.assertEqual(self.asset_plan.cli_main(["crop-refs", "--project-root", str(root)]), 0)
            crop = root / ".pixsembly/assets/refs/dashboard/acme-logo-crop.png"
            self.assertTrue(crop.exists())
            plan = json.loads((root / ".pixsembly/assets/assets-plan.json").read_text())
            asset = next(a for a in plan["screens"][0]["assets"] if a["id"] == "acme-logo")
            self.assertNotEqual(asset["reference_crop"], asset["storage"]["final_path"])

    def test_crop_refs_rejects_changed_source_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.init_project(root)
            self.assertEqual(self.asset_plan.cli_main([
                "propose", "--project-root", str(root), "--candidates", str(self.candidates(root)),
                "--include", "acme-logo", "--exclude", "analytics-chart",
            ]), 0)
            self.assertEqual(self.asset_plan.cli_main(["review", "--project-root", str(root), "--confirm", "acme-logo"]), 0)
            Image.new("RGB", (120, 90), "#ffffff").save(source)
            self.assertEqual(self.asset_plan.cli_main(["crop-refs", "--project-root", str(root)]), 1)
            self.assertFalse((root / ".pixsembly/assets/refs/dashboard/acme-logo-crop.png").exists())

    def test_crop_refs_rejects_symlink_destination_escape_before_write(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside_tmp:
            root = Path(tmp)
            outside = Path(outside_tmp)
            self.init_project(root)
            self.assertEqual(self.asset_plan.cli_main([
                "propose", "--project-root", str(root), "--candidates", str(self.candidates(root)),
                "--include", "acme-logo", "--exclude", "analytics-chart",
            ]), 0)
            self.assertEqual(self.asset_plan.cli_main(["review", "--project-root", str(root), "--confirm", "acme-logo"]), 0)
            refs = root / ".pixsembly/assets/refs"
            refs.rmdir()
            refs.symlink_to(outside, target_is_directory=True)
            self.assertEqual(self.asset_plan.cli_main(["crop-refs", "--project-root", str(root)]), 1)
            self.assertFalse((outside / "dashboard/acme-logo-crop.png").exists())

    def test_crop_refs_batch_preflight_writes_nothing_when_later_destination_is_unsafe(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside_tmp:
            root = Path(tmp)
            outside = Path(outside_tmp)
            safe_source = root / "safe.png"
            unsafe_source = root / "unsafe.png"
            Image.new("RGB", (40, 40), "#123456").save(safe_source)
            Image.new("RGB", (40, 40), "#654321").save(unsafe_source)
            self.assertEqual(self.asset_plan.cli_main([
                "init", "--project-root", str(root), "--project-name", "batch",
                "--screen", f"safe={safe_source}", "--screen", f"unsafe={unsafe_source}",
            ]), 0)
            for screen_id in ("safe", "unsafe"):
                candidates = root / f"{screen_id}-candidates.json"
                candidates.write_text(json.dumps({
                    "screen_id": screen_id,
                    "assets": [{
                        "id": f"{screen_id}-art", "label": f"{screen_id} art",
                        "category": "complex_visual", "rationale": "Complex visual.",
                        "source_bbox": {"x": 1, "y": 1, "width": 10, "height": 10},
                    }],
                }), encoding="utf-8")
                self.assertEqual(self.asset_plan.cli_main([
                    "propose", "--project-root", str(root), "--candidates", str(candidates),
                ]), 0)
                self.assertEqual(self.asset_plan.cli_main([
                    "review", "--project-root", str(root), "--confirm", f"{screen_id}-art",
                ]), 0)
            refs = root / ".pixsembly/assets/refs"
            (refs / "unsafe").symlink_to(outside, target_is_directory=True)

            self.assertEqual(self.asset_plan.cli_main(["crop-refs", "--project-root", str(root)]), 1)

            self.assertFalse((refs / "safe").exists())
            self.assertFalse((refs / "safe/safe-art-crop.png").exists())
            self.assertFalse((outside / "unsafe-art-crop.png").exists())

    def test_validate_plan_rejects_extra_top_level_and_nested_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.init_project(root)
            plan = json.loads((root / ".pixsembly/assets/assets-plan.json").read_text())
            plan["unexpected"] = True
            with self.assertRaises(self.asset_plan.PixsemblyError):
                self.asset_plan.validate_plan(plan)
            del plan["unexpected"]
            plan["screens"][0]["unexpected"] = True
            with self.assertRaises(self.asset_plan.PixsemblyError):
                self.asset_plan.validate_plan(plan)

    def test_validate_plan_rejects_wrong_public_types_and_malformed_nested_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.init_project(root)
            path = root / ".pixsembly/assets/assets-plan.json"
            original = json.loads(path.read_text())
            mutations = [
                lambda plan: plan.update(review_round=True),
                lambda plan: plan.update(status=3),
                lambda plan: plan["screens"][0].update(width="120"),
                lambda plan: plan["screens"][0].update(candidate_decisions={}),
            ]
            for mutate in mutations:
                plan = json.loads(json.dumps(original))
                mutate(plan)
                with self.subTest(plan=plan):
                    with self.assertRaises(self.asset_plan.PixsemblyError):
                        self.asset_plan.validate_plan(plan)

    def test_validate_plan_rejects_extra_bbox_fields_and_duplicate_screens(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.init_project(root)
            self.assertEqual(self.asset_plan.cli_main([
                "propose", "--project-root", str(root), "--candidates", str(self.candidates(root)),
                "--include", "acme-logo",
            ]), 0)
            path = root / ".pixsembly/assets/assets-plan.json"
            plan = json.loads(path.read_text())
            plan["screens"][0]["assets"][0]["source_bbox"]["unexpected"] = True
            with self.assertRaises(self.asset_plan.PixsemblyError):
                self.asset_plan.validate_plan(plan)
            plan = json.loads(path.read_text())
            plan["screens"].append(json.loads(json.dumps(plan["screens"][0])))
            with self.assertRaises(self.asset_plan.PixsemblyError):
                self.asset_plan.validate_plan(plan)

    def test_rejects_unsafe_internal_and_export_paths(self):
        module = self.asset_plan
        with self.assertRaises(module.PixsemblyError):
            module.validate_internal_asset_path("../escape.png", field_name="reference_crop", expected_prefix=("assets", "refs", "dashboard"))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(module.PixsemblyError):
                module.validate_export_path("../escape.png", project_root=Path(tmp))

    def test_planning_module_excludes_generation_responsibilities(self):
        text = MODULE_PATH.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "provider", "render_prompt", "postprocess", "generate_image"):
            self.assertNotIn(forbidden, text)
        help_text = self.asset_plan.build_parser().format_help()
        for command in ("propose", "import", "review", "crop-refs"):
            self.assertIn(command, help_text)
            self.assertNotIn("generate", help_text)


class AssetPromptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        background_spec = importlib.util.spec_from_file_location("background_contract", BACKGROUND_MODULE_PATH)
        background_module = importlib.util.module_from_spec(background_spec)
        assert background_spec.loader is not None
        sys.modules[background_spec.name] = background_module
        background_spec.loader.exec_module(background_module)
        cls.background = background_module
        spec = importlib.util.spec_from_file_location("writing_asset_prompts", PROMPT_MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        cls.prompts = module
        cls.asset_plan = load_module()

    def write_workspace(self, root: Path, *, approved: bool = True) -> tuple[Path, Path]:
        assets = root / ".pixsembly/assets"
        refs = assets / "refs/dashboard"
        refs.mkdir(parents=True)
        for asset_id in ("glass-orb", "hero-backdrop", "pending-art", "rejected-art"):
            Image.new("RGB", (8, 8), "#345678").save(refs / f"{asset_id}-crop.png")
        def asset(asset_id: str, status: str, category: str, label: str) -> dict:
            return {
                "id": asset_id, "label": label, "category": category, "status": status,
                "directive": "ai_candidate", "rationale": f"Render {label}.",
                "storage": {"final_path": f"assets/generated/dashboard/{asset_id}.png"},
                "reference_crop": f"assets/refs/dashboard/{asset_id}-crop.png",
                "history": [{"round": 1, "action": status, "note": "review"}],
            }
        plan = {
            "schema_version": "1.0", "stage": "assets", "status": "awaiting_approval",
            "review_round": 1, "project_name": "acme", "screens": [{
                "id": "dashboard", "source_image": str(root / "dashboard.png"),
                "width": 1200, "height": 800, "checksum": "sha256:" + "a" * 64,
                "candidate_decisions": [], "assets": [
                    asset("glass-orb", "confirmed", "complex_visual", "Glass orb with opaque white highlights and white etched stars"),
                    asset("hero-backdrop", "confirmed", "full_bleed", "Edge-to-edge hero backdrop"),
                    asset("pending-art", "proposed", "illustration", "Pending art"),
                    asset("rejected-art", "rejected", "illustration", "Rejected art"),
                ],
            }],
        }
        manifest = {
            "schema_version": "1.0", "stage": "assets", "status": "awaiting_approval",
            "mode": "interactive", "revision": 3, "inputs": [], "outputs": [],
            "approval": {"required": True, "status": "approved" if approved else "pending", "approved_by": "user" if approved else None},
            "errors": [], "created_by": "test",
        }
        plan_path = assets / "assets-plan.json"
        manifest_path = assets / "manifest.json"
        plan_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return plan_path, manifest_path

    def test_background_contract_schema_is_closed_and_requires_checksum_bindings(self):
        schema = json.loads((ROOT / "schemas/background-contract.schema.json").read_text())
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertFalse(schema["properties"]["candidates"]["items"]["additionalProperties"])
        self.assertEqual(schema["properties"]["reference_checksum"]["pattern"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(schema["properties"]["prompt_checksum"]["pattern"], r"^sha256:[0-9a-f]{64}$")

    def test_key_color_selection_is_deterministic_excludes_white_and_avoids_crop_colors(self):
        image = Image.open(ASSET_FIXTURES / "key-color-selection.png").convert("RGB")
        first = self.background.select_key_color(image, ["reflection"])
        second = self.background.select_key_color(image, ["reflection"])
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "selected")
        self.assertNotEqual(first["selected_color"], "#00ff00")
        colors = [item["color"] for item in first["candidates"]]
        self.assertNotIn("#ffffff", colors)
        self.assertEqual(colors, [item["color"] for item in second["candidates"]])
        self.assertEqual([item["score"] for item in first["candidates"]], sorted((item["score"] for item in first["candidates"]), reverse=True))
        green = next(item for item in first["candidates"] if item["color"] == "#00ff00")
        self.assertEqual(green["decision"], "rejected")
        self.assertGreater(green["conflict_ratio"], 0)

    def test_key_color_selection_returns_terminal_failure_when_all_candidates_conflict(self):
        image = Image.new("RGB", (6, 1))
        image.putdata([(0, 255, 0), (255, 0, 255), (0, 255, 255), (0, 0, 255), (255, 0, 0), (255, 255, 0)])
        result = self.background.select_key_color(image, [])
        self.assertEqual(result["status"], "no_safe_key_color")
        self.assertNotIn("selected_color", result)
        self.assertTrue(all(item["decision"] == "rejected" for item in result["candidates"]))

    def test_public_key_color_choice_selects_only_measured_safe_candidate(self):
        selection = self.background.select_key_color(Image.new("RGB", (8, 8), "#123456"), [])
        chosen = self.prompts.apply_key_color_choice(selection, "#ff00ff")
        self.assertEqual(chosen["selected_color"], "#ff00ff")
        self.assertEqual([item["color"] for item in chosen["candidates"] if item["decision"] == "selected"], ["#ff00ff"])
        unsafe = self.background.select_key_color(Image.new("RGB", (8, 8), "#ff00ff"), [])
        with self.assertRaises(self.prompts.AssetPromptError):
            self.prompts.apply_key_color_choice(unsafe, "#ff00ff")

    def test_write_prompts_publishes_checksum_bound_immutable_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, manifest_path = self.write_workspace(root)
            crop = root / ".pixsembly/assets/refs/dashboard/glass-orb-crop.png"
            Image.open(ASSET_FIXTURES / "key-color-selection.png").save(crop)

            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)

            contract_path = root / ".pixsembly/assets/background-contracts/dashboard/glass-orb.r1.json"
            contract = json.loads(contract_path.read_text())
            prompt_path = root / ".pixsembly/assets/prompts/dashboard/glass-orb.r1.md"
            self.assertEqual(contract["reference_checksum"], "sha256:" + __import__("hashlib").sha256(crop.read_bytes()).hexdigest())
            self.assertEqual(contract["prompt_checksum"], "sha256:" + __import__("hashlib").sha256(prompt_path.read_bytes()).hexdigest())
            self.assertIn(contract["selected_color"], prompt_path.read_text())
            outputs = json.loads(manifest_path.read_text())["outputs"]
            record = next(item for item in outputs if item["kind"] == "background_contract")
            self.assertEqual(record["path"], "assets/background-contracts/dashboard/glass-orb.r1.json")
            self.assertEqual(record["checksum"], "sha256:" + __import__("hashlib").sha256(contract_path.read_bytes()).hexdigest())
            before_contract = contract_path.read_bytes()
            contract_path.write_text("{}\n")
            before_manifest = manifest_path.read_bytes()
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)
            self.assertEqual(contract_path.read_text(), "{}\n")
            self.assertEqual(manifest_path.read_bytes(), before_manifest)
            self.assertNotEqual(before_contract, contract_path.read_bytes())

    def test_risk_changes_hard_eligibility_instead_of_only_candidate_scores(self):
        image = Image.new("RGB", (8, 8), "#408080")
        baseline = self.background.select_key_color(image, [])
        guarded = self.background.select_key_color(image, ["uncertain_segmentation"])
        self.assertEqual(baseline["status"], "selected")
        self.assertEqual(guarded["status"], "no_safe_key_color")
        self.assertNotEqual(
            [item["minimum_required_delta_e"] for item in baseline["candidates"]],
            [item["minimum_required_delta_e"] for item in guarded["candidates"]],
        )

    def test_contract_semantics_reject_duplicate_palette_and_mismatched_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.write_workspace(root)
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)
            contract = json.loads((root / ".pixsembly/assets/background-contracts/dashboard/glass-orb.r1.json").read_text())
            self.prompts.validate_background_contract(contract)
            duplicate = json.loads(json.dumps(contract)); duplicate["candidates"][1]["color"] = duplicate["candidates"][0]["color"]
            mismatch = json.loads(json.dumps(contract)); mismatch["selected_color"] = next(c for c in self.background.PALETTE if c != contract["selected_color"])
            arbitrary = json.loads(json.dumps(contract)); arbitrary["selected_color"] = "#123456"
            malformed = json.loads(json.dumps(contract)); malformed["candidates"][0]["minimum_delta_e"] = "far"
            for invalid in (duplicate, mismatch, arbitrary, malformed, {**contract, "unexpected": True}):
                with self.assertRaises(self.prompts.AssetPromptError):
                    self.prompts.validate_background_contract(invalid)

    def test_background_contract_manifest_record_replaces_stale_record_on_identical_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); _, manifest_path = self.write_workspace(root)
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)
            manifest = json.loads(manifest_path.read_text())
            record = next(item for item in manifest["outputs"] if item["kind"] == "background_contract")
            record["checksum"] = "sha256:" + "0" * 64
            manifest_path.write_text(json.dumps(manifest) + "\n")
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)
            outputs = json.loads(manifest_path.read_text())["outputs"]
            records = [item for item in outputs if item["kind"] == "background_contract"]
            self.assertEqual(len(records), 1)
            contract = root / ".pixsembly/assets/background-contracts/dashboard/glass-orb.r1.json"
            self.assertEqual(records[0]["checksum"], "sha256:" + __import__("hashlib").sha256(contract.read_bytes()).hexdigest())

    def test_destination_race_does_not_clobber_or_rollback_owner_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); _, manifest_path = self.write_workspace(root); before = manifest_path.read_bytes()
            original = self.prompts.promote_artifact; raced = False
            def race(staged, destination, transaction_fd, context):
                nonlocal raced
                if not raced:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_text("owner\n")
                    raced = True
                return original(staged, destination, transaction_fd, context)
            with mock.patch.object(self.prompts, "promote_artifact", side_effect=race):
                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)
            self.assertEqual((root / ".pixsembly/assets/prompts/dashboard/glass-orb.r1.md").read_text(), "owner\n")
            self.assertEqual(manifest_path.read_bytes(), before)

    def test_symlinked_plan_manifest_and_crop_are_rejected_without_writes(self):
        for leaf in ("assets-plan.json", "manifest.json", "refs/dashboard/glass-orb-crop.png"):
            with self.subTest(leaf=leaf), tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
                root = Path(tmp); self.write_workspace(root); target = root / ".pixsembly/assets" / leaf
                external = Path(outside) / "owned"; external.write_bytes(target.read_bytes())
                target.unlink(); target.symlink_to(external)
                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)
                self.assertFalse((root / ".pixsembly/assets/prompts").exists())

    def test_pixsembly_ancestor_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp); external = Path(outside); self.write_workspace(external)
            (root / ".pixsembly").symlink_to(external / ".pixsembly", target_is_directory=True)
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)
            self.assertFalse((external / ".pixsembly/assets/prompts").exists())

    def test_failed_validation_closes_descriptors_and_clears_publication_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.write_workspace(root, approved=False)
            before = len(list(Path("/dev/fd").iterdir()))
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)
            after = len(list(Path("/dev/fd").iterdir()))
            self.assertEqual(after, before)
            self.assertFalse(hasattr(self.prompts, "_PUBLICATION_DIR_FDS"))

    def test_pixsembly_ancestor_swap_publishes_only_to_opened_inode(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp); self.write_workspace(root); external = Path(outside); swapped = False
            original = self.prompts._confined_regular_bytes
            def swap_after_open(*args, **kwargs):
                nonlocal swapped
                result = original(*args, **kwargs)
                if not swapped:
                    (root / ".pixsembly").rename(root / ".pixsembly-opened")
                    (root / ".pixsembly").symlink_to(external, target_is_directory=True)
                    swapped = True
                return result
            with mock.patch.object(self.prompts, "_confined_regular_bytes", side_effect=swap_after_open):
                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)
            self.assertEqual(list(external.rglob("*")), [])
            self.assertTrue((root / ".pixsembly-opened/assets/prompts/dashboard/glass-orb.r1.md").exists())

    def test_schema_selected_color_is_exact_palette_enum(self):
        schema = json.loads((ROOT / "schemas/background-contract.schema.json").read_text())
        self.assertEqual(set(schema["properties"]["selected_color"]["enum"]), set(self.background.PALETTE))

    def test_all_post_open_failures_close_descriptors_and_clear_state(self):
        failures = (
            mock.patch.object(self.prompts, "select_key_color", return_value={"status": "no_safe_key_color", "candidates": []}),
            mock.patch.object(self.prompts, "validate_background_contract", side_effect=self.prompts.AssetPromptError("schema")),
            mock.patch.object(self.prompts.os, "mkdir", side_effect=OSError("mkdir")),
        )
        for failure in failures:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp); self.write_workspace(root); before = len(list(Path("/dev/fd").iterdir()))
                with failure:
                    self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)
                self.assertEqual(len(list(Path("/dev/fd").iterdir())), before)
                self.assertFalse(hasattr(self.prompts, "_PUBLICATION_DIR_FDS"))

    def test_staging_directory_is_on_opened_assets_filesystem(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.write_workspace(root); observed = []
            original = self.prompts.promote_artifact
            def inspect(staged_name, destination, transaction_fd, context):
                observed.append((os.fstat(transaction_fd).st_dev, os.stat(root / ".pixsembly/assets").st_dev))
                return original(staged_name, destination, transaction_fd, context)
            with mock.patch.object(self.prompts, "promote_artifact", side_effect=inspect):
                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)
            self.assertTrue(observed); self.assertTrue(all(left == right for left, right in observed))

    def test_overlapping_workspaces_do_not_cross_close_publication_descriptors(self):
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            roots = [Path(one), Path(two)]; [self.write_workspace(root) for root in roots]
            barrier = threading.Barrier(2); original = self.prompts.promote_artifact; results = []
            def overlap(staged, destination, transaction_fd, context):
                barrier.wait(timeout=5)
                return original(staged, destination, transaction_fd, context)
            def run(root): results.append(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]))
            with mock.patch.object(self.prompts, "promote_artifact", side_effect=overlap):
                threads = [threading.Thread(target=run, args=(root,)) for root in roots]
                [thread.start() for thread in threads]; [thread.join() for thread in threads]
            self.assertEqual(results, [0, 0])
            self.assertTrue(all((root / ".pixsembly/assets/prompts/dashboard/glass-orb.r1.md").exists() for root in roots))

    def test_transaction_open_failure_removes_created_directory_without_fd_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.write_workspace(root); before = len(list(Path("/dev/fd").iterdir())); original = self.prompts.os.open
            def fail_transaction(path, flags, *args, **kwargs):
                if isinstance(path, str) and path.startswith(".asset-prompts-txn-"):
                    raise OSError("transaction open")
                return original(path, flags, *args, **kwargs)
            with mock.patch.object(self.prompts.os, "open", side_effect=fail_transaction):
                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)
            self.assertEqual(len(list(Path("/dev/fd").iterdir())), before)
            self.assertEqual(list((root / ".pixsembly/assets").glob(".asset-prompts-txn-*")), [])
            self.assertFalse((root / ".pixsembly/assets/prompts").exists())

    def test_real_draft_202012_validator_accepts_produced_and_rejects_negatives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.write_workspace(root)
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)
            valid_path = root / ".pixsembly/assets/background-contracts/dashboard/glass-orb.r1.json"
            valid = json.loads(valid_path.read_text()); schema = ROOT / "schemas/background-contract.schema.json"
            self.assertEqual(subprocess.run(["check-jsonschema", "--schemafile", str(schema), str(valid_path)], capture_output=True).returncode, 0)
            mutations = [
                lambda v: v["candidates"].__setitem__(1, {**v["candidates"][1], "color": v["candidates"][0]["color"]}),
                lambda v: v.update(selected_color="#123456"),
                lambda v: v.update(selected_color=next(c["color"] for c in v["candidates"] if c["decision"] != "selected")),
                lambda v: v.update(unexpected=True),
                lambda v: v["candidates"][0].update(minimum_delta_e="far"),
            ]
            for index, mutate in enumerate(mutations):
                invalid = json.loads(json.dumps(valid)); mutate(invalid); path = root / f"invalid-{index}.json"; path.write_text(json.dumps(invalid))
                self.assertNotEqual(subprocess.run(["check-jsonschema", "--schemafile", str(schema), str(path)], capture_output=True).returncode, 0)

    def test_prompt_contract_publication_rolls_back_both_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_workspace(root)
            crop = root / ".pixsembly/assets/refs/dashboard/glass-orb-crop.png"
            Image.open(ASSET_FIXTURES / "key-color-selection.png").save(crop)
            original = self.prompts.promote_artifact
            calls = 0
            def fail_second(staged, destination, transaction_fd, context):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("publication failed")
                return original(staged, destination, transaction_fd, context)
            with mock.patch.object(self.prompts, "promote_artifact", side_effect=fail_second):
                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)
            self.assertFalse((root / ".pixsembly/assets/prompts/dashboard/glass-orb.r1.md").exists())
            self.assertFalse((root / ".pixsembly/assets/background-contracts/dashboard/glass-orb.r1.json").exists())

    def test_write_prompts_renders_only_confirmed_assets_and_records_checksums(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan_path, manifest_path = self.write_workspace(root)
            original_plan = plan_path.read_bytes()
            original_manifest = json.loads(manifest_path.read_text())

            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)

            prompt_root = root / ".pixsembly/assets/prompts/dashboard"
            self.assertEqual({p.name for p in prompt_root.iterdir()}, {"glass-orb.r1.md", "hero-backdrop.r1.md"})
            self.assertEqual(plan_path.read_bytes(), original_plan)
            updated = json.loads(manifest_path.read_text())
            self.assertEqual({k: v for k, v in updated.items() if k != "outputs"}, {k: v for k, v in original_manifest.items() if k != "outputs"})
            self.assertEqual({item["asset_id"] for item in updated["outputs"]}, {"glass-orb", "hero-backdrop"})
            for item in updated["outputs"]:
                self.assertIn(item["kind"], {"asset_prompt", "background_contract"})
                self.assertEqual(item["status"], "completed")
                self.assertRegex(item["checksum"], r"^sha256:[0-9a-f]{64}$")
            self.assertEqual(sum(item["kind"] == "background_contract" for item in updated["outputs"]), 1)

    def test_transparent_prompt_preserves_internal_whites_and_has_exact_anti_fringe_constraints(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_workspace(root)
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)
            prompt = (root / ".pixsembly/assets/prompts/dashboard/glass-orb.r1.md").read_text()
            self.assertIn("perfectly flat solid #00ff00 background", prompt)
            self.assertIn("No surrounding dashboard UI.", prompt)
            self.assertIn("Preserve legitimate internal white highlights and white subject details; do not remove or make them transparent.", prompt)
            self.assertIn("No key-color spill, fringe, halo, glow, matte outline, or color contamination on the subject edges.", prompt)
            self.assertNotIn("remove all white", prompt.lower())
            self.assertNotIn("complete UI", prompt)

    def test_full_bleed_prompt_is_opaque_and_omits_key_color(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_workspace(root)
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 0)
            prompt = (root / ".pixsembly/assets/prompts/dashboard/hero-backdrop.r1.md").read_text()
            self.assertIn("Render as an opaque full-bleed rectangular image.", prompt)
            self.assertIn("Do not add transparency.", prompt)
            for forbidden in ("#00ff00", "key color", "key-color"):
                self.assertNotIn(forbidden, prompt.lower())

    def test_write_prompts_requires_approved_manifest_before_any_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, manifest_path = self.write_workspace(root, approved=False)
            before = manifest_path.read_bytes()
            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)
            self.assertFalse((root / ".pixsembly/assets/prompts").exists())
            self.assertEqual(manifest_path.read_bytes(), before)

    def test_prompt_batch_is_immutable_and_preflighted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, manifest_path = self.write_workspace(root)
            prompt = root / ".pixsembly/assets/prompts/dashboard/hero-backdrop.r1.md"
            prompt.parent.mkdir(parents=True)
            prompt.write_text("user-owned prompt\n", encoding="utf-8")
            before_manifest = manifest_path.read_bytes()

            self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)

            self.assertEqual(prompt.read_text(), "user-owned prompt\n")
            self.assertFalse((prompt.parent / "glass-orb.md").exists())
            self.assertEqual(manifest_path.read_bytes(), before_manifest)


class AssetGenerationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scripts = str(GENERATION_MODULE_PATH.parent)
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        spec = importlib.util.spec_from_file_location("generating_image_assets", GENERATION_MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        cls.generator = module

    @staticmethod
    def png_bytes(color="#ff00ff", *, subject=True):
        image = Image.new("RGB", (24, 24), color)
        if subject:
            for y in range(7, 17):
                for x in range(7, 17):
                    image.putpixel((x, y), (20, 40, 80))
        output = io.BytesIO(); image.save(output, format="PNG")
        return output.getvalue()

    def write_workspace(self, root: Path) -> Path:
        assets = root / ".pixsembly/assets"
        refs = assets / "refs/dashboard"
        prompts = assets / "prompts/dashboard"
        refs.mkdir(parents=True)
        prompts.mkdir(parents=True)
        contracts = assets / "background-contracts/dashboard"
        contracts.mkdir(parents=True)
        records = []
        plan_assets = []
        for asset_id, status in (("glass-orb", "confirmed"), ("hero-backdrop", "confirmed"), ("rejected-art", "rejected")):
            ref = refs / f"{asset_id}-crop.png"
            Image.new("RGB", (8, 8), "#123456").save(ref)
            prompt = prompts / f"{asset_id}.r1.md"
            prompt.write_text(f"Render {asset_id}.\n", encoding="utf-8")
            checksum = "sha256:" + __import__("hashlib").sha256(prompt.read_bytes()).hexdigest()
            records.append({"kind": "asset_prompt", "status": "completed", "asset_id": asset_id,
                            "path": f"assets/prompts/dashboard/{asset_id}.r1.md", "checksum": checksum})
            ref_checksum = "sha256:" + __import__("hashlib").sha256(ref.read_bytes()).hexdigest()
            contract = {
                "schema_version": "1.0", "revision": 1, "screen_id": "dashboard", "asset_id": asset_id,
                "mode": "key_color", "selected_color": "#ff00ff", "threshold_delta_e": 18.0,
                "feather_delta_e": 8.0, "edge_contract": 1, "padding": 8, "despill": True,
                "material_risks": [], "candidates": [{"color": color, "minimum_delta_e": 50.0,
                "edge_minimum_delta_e": 50.0, "conflict_ratio": 0.0, "minimum_required_delta_e": 24.0,
                "dominant_minimum_delta_e": 50.0, "protected_minimum_delta_e": 50.0, "score": 100.0-index,
                "decision": "selected" if color == "#ff00ff" else "rejected", "reason": "safe"}
                for index, color in enumerate(("#00ff00", "#ff00ff", "#00ffff", "#0000ff", "#ff0000", "#ffff00"))],
                "reference_crop": f"assets/refs/dashboard/{asset_id}-crop.png", "reference_checksum": ref_checksum,
                "prompt_path": f"assets/prompts/dashboard/{asset_id}.r1.md", "prompt_checksum": checksum,
            }
            contract_path = contracts / f"{asset_id}.r1.json"
            contract_path.write_text(json.dumps(contract), encoding="utf-8")
            contract_checksum = "sha256:" + __import__("hashlib").sha256(contract_path.read_bytes()).hexdigest()
            records.append({"kind": "background_contract", "status": "completed", "screen_id": "dashboard",
                            "asset_id": asset_id, "revision": 1, "path": f"assets/background-contracts/dashboard/{asset_id}.r1.json",
                            "checksum": contract_checksum})
            plan_assets.append({
                "id": asset_id, "label": asset_id, "category": "illustration", "status": status,
                "directive": "ai_candidate", "rationale": "test", "storage": {"final_path": f"assets/generated/dashboard/{asset_id}.png"},
                "reference_crop": f"assets/refs/dashboard/{asset_id}-crop.png",
                "history": [{"round": 1, "action": status, "note": "review"}],
            })
        plan = {"schema_version": "1.0", "stage": "assets", "status": "awaiting_approval", "review_round": 1,
                "project_name": "acme", "screens": [{"id": "dashboard", "source_image": str(root / "dashboard.png"),
                "width": 100, "height": 100, "checksum": "sha256:" + "a" * 64, "candidate_decisions": [], "assets": plan_assets}]}
        manifest = {"schema_version": "1.0", "stage": "assets", "status": "awaiting_approval", "mode": "interactive",
                    "revision": 1, "inputs": [], "outputs": records, "approval": {"required": True, "status": "approved", "approved_by": "user"},
                    "errors": [], "created_by": "test"}
        (assets / "assets-plan.json").write_text(json.dumps(plan), encoding="utf-8")
        path = assets / "manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return path

    def authorize_retry(self, manifest_path: Path, *, asset_id="glass-orb", actor="user", prior=1, budget=1, consumed=0):
        value=json.loads(manifest_path.read_text()); contract=next(r for r in value["outputs"] if r.get("kind")=="background_contract" and r.get("asset_id")==asset_id)
        failure=next((r for r in value["outputs"] if r.get("kind")=="raw_generation_failure" and r.get("asset_id")==asset_id),None)
        if failure is None:
            failure_path=manifest_path.parent/"raw-failures/dashboard"/f"{asset_id}.a{prior}.{'1'*32}.json"; failure_path.parent.mkdir(parents=True,exist_ok=True); failure_path.write_text(json.dumps({"schema_version":"1.0","screen_id":"dashboard","asset_id":asset_id,"contract_path":contract["path"],"contract_checksum":contract["checksum"],"contract_revision":1,"candidate":"#ff00ff","raw_attempt_count":prior,"failure_code":"provider_exhausted","raw_checksum":None,"details":"details redacted"}))
            failure={"kind":"raw_generation_failure","status":"completed","screen_id":"dashboard","asset_id":asset_id,"path":f"assets/raw-failures/dashboard/{asset_id}.a{prior}.{'1'*32}.json","checksum":self.generator.checksum(failure_path)}; value["outputs"].append(failure)
        for pending in (r for r in value["outputs"] if r.get("kind")=="asset_raw" and r.get("status")=="pending" and r.get("asset_id")==asset_id):
            pending.update(attempt_id=Path(failure["path"]).stem.rsplit(".",1)[-1],failure_candidate_path=failure["path"])
        root=manifest_path.parent; old=json.loads((root/"background-contracts/dashboard"/f"{asset_id}.r1.json").read_text()); prompt=root/"prompts/dashboard"/f"{asset_id}.r2.md"; prompt.write_text(f"Render {asset_id} on cyan.\n")
        new=json.loads(json.dumps(old)); new.update(revision=2,selected_color="#00ffff",prompt_path=f"assets/prompts/dashboard/{asset_id}.r2.md",prompt_checksum=self.generator.checksum(prompt))
        for candidate in new["candidates"]: candidate["decision"]="selected" if candidate["color"]=="#00ffff" else "rejected"
        next_path=root/"background-contracts/dashboard"/f"{asset_id}.r2.json"; next_path.write_text(json.dumps(new))
        value["outputs"].append({"kind":"background_retry_authorization","status":"approved","schema_version":"1.0","screen_id":"dashboard","asset_id":asset_id,"mode":value["mode"],"actor":actor,"prior_attempt_count":prior,"prior_contract_checksum":contract["checksum"],"prior_contract_revision":1,"failure_path":failure["path"],"failure_checksum":failure["checksum"],"next_candidate":"#00ffff","next_contract_path":f"assets/background-contracts/dashboard/{asset_id}.r2.json","next_contract_checksum":self.generator.checksum(next_path),"next_contract_revision":2,"additional_attempt_budget":budget,"consumed_count":consumed})
        manifest_path.write_text(json.dumps(value)); return value

    def test_failed_generation_publishes_checksum_bound_closed_failure_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest=self.write_workspace(root)
            with mock.patch.object(self.generator,"generate_raw",side_effect=RuntimeError("SECRET details")): self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            value=json.loads(manifest.read_text()); record=next(r for r in value["outputs"] if r.get("kind")=="raw_generation_failure"); path=root/".pixsembly"/record["path"]; failure=json.loads(path.read_text())
            self.assertEqual(record["checksum"],self.generator.checksum(path)); self.assertEqual(set(failure),{"schema_version","screen_id","asset_id","contract_path","contract_checksum","contract_revision","candidate","raw_attempt_count","failure_code","raw_checksum","details"}); self.assertNotIn("SECRET",path.read_text())

    def test_pending_attempt_without_matching_failure_cannot_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest=self.write_workspace(root); value=json.loads(manifest.read_text()); value["outputs"].append({"kind":"asset_raw","status":"pending","state":"generating","screen_id":"dashboard","asset_id":"glass-orb","path":"assets/raw/dashboard/glass-orb.png","attempts":1}); manifest.write_text(json.dumps(value))
            with mock.patch.object(self.generator,"generate_raw") as call: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            call.assert_not_called()

    def test_retry_requires_exactly_one_matching_completed_failure_output(self):
        for mutation in ("absent","duplicate","conflict","not_completed"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp); manifest=self.write_workspace(root); value=json.loads(manifest.read_text()); value["outputs"].append({"kind":"asset_raw","status":"pending","state":"generating","screen_id":"dashboard","asset_id":"glass-orb","path":"assets/raw/dashboard/glass-orb.png","attempts":1}); manifest.write_text(json.dumps(value)); self.authorize_retry(manifest)
                value=json.loads(manifest.read_text()); failures=[r for r in value["outputs"] if r.get("kind")=="raw_generation_failure"]
                if mutation=="absent": value["outputs"].remove(failures[0])
                elif mutation=="duplicate": value["outputs"].append(dict(failures[0]))
                elif mutation=="conflict": other=dict(failures[0]); other["checksum"]="sha256:"+"0"*64; value["outputs"].append(other)
                else: failures[0]["status"]="pending"
                manifest.write_text(json.dumps(value))
                with mock.patch.object(self.generator,"generate_raw") as call: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
                call.assert_not_called()

    def test_retry_failure_artifact_validator_is_closed_and_typed(self):
        mutations={"attempt_bool":("raw_attempt_count",True),"attempt_zero":("raw_attempt_count",0),"bad_raw_checksum":("raw_checksum","sha256:ABC"),"bad_code":("failure_code","provider_failed"),"bad_path":("contract_path","assets/background-contracts/dashboard/other.r1.json"),"bad_revision":("contract_revision",True),"bad_candidate":("candidate","#00ffff")}
        for name,(field,replacement) in mutations.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp); manifest=self.write_workspace(root); value=json.loads(manifest.read_text()); value["outputs"].append({"kind":"asset_raw","status":"pending","state":"generating","screen_id":"dashboard","asset_id":"glass-orb","path":"assets/raw/dashboard/glass-orb.png","attempts":1}); manifest.write_text(json.dumps(value)); self.authorize_retry(manifest)
                value=json.loads(manifest.read_text()); record=next(r for r in value["outputs"] if r.get("kind")=="raw_generation_failure"); path=root/".pixsembly"/record["path"]; failure=json.loads(path.read_text()); failure[field]=replacement; path.write_text(json.dumps(failure)); record["checksum"]=self.generator.checksum(path); manifest.write_text(json.dumps(value))
                with mock.patch.object(self.generator,"generate_raw") as call: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
                call.assert_not_called()

    def test_failure_publication_fault_orphans_are_unique_and_nonblocking(self):
        for fault in ("write","fsync"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp); manifest_path=self.write_workspace(root); manifest=json.loads(manifest_path.read_text()); contract_record=next(r for r in manifest["outputs"] if r.get("kind")=="background_contract" and r.get("asset_id")=="glass-orb"); contract_path=root/".pixsembly"/contract_record["path"]
                job={"root":root,"screen_id":"dashboard","asset_id":"glass-orb","attempts":1,"failure_code":"provider_exhausted","contract_path":contract_path,"contract_checksum":contract_record["checksum"],"contract":json.loads(contract_path.read_text())}; assets_fd=self.generator.open_assets_fd(root)
                directory=root/".pixsembly/assets/raw-failures/dashboard"
                try:
                    patcher=mock.patch.object(self.generator,"write_all",side_effect=OSError("fault")) if fault=="write" else mock.patch.object(self.generator.os,"fsync",side_effect=OSError("fault"))
                    with patcher, self.assertRaises(OSError): self.generator.publish_failure(assets_fd,manifest,job)
                    first=set(directory.glob("*.json")); self.assertEqual(len(first),1); self.assertFalse(any(r.get("kind")=="raw_generation_failure" for r in manifest["outputs"])); self.generator.publish_failure(assets_fd,manifest,job); second=set(directory.glob("*.json")); self.assertEqual(len(second),2); self.assertTrue(first < second)
                finally: os.close(assets_fd)

    def test_failure_publication_does_not_unlink_racing_victim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest_path=self.write_workspace(root); manifest=json.loads(manifest_path.read_text()); record=next(r for r in manifest["outputs"] if r.get("kind")=="background_contract" and r.get("asset_id")=="glass-orb"); contract_path=root/".pixsembly"/record["path"]; job={"root":root,"screen_id":"dashboard","asset_id":"glass-orb","attempts":1,"failure_code":"provider_exhausted","contract_path":contract_path,"contract_checksum":record["checksum"],"contract":json.loads(contract_path.read_text())}; assets_fd=self.generator.open_assets_fd(root); target=root/".pixsembly/assets/raw-failures/dashboard"/f"glass-orb.a1.{'2'*32}.json"
            def race(fd,content): target.unlink(); target.write_bytes(b"victim"); raise OSError("fault")
            try:
                with mock.patch.object(self.generator.secrets,"token_hex",return_value="2"*32), mock.patch.object(self.generator,"write_all",side_effect=race), self.assertRaises(OSError): self.generator.publish_failure(assets_fd,manifest,job)
                self.assertEqual(target.read_bytes(),b"victim")
            finally: os.close(assets_fd)

    def test_failure_manifest_commit_failure_leaves_non_authoritative_unique_orphan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest=self.write_workspace(root); plan_path=root/".pixsembly/assets/assets-plan.json"; plan=json.loads(plan_path.read_text()); plan["screens"][0]["assets"][1]["status"]="rejected"; plan_path.write_text(json.dumps(plan)); disk=json.loads(manifest.read_text()); disk["outputs"]=[r for r in disk["outputs"] if r.get("asset_id")!="hero-backdrop"]; manifest.write_text(json.dumps(disk)); real_atomic=self.generator.atomic_manifest
            def fail_authority(path,value):
                if any(r.get("kind")=="raw_generation_failure" for r in value.get("outputs",[]) if isinstance(r,dict)): raise OSError("manifest authority commit failed")
                return real_atomic(path,value)
            args=self.generator.build_parser().parse_args(["generate-assets","--project-root",str(root)])
            with mock.patch.object(self.generator,"generate_raw",side_effect=RuntimeError("provider failed")) as first_call, mock.patch.object(self.generator,"atomic_manifest",side_effect=fail_authority), self.assertRaisesRegex(OSError,"authority commit failed"): self.generator.run(args)
            self.assertEqual(first_call.call_count,1)
            disk=json.loads(manifest.read_text()); self.assertFalse(any(r.get("kind")=="raw_generation_failure" for r in disk["outputs"])); directory=root/".pixsembly/assets/raw-failures/dashboard"; first=set(directory.glob("*.json")); self.assertEqual(len(first),1)
            with mock.patch.object(self.generator,"generate_raw") as recovery_call: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            recovery_call.assert_not_called(); disk=json.loads(manifest.read_text()); authoritative=next(r for r in disk["outputs"] if r.get("kind")=="raw_generation_failure"); self.assertEqual(root/".pixsembly"/authoritative["path"],next(iter(first)))
            self.authorize_retry(manifest)
            with mock.patch.object(self.generator,"generate_raw",return_value=(self.png_bytes("#00ffff"),"image/png","p","m")) as retry_call: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),0)
            self.assertEqual(retry_call.call_count,1)

    def test_failure_reconciliation_rejects_missing_malformed_mismatched_or_multiple_state(self):
        for mutation in ("missing","malformed","path_mismatch","multiple"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp); manifest=self.write_workspace(root); plan_path=root/".pixsembly/assets/assets-plan.json"; plan=json.loads(plan_path.read_text()); plan["screens"][0]["assets"][1]["status"]="rejected"; plan_path.write_text(json.dumps(plan)); disk=json.loads(manifest.read_text()); disk["outputs"]=[r for r in disk["outputs"] if r.get("asset_id")!="hero-backdrop"]; manifest.write_text(json.dumps(disk)); real_atomic=self.generator.atomic_manifest
                def fail_authority(path,value):
                    if any(r.get("kind")=="raw_generation_failure" for r in value.get("outputs",[]) if isinstance(r,dict)): raise OSError("authority failure")
                    return real_atomic(path,value)
                with mock.patch.object(self.generator,"generate_raw",side_effect=RuntimeError("provider failed")), mock.patch.object(self.generator,"atomic_manifest",side_effect=fail_authority): self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
                disk=json.loads(manifest.read_text()); pending=next(r for r in disk["outputs"] if r.get("kind")=="asset_raw" and r.get("status")=="pending"); candidate=root/".pixsembly"/pending["failure_candidate_path"]
                if mutation=="missing": candidate.unlink()
                elif mutation=="malformed": candidate.chmod(0o600); candidate.write_text("{}")
                elif mutation=="path_mismatch": pending["failure_candidate_path"]=pending["failure_candidate_path"].replace(pending["attempt_id"],"f"*32); manifest.write_text(json.dumps(disk))
                else: disk["outputs"].append(dict(pending)); manifest.write_text(json.dumps(disk))
                with mock.patch.object(self.generator,"generate_raw") as call: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
                call.assert_not_called()

    def test_exhausted_retry_authorization_can_reconcile_but_cannot_spend_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest=self.write_workspace(root); plan_path=root/".pixsembly/assets/assets-plan.json"; plan=json.loads(plan_path.read_text()); plan["screens"][0]["assets"][1]["status"]="rejected"; plan_path.write_text(json.dumps(plan)); value=json.loads(manifest.read_text()); value["outputs"]=[r for r in value["outputs"] if r.get("asset_id")!="hero-backdrop"]; value["outputs"].append({"kind":"asset_raw","status":"pending","state":"generating","screen_id":"dashboard","asset_id":"glass-orb","path":"assets/raw/dashboard/glass-orb.png","attempts":1}); manifest.write_text(json.dumps(value)); self.authorize_retry(manifest,budget=1)
            real_atomic=self.generator.atomic_manifest
            def fail_second_failure(path,value):
                if sum(1 for r in value.get("outputs",[]) if isinstance(r,dict) and r.get("kind")=="raw_generation_failure")>1: raise OSError("r2 authority commit failed")
                return real_atomic(path,value)
            with mock.patch.object(self.generator,"generate_raw",return_value=(self.png_bytes("#ff00ff"),"image/png","p","m")) as first, mock.patch.object(self.generator,"atomic_manifest",side_effect=fail_second_failure): self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            self.assertEqual(first.call_count,1); auth=next(r for r in json.loads(manifest.read_text())["outputs"] if r.get("kind")=="background_retry_authorization"); self.assertEqual(auth["consumed_count"],1)
            with mock.patch.object(self.generator,"generate_raw") as recovery: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            recovery.assert_not_called(); failures=[r for r in json.loads(manifest.read_text())["outputs"] if r.get("kind")=="raw_generation_failure"]; self.assertEqual(len(failures),2)
            with mock.patch.object(self.generator,"generate_raw") as exhausted: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            exhausted.assert_not_called()

    def test_generation_lock_rejects_non_regular_entries(self):
        for kind in ("fifo","directory"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp); self.write_workspace(root); lock=root/".pixsembly/assets/.generation.lock"
                os.mkfifo(lock) if kind=="fifo" else lock.mkdir()
                with mock.patch.object(self.generator,"generate_raw") as call: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root),"--dry-run"]),1)
                call.assert_not_called()

    def test_generation_lock_serializes_concurrent_runs_to_one_provider_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest=self.write_workspace(root); plan_path=root/".pixsembly/assets/assets-plan.json"; plan=json.loads(plan_path.read_text()); plan["screens"][0]["assets"][1]["status"]="rejected"; plan_path.write_text(json.dumps(plan)); value=json.loads(manifest.read_text()); value["outputs"]=[r for r in value["outputs"] if r.get("asset_id")!="hero-backdrop"]; manifest.write_text(json.dumps(value))
            entered=threading.Event(); release=threading.Event(); results=[]
            def fake(**kwargs): entered.set(); release.wait(2); return self.png_bytes(),"image/png","p","m"
            def invoke(): results.append(self.generator.cli_main(["generate-assets","--project-root",str(root)]))
            with mock.patch.object(self.generator,"generate_raw",side_effect=fake) as call:
                first=threading.Thread(target=invoke); second=threading.Thread(target=invoke); first.start(); entered.wait(2); second.start(); release.set(); first.join(); second.join()
            self.assertEqual(call.call_count,1); self.assertEqual(sorted(results),[0,0])

    def test_retry_requires_fresh_mode_matching_bounded_authorization(self):
        cases=(("missing",None),("wrong_actor",{"actor":"automation"}),("stale",{"prior":0}),("replayed",{"consumed":1}))
        for name,auth in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp); manifest=self.write_workspace(root)
                value=json.loads(manifest.read_text()); value["outputs"].append({"kind":"asset_raw","status":"pending","state":"generating","screen_id":"dashboard","asset_id":"glass-orb","path":"assets/raw/dashboard/glass-orb.png","attempts":1}); manifest.write_text(json.dumps(value))
                if auth is not None: self.authorize_retry(manifest,**auth)
                with mock.patch.object(self.generator,"generate_raw") as call:
                    self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
                call.assert_not_called()

    def test_automatic_retry_budget_is_consumed_cumulatively_across_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest=self.write_workspace(root); value=json.loads(manifest.read_text()); value["mode"]="automatic"; value["approval"]["approved_by"]="automation"
            value["outputs"].append({"kind":"asset_raw","status":"pending","state":"generating","screen_id":"dashboard","asset_id":"glass-orb","path":"assets/raw/dashboard/glass-orb.png","attempts":1}); manifest.write_text(json.dumps(value))
            self.authorize_retry(manifest,actor="automation",budget=2)
            with mock.patch.object(self.generator,"generate_raw",side_effect=RuntimeError("fail")) as call:
                self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            self.assertEqual(call.call_count,1)
            auth=next(r for r in json.loads(manifest.read_text())["outputs"] if r.get("kind")=="background_retry_authorization"); self.assertEqual(auth["consumed_count"],1)
            with mock.patch.object(self.generator,"generate_raw",side_effect=RuntimeError("fail again")) as second:
                self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            self.assertEqual(second.call_count,1); auth=next(r for r in json.loads(manifest.read_text())["outputs"] if r.get("kind")=="background_retry_authorization"); self.assertEqual(auth["consumed_count"],2)
            with mock.patch.object(self.generator,"generate_raw") as replay:
                self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            replay.assert_not_called()

    def test_retry_rejects_same_candidate_revision_and_reference_mismatch(self):
        for mutation in ("candidate","revision","reference"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp); manifest=self.write_workspace(root); value=json.loads(manifest.read_text()); value["outputs"].append({"kind":"asset_raw","status":"pending","state":"generating","screen_id":"dashboard","asset_id":"glass-orb","path":"assets/raw/dashboard/glass-orb.png","attempts":1}); manifest.write_text(json.dumps(value)); self.authorize_retry(manifest)
                value=json.loads(manifest.read_text()); auth=next(r for r in value["outputs"] if r.get("kind")=="background_retry_authorization")
                if mutation=="candidate": auth["next_candidate"]="#ff00ff"
                elif mutation=="revision": auth["next_contract_revision"]=1
                else:
                    path=root/".pixsembly/assets/background-contracts/dashboard/glass-orb.r2.json"; contract=json.loads(path.read_text()); contract["reference_checksum"]="sha256:"+"b"*64; path.write_text(json.dumps(contract)); auth["next_contract_checksum"]=self.generator.checksum(path)
                manifest.write_text(json.dumps(value))
                with mock.patch.object(self.generator,"generate_raw") as call: self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
                call.assert_not_called()

    def test_write_all_handles_repeated_short_writes(self):
        read_fd,write_fd=os.pipe(); original=os.write
        try:
            with mock.patch.object(self.generator.os,"write",side_effect=lambda fd,data: original(fd,bytes(data[:3]))): self.generator.write_all(write_fd,b"abcdefghij")
            os.close(write_fd); write_fd=-1; self.assertEqual(os.read(read_fd,20),b"abcdefghij")
        finally:
            os.close(read_fd)
            if write_fd>=0: os.close(write_fd)

    def test_assets_fd_is_closed_when_parse_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest=self.write_workspace(root); manifest.write_text("not-json")
            opened=[]; original=self.generator.open_assets_fd
            def capture(path): fd=original(path); opened.append(fd); return fd
            with mock.patch.object(self.generator,"open_assets_fd",side_effect=capture): self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            with self.assertRaises(OSError): os.fstat(opened[0])

    def test_transaction_setup_failures_close_preopened_destination_descriptors(self):
        for fault in ("mkdir", "open"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp); self.write_workspace(root); opened=[]
                real_preopen=self.generator.preopen_destinations; real_mkdir=os.mkdir; real_open=os.open
                def capture(jobs):
                    result=real_preopen(jobs); opened.extend(result); return result
                def fail_mkdir(path,*args,**kwargs):
                    if fault=="mkdir" and isinstance(path,str) and path.startswith(".raw-assets-txn-"): raise OSError("injected mkdir failure")
                    return real_mkdir(path,*args,**kwargs)
                def fail_open(path,*args,**kwargs):
                    if fault=="open" and isinstance(path,str) and path.startswith(".raw-assets-txn-"): raise OSError("injected open failure")
                    return real_open(path,*args,**kwargs)
                with mock.patch.object(self.generator,"preopen_destinations",side_effect=capture), mock.patch.object(self.generator.os,"mkdir",side_effect=fail_mkdir), mock.patch.object(self.generator.os,"open",side_effect=fail_open):
                    self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
                self.assertTrue(opened)
                for descriptor in opened:
                    with self.assertRaises(OSError): os.fstat(descriptor)

    def test_transaction_write_failure_closes_new_file_descriptor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); self.write_workspace(root); opened=[]; real_open=os.open
            def capture(path,*args,**kwargs):
                descriptor=real_open(path,*args,**kwargs)
                if isinstance(path,str) and path.endswith("--reference.png"): opened.append(descriptor)
                return descriptor
            with mock.patch.object(self.generator.os,"open",side_effect=capture), mock.patch.object(self.generator,"write_all",side_effect=OSError("injected write failure")):
                self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            self.assertEqual(len(opened),1)
            with self.assertRaises(OSError): os.fstat(opened[0])

    def test_dry_run_reports_only_confirmed_requests_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); manifest = self.write_workspace(root); before = manifest.read_bytes()
            with mock.patch.object(self.generator, "generate_raw") as call:
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root), "--dry-run"]), 0)
            call.assert_not_called()
            self.assertFalse((root / ".pixsembly/assets/raw").exists())
            self.assertEqual(manifest.read_bytes(), before)

    def test_generates_confirmed_only_with_crop_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); manifest = self.write_workspace(root); calls = []
            def fake(**kwargs):
                calls.append(kwargs); return self.png_bytes(), "image/png", "fake-provider", "fake-model"
            with mock.patch.object(self.generator, "generate_raw", side_effect=fake):
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root), "--model", "fake"]), 0)
            self.assertEqual(len(calls), 2)
            raw = root / ".pixsembly/assets/raw/dashboard"
            self.assertEqual({p.name for p in raw.glob("*.png")}, {"glass-orb.png", "hero-backdrop.png"})
            metadata = json.loads((raw / "glass-orb.png.json").read_text())
            self.assertEqual(metadata["state"], "generated_raw")
            self.assertEqual(metadata["provider"], "fake-provider")
            self.assertEqual(metadata["background_validation"]["status"], "passed")
            self.assertEqual(len(calls), 2)
            updated = json.loads(manifest.read_text())
            self.assertEqual({o.get("asset_id") for o in updated["outputs"] if o["kind"] == "asset_raw"}, {"glass-orb", "hero-backdrop"})

    def test_changed_prompt_or_reference_and_unsafe_raw_destination_write_nothing(self):
        for mutation in ("prompt", "reference", "symlink"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
                root = Path(tmp); manifest = self.write_workspace(root); before = manifest.read_bytes()
                if mutation == "prompt":
                    (root / ".pixsembly/assets/prompts/dashboard/glass-orb.r1.md").write_text("changed")
                elif mutation == "reference":
                    plan_path = root / ".pixsembly/assets/assets-plan.json"; plan = json.loads(plan_path.read_text())
                    plan["screens"][0]["assets"][0]["reference_crop"] = "assets/refs/dashboard/../escape.png"; plan_path.write_text(json.dumps(plan))
                else:
                    (root / ".pixsembly/assets/raw").symlink_to(Path(outside), target_is_directory=True)
                with mock.patch.object(self.generator, "generate_raw") as call:
                    self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 1)
                call.assert_not_called(); self.assertEqual(manifest.read_bytes(), before)

    def test_raw_outputs_are_immutable_and_batch_preflighted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); manifest = self.write_workspace(root); raw = root / ".pixsembly/assets/raw/dashboard"
            raw.mkdir(parents=True); (raw / "hero-backdrop.png").write_bytes(b"owned"); before = manifest.read_bytes()
            with mock.patch.object(self.generator, "generate_raw") as call:
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 1)
            call.assert_not_called(); self.assertFalse((raw / "glass-orb.png").exists()); self.assertEqual(manifest.read_bytes(), before)

    def test_bounded_retry_persists_redacted_failure_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); manifest = self.write_workspace(root)
            with mock.patch.object(self.generator, "generate_raw", side_effect=RuntimeError("token=SECRET traceback line")) as call:
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root), "--max-attempts", "2"]), 1)
            self.assertEqual(call.call_count, 1)
            updated = json.loads(manifest.read_text()); error = updated["errors"][-1]
            self.assertEqual(error["state"], "failed"); self.assertEqual(error["attempts"], 1)
            serialized = json.dumps(error)
            self.assertNotIn("SECRET", serialized); self.assertNotIn("traceback", serialized.lower())
            self.assertFalse((root / ".pixsembly/assets/raw/dashboard/glass-orb.png").exists())

    def test_raw_background_validator_classifies_contract_failures_without_mutation(self):
        spec = importlib.util.spec_from_file_location("raw_background_validation", RAW_VALIDATION_MODULE_PATH)
        module = importlib.util.module_from_spec(spec); assert spec.loader is not None
        sys.modules[spec.name] = module; spec.loader.exec_module(module)
        contract = {"selected_color": "#ff00ff", "threshold_delta_e": 18.0, "edge_contract": 1}
        uniform = Image.open(io.BytesIO(self.png_bytes())); before = uniform.tobytes()
        self.assertEqual(module.validate_raw_background(uniform, contract)["status"], "passed")
        self.assertEqual(uniform.tobytes(), before)
        missing = Image.new("RGB", (24, 24), "#00ff00")
        self.assertEqual(module.validate_raw_background(missing, contract)["failure_code"], "key_color_absent")
        gradient = Image.open(ASSET_FIXTURES / "nonuniform-key-background.png").convert("RGB")
        self.assertEqual(module.validate_raw_background(gradient, contract)["failure_code"], "background_not_uniform")
        conflict = Image.open(ASSET_FIXTURES / "key-color-subject-conflict.png")
        self.assertEqual(module.validate_raw_background(conflict, contract)["failure_code"], "subject_color_conflict")

    def test_validation_failure_uses_one_call_and_publishes_no_raw_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); manifest_path = self.write_workspace(root)
            with mock.patch.object(self.generator, "generate_raw", return_value=(self.png_bytes("#00ff00", subject=False), "image/png", "p", "m")) as call:
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 1)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(list((root / ".pixsembly/assets/raw").rglob("*.png")), [])
            outputs = json.loads(manifest_path.read_text())["outputs"]
            self.assertFalse(any(item.get("kind") == "asset_raw" and item.get("status") == "completed" for item in outputs))

    def test_contract_checksum_mismatch_stops_before_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.write_workspace(root)
            path = root / ".pixsembly/assets/background-contracts/dashboard/glass-orb.r1.json"
            path.write_text(path.read_text() + " ", encoding="utf-8")
            with mock.patch.object(self.generator, "generate_raw") as call:
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 1)
            call.assert_not_called()

    def test_consumer_rejects_malformed_task1_contract_evidence(self):
        mutations = [
            lambda c: c["candidates"].pop(),
            lambda c: c["candidates"].append(dict(c["candidates"][0])),
            lambda c: c["candidates"][0].pop("score"),
            lambda c: c["candidates"][0].update(score=True),
            lambda c: c["candidates"][0].update(color="#ffffff"),
            lambda c: c.update(material_risks=[3]),
            lambda c: c.update(prompt_path="../escape.md"),
            lambda c: c.update(threshold_delta_e=201.0),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp); manifest_path = self.write_workspace(root)
                path = root / ".pixsembly/assets/background-contracts/dashboard/glass-orb.r1.json"
                contract = json.loads(path.read_text()); mutate(contract); path.write_text(json.dumps(contract))
                manifest = json.loads(manifest_path.read_text())
                next(r for r in manifest["outputs"] if r.get("kind") == "background_contract" and r.get("asset_id") == "glass-orb")["checksum"] = self.generator.checksum(path)
                manifest_path.write_text(json.dumps(manifest))
                with mock.patch.object(self.generator, "generate_raw") as call:
                    self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 1)
                call.assert_not_called()

    def test_task1_producer_and_generator_contract_validators_have_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); self.write_workspace(root); path=root/".pixsembly/assets/background-contracts/dashboard/glass-orb.r1.json"; base=json.loads(path.read_text())
            background_spec=importlib.util.spec_from_file_location("background_contract",BACKGROUND_MODULE_PATH); background=importlib.util.module_from_spec(background_spec); assert background_spec.loader is not None; sys.modules[background_spec.name]=background; background_spec.loader.exec_module(background)
            producer_spec=importlib.util.spec_from_file_location("parity_asset_prompts",PROMPT_MODULE_PATH); producer=importlib.util.module_from_spec(producer_spec); assert producer_spec.loader is not None; sys.modules[producer_spec.name]=producer; producer_spec.loader.exec_module(producer)
            mutations=[lambda c:None,lambda c:c.update(threshold_delta_e=201),lambda c:c.update(material_risks=["glass","glass"]),lambda c:c["candidates"][0].update(reason=""),lambda c:c.update(prompt_path="assets/prompts/other/x.md")]
            for mutate in mutations:
                contract=json.loads(json.dumps(base)); mutate(contract)
                try: producer.validate_background_contract(contract); producer_ok=True
                except producer.AssetPromptError: producer_ok=False
                try: self.generator._PLAN_CONTRACT.validate_background_contract(contract,screen_id="dashboard",asset_id="glass-orb"); consumer_ok=True
                except self.generator._PLAN_CONTRACT.AssetPromptError: consumer_ok=False
                self.assertEqual(consumer_ok,producer_ok)

    def test_duplicate_prompt_or_contract_records_stop_before_provider(self):
        for kind in ("asset_prompt", "background_contract"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp); manifest_path = self.write_workspace(root); value = json.loads(manifest_path.read_text())
                record = next(r for r in value["outputs"] if r["kind"] == kind and r.get("asset_id") == "glass-orb")
                value["outputs"].append(dict(record)); manifest_path.write_text(json.dumps(value))
                with mock.patch.object(self.generator, "generate_raw") as call:
                    self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 1)
                call.assert_not_called()

    def test_nearly_all_key_color_with_one_speck_is_ambiguous(self):
        spec = importlib.util.spec_from_file_location("speck_validation", RAW_VALIDATION_MODULE_PATH)
        module = importlib.util.module_from_spec(spec); assert spec.loader is not None
        sys.modules[spec.name] = module; spec.loader.exec_module(module)
        image = Image.new("RGB", (40, 40), "#ff00ff"); image.putpixel((20, 20), (0, 0, 0))
        result = module.validate_raw_background(image, {"selected_color":"#ff00ff", "threshold_delta_e":18.0, "edge_contract":1})
        self.assertEqual(result["failure_code"], "ambiguous_boundary")

    def test_provider_uses_checksum_verified_snapshots_after_source_swap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.write_workspace(root); seen = []
            prompt = root / ".pixsembly/assets/prompts/dashboard/glass-orb.r1.md"
            reference = root / ".pixsembly/assets/refs/dashboard/glass-orb-crop.png"
            expected_prompt = prompt.read_text(); expected_reference = reference.read_bytes()
            def fake(**kwargs):
                prompt.write_text("attacker prompt"); Image.new("RGB", (8, 8), "red").save(reference)
                seen.append((kwargs["prompt"], kwargs["reference_path"].read_bytes()))
                return self.png_bytes(), "image/png", "p", "m"
            with mock.patch.object(self.generator, "generate_raw", side_effect=fake):
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 0)
            self.assertEqual(seen[0], (expected_prompt.strip(), expected_reference))

    def test_nofollow_input_reads_reject_leaf_and_ancestor_symlinks(self):
        for target in ("prompt", "ancestor"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside_tmp:
                root=Path(tmp); self.write_workspace(root); outside=Path(outside_tmp)
                if target == "prompt":
                    path=root/".pixsembly/assets/prompts/dashboard/glass-orb.r1.md"; copy=outside/"prompt.md"; copy.write_bytes(path.read_bytes()); path.unlink(); path.symlink_to(copy)
                else:
                    directory=root/".pixsembly/assets/background-contracts"; moved=outside/"background-contracts"; directory.rename(moved); directory.symlink_to(moved, target_is_directory=True)
                with mock.patch.object(self.generator,"generate_raw") as call:
                    self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
                call.assert_not_called()

    def test_attempt_accounting_is_persisted_before_each_call_and_attributed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); manifest_path = self.write_workspace(root); observed=[]
            value=json.loads(manifest_path.read_text()); value["outputs"].append({"kind":"asset_raw","status":"pending","state":"generating","screen_id":"dashboard","asset_id":"glass-orb","path":"assets/raw/dashboard/glass-orb.png","attempts":1}); manifest_path.write_text(json.dumps(value)); self.authorize_retry(manifest_path,prior=1,budget=2)
            def fake(**kwargs):
                current=json.loads(manifest_path.read_text()); pending=[r for r in current["outputs"] if r.get("kind")=="asset_raw" and r.get("status")=="pending"]
                observed.append((pending[-1]["asset_id"], pending[-1]["attempts"])); raise RuntimeError("SECRET")
            with mock.patch.object(self.generator, "generate_raw", side_effect=fake):
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root), "--max-attempts", "2"]), 1)
            self.assertEqual(observed, [("glass-orb",2),("glass-orb",3)])
            value=json.loads(manifest_path.read_text()); self.assertEqual(value["errors"][-1]["asset_id"],"glass-orb")
            self.assertEqual(value["errors"][-1]["attempts"],3)

    def test_failed_attempt_record_is_resumable_without_duplicate_pending_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest_path=self.write_workspace(root)
            with mock.patch.object(self.generator,"generate_raw",side_effect=RuntimeError("fail")):
                self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            self.authorize_retry(manifest_path, prior=1)
            with mock.patch.object(self.generator,"generate_raw",side_effect=[(self.png_bytes("#00ffff"),"image/png","p","m"),(self.png_bytes(),"image/png","p","m")]) as calls:
                self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),0)
            self.assertEqual(calls.call_count,2)
            outputs=json.loads(manifest_path.read_text())["outputs"]
            raw=[item for item in outputs if item.get("kind")=="asset_raw"]
            self.assertEqual(len(raw),2); self.assertTrue(all(item["status"]=="completed" for item in raw))
            metadata=json.loads((root/".pixsembly/assets/raw/dashboard/glass-orb.png.json").read_text())
            self.assertTrue(metadata["background_contract_path"].endswith("glass-orb.r2.json")); self.assertEqual(metadata["background_validation"]["status"],"passed")

    def test_later_asset_failure_is_attributed_to_that_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest_path=self.write_workspace(root); count=0
            def fake(**kwargs):
                nonlocal count; count+=1
                if count==2: raise RuntimeError("second failed")
                return self.png_bytes(),"image/png","p","m"
            with mock.patch.object(self.generator,"generate_raw",side_effect=fake):
                self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),1)
            error=json.loads(manifest_path.read_text())["errors"][-1]
            self.assertEqual((error["asset_id"],error["attempts"]),("hero-backdrop",1))

    def test_generation_module_has_no_post_processing_or_sibling_imports(self):
        text = GENERATION_MODULE_PATH.read_text(encoding="utf-8")
        for forbidden in ("remove_chroma", "alpha", "postprocess", "planning-image-assets", "generating-ui-mockups"):
            self.assertNotIn(forbidden, text)
        help_text = self.generator.build_parser().format_help()
        self.assertIn("generate-assets", help_text)

    def test_generation_skill_documents_single_call_and_explicit_retry_authority(self):
        skill = (GENERATION_MODULE_PATH.parents[1] / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("exactly one provider call", skill)
        self.assertIn("validation failure", skill)
        self.assertIn("recorded user approval", skill)
        self.assertNotIn("Failures are bounded to three attempts", skill)

    def test_persists_generating_before_provider_and_accepts_automatic_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); manifest_path = self.write_workspace(root)
            manifest = json.loads(manifest_path.read_text()); manifest["mode"] = "automatic"
            manifest["approval"]["approved_by"] = "automation"; manifest_path.write_text(json.dumps(manifest))
            observed = []
            def fake(**kwargs):
                current = json.loads(manifest_path.read_text())
                observed.append([item.get("state") for item in current["outputs"] if item.get("kind") == "asset_raw"])
                return self.png_bytes(), "image/png", "fake-provider", "fake-model"
            with mock.patch.object(self.generator, "generate_raw", side_effect=fake):
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 0)
            self.assertEqual(observed, [["generating"], ["generating", "generating"]])

    def test_unsupported_provider_is_rejected_by_local_adapter(self):
        with self.assertRaises(ValueError):
            self.generator._IMAGE._PROVIDERS.resolve_model("model", provider_hint="made-up")

    def test_task5_task7_plan_acceptance_matrix(self):
        producer = load_module()
        mutations = [lambda p: None, lambda p: p.update(schema_version="2"),
                     lambda p: p["screens"][0].update(width=True),
                     lambda p: p["screens"][0]["assets"][0].pop("storage"),
                     lambda p: p["screens"][0]["assets"][0].update(reference_crop="../escape.png")]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp); manifest_path = self.write_workspace(root)
                plan_path = root / ".pixsembly/assets/assets-plan.json"; plan = json.loads(plan_path.read_text()); mutate(plan)
                try: producer.validate_plan(plan); producer_ok = True
                except producer.PixsemblyError: producer_ok = False
                try: self.generator.requests_for(root, plan, json.loads(manifest_path.read_text())); consumer_ok = True
                except self.generator.GenerationError: consumer_ok = False
                self.assertEqual(consumer_ok, producer_ok)

    def test_post_start_fault_matrix_persists_redacted_failure_without_partials(self):
        fault_points = ("staging", "metadata", "promotion", "manifest")
        for fault in fault_points:
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp); manifest_path = self.write_workspace(root)
                fake = mock.Mock(return_value=(self.png_bytes(), "image/png", "p", "m"))
                patches = [mock.patch.object(self.generator, "generate_raw", fake)]
                if fault in {"staging","metadata"}:
                    original_open=self.generator.os.open
                    def fail_stage(path,*args,**kwargs):
                        name=str(path)
                        if (fault=="staging" and name.endswith("glass-orb.png") and "reference" not in name) or (fault=="metadata" and name.endswith("glass-orb.png.json")): raise OSError("SECRET traceback")
                        return original_open(path,*args,**kwargs)
                    patches.append(mock.patch.object(self.generator.os,"open",side_effect=fail_stage))
                elif fault == "promotion":
                    patches.append(mock.patch.object(self.generator.os, "link", side_effect=OSError("SECRET traceback")))
                else:
                    original = self.generator.atomic_manifest; calls = 0
                    def fail_once(path, value):
                        nonlocal calls; calls += 1
                        if calls == 2: raise OSError("SECRET traceback")
                        return original(path, value)
                    patches.append(mock.patch.object(self.generator, "atomic_manifest", side_effect=fail_once))
                with patches[0], patches[1]:
                    self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 1)
                manifest = json.loads(manifest_path.read_text()); serialized = json.dumps(manifest)
                self.assertIn('"state": "failed"', serialized); self.assertNotIn("SECRET", serialized)
                self.assertEqual(list((root / ".pixsembly/assets/raw").rglob("*.png")), [])

    def test_symlink_swap_after_preopen_cannot_publish_outside(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside_tmp:
            root = Path(tmp); self.write_workspace(root); outside = Path(outside_tmp); swapped = False
            def fake(**kwargs):
                nonlocal swapped
                if not swapped:
                    raw = root / ".pixsembly/assets/raw"; original = raw.with_name("raw-original")
                    raw.rename(original); raw.symlink_to(outside, target_is_directory=True); swapped = True
                return self.png_bytes(), "image/png", "p", "m"
            with mock.patch.object(self.generator, "generate_raw", side_effect=fake):
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 0)
            self.assertEqual(list(outside.rglob("*")), [])
            self.assertTrue((root / ".pixsembly/assets/raw-original/dashboard/glass-orb.png").exists())

    def test_assets_ancestor_swap_cannot_redirect_transaction_manifest_or_outputs(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside_tmp:
            root=Path(tmp); self.write_workspace(root); outside=Path(outside_tmp); swapped=False
            def fake(**kwargs):
                nonlocal swapped
                if not swapped:
                    assets=root/".pixsembly/assets"; assets.rename(root/".pixsembly/assets-opened"); assets.symlink_to(outside,target_is_directory=True); swapped=True
                self.assertTrue(kwargs["reference_path"].read_bytes()); return self.png_bytes(),"image/png","p","m"
            with mock.patch.object(self.generator,"generate_raw",side_effect=fake):
                self.assertEqual(self.generator.cli_main(["generate-assets","--project-root",str(root)]),0)
            self.assertEqual(list(outside.rglob("*")),[])
            opened=root/".pixsembly/assets-opened"; self.assertTrue((opened/"raw/dashboard/glass-orb.png").is_file())
            self.assertEqual(len(json.loads((opened/"manifest.json").read_text())["outputs"]),8)
            self.assertEqual(list(opened.glob(".raw-assets-txn-*")),[])

    def test_leaf_created_after_preopen_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); manifest = self.write_workspace(root); created = False
            def fake(**kwargs):
                nonlocal created
                if not created:
                    leaf = root / ".pixsembly/assets/raw/dashboard/glass-orb.png"
                    leaf.write_bytes(b"owner"); created = True
                return self.png_bytes(), "image/png", "p", "m"
            with mock.patch.object(self.generator, "generate_raw", side_effect=fake):
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 1)
            self.assertEqual((root / ".pixsembly/assets/raw/dashboard/glass-orb.png").read_bytes(), b"owner")
            self.assertIn('"state": "failed"', manifest.read_text())

    def test_final_manifest_commit_failure_rolls_back_promotions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); manifest = self.write_workspace(root)
            with mock.patch.object(self.generator, "generate_raw", return_value=(self.png_bytes(), "image/png", "p", "m")), \
                 mock.patch.object(self.generator, "commit_final_manifest", side_effect=OSError("SECRET traceback")) as hook:
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root)]), 1)
            hook.assert_called_once(); self.assertEqual(list((root / ".pixsembly/assets/raw").rglob("*.png")), [])
            self.assertIn('"state": "failed"', manifest.read_text()); self.assertNotIn("SECRET", manifest.read_text())

    def test_swap_then_final_commit_failure_rolls_back_open_inode_only(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside_tmp:
            root = Path(tmp); manifest = self.write_workspace(root); outside = Path(outside_tmp)
            sentinel = outside / "dashboard/glass-orb.png"; sentinel.parent.mkdir(); sentinel.write_bytes(b"outside")
            swapped = False
            def fake(**kwargs):
                nonlocal swapped
                if not swapped:
                    raw = root / ".pixsembly/assets/raw"; raw.rename(raw.with_name("raw-opened"))
                    raw.symlink_to(outside, target_is_directory=True); swapped = True
                return self.png_bytes(), "image/png", "p", "m"
            with mock.patch.object(self.generator, "generate_raw", side_effect=fake), \
                 mock.patch.object(self.generator, "commit_final_manifest", side_effect=OSError("fail")):
                self.assertEqual(self.generator.cli_main(["generate-assets", "--project-root", str(root), "--max-attempts", "3"]), 1)
            self.assertEqual(sentinel.read_bytes(), b"outside")
            self.assertEqual(list((root / ".pixsembly/assets/raw-opened").rglob("*.png")), [])
            failure = json.loads(manifest.read_text())["errors"][-1]
            self.assertEqual(failure["attempts"], 1)


class AssetPromptTestsContinued(unittest.TestCase):
    setUpClass = classmethod(AssetPromptTests.setUpClass.__func__)
    write_workspace = AssetPromptTests.write_workspace

    def test_prompt_module_excludes_provider_and_processing_responsibilities(self):
        text = PROMPT_MODULE_PATH.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "image_gen", "postprocess", "remove_chroma", "planning-image-assets"):
            self.assertNotIn(forbidden, text)
        help_text = self.prompts.build_parser().format_help()
        self.assertIn("write-prompts", help_text)
        self.assertNotIn("generate", help_text)

    def test_malformed_public_plan_shapes_write_nothing(self):
        mutations = [
            lambda plan: plan["screens"][0].update(width=True),
            lambda plan: plan["screens"][0].update(checksum="not-a-checksum"),
            lambda plan: plan["screens"][0]["assets"][0].pop("storage"),
            lambda plan: plan["screens"][0]["assets"][0].update(storage={"final_path": "../escape.png"}),
            lambda plan: plan["screens"][0]["assets"][0].update(history=[{"round": True, "action": "confirmed", "note": "review"}]),
            lambda plan: plan["screens"][0]["assets"][0].update(directive=3),
            lambda plan: plan["screens"][0].update(candidate_decisions=[{"id": "x", "decision": "excluded", "directive": "ai_candidate", "history": []}, {"id": "x", "decision": "excluded", "directive": "ai_candidate", "history": []}]),
            lambda plan: plan["screens"][0]["assets"][0].update(source_bbox={"x": 0, "y": 0, "width": 10, "height": 10, "unexpected": True}),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                plan_path, manifest_path = self.write_workspace(root)
                plan = json.loads(plan_path.read_text())
                mutate(plan)
                plan_path.write_text(json.dumps(plan) + "\n")
                before_manifest = manifest_path.read_bytes()

                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)

                self.assertFalse((root / ".pixsembly/assets/prompts").exists())
                self.assertEqual(manifest_path.read_bytes(), before_manifest)

    def test_later_prompt_promotion_failure_rolls_back_batch_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, manifest_path = self.write_workspace(root)
            before_manifest = manifest_path.read_bytes()
            original = self.prompts.promote_prompt
            calls = 0

            def fail_second(staged, destination, transaction_fd, context):
                nonlocal calls
                calls += 1
                result = original(staged, destination, transaction_fd, context)
                if calls == 2:
                    raise OSError("injected later promotion failure")
                return result

            with mock.patch.object(self.prompts, "promote_prompt", side_effect=fail_second):
                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)

            self.assertFalse((root / ".pixsembly/assets/prompts").exists())
            self.assertEqual(manifest_path.read_bytes(), before_manifest)
            self.assertEqual(list((root / ".pixsembly/assets").glob(".asset-prompts-txn-*")), [])

    def test_manifest_atomic_write_failure_rolls_back_new_prompts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, manifest_path = self.write_workspace(root)
            before_manifest = manifest_path.read_bytes()
            original = self.prompts.atomic_write

            def fail_manifest(path, content, context):
                if path.resolve() == manifest_path.resolve():
                    original(path, content, context)
                    raise OSError("injected manifest failure")
                return original(path, content, context)

            with mock.patch.object(self.prompts, "atomic_write", side_effect=fail_manifest):
                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)

            self.assertFalse((root / ".pixsembly/assets/prompts").exists())
            self.assertEqual(manifest_path.read_bytes(), before_manifest)
            self.assertEqual(list((root / ".pixsembly/assets").glob(".asset-prompts-txn-*")), [])

    def test_manifest_output_entries_require_safe_typed_records(self):
        invalid_outputs = [None, "record", {}, {"kind": "design", "status": "completed", "path": "../escape", "checksum": "sha256:" + "a" * 64}]
        for output in invalid_outputs:
            with self.subTest(output=output), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _, manifest_path = self.write_workspace(root)
                manifest = json.loads(manifest_path.read_text())
                manifest["outputs"] = [output]
                manifest_path.write_text(json.dumps(manifest) + "\n")
                before = manifest_path.read_bytes()

                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)

                self.assertFalse((root / ".pixsembly/assets/prompts").exists())
                self.assertEqual(manifest_path.read_bytes(), before)

    def test_task5_and_task6_plan_validation_have_matching_public_semantics(self):
        cases = {
            "candidate-decisions-optional": lambda plan: plan["screens"][0].pop("candidate_decisions"),
            "empty-asset-history": lambda plan: plan["screens"][0]["assets"][0].update(history=[]),
            "empty-decision-history": lambda plan: plan["screens"][0].update(candidate_decisions=[{"id": "note", "decision": "excluded", "directive": "custom directive", "history": []}]),
            "coordinate-only-bbox": lambda plan: plan["screens"][0]["assets"][0].update(source_bbox={"x": 0, "y": 0, "width": 10, "height": 10}),
            "optional-purpose-bbox": lambda plan: plan["screens"][0]["assets"][0].update(source_bbox={"x": 0, "y": 0, "width": 10, "height": 10, "purpose": "reference"}),
            "arbitrary-text-directive": lambda plan: plan["screens"][0]["assets"][0].update(directive="custom approved directive"),
            "multiline-text": lambda plan: plan["screens"][0]["assets"][0].update(label="Glass orb\nwith highlights"),
            "relative-source-rejected": lambda plan: plan["screens"][0].update(source_image="dashboard.png"),
            "unknown-screen-key-rejected": lambda plan: plan["screens"][0].update(unexpected=True),
            "missing-bbox-coordinate-rejected": lambda plan: plan["screens"][0]["assets"][0].update(source_bbox={"x": 0, "y": 0, "width": 10}),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                plan_path, _ = self.write_workspace(root)
                plan = json.loads(plan_path.read_text())
                mutate(plan)

                try:
                    self.asset_plan.validate_plan(plan)
                    planning_accepts = True
                except self.asset_plan.PixsemblyError:
                    planning_accepts = False
                try:
                    self.prompts.validate_plan(plan, root.resolve())
                    prompt_accepts = True
                except self.prompts.AssetPromptError:
                    prompt_accepts = False

                self.assertEqual(prompt_accepts, planning_accepts)

    def test_rollback_preserves_preexisting_empty_prompt_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, manifest_path = self.write_workspace(root)
            preserved = root / ".pixsembly/assets/prompts/preexisting-empty"
            preserved.mkdir(parents=True)
            before_manifest = manifest_path.read_bytes()

            with mock.patch.object(self.prompts, "promote_prompt", side_effect=OSError("injected promotion failure")):
                self.assertEqual(self.prompts.cli_main(["write-prompts", "--project-root", str(root)]), 1)

            self.assertTrue(preserved.is_dir())
            self.assertEqual(list(preserved.iterdir()), [])
            self.assertEqual(manifest_path.read_bytes(), before_manifest)


class TransparentPreparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("preparing_transparent_assets", PREPARATION_MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        cls.preparer = module
        cls.asset_plan = load_module()
        background_spec = importlib.util.spec_from_file_location("background_contract", BACKGROUND_MODULE_PATH)
        background_module = importlib.util.module_from_spec(background_spec)
        assert background_spec.loader is not None
        sys.modules[background_spec.name] = background_module
        background_spec.loader.exec_module(background_module)
        prompt_spec = importlib.util.spec_from_file_location("task8_prompt_contract", PROMPT_MODULE_PATH)
        prompt_module = importlib.util.module_from_spec(prompt_spec)
        assert prompt_spec.loader is not None
        sys.modules[prompt_spec.name] = prompt_module
        prompt_spec.loader.exec_module(prompt_module)
        cls.prompt_contract = prompt_module
        generator_spec = importlib.util.spec_from_file_location("task3_generator_plan_contract", GENERATOR_PLAN_CONTRACT_PATH)
        generator_module = importlib.util.module_from_spec(generator_spec)
        assert generator_spec.loader is not None
        generator_spec.loader.exec_module(generator_module)
        cls.generator_contract = generator_module

    def write_workspace(self, root: Path, jobs: list[tuple[str, str]]) -> Path:
        assets_root = root / ".pixsembly/assets"
        raw_root = assets_root / "raw/dashboard"
        raw_root.mkdir(parents=True)
        refs_root = assets_root / "refs/dashboard"
        refs_root.mkdir(parents=True)
        plan_assets = []
        outputs = []
        contracts_root = assets_root / "background-contracts/dashboard"
        contracts_root.mkdir(parents=True)
        for asset_id, mode in jobs:
            fixture = ASSET_FIXTURES / {
                "key_color": "key-color.png",
                "white_to_alpha": "white-highlight.png",
                "opaque": "opaque.png",
            }[mode]
            raw = raw_root / f"{asset_id}.png"
            raw.write_bytes(fixture.read_bytes())
            raw_checksum = "sha256:" + __import__("hashlib").sha256(raw.read_bytes()).hexdigest()
            if mode == "key_color":
                strategy = {"needs_transparency": True, "mode": mode, "color": "#00ff00",
                            "threshold": 24, "feather": 96, "despill": True,
                            "edge_contract": 0, "padding": 1}
                contract = {"schema_version": "1.0", "revision": 1, "screen_id": "dashboard",
                            "asset_id": asset_id, "mode": "key_color", "selected_color": "#00ff00",
                            "threshold_delta_e": 18.0, "feather_delta_e": 8.0,
                            "edge_contract": 0, "padding": 1, "despill": True,
                            "material_risks": [], "reference_crop": f"assets/refs/dashboard/{asset_id}-crop.png",
                            "reference_checksum": "sha256:" + "1" * 64,
                            "prompt_path": f"assets/prompts/dashboard/{asset_id}.r1.md",
                            "prompt_checksum": "sha256:" + "2" * 64,
                            "candidates": [{"color": color, "minimum_delta_e": 50.0,
                                "edge_minimum_delta_e": 50.0, "conflict_ratio": 0.0,
                                "minimum_required_delta_e": 24.0, "dominant_minimum_delta_e": 50.0,
                                "protected_minimum_delta_e": 50.0, "score": 100.0 - index,
                                "decision": "selected" if color == "#00ff00" else "rejected", "reason": "safe"}
                                for index, color in enumerate(("#00ff00", "#ff00ff", "#00ffff", "#0000ff", "#ff0000", "#ffff00"))]}
                contract_path = contracts_root / f"{asset_id}.r1.json"
                contract_path.write_text(json.dumps(contract), encoding="utf-8")
                contract_checksum = "sha256:" + __import__("hashlib").sha256(contract_path.read_bytes()).hexdigest()
                contract_rel = f"assets/background-contracts/dashboard/{asset_id}.r1.json"
                outputs.append({"kind": "background_contract", "status": "completed",
                                "screen_id": "dashboard", "asset_id": asset_id, "revision": 1,
                                "path": contract_rel, "checksum": contract_checksum})
                raw.with_suffix(".png.json").write_text(json.dumps({
                    "schema_version": "1.0", "state": "generated_raw", "screen_id": "dashboard",
                    "asset_id": asset_id, "background_contract_path": contract_rel,
                    "background_contract_checksum": contract_checksum, "output_checksum": raw_checksum,
                    "background_validation": {"status": "passed", "failure_code": None,
                        "raw_checksum": raw_checksum, "contract_checksum": contract_checksum,
                        "measurements": {}}}), encoding="utf-8")
            elif mode == "white_to_alpha":
                strategy = {"needs_transparency": True, "mode": mode,
                            "threshold": 248, "feather": 8, "edge_contract": 0, "padding": 1}
            else:
                strategy = {"needs_transparency": False, "mode": "opaque"}
            reference = refs_root / f"{asset_id}-crop.png"
            reference.write_bytes(fixture.read_bytes())
            plan_assets.append({
                "id": asset_id, "label": asset_id, "category": "illustration",
                "status": "confirmed", "directive": "ai_candidate", "rationale": "test asset",
                "storage": {"final_path": f"assets/generated/dashboard/{asset_id}.png"},
                "reference_crop": f"assets/refs/dashboard/{asset_id}-crop.png",
                "history": [{"round": 1, "action": "confirmed", "note": "review"}],
                "source_bbox": {"x": 1, "y": 1, "width": 4, "height": 4,
                                "purpose": "reference_only_not_final_asset"},
                "background_strategy": strategy,
            })
            outputs.append({"kind": "asset_raw", "status": "completed", "state": "generated_raw",
                            "screen_id": "dashboard", "asset_id": asset_id,
                            "path": f"assets/raw/dashboard/{asset_id}.png", "checksum": raw_checksum})
        plan = {"schema_version": "1.0", "stage": "assets", "status": "awaiting_approval",
                "review_round": 1, "project_name": "acme",
                "screens": [{"id": "dashboard", "source_image": str(root / "dashboard.png"),
                             "width": 100, "height": 100, "checksum": "sha256:" + "a" * 64,
                             "candidate_decisions": [], "assets": plan_assets}]}
        manifest = {"schema_version": "1.0", "stage": "assets", "status": "awaiting_approval",
                    "mode": "interactive", "revision": 1, "inputs": [], "outputs": outputs,
                    "approval": {"required": True, "status": "approved", "approved_by": "user"},
                    "errors": [], "created_by": "test"}
        (assets_root / "assets-plan.json").write_text(json.dumps(plan), encoding="utf-8")
        manifest_path = assets_root / "manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        return manifest_path

    def assert_no_preparation_residue(self, root: Path, manifest_path: Path, before: bytes) -> None:
        self.assertEqual(manifest_path.read_bytes(), before)
        self.assertEqual(list((root / ".pixsembly/assets").glob(".prepared-assets-txn-*")), [])
        prepared = root / ".pixsembly/assets/prepared"
        self.assertEqual(list(prepared.rglob("*.png")) if prepared.exists() else [], [])

    def test_connected_key_color_removes_only_boundary_reachable_pixels(self):
        image = Image.open(ASSET_FIXTURES / "key-color-internal-subject.png")
        strategy = {"selected_color": "#00ff00", "threshold_delta_e": 18.0,
                    "feather_delta_e": 8.0}

        output = self.preparer.connected_key_color_to_alpha(image, strategy)

        self.assertEqual(output.getpixel((0, 0))[3], 0)
        self.assertEqual(output.getpixel((4, 4)), (0, 255, 0, 255))
        self.assertEqual(output.getpixel((3, 3)), (255, 255, 255, 255))

    def test_connected_key_color_removes_hole_connected_to_outer_background(self):
        image = Image.open(ASSET_FIXTURES / "key-color-hole.png")
        strategy = {"selected_color": "#00ff00", "threshold_delta_e": 18.0,
                    "feather_delta_e": 8.0}

        output = self.preparer.connected_key_color_to_alpha(image, strategy)

        self.assertEqual(output.getpixel((4, 4))[3], 0)
        self.assertEqual(output.getpixel((3, 4))[3], 255)

    def test_connected_key_color_feathers_only_reached_boundary_band(self):
        image = Image.new("RGB", (7, 5), (30, 40, 80))
        for y in range(5):
            image.putpixel((0, y), (0, 255, 0))
            image.putpixel((1, y), (20, 235, 20))
        image.putpixel((4, 2), (20, 235, 20))
        strategy = {"selected_color": "#00ff00", "threshold_delta_e": 8.0,
                    "feather_delta_e": 20.0}

        output = self.preparer.connected_key_color_to_alpha(image, strategy)

        self.assertEqual(output.getpixel((0, 2))[3], 0)
        self.assertGreater(output.getpixel((1, 2))[3], 0)
        self.assertLess(output.getpixel((1, 2))[3], 255)
        self.assertEqual(output.getpixel((4, 2))[3], 255)

    def test_feather_chain_does_not_connect_an_isolated_exact_key_pixel(self):
        image = Image.new("RGB", (7, 3), (30, 40, 80))
        image.putpixel((0, 1), (0, 255, 0))
        for x in (1, 2, 3):
            image.putpixel((x, 1), (20, 235, 20))
        image.putpixel((4, 1), (0, 255, 0))
        strategy = {"selected_color": "#00ff00", "threshold_delta_e": 8.0,
                    "feather_delta_e": 20.0}

        output = self.preparer.connected_key_color_to_alpha(image, strategy)

        self.assertEqual(output.getpixel((0, 1))[3], 0)
        self.assertLess(output.getpixel((1, 1))[3], 255)
        self.assertEqual(output.getpixel((2, 1))[3], 255)
        self.assertEqual(output.getpixel((4, 1))[3], 255)

    def test_preparer_contract_validator_rejects_nonfinite_invalid_and_extra_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
            manifest = json.loads(manifest_path.read_text())
            record = next(item for item in manifest["outputs"] if item.get("kind") == "background_contract")
            contract = json.loads((root / ".pixsembly" / record["path"]).read_text())
            mutations = [
                lambda value: value.update(revision=0),
                lambda value: value.update(selected_color="#123456"),
                lambda value: value.update(threshold_delta_e=float("nan")),
                lambda value: value.update(feather_delta_e=float("inf")),
                lambda value: value.update(edge_contract=9),
                lambda value: value.update(extra=True),
                lambda value: value["candidates"].append(dict(value["candidates"][0])),
            ]
            for mutate in mutations:
                with self.subTest(mutate=mutate):
                    invalid = json.loads(json.dumps(contract))
                    mutate(invalid)
                    with self.assertRaises(self.preparer.PreparationError):
                        self.preparer.validate_background_contract(invalid, screen_id="dashboard", asset_id="glass-orb")

    def test_all_three_contract_validators_have_edge_and_numeric_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
            manifest = json.loads(manifest_path.read_text())
            record = next(item for item in manifest["outputs"] if item.get("kind") == "background_contract")
            baseline = json.loads((root / ".pixsembly" / record["path"]).read_text())
            mutations = [lambda value: None, lambda value: value.update(edge_contract=8),
                         lambda value: value.update(edge_contract=9), lambda value: value.update(revision=0),
                         lambda value: value.update(threshold_delta_e=float("nan")),
                         lambda value: value["candidates"][0].update(score=float("inf")),
                         lambda value: value["candidates"][0].update(color="#123456")]
            for mutate in mutations:
                with self.subTest(mutate=mutate):
                    contract = json.loads(json.dumps(baseline)); mutate(contract)
                    accepted = []
                    for validator in (
                        lambda: self.prompt_contract.validate_background_contract(contract),
                        lambda: self.generator_contract.validate_background_contract(contract, screen_id="dashboard", asset_id="glass-orb"),
                        lambda: self.preparer.validate_background_contract(contract, screen_id="dashboard", asset_id="glass-orb"),
                    ):
                        try: validator(); accepted.append(True)
                        except (self.prompt_contract.AssetPromptError, self.generator_contract.AssetPromptError,
                                self.preparer.PreparationError): accepted.append(False)
                    self.assertEqual(accepted, [accepted[0]] * 3)

    def test_preparation_rejects_image_over_pixel_budget_before_decode(self):
        class OversizedImage:
            size = (self.preparer.MAX_IMAGE_PIXELS + 1, 1)
            def __enter__(inner): return inner
            def __exit__(inner, *args): return False
            def load(inner): raise AssertionError("oversized image must not decode")
        strategy = {"needs_transparency": True, "mode": "white_to_alpha",
                    "threshold": 248, "feather": 8, "edge_contract": 0, "padding": 1}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(self.preparer.Image, "open", return_value=OversizedImage()):
            with self.assertRaises(self.preparer.PreparationError):
                self.preparer.prepare_bytes(b"png", Path(tmp) / "output.png", strategy)

    def test_preparation_rejects_oversized_png_header(self):
        output = io.BytesIO(); Image.new("RGB", (1, 1), "red").save(output, format="PNG")
        source = bytearray(output.getvalue())
        source[16:24] = struct.pack(">II", 5000, 5000)
        source[29:33] = struct.pack(">I", zlib.crc32(source[12:29]) & 0xffffffff)
        strategy = {"needs_transparency": True, "mode": "white_to_alpha",
                    "threshold": 248, "feather": 8, "edge_contract": 0, "padding": 1}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(self.preparer.PreparationError):
                self.preparer.prepare_bytes(bytes(source), Path(tmp) / "output.png", strategy)

    def test_invalid_or_stale_raw_validation_publishes_nothing(self):
        for mutation in ("failed", "raw_checksum", "contract_checksum", "revision"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
                metadata_path = root / ".pixsembly/assets/raw/dashboard/glass-orb.png.json"
                metadata = json.loads(metadata_path.read_text())
                if mutation == "failed":
                    metadata["background_validation"]["status"] = "failed"
                elif mutation == "raw_checksum":
                    metadata["background_validation"]["raw_checksum"] = "sha256:" + "b" * 64
                elif mutation == "contract_checksum":
                    metadata["background_validation"]["contract_checksum"] = "sha256:" + "c" * 64
                else:
                    manifest = json.loads(manifest_path.read_text())
                    next(record for record in manifest["outputs"] if record.get("kind") == "background_contract")["revision"] = 2
                    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
                before = manifest_path.read_bytes()

                self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)
                self.assert_no_preparation_residue(root, manifest_path, before)

    def test_task5_plan_acceptance_parity_and_task8_extension(self):
        mutations = [
            lambda plan: None,
            lambda plan: plan.update(schema_version="2.0"),
            lambda plan: plan.update(review_round=True),
            lambda plan: plan["screens"][0].update(width="100"),
            lambda plan: plan["screens"][0].update(checksum="bad"),
            lambda plan: plan["screens"][0]["assets"][0].update(storage={"final_path": "../bad.png"}),
            lambda plan: plan["screens"][0]["assets"][0].update(history=[{"round": 0, "action": "x", "note": "x"}]),
            lambda plan: plan["screens"].append(json.loads(json.dumps(plan["screens"][0]))),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.write_workspace(root, [("glass-orb", "key_color")])
                extended = json.loads((root / ".pixsembly/assets/assets-plan.json").read_text())
                mutate(extended)
                upstream = json.loads(json.dumps(extended))
                for screen in upstream.get("screens", []):
                    for asset in screen.get("assets", []):
                        asset.pop("background_strategy", None)
                try:
                    self.asset_plan.validate_plan(upstream)
                    task5_ok = True
                except self.asset_plan.PixsemblyError:
                    task5_ok = False
                try:
                    self.prompt_contract.validate_plan(upstream, root)
                    task6_ok = True
                except self.prompt_contract.AssetPromptError:
                    task6_ok = False
                try:
                    self.preparer.validate_plan(extended, root)
                    consumer_ok = True
                except self.preparer.PreparationError:
                    consumer_ok = False
                self.assertEqual(task6_ok, task5_ok)
                self.assertEqual(consumer_ok, task5_ok)

    def test_task6_manifest_acceptance_parity(self):
        mutations = [
            lambda manifest: None,
            lambda manifest: manifest.update(status="paused"),
            lambda manifest: manifest.update(revision=True),
            lambda manifest: manifest.update(inputs={}),
            lambda manifest: manifest.update(outputs=[None]),
            lambda manifest: manifest.update(errors={}),
            lambda manifest: manifest.update(created_by=""),
            lambda manifest: manifest.update(mode="batch"),
            lambda manifest: manifest.update(approval={"required": True, "status": "approved", "approved_by": "automation"}),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
                manifest = json.loads(manifest_path.read_text())
                mutate(manifest)
                try:
                    self.prompt_contract.validate_manifest(manifest)
                    producer_ok = True
                except self.prompt_contract.AssetPromptError:
                    producer_ok = False
                try:
                    self.preparer.require_approval(manifest)
                    consumer_ok = True
                except self.preparer.PreparationError:
                    consumer_ok = False
                self.assertEqual(consumer_ok, producer_ok)

    def test_manifest_contract_rejects_public_shape_and_type_mutations(self):
        mutations = [
            lambda manifest: manifest.update(extra=True),
            lambda manifest: manifest.update(status="paused"),
            lambda manifest: manifest.update(revision=True),
            lambda manifest: manifest.update(inputs={}),
            lambda manifest: manifest.update(outputs=[None]),
            lambda manifest: manifest.update(errors={}),
            lambda manifest: manifest.update(created_by=""),
            lambda manifest: manifest.update(mode="batch"),
            lambda manifest: manifest.update(approval={"required": True, "status": "approved", "approved_by": "automation"}),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
                manifest = json.loads(manifest_path.read_text())
                mutate(manifest)
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                before = manifest_path.read_bytes()
                self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)
                self.assert_no_preparation_residue(root, manifest_path, before)

    def test_background_strategy_requires_exact_mode_specific_schema(self):
        mutations = [
            lambda strategy: strategy.update(extra=True),
            lambda strategy: strategy.pop("threshold"),
            lambda strategy: strategy.update(padding=True),
            lambda strategy: strategy.update(despill="yes"),
            lambda strategy: strategy.update(needs_transparency=False),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
                plan_path = root / ".pixsembly/assets/assets-plan.json"
                plan = json.loads(plan_path.read_text())
                mutate(plan["screens"][0]["assets"][0]["background_strategy"])
                plan_path.write_text(json.dumps(plan), encoding="utf-8")
                before = manifest_path.read_bytes()
                self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)
                self.assert_no_preparation_residue(root, manifest_path, before)

        for forbidden in ({"color": "#00ff00"}, {"threshold": 1}, {"padding": 1}):
            with self.subTest(opaque=forbidden), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manifest_path = self.write_workspace(root, [("backdrop", "opaque")])
                plan_path = root / ".pixsembly/assets/assets-plan.json"
                plan = json.loads(plan_path.read_text())
                plan["screens"][0]["assets"][0]["background_strategy"].update(forbidden)
                plan_path.write_text(json.dumps(plan), encoding="utf-8")
                before = manifest_path.read_bytes()
                self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)
                self.assert_no_preparation_residue(root, manifest_path, before)

    def test_key_color_transparency_preserves_white_and_removes_chroma_fringe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_workspace(root, [("glass-orb", "key_color")])

            self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 0)

            with Image.open(root / ".pixsembly/assets/prepared/dashboard/glass-orb.png") as output:
                self.assertEqual(output.mode, "RGBA")
                self.assertEqual(output.size, (8, 8))
                alpha = output.getchannel("A")
                self.assertEqual(alpha.getbbox(), (1, 1, 7, 7))
                self.assertEqual(output.getpixel((0, 0))[3], 0)
                self.assertEqual(output.getpixel((4, 4))[:3], (255, 255, 255))
                self.assertGreater(output.getpixel((4, 4))[3], 240)
                for y in range(output.height):
                    for x in range(output.width):
                        red, green, blue, value = output.getpixel((x, y))
                        if 0 < value < 255:
                            self.assertLessEqual(green - max(red, blue), 12)

    def test_edge_contraction_then_despill_cleans_new_semitransparent_pixels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.png"
            output = root / "output.png"
            image = Image.new("RGB", (7, 7), (0, 255, 0))
            pixels = image.load()
            for y in range(1, 6):
                for x in range(1, 6):
                    pixels[x, y] = ((50, 220, 50) if x in (1, 5) or y in (1, 5)
                                    else (80, 170, 80))
            pixels[3, 3] = (255, 255, 255)
            image.save(source)
            strategy = {"needs_transparency": True, "mode": "key_color", "color": "#00ff00",
                        "threshold": 24, "feather": 96, "despill": True,
                        "edge_contract": 1, "padding": 1}

            self.preparer.prepare(source, output, strategy)

            with Image.open(output) as prepared:
                self.assertEqual(prepared.getpixel((2, 2))[:3], (255, 255, 255))
                self.assertGreater(prepared.getpixel((2, 2))[3], 240)
                semitransparent = [prepared.getpixel((x, y)) for y in range(prepared.height)
                                   for x in range(prepared.width) if 0 < prepared.getpixel((x, y))[3] < 255]
                self.assertTrue(semitransparent)
                for red, green, blue, _ in semitransparent:
                    self.assertLessEqual(green - max(red, blue), 12)

    def test_white_to_alpha_only_removes_edge_connected_white(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_workspace(root, [("white-glass", "white_to_alpha")])

            self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 0)

            with Image.open(root / ".pixsembly/assets/prepared/dashboard/white-glass.png") as output:
                self.assertEqual(output.getpixel((0, 0))[3], 0)
                self.assertEqual(output.getpixel((3, 3))[:3], (255, 255, 255))
                self.assertGreater(output.getpixel((3, 3))[3], 240)

    def test_opaque_input_is_byte_for_byte_passed_through_without_alpha(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("hero-backdrop", "opaque")])
            source = root / ".pixsembly/assets/raw/dashboard/hero-backdrop.png"

            self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 0)

            output = root / ".pixsembly/assets/prepared/dashboard/hero-backdrop.png"
            self.assertEqual(output.read_bytes(), source.read_bytes())
            with Image.open(output) as opened:
                self.assertEqual(opened.mode, "RGB")
            metadata = json.loads(output.with_suffix(".png.json").read_text())
            self.assertEqual(metadata["state"], "post_processed")
            self.assertEqual(metadata["background_strategy"]["mode"], "opaque")
            manifest = json.loads(manifest_path.read_text())
            record = next(item for item in manifest["outputs"] if item["kind"] == "prepared_asset")
            self.assertEqual(record["path"], "assets/prepared/dashboard/hero-backdrop.png")

    def test_strategy_is_required_and_never_guessed_from_white_pixels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("white-glass", "white_to_alpha")])
            plan_path = root / ".pixsembly/assets/assets-plan.json"
            plan = json.loads(plan_path.read_text())
            del plan["screens"][0]["assets"][0]["background_strategy"]
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            before = manifest_path.read_bytes()

            self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)

            self.assertFalse((root / ".pixsembly/assets/prepared").exists())
            self.assertEqual(manifest_path.read_bytes(), before)

    def test_key_color_strategy_is_derived_from_approved_contract_when_plan_has_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_workspace(root, [("glass-orb", "key_color")])
            plan_path = root / ".pixsembly/assets/assets-plan.json"
            plan = json.loads(plan_path.read_text()); del plan["screens"][0]["assets"][0]["background_strategy"]
            plan_path.write_text(json.dumps(plan))
            self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 0)
            metadata = json.loads((root / ".pixsembly/assets/prepared/dashboard/glass-orb.png.json").read_text())
            self.assertEqual(metadata["background_strategy"]["mode"], "key_color")

    def test_outputs_are_immutable_and_batch_preflighted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color"), ("owned", "opaque")])
            prepared = root / ".pixsembly/assets/prepared/dashboard"
            prepared.mkdir(parents=True)
            owned = prepared / "owned.png"
            owned.write_bytes(b"user-owned")
            before = manifest_path.read_bytes()

            self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)

            self.assertEqual(owned.read_bytes(), b"user-owned")
            self.assertFalse((prepared / "glass-orb.png").exists())
            self.assertEqual(manifest_path.read_bytes(), before)

    def test_symlink_destination_escape_is_rejected_before_writes(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside_tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
            before = manifest_path.read_bytes()
            (root / ".pixsembly/assets/prepared").symlink_to(Path(outside_tmp), target_is_directory=True)

            self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)

            self.assertEqual(list(Path(outside_tmp).rglob("*")), [])
            self.assertEqual(manifest_path.read_bytes(), before)

    def test_raw_source_rejects_symlink_leaf_even_when_checksum_matches(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside_tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
            raw = root / ".pixsembly/assets/raw/dashboard/glass-orb.png"
            outside = Path(outside_tmp) / "same.png"
            outside.write_bytes(raw.read_bytes())
            raw.unlink()
            raw.symlink_to(outside)
            before = manifest_path.read_bytes()

            self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)

            self.assert_no_preparation_residue(root, manifest_path, before)

    def test_raw_source_rejects_parent_symlink_into_other_pixsembly_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
            raw_parent = root / ".pixsembly/assets/raw/dashboard"
            relocated = root / ".pixsembly/assets/refs/raw-relocated"
            raw_parent.rename(relocated)
            raw_parent.symlink_to(relocated, target_is_directory=True)
            before = manifest_path.read_bytes()

            self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)

            self.assert_no_preparation_residue(root, manifest_path, before)

    def test_manifest_commit_failure_rolls_back_artifacts_and_temporary_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
            before = manifest_path.read_bytes()

            with mock.patch.object(Path, "replace", side_effect=OSError("injected commit failure")):
                self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)

            self.assertEqual(manifest_path.read_bytes(), before)
            self.assertFalse(manifest_path.with_name(".manifest.json.tmp").exists())
            self.assertEqual(list((root / ".pixsembly/assets/prepared").rglob("*.png")), [])

    def test_transaction_creation_failure_closes_preopened_descriptors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
            before = manifest_path.read_bytes()
            opened: list[int] = []
            real_open = self.preparer.os.open

            def tracked_open(*args, **kwargs):
                descriptor = real_open(*args, **kwargs)
                opened.append(descriptor)
                return descriptor

            with mock.patch.object(self.preparer.os, "open", side_effect=tracked_open), \
                 mock.patch.object(self.preparer.tempfile, "mkdtemp", side_effect=OSError("injected txn failure")):
                self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)

            self.assertTrue(opened)
            for descriptor in opened:
                with self.assertRaises(OSError):
                    os.fstat(descriptor)
            self.assert_no_preparation_residue(root, manifest_path, before)

    def test_destination_mkdir_failure_closes_prior_descriptor_without_transaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("first", "key_color"), ("second", "opaque")])
            before = manifest_path.read_bytes()
            (root / ".pixsembly/assets/prepared/dashboard").mkdir(parents=True)
            opened: list[int] = []
            real_open = self.preparer.os.open
            real_mkdir = Path.mkdir
            mkdir_calls = 0

            def tracked_open(*args, **kwargs):
                descriptor = real_open(*args, **kwargs)
                opened.append(descriptor)
                return descriptor

            def fail_second_mkdir(path, *args, **kwargs):
                nonlocal mkdir_calls
                if "assets/prepared" in path.as_posix():
                    mkdir_calls += 1
                    if mkdir_calls == 2:
                        raise OSError("injected mkdir failure")
                return real_mkdir(path, *args, **kwargs)

            with mock.patch.object(self.preparer.os, "open", side_effect=tracked_open), \
                 mock.patch.object(Path, "mkdir", new=fail_second_mkdir):
                self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)

            self.assertTrue(opened)
            for descriptor in opened:
                with self.assertRaises(OSError):
                    os.fstat(descriptor)
            self.assert_no_preparation_residue(root, manifest_path, before)

    def test_destination_leaf_race_closes_current_descriptor_and_preserves_owner_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
            before = manifest_path.read_bytes()
            destination_parent = root / ".pixsembly/assets/prepared/dashboard"
            raced_leaf = destination_parent / "glass-orb.png"
            destination_descriptors: list[int] = []
            closed: list[int] = []
            real_open = self.preparer.os.open
            real_close = self.preparer.os.close

            def open_then_race(path, flags, *args, **kwargs):
                descriptor = real_open(path, flags, *args, **kwargs)
                if isinstance(path, Path) and path.as_posix().endswith("/.pixsembly/assets/prepared/dashboard"):
                    closed.clear()
                    destination_descriptors.append(descriptor)
                    raced_leaf.write_bytes(b"race-owned")
                return descriptor

            def track_close(descriptor):
                closed.append(descriptor)
                return real_close(descriptor)

            with mock.patch.object(self.preparer.os, "open", side_effect=open_then_race), \
                 mock.patch.object(self.preparer.os, "close", side_effect=track_close):
                self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)

            self.assertEqual(len(destination_descriptors), 1)
            descriptor = destination_descriptors[0]
            self.assertIn(descriptor, closed)
            with self.assertRaises(OSError):
                os.fstat(descriptor)
            self.assertEqual(raced_leaf.read_bytes(), b"race-owned")
            self.assertFalse(raced_leaf.with_suffix(".png.json").exists())
            self.assertEqual(list((root / ".pixsembly/assets").glob(".prepared-assets-txn-*")), [])
            self.assertEqual(manifest_path.read_bytes(), before)

    def test_manifest_read_failure_creates_no_transaction_or_descriptor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = self.write_workspace(root, [("glass-orb", "key_color")])
            before = manifest_path.read_bytes()
            with mock.patch.object(self.preparer, "read_object", side_effect=self.preparer.PreparationError("injected read failure")), \
                 mock.patch.object(self.preparer.os, "open") as open_call, \
                 mock.patch.object(self.preparer.tempfile, "mkdtemp") as txn_call:
                self.assertEqual(self.preparer.cli_main(["prepare-assets", "--project-root", str(root)]), 1)
            open_call.assert_not_called()
            txn_call.assert_not_called()
            self.assert_no_preparation_residue(root, manifest_path, before)

    def test_preparation_module_is_self_contained_and_provider_free(self):
        text = PREPARATION_MODULE_PATH.read_text(encoding="utf-8")
        for forbidden in ("image_providers", "generate_image", "planning-image-assets", "generating-image-assets"):
            self.assertNotIn(forbidden, text)
        help_text = self.preparer.build_parser().format_help()
        self.assertIn("prepare-assets", help_text)

    def test_preparation_skill_requires_revision_bound_validation_and_boundary_removal(self):
        text = (ROOT / "skills/preparing-transparent-assets/SKILL.md").read_text(encoding="utf-8").lower()
        for phrase in ("background contract", "raw checksum", "boundary-connected",
                       "isolated", "contract revision", "validation", "pixel budget",
                       "feather pixels never propagate"):
            self.assertIn(phrase, text)

if __name__ == "__main__":
    unittest.main()
