from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "skills/planning-image-assets/scripts/asset_plan.py"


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

    def test_import_alias_preserves_explicit_directives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.init_project(root)
            self.assertEqual(self.asset_plan.cli_main([
                "import", "--project-root", str(root), "--candidates", str(self.candidates(root)),
                "--include", "acme-logo", "--exclude", "analytics-chart",
            ]), 0)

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


if __name__ == "__main__":
    unittest.main()
