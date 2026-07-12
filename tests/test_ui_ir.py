from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "extracting-ui-ir" / "scripts" / "write_ui_ir.py"


def load_module():
    spec = importlib.util.spec_from_file_location("write_ui_ir", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load UI IR writer")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def candidate(asset_id: str = "hero-orb") -> dict:
    return {
        "project": {"id": "acme", "name": "Acme"},
        "screen": {"id": "home", "name": "Home"},
        "viewport": {"width": 1440, "height": 1200, "unit": "px"},
        "breakpoints": [
            {"id": "mobile", "max_width": 767},
            {"id": "desktop", "min_width": 768},
        ],
        "design_tokens": {
            "colors": {"surface": "#ffffff", "text": "#17212b"},
            "spacing": {"section": 96, "card_gap": 24},
            "typography": {"display": {"family": "Inter", "size": 64, "weight": 700}},
            "radii": {"card": 8},
        },
        "component_tree": {
            "id": "home-page",
            "type": "page",
            "layout": {"mode": "flow", "direction": "column"},
            "children": [
                {
                    "id": "hero",
                    "type": "section",
                    "layout": {"mode": "flow", "direction": "column"},
                    "responsive": [{"breakpoint": "mobile", "changes": {"padding": 24}}],
                    "children": [
                        {"id": "hero-title", "type": "heading", "text": "Ship clearer analytics"},
                        {
                            "id": "hero-art",
                            "type": "asset",
                            "asset_id": asset_id,
                            "layout": {"mode": "absolute", "anchor": "hero"},
                        },
                    ],
                },
                {
                    "id": "feature-grid",
                    "type": "list",
                    "layout": {"mode": "grid", "columns": 3},
                    "responsive": [{"breakpoint": "mobile", "changes": {"columns": 1}}],
                    "children": [{"id": "feature-card-1", "type": "card", "text": "Live metrics"}],
                },
            ],
        },
        "asset_bindings": [
            {
                "asset_id": asset_id,
                "component_id": "hero-art",
                "prepared_path": f"assets/prepared/home/{asset_id}.png",
                "fit": "contain",
                "alt": "Glass analytics orb",
            }
        ],
        "interactions": [],
        "confidence": 0.94,
        "source_references": [
            {
                "id": "mockup-home-r2",
                "kind": "confirmed_mockup",
                "path": "design/mockups/home/2.png",
                "checksum": "sha256:" + "a" * 64,
            },
            {
                "id": "prepared-hero-orb",
                "kind": "prepared_asset",
                "asset_id": asset_id,
                "path": f"assets/prepared/home/{asset_id}.png",
                "checksum": "sha256:" + "b" * 64,
            },
        ],
    }


def write_upstream(root: Path, *, asset_id: str = "hero-orb") -> tuple[Path, Path, Path, Path]:
    design_manifest = root / ".pixsembly/design/manifest.json"
    asset_plan = root / ".pixsembly/assets/assets-plan.json"
    assets_manifest = root / ".pixsembly/assets/manifest.json"
    candidate_path = root / "candidate.json"
    for path in (design_manifest, asset_plan, assets_manifest):
        path.parent.mkdir(parents=True, exist_ok=True)
    design_manifest.write_text(json.dumps({
        "schema_version": "1.0", "stage": "design", "status": "completed", "mode": "interactive",
        "revision": 3, "inputs": [], "outputs": [
        {"path": "design/mockups/home/2.png", "sha256": "a" * 64},
        {"path": "design/mockups/home/2.png.json", "sha256": "e" * 64}],
        "approval": {"required": True, "status": "approved", "approved_by": "owner"},
        "errors": [], "created_by": "generating-ui-mockups",
    }), encoding="utf-8")
    asset_plan.write_text(json.dumps({
        "schema_version": "1.0", "stage": "assets", "status": "awaiting_approval", "review_round": 2,
        "project_name": "Acme", "screens": [{"id": "home", "source_image": "/tmp/home.png",
        "width": 1440, "height": 1200, "checksum": "sha256:" + "c" * 64,
        "assets": [{"id": asset_id, "status": "confirmed"}]}],
    }), encoding="utf-8")
    assets_manifest.write_text(json.dumps({
        "schema_version": "1.0", "stage": "assets", "status": "awaiting_approval", "mode": "interactive",
        "revision": 4, "inputs": [], "outputs": [{"kind": "prepared_asset", "status": "completed",
        "state": "post_processed", "screen_id": "home", "asset_id": asset_id,
        "path": f"assets/prepared/home/{asset_id}.png", "checksum": "sha256:" + "b" * 64,
        "source_checksum": "sha256:" + "d" * 64, "background_strategy": {"mode": "opaque"}}],
        "approval": {"required": True, "status": "approved", "approved_by": "owner"},
        "errors": [], "created_by": "preparing-transparent-assets",
    }), encoding="utf-8")
    candidate_path.write_text(json.dumps(candidate(asset_id)), encoding="utf-8")
    return design_manifest, asset_plan, assets_manifest, candidate_path


class UiIrWriterTests(unittest.TestCase):
    def test_writes_versioned_schema_shaped_ir_with_stable_ids_and_evidence(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            destination = module.write_ui_ir(root, source, design, plan, assets, "home")
            value = json.loads(destination.read_text(encoding="utf-8"))

        self.assertEqual(destination, root.resolve() / ".pixsembly/ui-ir/screens/home.json")
        self.assertEqual(value["schema_version"], "1.0")
        self.assertEqual(set(value), {"schema_version", "project", "screen", "viewport", "breakpoints",
                         "design_tokens", "component_tree", "asset_bindings", "interactions", "confidence",
                         "source_references"})
        self.assertEqual(value["component_tree"]["children"][0]["id"], "hero")
        self.assertEqual(value["asset_bindings"][0]["prepared_path"], "assets/prepared/home/hero-orb.png")
        self.assertEqual(value["source_references"][0]["kind"], "confirmed_mockup")

    def test_rejects_duplicate_component_ids(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            value = candidate()
            value["component_tree"]["children"][1]["id"] = "hero"
            source.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(module.UiIrError, "duplicate component id: hero"):
                module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_rejects_asset_absent_from_confirmed_plan(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            value = candidate("unplanned-orb")
            source.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(module.UiIrError, "asset is not confirmed in plan: unplanned-orb"):
                module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_rejects_binding_path_not_backed_by_prepared_manifest(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            value = candidate()
            value["asset_bindings"][0]["prepared_path"] = "assets/prepared/home/other.png"
            source.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(module.UiIrError, "prepared path does not match manifest"):
                module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_rejects_framework_code_and_validation_stage_corrections(self):
        module = load_module()
        for field, value, pattern in [
            ("framework_code", "<main />", "unsupported candidate fields"),
            ("validation_corrections", [], "unsupported candidate fields"),
        ]:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                design, plan, assets, source = write_upstream(root)
                payload = candidate()
                payload[field] = value
                source.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(module.UiIrError, pattern):
                    module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_rejects_absolute_positioning_for_normal_flow_components(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            value = candidate()
            value["component_tree"]["children"][1]["layout"] = {"mode": "absolute", "anchor": "page"}
            source.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(module.UiIrError, "absolute layout requires a layered component"):
                module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_rejects_malformed_viewport_tokens_breakpoints_and_responsive_references(self):
        module = load_module()
        mutations = [
            (lambda value: value.update(viewport={"width": 1440}), "viewport must contain"),
            (lambda value: value.update(design_tokens={"colors": {}}), "design tokens missing"),
            (lambda value: value.update(breakpoints=[]), "breakpoints must be non-empty"),
            (lambda value: value["component_tree"]["children"][0]["responsive"][0].update(breakpoint="tablet"),
             "unknown responsive breakpoint"),
            (lambda value: value["component_tree"]["children"][1]["layout"].update(mode="canvas"),
             "unsupported layout mode"),
        ]
        for mutate, pattern in mutations:
            with self.subTest(pattern=pattern), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                design, plan, assets, source = write_upstream(root)
                value = candidate()
                mutate(value)
                source.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaisesRegex(module.UiIrError, pattern):
                    module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_destination_is_immutable_and_candidate_path_is_confined(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            destination = module.write_ui_ir(root, source, design, plan, assets, "home")
            original = destination.read_bytes()
            with self.assertRaisesRegex(module.UiIrError, "refusing to overwrite"):
                module.write_ui_ir(root, source, design, plan, assets, "home")
            self.assertEqual(destination.read_bytes(), original)
            outside = root.parent / "outside-candidate.json"
            outside.write_text(json.dumps(candidate()), encoding="utf-8")
            self.addCleanup(outside.unlink, missing_ok=True)
            with self.assertRaisesRegex(module.UiIrError, "candidate must be inside project root"):
                module.write_ui_ir(root, outside, design, plan, assets, "other")

    def test_atomic_failure_leaves_no_output_or_temporary_file(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            with mock.patch.object(os, "link", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    module.write_ui_ir(root, source, design, plan, assets, "home")
            output_dir = root / ".pixsembly/ui-ir/screens"
            self.assertFalse((output_dir / "home.json").exists())
            self.assertEqual(list(output_dir.glob(".*.tmp")), [])

    def test_publish_race_and_output_symlink_cannot_overwrite_or_escape(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            destination = root / ".pixsembly/ui-ir/screens/home.json"
            original_link = os.link

            def create_racer(source_path, destination_path):
                Path(destination_path).write_text("owner", encoding="utf-8")
                return original_link(source_path, destination_path)

            with mock.patch.object(module.os, "link", side_effect=create_racer):
                with self.assertRaises(FileExistsError):
                    module.write_ui_ir(root, source, design, plan, assets, "home")
            self.assertEqual(destination.read_text(encoding="utf-8"), "owner")

        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_directory:
            root = Path(directory)
            outside = Path(outside_directory)
            design, plan, assets, source = write_upstream(root)
            output_parent = root / ".pixsembly/ui-ir"
            output_parent.mkdir(parents=True)
            (output_parent / "screens").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(module.UiIrError, "output directory escapes project root"):
                module.write_ui_ir(root, source, design, plan, assets, "home")
            self.assertEqual(list(outside.iterdir()), [])

        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_directory:
            root = Path(directory)
            outside = Path(outside_directory)
            design, plan, assets, source = write_upstream(root)
            ui_ir = root / ".pixsembly/ui-ir"
            ui_ir.symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(module.UiIrError, "output directory escapes project root"):
                module.write_ui_ir(root, source, design, plan, assets, "home")
            self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
