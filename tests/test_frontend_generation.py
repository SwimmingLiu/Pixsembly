from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/generating-frontend/scripts/generate_frontend.py"


def load_module():
    spec = importlib.util.spec_from_file_location("generate_frontend", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load frontend generator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sample_ir() -> dict:
    return {
        "schema_version": "1.0",
        "project": {"id": "acme", "name": "Acme"},
        "screen": {"id": "home", "name": "Home"},
        "viewport": {"width": 1440, "height": 900, "unit": "px"},
        "breakpoints": [{"id": "mobile", "max_width": 767}],
        "design_tokens": {
            "colors": {"surface": "#ffffff", "text": "#17212b", "accent": "#6750a4"},
            "spacing": {"section": 64, "card_gap": 24},
            "typography": {"display": {"family": "Inter", "size": 48, "weight": 700}},
            "radii": {"card": 12},
        },
        "component_tree": {
            "id": "home-page", "type": "page", "layout": {"mode": "flow", "direction": "column"},
            "children": [
                {"id": "hero", "type": "section", "layout": {"mode": "flow", "direction": "column"},
                 "children": [
                    {"id": "title", "type": "heading", "text": "Ship clearer analytics"},
                    {"id": "copy", "type": "text", "text": "A useful dashboard for every team."},
                    {"id": "orb", "type": "asset", "asset_id": "hero-orb",
                     "layout": {"mode": "absolute", "anchor": "hero"}},
                 ]},
                {"id": "features", "type": "list", "layout": {"mode": "grid", "columns": 3},
                 "responsive": [{"breakpoint": "mobile", "changes": {"columns": 1}}],
                 "children": [{"id": "card", "type": "card", "text": "Live metrics"}]},
            ],
        },
        "asset_bindings": [{"asset_id": "hero-orb", "component_id": "orb",
                            "prepared_path": "assets/prepared/home/hero-orb.png",
                            "fit": "contain", "alt": "Glass analytics orb"}],
        "interactions": [], "confidence": 0.95, "source_references": [],
    }


class StackSelectionTests(unittest.TestCase):
    def test_explicit_adapter_takes_precedence(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(json.dumps({"dependencies": {"vue": "^3"}}))
            self.assertEqual(module.select_adapter(root, "react"), "react")

    def test_detects_react_and_vue_dependencies(self):
        module = load_module()
        for dependency, expected in (("react", "react"), ("vue", "vue")):
            with self.subTest(dependency=dependency), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "package.json").write_text(json.dumps({"dependencies": {dependency: "latest"}}))
                self.assertEqual(module.detect_stack(root), expected)
                self.assertEqual(module.select_adapter(root, None), expected)

    def test_mixed_framework_dependencies_are_ambiguous(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(json.dumps({"dependencies": {"react": "latest", "vue": "latest"}}))
            self.assertIsNone(module.detect_stack(root))
            with self.assertRaisesRegex(module.FrontendGenerationError, "ambiguous"):
                module.select_adapter(root, None)

    def test_html_fallback_is_only_for_empty_targets(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(module.select_adapter(root, None), "html")
            (root / "README.md").write_text("owned by user")
            with self.assertRaisesRegex(module.FrontendGenerationError, "non-empty"):
                module.select_adapter(root, None)


class GenerationTests(unittest.TestCase):
    def test_owner_publication_rejects_symlinked_frontend_parent_without_external_write(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_directory:
            target = Path(directory); outside = Path(outside_directory)
            (target / ".pixsembly").mkdir(); (target / ".pixsembly/frontend").symlink_to(outside, target_is_directory=True)
            with self.assertRaises((OSError, module.FrontendGenerationError)):
                module.generate(sample_ir(), target, "html", None)
            self.assertEqual(list(outside.iterdir()), [])

    def test_css_has_exact_leading_header_and_regenerates_after_token_change(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            module.generate(sample_ir(), target, "vue", None)
            css_path = target / "src/styles/pixsembly.css"
            self.assertTrue(css_path.read_text(encoding="utf-8").startswith(
                "/* Generated by Pixsembly. Safe to regenerate. */\n"
            ))
            changed = sample_ir()
            changed["design_tokens"]["colors"]["surface"] = "#f5f5f5"
            module.generate(changed, target, "vue", None)
            self.assertIn("--color-surface: #f5f5f5", css_path.read_text(encoding="utf-8"))
            report = json.loads((target / ".pixsembly/frontend/generation-report.json").read_text())
            self.assertIn("src/styles/pixsembly.css", report["updated"])

    def test_generates_each_internal_adapter_with_assets_and_responsive_css(self):
        module = load_module()
        expected = {"react": "src/components/Home.tsx", "vue": "src/components/Home.vue", "html": "index.html"}
        for adapter, page in expected.items():
            with self.subTest(adapter=adapter), tempfile.TemporaryDirectory() as directory:
                target = Path(directory)
                paths = module.generate(sample_ir(), target, adapter, None)
                self.assertIn(target / page, paths)
                text = (target / page).read_text(encoding="utf-8")
                css = (target / "src/styles/pixsembly.css").read_text(encoding="utf-8")
                self.assertIn("assets/prepared/home/hero-orb.png", text)
                self.assertIn("@media (max-width: 767px)", css)
                self.assertIn("--color-surface: #ffffff", css)
                self.assertNotIn("position: absolute", css.split("[data-component-id=\"features\"]")[1])

    def test_applies_text_and_style_corrections_without_mutating_ir(self):
        module = load_module()
        ir = sample_ir()
        original = json.dumps(ir, sort_keys=True)
        corrections = {"text": {"title": "Corrected headline"},
                       "styles": {"features": {"gap": "32px"}}}
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            module.generate(ir, target, "html", corrections)
            page = (target / "index.html").read_text(encoding="utf-8")
            css = (target / "src/styles/pixsembly.css").read_text(encoding="utf-8")
        self.assertIn("Corrected headline", page)
        self.assertIn("gap: 32px", css)
        self.assertEqual(json.dumps(ir, sort_keys=True), original)

    def test_reserved_root_correction_targets_actual_component_tree_id(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            module.generate(sample_ir(), target, "html", {"text": {}, "styles": {"$root": {"transform": "translate(2px, 0px)"}}})
            css = (target / "src/styles/pixsembly.css").read_text()
        self.assertIn('[data-component-id="home-page"]', css)
        self.assertIn("transform: translate(2px, 0px)", css)

    def test_refuses_unowned_overwrite_and_reports_conflict(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            path = target / "src/components/Home.tsx"
            path.parent.mkdir(parents=True)
            path.write_text("user code", encoding="utf-8")
            with self.assertRaisesRegex(module.FrontendGenerationError, "unowned"):
                module.generate(sample_ir(), target, "react", None)
            report = json.loads((target / ".pixsembly/frontend/generation-report.json").read_text())
            self.assertEqual(report["conflicted"], ["src/components/Home.tsx"])
            self.assertEqual(path.read_text(), "user code")

    def test_marker_text_away_from_exact_leading_header_does_not_claim_ownership(self):
        module = load_module()
        cases = {
            "react": ("src/components/Home.tsx", "// user file\nconst note = 'Generated by Pixsembly';\n"),
            "vue": ("src/components/Home.vue", "<!-- user file -->\n<p>Generated by Pixsembly</p>\n"),
            "html": ("index.html", "<!doctype html>\n<!-- Generated by Pixsembly. Safe to regenerate. -->\n<p>user file</p>\n"),
        }
        for adapter, (relative, content) in cases.items():
            with self.subTest(adapter=adapter), tempfile.TemporaryDirectory() as directory:
                target = Path(directory)
                path = target / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(module.FrontendGenerationError, "unowned"):
                    module.generate(sample_ir(), target, adapter, None)
                self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_overwrite_updates_and_report_tracks_all_outcomes(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            first = module.generate(sample_ir(), target, "html", None)
            second = module.generate(sample_ir(), target, "html", None)
            self.assertEqual(first, second)
            report = json.loads((target / ".pixsembly/frontend/generation-report.json").read_text())
            self.assertTrue(report["skipped"])
            changed = sample_ir()
            changed["component_tree"]["children"][0]["children"][0]["text"] = "Updated"
            module.generate(changed, target, "html", None, overwrite=True)
            report = json.loads((target / ".pixsembly/frontend/generation-report.json").read_text())
            self.assertIn("index.html", report["updated"])


if __name__ == "__main__":
    unittest.main()
