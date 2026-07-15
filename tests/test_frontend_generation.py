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
    def test_generate_rejects_symlinked_target_ancestor_without_touching_victim(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as victim_directory:
            parent = Path(directory); real = parent / "real"; real.mkdir()
            victim = Path(victim_directory); link = parent / "link"; link.symlink_to(victim, target_is_directory=True)
            source = write_validated_evidence(victim)
            with self.assertRaisesRegex(module.FrontendGenerationError, "symlink|trusted target"):
                module.generate(link / source.relative_to(victim), link, "html")
            self.assertFalse((victim / "index.html").exists())

    def test_target_ancestor_swap_keeps_all_publication_out_of_victim(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve(); safe = parent / "safe"; safe.mkdir()
            source = write_validated_evidence(safe)
            moved = parent / "moved"; victim = parent / "victim"; victim.mkdir()
            real_open = module.os.open; swapped = False

            def racing_open(path, flags, *args, **kwargs):
                nonlocal swapped
                fd = real_open(path, flags, *args, **kwargs)
                if path == "safe" and kwargs.get("dir_fd") is not None and not swapped:
                    safe.rename(moved); safe.symlink_to(victim, target_is_directory=True); swapped = True
                return fd

            with mock.patch.object(module.os, "open", side_effect=racing_open):
                module.generate(source, safe, "html")
            self.assertEqual(list(victim.iterdir()), [])
            self.assertTrue((moved / "index.html").is_file())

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

    def test_missing_or_forged_history_blocks_source_changes(self):
        module = load_module()
        for mutation in ("missing", "forged manifest", "forged generated"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                target = Path(directory); source = write_validated_evidence(target)
                module.generate(source, target, "html")
                module.generate(source, target, "html", {"text": {"title": "second"}}, overwrite=True)
                page = target / "index.html"; before = page.read_bytes()
                history = target / ".pixsembly/frontend/history/1"
                if mutation == "missing":
                    (history / "manifest.json").unlink()
                elif mutation == "forged manifest":
                    value = json.loads((history / "manifest.json").read_text())
                    value["revision"] = 2
                    (history / "manifest.json").write_text(json.dumps(value))
                else:
                    (history / "generated/index.html").write_text("forged")
                with self.assertRaisesRegex(module.FrontendGenerationError, "history"):
                    module.generate(source, target, "html", {"text": {"title": "must not publish"}}, overwrite=True)
                self.assertEqual(page.read_bytes(), before)

    def test_current_manifest_checksum_authentication_precedes_source_changes(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory); source = write_validated_evidence(target)
            module.generate(source, target, "html")
            page = target / "index.html"; before = page.read_bytes()
            manifest_path = target / ".pixsembly/frontend/manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["outputs"][0]["checksum"] = "sha256:" + "0" * 64
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(module.FrontendGenerationError, "current frontend|checksum"):
                module.generate(source, target, "html", {"text": {"title": "must not publish"}}, overwrite=True)
            self.assertEqual(page.read_bytes(), before)

    def test_archive_evidence_and_manifest_failures_roll_back_live_state(self):
        module = load_module()
        for stage, failure_call, remove_archive in (("evidence", 3, False), ("archive", 5, True),
                                                    ("revision manifest", 5, False), ("current manifest", 6, False)):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as directory:
                target = Path(directory); source = write_validated_evidence(target)
                module.generate(source, target, "html")
                if remove_archive:
                    (target / ".pixsembly/frontend/history/1/manifest.json").unlink()
                page = target / "index.html"; manifest = target / ".pixsembly/frontend/manifest.json"
                before_page, before_manifest = page.read_bytes(), manifest.read_bytes()
                original = module._promote_staged; calls = 0

                def fail_after_source(*args, **kwargs):
                    nonlocal calls
                    calls += 1
                    if calls == failure_call:
                        raise OSError(f"injected {stage} publication failure")
                    return original(*args, **kwargs)

                with mock.patch.object(module, "_promote_staged", side_effect=fail_after_source):
                    with self.assertRaisesRegex(module.FrontendGenerationError, "transaction"):
                        module.generate(source, target, "html", {"text": {"title": "rolled back"}}, overwrite=True)
                self.assertEqual(page.read_bytes(), before_page)
                self.assertEqual(manifest.read_bytes(), before_manifest)

    def test_exception_after_completed_promotion_is_still_rolled_back(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory); source = write_validated_evidence(target)
            module.generate(source, target, "html")
            page = target / "index.html"; manifest = target / ".pixsembly/frontend/manifest.json"
            before_page, before_manifest = page.read_bytes(), manifest.read_bytes()
            original = module._promote_staged; raised = False

            def promote_then_raise(*args, **kwargs):
                nonlocal raised
                result = original(*args, **kwargs)
                if not raised:
                    raised = True
                    raise OSError("injected immediately after promotion")
                return result

            with mock.patch.object(module, "_promote_staged", side_effect=promote_then_raise):
                with self.assertRaisesRegex(module.FrontendGenerationError, "transaction"):
                    module.generate(source, target, "html", {"text": {"title": "rolled back"}}, overwrite=True)
            self.assertEqual(page.read_bytes(), before_page)
            self.assertEqual(manifest.read_bytes(), before_manifest)

    def test_post_promotion_victim_replacement_is_never_touched_by_rollback(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory); source = write_validated_evidence(target)
            module.generate(source, target, "html")
            original = module._promote_staged; raced = False

            def promote_replace_then_raise(staged_name, destination_name, transaction_fd, parent_fd,
                                           existing_identity, backup_name):
                nonlocal raced
                result = original(staged_name, destination_name, transaction_fd, parent_fd,
                                  existing_identity, backup_name)
                if not raced:
                    raced = True
                    os.unlink(destination_name, dir_fd=parent_fd)
                    victim = os.open(destination_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent_fd)
                    try: os.write(victim, b"attacker victim")
                    finally: os.close(victim)
                    raise OSError("injected raced victim after promotion")
                return result

            with mock.patch.object(module, "_promote_staged", side_effect=promote_replace_then_raise):
                with self.assertRaisesRegex(module.FrontendGenerationError, "transaction|conflict"):
                    module.generate(source, target, "html", {"text": {"title": "raced"}}, overwrite=True)
            self.assertEqual((target / "index.html").read_bytes(), b"attacker victim")
            self.assertEqual(list(target.glob(".pixsembly-frontend-txn-*")), [])

    def test_link_race_preserves_victim_and_confines_authenticated_backup_for_manual_recovery(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_directory:
            target = Path(directory); source = write_validated_evidence(target)
            module.generate(source, target, "html")
            page = target / "index.html"; old = page.read_bytes()
            old_checksum = module._checksum(old)
            outside = Path(outside_directory) / "external.txt"; outside.write_text("untouched")
            original_link = module.os.link; raced = False; victim_inode = None

            def race_before_link(src, dst, *args, **kwargs):
                nonlocal raced, victim_inode
                if dst == "index.html" and kwargs.get("dst_dir_fd") is not None and not raced:
                    raced = True
                    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600,
                                 dir_fd=kwargs["dst_dir_fd"])
                    try: os.write(fd, b"link-race victim")
                    finally: os.close(fd)
                    info = os.stat(dst, dir_fd=kwargs["dst_dir_fd"], follow_symlinks=False)
                    victim_inode = (info.st_dev, info.st_ino)
                return original_link(src, dst, *args, **kwargs)

            with mock.patch.object(module.os, "link", side_effect=race_before_link):
                with self.assertRaisesRegex(module.FrontendGenerationError, "recovery|occupied|conflict"):
                    module.generate(source, target, "html", {"text": {"title": "must not publish"}}, overwrite=True)
            self.assertEqual(page.read_bytes(), b"link-race victim")
            info = page.stat(); self.assertEqual((info.st_dev, info.st_ino), victim_inode)
            self.assertEqual(outside.read_text(), "untouched")
            current = json.loads((target / ".pixsembly/frontend/manifest.json").read_text())
            self.assertEqual(current["revision"], 1)
            self.assertFalse((target / ".pixsembly/frontend/history/2/manifest.json").exists())
            recovered = list((target / ".pixsembly/frontend/recovery").glob("*/index.html"))
            if not recovered:
                recovered = list((target / ".pixsembly/frontend/recovery").glob("**/index.html"))
            self.assertEqual(len(recovered), 1)
            self.assertEqual(module._checksum(recovered[0].read_bytes()), old_checksum)

            # A human can reconcile without any overwrite primitive, then retry normally.
            page.unlink(); os.link(recovered[0], page)
            module.generate(source, target, "html", {"text": {"title": "safe retry"}}, overwrite=True)
            self.assertIn("safe retry", page.read_text())

    def test_noncanonical_history_output_path_is_rejected_before_source_changes(self):
        module = load_module()
        mutations = ("/tmp/victim", "frontend/history/1/generated/../index.html",
                     "frontend/history/1/generated\\index.html", "frontend//history/1/generated/index.html")
        for forged in mutations:
            with self.subTest(path=forged), tempfile.TemporaryDirectory() as directory:
                target = Path(directory); source = write_validated_evidence(target)
                module.generate(source, target, "html")
                page = target / "index.html"; before = page.read_bytes()
                for manifest_path in (target / ".pixsembly/frontend/manifest.json",
                                      target / ".pixsembly/frontend/history/1/manifest.json"):
                    value = json.loads(manifest_path.read_text()); value["outputs"][0]["path"] = forged
                    manifest_path.write_text(json.dumps(value))
                with self.assertRaisesRegex(module.FrontendGenerationError, "manifest|path"):
                    module.generate(source, target, "html", {"text": {"title": "must not publish"}}, overwrite=True)
                self.assertEqual(page.read_bytes(), before)

    def test_forged_stale_revision_is_not_archived_or_used_for_increment(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory); source = write_validated_evidence(target)
            module.generate(source, target, "html")
            manifest_path = target / ".pixsembly/frontend/manifest.json"
            stale = json.loads(manifest_path.read_text())
            stale["status"] = "stale"; stale["revision"] = 2
            manifest_path.write_text(json.dumps(stale, indent=2, sort_keys=True) + "\n", encoding="utf-8")

            page = target / "index.html"; before = page.read_bytes()
            with self.assertRaisesRegex(module.FrontendGenerationError, "existing frontend"):
                module.generate(source, target, "html")
            self.assertFalse((target / ".pixsembly/frontend/history/2/manifest.json").exists())
            self.assertEqual(page.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
