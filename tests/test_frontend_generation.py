from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
import os
from unittest import mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/generating-frontend/scripts/generate_frontend.py"
VALIDATOR = ROOT / "skills/validating-ui-ir/scripts/validate_ui_ir.py"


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


def write_validated_evidence(root: Path, *, mode: str = "interactive") -> Path:
    value = sample_ir()
    value["component_tree"]["children"][0]["children"] = value["component_tree"]["children"][0]["children"][:2]
    value["asset_bindings"] = []
    mockup = root / ".pixsembly/design/mockups/home/1.png"
    mockup.parent.mkdir(parents=True); mockup.write_bytes(b"mockup")
    import hashlib
    value["source_references"] = [{"id": "mockup-home", "kind": "confirmed_mockup",
        "path": "design/mockups/home/1.png", "checksum": "sha256:" + hashlib.sha256(mockup.read_bytes()).hexdigest()}]
    source = root / ".pixsembly/ui-ir/screens/home.json"
    source.parent.mkdir(parents=True); source.write_text(json.dumps(value), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("validate_ui_ir_for_frontend", VALIDATOR)
    validator = importlib.util.module_from_spec(spec); spec.loader.exec_module(validator)
    validator.validate_ui_ir(root, source, "home")
    manifest_path = root / ".pixsembly/ui-ir/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if mode == "automatic":
        manifest["mode"] = "automatic"; manifest["approval"]["approved_by"] = "automation"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return source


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
                module._generate_files(sample_ir(), target, "html", None)
            self.assertEqual(list(outside.iterdir()), [])

    def test_css_has_exact_leading_header_and_regenerates_after_token_change(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            module._generate_files(sample_ir(), target, "vue", None)
            css_path = target / "src/styles/pixsembly.css"
            self.assertTrue(css_path.read_text(encoding="utf-8").startswith(
                "/* Generated by Pixsembly. Safe to regenerate. */\n"
            ))
            changed = sample_ir()
            changed["design_tokens"]["colors"]["surface"] = "#f5f5f5"
            module._generate_files(changed, target, "vue", None)
            self.assertIn("--color-surface: #f5f5f5", css_path.read_text(encoding="utf-8"))
            report = json.loads((target / ".pixsembly/frontend/generation-report.json").read_text())
            self.assertIn("src/styles/pixsembly.css", report["updated"])

    def test_generates_each_internal_adapter_with_assets_and_responsive_css(self):
        module = load_module()
        expected = {"react": "src/components/Home.tsx", "vue": "src/components/Home.vue", "html": "index.html"}
        for adapter, page in expected.items():
            with self.subTest(adapter=adapter), tempfile.TemporaryDirectory() as directory:
                target = Path(directory)
                paths = module._generate_files(sample_ir(), target, adapter, None)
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
            module._generate_files(ir, target, "html", corrections)
            page = (target / "index.html").read_text(encoding="utf-8")
            css = (target / "src/styles/pixsembly.css").read_text(encoding="utf-8")
        self.assertIn("Corrected headline", page)
        self.assertIn("gap: 32px", css)
        self.assertEqual(json.dumps(ir, sort_keys=True), original)

    def test_reserved_root_correction_targets_actual_component_tree_id(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            module._generate_files(sample_ir(), target, "html", {"text": {}, "styles": {"$root": {"transform": "translate(2px, 0px)"}}})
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
                module._generate_files(sample_ir(), target, "react", None)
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
                    module._generate_files(sample_ir(), target, adapter, None)
                self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_overwrite_updates_and_report_tracks_all_outcomes(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            first = module._generate_files(sample_ir(), target, "html", None)
            second = module._generate_files(sample_ir(), target, "html", None)
            self.assertEqual(first, second)
            report = json.loads((target / ".pixsembly/frontend/generation-report.json").read_text())
            self.assertTrue(report["skipped"])
            changed = sample_ir()
            changed["component_tree"]["children"][0]["children"][0]["text"] = "Updated"
            module._generate_files(changed, target, "html", None, overwrite=True)
            report = json.loads((target / ".pixsembly/frontend/generation-report.json").read_text())
            self.assertIn("index.html", report["updated"])

    def test_explicit_overwrite_replaces_an_unowned_regular_file(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            path = target / "index.html"
            path.write_text("user-authorized victim", encoding="utf-8")
            module._generate_files(sample_ir(), target, "html", None, overwrite=True)
            self.assertTrue(path.read_text(encoding="utf-8").startswith(
                "<!-- Generated by Pixsembly. Safe to regenerate. -->\n"
            ))

    def test_overwrite_race_preserves_replacement_victim(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory); path = target / "index.html"
            path.write_text("authorized victim", encoding="utf-8")
            original_stat = module.os.stat; raced = False

            def race(name, *args, **kwargs):
                nonlocal raced
                if name == "index.html" and kwargs.get("dir_fd") is not None and not raced:
                    raced = True
                    path.unlink(); path.write_text("raced competitor", encoding="utf-8")
                return original_stat(name, *args, **kwargs)

            with mock.patch.object(module.os, "stat", side_effect=race):
                with self.assertRaisesRegex(module.FrontendGenerationError, "changed during publication"):
                    module._generate_files(sample_ir(), target, "html", None, overwrite=True)
            self.assertEqual(path.read_text(encoding="utf-8"), "raced competitor")

    def test_cli_rejects_ir_without_canonical_validation_evidence(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            source = target / ".pixsembly/ui-ir/screens/home.json"
            source.parent.mkdir(parents=True)
            source.write_text(json.dumps(sample_ir()), encoding="utf-8")
            with self.assertRaisesRegex(module.FrontendGenerationError, "validation"):
                module.main([str(source), str(target), "--adapter", "html"])
            with self.assertRaisesRegex(module.FrontendGenerationError, "validation"):
                module.generate(source, target, "html", None)

    def test_cli_binds_manifest_inputs_inherits_mode_and_increments_revision(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory); source = write_validated_evidence(target, mode="automatic")
            self.assertEqual(module.main([str(source), str(target), "--adapter", "html"]), 0)
            first = json.loads((target / ".pixsembly/frontend/manifest.json").read_text())
            self.assertEqual(first["mode"], "automatic")
            self.assertEqual({item["kind"] for item in first["inputs"]}, {"ui_ir", "ui_ir_validation"})
            self.assertEqual(first["revision"], 1)
            self.assertEqual(module.main([str(source), str(target), "--adapter", "html"]), 0)
            second = json.loads((target / ".pixsembly/frontend/manifest.json").read_text())
            self.assertEqual(second["revision"], 2)
            self.assertTrue((target / ".pixsembly/frontend/history/1/manifest.json").is_file())

    def test_api_rejects_invalid_stale_mismatched_and_symlink_validation_evidence(self):
        module = load_module()
        mutations = ("invalid", "stale", "mismatched", "symlink")
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_dir:
                target = Path(directory); source = write_validated_evidence(target)
                report_path = target / ".pixsembly/ui-ir/validation/home.json"
                manifest_path = target / ".pixsembly/ui-ir/manifest.json"
                if mutation == "invalid":
                    report = json.loads(report_path.read_text()); report["valid"] = False
                    report_path.write_text(json.dumps(report), encoding="utf-8")
                elif mutation == "stale":
                    value = json.loads(source.read_text()); value["confidence"] = 0.5
                    source.write_text(json.dumps(value), encoding="utf-8")
                elif mutation == "mismatched":
                    manifest = json.loads(manifest_path.read_text()); manifest["outputs"][0]["checksum"] = "sha256:" + "0" * 64
                    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                else:
                    outside = Path(outside_dir) / "report.json"; outside.write_bytes(report_path.read_bytes())
                    report_path.unlink(); report_path.symlink_to(outside)
                with self.assertRaisesRegex(module.FrontendGenerationError, "valid|stale|mismatch|unsafe"):
                    module.generate(source, target, "html")

    def test_api_rejects_symlink_alias_to_canonical_ir(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory); source = write_validated_evidence(target)
            alias = target / "validated-home.json"; alias.symlink_to(source)
            with self.assertRaisesRegex(module.FrontendGenerationError, "canonical"):
                module.generate(alias, target, "html")

    def test_api_rejects_malformed_validation_manifest_contracts(self):
        module = load_module()
        mutations = {
            "boolean revision": lambda value: value.__setitem__("revision", True),
            "stale output": lambda value: value["outputs"][0].__setitem__("status", "stale"),
            "malformed approval": lambda value: value.__setitem__(
                "approval", {"required": False, "status": "approved", "approved_by": "user"}
            ),
            "unexpected input": lambda value: value["inputs"].append({"kind": "forged"}),
            "duplicate output": lambda value: value["outputs"].append(dict(value["outputs"][0])),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                target = Path(directory); source = write_validated_evidence(target)
                manifest_path = target / ".pixsembly/ui-ir/manifest.json"
                manifest = json.loads(manifest_path.read_text()); mutate(manifest)
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(module.FrontendGenerationError, "manifest"):
                    module.generate(source, target, "html")

    def test_invalid_existing_frontend_manifest_blocks_source_changes(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory); source = write_validated_evidence(target)
            module.generate(source, target, "html")
            page = target / "index.html"; original = page.read_bytes()
            manifest_path = target / ".pixsembly/frontend/manifest.json"
            manifest = json.loads(manifest_path.read_text()); manifest["revision"] = True
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(module.FrontendGenerationError, "existing frontend manifest"):
                module.generate(source, target, "html", {"text": {"title": "must not publish"}})
            self.assertEqual(page.read_bytes(), original)

    def test_regeneration_archives_the_stale_revision_before_incrementing(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory); source = write_validated_evidence(target)
            module.generate(source, target, "html")
            manifest_path = target / ".pixsembly/frontend/manifest.json"
            stale = json.loads(manifest_path.read_text())
            stale["status"] = "stale"; stale["revision"] = 2
            manifest_path.write_text(json.dumps(stale, indent=2, sort_keys=True) + "\n", encoding="utf-8")

            module.generate(source, target, "html")

            current = json.loads(manifest_path.read_text())
            archived = json.loads((target / ".pixsembly/frontend/history/2/manifest.json").read_text())
            self.assertEqual(current["revision"], 3)
            self.assertEqual(archived, stale)
            self.assertEqual(archived["status"], "stale")


if __name__ == "__main__":
    unittest.main()
