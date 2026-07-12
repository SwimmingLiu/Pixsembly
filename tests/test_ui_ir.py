from __future__ import annotations

import importlib.util
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "extracting-ui-ir" / "scripts" / "write_ui_ir.py"
VALIDATOR_SCRIPT = ROOT / "skills" / "validating-ui-ir" / "scripts" / "validate_ui_ir.py"


def load_module():
    spec = importlib.util.spec_from_file_location("write_ui_ir", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load UI IR writer")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_validator():
    spec = importlib.util.spec_from_file_location("validate_ui_ir", VALIDATOR_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load UI IR validator")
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
        "schema_version": "1.0", "stage": "assets", "status": "completed", "mode": "interactive",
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
            ("framework_code", "<main />", "reserved field"),
            ("validation_corrections", [], "reserved field"),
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
            (lambda value: value.update(design_tokens={"colors": {}}), "design tokens must contain exactly"),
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

    def test_requires_completed_mode_matched_assets_approval(self):
        module = load_module()
        mutations = [
            (lambda manifest: manifest.update(status="awaiting_approval"), "approved version"),
            (lambda manifest: manifest["approval"].update(required=False), "approval tuple"),
            (lambda manifest: manifest.update(mode="automatic") or manifest["approval"].update(approved_by="owner"), "mode-matched"),
            (lambda manifest: manifest["approval"].update(approved_by="automation"), "mode-matched"),
        ]
        for mutate, pattern in mutations:
            with self.subTest(pattern=pattern), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                design, plan, assets, source = write_upstream(root)
                value = json.loads(assets.read_text(encoding="utf-8"))
                mutate(value)
                assets.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaisesRegex(module.UiIrError, pattern):
                    module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_rejects_recursive_extra_reserved_and_executable_content(self):
        module = load_module()
        mutations = [
            (lambda value: value["component_tree"].update(className="hero"), "unsupported component fields"),
            (lambda value: value["component_tree"]["children"][0].update(validation_fix="move"), "reserved field"),
            (lambda value: value["component_tree"]["children"][0].update(text="export default function App() {}"), "forbidden stage or code payload"),
            (lambda value: value["asset_bindings"][0].update(style={"position": "absolute"}), "unsupported asset binding fields"),
            (lambda value: value["source_references"][0].update(note="extra"), "unsupported source reference fields"),
        ]
        for mutate, pattern in mutations:
            with self.subTest(pattern=pattern), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                design, plan, assets, source = write_upstream(root)
                value = candidate(); mutate(value); source.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaisesRegex(module.UiIrError, pattern):
                    module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_allows_legitimate_fix_ids_and_visible_prose_but_rejects_nested_payload_markers(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            value = candidate()
            value["design_tokens"]["spacing"]["prefix"] = 8
            value["design_tokens"]["spacing"]["fixed-header"] = 72
            value["component_tree"]["children"][0]["children"][0]["text"] = "A simple fix for reporting friction"
            source.write_text(json.dumps(value), encoding="utf-8")
            module.write_ui_ir(root, source, design, plan, assets, "home")

        markers = [
            "Validation correction: move the hero down 12px",
            "Validation correction move the hero down 12px",
            "Validation fix — increase the hero padding",
            "Visual diff fix: increase padding until the screenshot matches",
            "Visual diff correction increase padding until the screenshot matches",
            "Visual diff instructions for matching the reference",
            "Correction instructions should be applied after extraction",
            "export default function Hero() { return <main className=\"hero\" />; }",
            "React.createElement('main', { className: 'hero' })",
            "const renderHero = () => buildHero()",
            "let onClick = (event) => submit(event)",
            ".hero { position: absolute; color: red; }",
            "color: red; position: absolute; display: grid;",
        ]
        for marker in markers:
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                design, plan, assets, source = write_upstream(root)
                value = candidate()
                value["component_tree"]["children"][0]["children"][0]["text"] = marker
                source.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaisesRegex(module.UiIrError, "forbidden stage or code payload"):
                    module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_link_to_stat_competitor_replacement_is_not_adopted_or_deleted(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            destination = root / ".pixsembly/ui-ir/screens/home.json"
            original_stat = module.os.stat
            replaced = False

            def replace_before_destination_stat(path, *args, **kwargs):
                nonlocal replaced
                if path == "home.json" and kwargs.get("dir_fd") is not None and not replaced:
                    replaced = True
                    os.unlink(path, dir_fd=kwargs["dir_fd"])
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=kwargs["dir_fd"])
                    os.write(fd, b"competitor")
                    os.close(fd)
                return original_stat(path, *args, **kwargs)

            with mock.patch.object(module.os, "stat", side_effect=replace_before_destination_stat):
                with self.assertRaisesRegex(module.UiIrError, "publication ownership conflict"):
                    module.atomic_create(destination, {"schema_version": "1.0"})
            self.assertEqual(destination.read_bytes(), b"competitor")
            self.assertEqual(list(destination.parent.glob(".*.tmp")), [])

    def test_prepared_evidence_ids_equal_bound_asset_ids_exactly(self):
        module = load_module()
        mutations = [
            lambda value: value["source_references"].append(dict(value["source_references"][1], id="prepared-duplicate")),
            lambda value: value["source_references"].append({"id": "prepared-extra", "kind": "prepared_asset",
                "asset_id": "extra-orb", "path": "assets/prepared/home/extra-orb.png", "checksum": "sha256:" + "f" * 64}),
            lambda value: value["source_references"].pop(),
        ]
        for mutate in mutations:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                design, plan, assets, source = write_upstream(root)
                value = candidate(); mutate(value); source.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaisesRegex(module.UiIrError, "prepared evidence ids must exactly match bound assets"):
                    module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_enforces_layer_boolean_evidence_and_responsive_absolute_policy(self):
        module = load_module()
        mutations = [
            (lambda value: value["component_tree"]["children"][0].update(layer="yes"), "layer must be a boolean"),
            (lambda value: value["component_tree"]["children"][0].update(layer=True), "layer true requires bound source evidence"),
            (lambda value: value["component_tree"]["children"][1]["responsive"][0]["changes"].update(mode="absolute", anchor="page"), "absolute layout requires a layered component"),
        ]
        for mutate, pattern in mutations:
            with self.subTest(pattern=pattern), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                design, plan, assets, source = write_upstream(root)
                value = candidate(); mutate(value); source.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaisesRegex(module.UiIrError, pattern):
                    module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_rejects_invalid_ids_tokens_interactions_and_breakpoint_ranges(self):
        module = load_module()
        mutations = [
            (lambda value: value["project"].update(id="Bad ID"), "project id must be"),
            (lambda value: value["design_tokens"]["colors"].update(**{"Bad Token": "red"}), "token id must be"),
            (lambda value: value["design_tokens"]["spacing"].update(section="96px"), "spacing token"),
            (lambda value: value["breakpoints"][1].update(min_width=700), "breakpoints overlap"),
            (lambda value: value.update(interactions=[{"id": "open", "event": "click", "action": "open", "target_id": "missing"}]), "unknown interaction target"),
            (lambda value: value.update(interactions=[{"id": "open", "event": "eval", "action": "open", "target_id": "hero"}]), "unsupported interaction event"),
        ]
        for mutate, pattern in mutations:
            with self.subTest(pattern=pattern), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                design, plan, assets, source = write_upstream(root)
                value = candidate(); mutate(value); source.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaisesRegex(module.UiIrError, pattern):
                    module.write_ui_ir(root, source, design, plan, assets, "home")

    def test_parent_swap_after_directory_open_cannot_publish_outside(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_directory:
            root = Path(directory); outside = Path(outside_directory)
            design, plan, assets, source = write_upstream(root)
            original_link = module.os.link
            swapped = root / ".pixsembly/ui-ir/screens-held"

            def swap_then_link(src, dst, **kwargs):
                screens = root / ".pixsembly/ui-ir/screens"
                screens.rename(swapped)
                screens.symlink_to(outside, target_is_directory=True)
                return original_link(src, dst, **kwargs)

            with mock.patch.object(module.os, "link", side_effect=swap_then_link):
                module.write_ui_ir(root, source, design, plan, assets, "home")
            self.assertEqual(list(outside.iterdir()), [])
            self.assertTrue((swapped / "home.json").is_file())
            self.assertEqual(list(swapped.glob(".*.tmp")), [])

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

    def test_post_link_sync_failure_rolls_back_published_output(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            calls = 0
            original_fsync = os.fsync

            def fail_directory_sync(fd):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("directory sync failed")
                return original_fsync(fd)

            with mock.patch.object(module.os, "fsync", side_effect=fail_directory_sync):
                with self.assertRaisesRegex(OSError, "directory sync failed"):
                    module.write_ui_ir(root, source, design, plan, assets, "home")
            output_dir = root / ".pixsembly/ui-ir/screens"
            self.assertFalse((output_dir / "home.json").exists())
            self.assertEqual(list(output_dir.glob(".*.tmp")), [])

    def test_post_link_failure_preserves_competitor_replacement(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            destination = root / ".pixsembly/ui-ir/screens/home.json"
            calls = 0
            original_fsync = os.fsync

            def replace_then_fail(fd):
                nonlocal calls
                calls += 1
                if calls == 2:
                    destination.unlink()
                    destination.write_bytes(b"competitor")
                    raise OSError("directory sync failed")
                return original_fsync(fd)

            with mock.patch.object(module.os, "fsync", side_effect=replace_then_fail):
                with self.assertRaisesRegex(OSError, "directory sync failed"):
                    module.write_ui_ir(root, source, design, plan, assets, "home")
            self.assertEqual(destination.read_bytes(), b"competitor")
            self.assertEqual(list(destination.parent.glob(".*.tmp")), [])

    def test_publish_race_and_output_symlink_cannot_overwrite_or_escape(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design, plan, assets, source = write_upstream(root)
            destination = root / ".pixsembly/ui-ir/screens/home.json"
            original_link = os.link

            def create_racer(source_path, destination_path, **kwargs):
                racer_fd = os.open(destination_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600,
                                   dir_fd=kwargs["dst_dir_fd"])
                os.write(racer_fd, b"owner")
                os.close(racer_fd)
                return original_link(source_path, destination_path, **kwargs)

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

class UiIrValidationTests(unittest.TestCase):
    def test_success_manifest_symlink_victim_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            module = load_validator()
            root = Path(directory); source = self.produce_ir(root)
            victim = root / "victim.json"; victim.write_text("owned")
            manifest = root / ".pixsembly/ui-ir/manifest.json"; manifest.symlink_to(victim)
            with self.assertRaises((OSError, module.ValidationError)):
                module.validate_ui_ir(root, source, "home")
            self.assertEqual(victim.read_text(), "owned")

    def write_ir(self, root: Path, value: dict | None = None) -> Path:
        path = root / ".pixsembly/ui-ir/screens/home.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"schema_version": "1.0", **(value or candidate())}), encoding="utf-8")
        return path

    def prepare_asset(self, root: Path, value: dict) -> None:
        path = root / ".pixsembly" / value["asset_bindings"][0]["prepared_path"]
        path.parent.mkdir(parents=True)
        path.write_bytes(b"prepared hero orb")
        checksum = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        value["source_references"][1]["checksum"] = checksum

    def produce_ir(self, root: Path) -> Path:
        writer = load_module()
        design, plan, assets, source = write_upstream(root)
        mockup = root / ".pixsembly/design/mockups/home/2.png"
        prepared = root / ".pixsembly/assets/prepared/home/hero-orb.png"
        mockup.parent.mkdir(parents=True); prepared.parent.mkdir(parents=True)
        mockup.write_bytes(b"confirmed home mockup"); prepared.write_bytes(b"prepared hero orb")
        mockup_hash = hashlib.sha256(mockup.read_bytes()).hexdigest()
        prepared_checksum = "sha256:" + hashlib.sha256(prepared.read_bytes()).hexdigest()
        design_value = json.loads(design.read_text(encoding="utf-8"))
        design_value["outputs"][0]["sha256"] = mockup_hash
        design.write_text(json.dumps(design_value), encoding="utf-8")
        assets_value = json.loads(assets.read_text(encoding="utf-8"))
        assets_value["outputs"][0]["checksum"] = prepared_checksum
        assets.write_text(json.dumps(assets_value), encoding="utf-8")
        candidate_value = json.loads(source.read_text(encoding="utf-8"))
        candidate_value["source_references"][0]["checksum"] = "sha256:" + mockup_hash
        candidate_value["source_references"][1]["checksum"] = prepared_checksum
        source.write_text(json.dumps(candidate_value), encoding="utf-8")
        return writer.write_ui_ir(root, source, design, plan, assets, "home")

    def test_reports_all_duplicate_token_and_missing_asset_errors_without_mutating_source(self):
        module = load_validator()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); value = candidate()
            value["component_tree"]["children"][1]["id"] = "hero"
            value["component_tree"]["children"][0]["layout"]["padding"] = "$spacing.missing"
            source = self.write_ir(root, value)
            before = __import__("hashlib").sha256(source.read_bytes()).hexdigest()
            report = json.loads(module.validate_ui_ir(root, source, "home").read_text(encoding="utf-8"))
            after = __import__("hashlib").sha256(source.read_bytes()).hexdigest()
        self.assertFalse(report["valid"]); self.assertEqual(before, after)
        codes = {error["code"] for error in report["errors"]}
        self.assertTrue({"duplicate_id", "missing_token", "asset_missing"}.issubset(codes))
        self.assertTrue(all(set(error) == {"code", "message", "path", "retryable", "owner_stage"} for error in report["errors"]))
        self.assertTrue(all(error["owner_stage"] == "extracting-ui-ir" for error in report["errors"]))

    def test_valid_ir_writes_success_report_and_cli_semantics(self):
        module = load_validator()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = self.produce_ir(root)
            report = json.loads(module.validate_ui_ir(root, source, "home").read_text(encoding="utf-8"))
            self.assertTrue(report["valid"]); self.assertEqual(report["errors"], [])
            self.assertEqual(report["source_checksum"], "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(module.cli_main(["--project-root", str(root), "--ui-ir", str(source), "--screen-id", "other"]), 1)

    def test_aggregates_layer_and_exact_evidence_contract_errors(self):
        module = load_validator()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = self.produce_ir(root)
            value = json.loads(source.read_text(encoding="utf-8"))
            value["component_tree"]["children"][0]["layer"] = True
            value["source_references"] = [
                dict(value["source_references"][1]),
                dict(value["source_references"][1], id="prepared-duplicate"),
                {"id": "prepared-extra", "kind": "prepared_asset", "asset_id": "extra-orb",
                 "path": "assets/prepared/home/extra-orb.png", "checksum": "sha256:" + "f" * 64},
            ]
            source.write_text(json.dumps(value), encoding="utf-8")
            report = json.loads(module.validate_ui_ir(root, source, "home").read_text(encoding="utf-8"))
        messages = "\n".join(error["message"] for error in report["errors"])
        self.assertIn("layer true requires bound source evidence: hero", messages)
        self.assertIn("exactly one confirmed mockup", messages)
        self.assertIn("prepared evidence ids must exactly match bound assets", messages)
        self.assertIn("exactly one prepared source reference: hero-orb", messages)

    def test_rejects_reserved_keys_and_payloads_recursively_but_preserves_legitimate_text(self):
        module = load_validator()
        markers = [
            "Validation correction: move the hero down 12px",
            "Visual diff instructions for matching the reference",
            "export default function Hero() { return <main className=\"hero\" />; }",
            ".hero { position: absolute; color: red; }",
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = self.produce_ir(root)
            value = json.loads(source.read_text(encoding="utf-8"))
            value["component_tree"]["children"][0]["children"][0]["text"] = "A simple fix for reporting friction"
            source.write_text(json.dumps(value), encoding="utf-8")
            report = json.loads(module.validate_ui_ir(root, source, "home").read_text(encoding="utf-8"))
            self.assertTrue(report["valid"])
        for index, marker in enumerate(markers):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); source = self.produce_ir(root)
                value = json.loads(source.read_text(encoding="utf-8"))
                value["component_tree"]["children"][0]["children"][0]["text"] = marker
                if index == 0:
                    value["component_tree"]["children"][0]["children"][0]["validation_fix"] = "move"
                source.write_text(json.dumps(value), encoding="utf-8")
                report = json.loads(module.validate_ui_ir(root, source, "home").read_text(encoding="utf-8"))
                self.assertIn("reserved_payload", {error["code"] for error in report["errors"]})

    def test_aggregates_version_bounds_breakpoint_interaction_checksum_and_recursive_shape_errors(self):
        module = load_validator()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); value = candidate(); self.prepare_asset(root, value)
            value["schema_version"] = "2.0"; value["viewport"]["width"] = -1
            value["breakpoints"] = [{"id": "desktop", "min_width": 768}, {"id": "mobile", "max_width": 767}]
            value["interactions"] = [
                {"id": "open", "event": "eval", "action": "launch", "target_id": "missing"},
                {"id": "open", "event": "click", "action": "open", "target_id": "hero"},
            ]
            value["component_tree"]["children"][0]["children"][0]["style"] = {"color": "red"}
            value["source_references"][1]["checksum"] = "sha256:" + "0" * 64
            report = json.loads(module.validate_ui_ir(root, self.write_ir(root, value), "home").read_text(encoding="utf-8"))
        codes = {error["code"] for error in report["errors"]}
        self.assertTrue({"unsupported_schema_version", "invalid_bounds", "breakpoint_order", "duplicate_id",
                         "invalid_interaction", "unknown_target", "closed_shape", "asset_checksum_mismatch"}.issubset(codes))

    def test_refuses_overwrite_and_confines_input_and_output_symlinks(self):
        module = load_validator()
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_directory:
            root = Path(directory); outside = Path(outside_directory)
            value = candidate(); self.prepare_asset(root, value); source = self.write_ir(root, value)
            module.validate_ui_ir(root, source, "home")
            with self.assertRaisesRegex(module.ValidationError, "refusing to overwrite"):
                module.validate_ui_ir(root, source, "home")
            outside_ir = outside / "home.json"; outside_ir.write_text(json.dumps({"schema_version": "1.0", **value}), encoding="utf-8")
            with self.assertRaisesRegex(module.ValidationError, "UI IR must be inside project root"):
                module.validate_ui_ir(root, outside_ir, "other")
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_directory:
            root = Path(directory); outside = Path(outside_directory)
            value = candidate(); self.prepare_asset(root, value); source = self.write_ir(root, value)
            (root / ".pixsembly/ui-ir/validation").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(module.ValidationError, "output directory escapes project root"):
                module.validate_ui_ir(root, source, "home")
            self.assertEqual(list(outside.iterdir()), [])

    def test_report_destination_link_race_preserves_competitor(self):
        module = load_validator()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = self.produce_ir(root)
            destination = root / ".pixsembly/ui-ir/validation/home.json"
            original_link = module.os.link

            def create_racer(source_path, destination_path, **kwargs):
                fd = os.open(destination_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600,
                             dir_fd=kwargs["dst_dir_fd"])
                os.write(fd, b"owner"); os.close(fd)
                return original_link(source_path, destination_path, **kwargs)

            with mock.patch.object(module.os, "link", side_effect=create_racer):
                with self.assertRaises(FileExistsError):
                    module.validate_ui_ir(root, source, "home")
            self.assertEqual(destination.read_bytes(), b"owner")
            self.assertEqual(list(destination.parent.glob(".*.tmp")), [])

    def test_post_link_sync_failure_preserves_competitor_replacement(self):
        module = load_validator()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = self.produce_ir(root)
            destination = root / ".pixsembly/ui-ir/validation/home.json"
            calls = 0; original_fsync = module.os.fsync

            def replace_then_fail(fd):
                nonlocal calls
                calls += 1
                if calls == 2:
                    destination.unlink(); destination.write_bytes(b"competitor")
                    raise OSError("directory sync failed")
                return original_fsync(fd)

            with mock.patch.object(module.os, "fsync", side_effect=replace_then_fail):
                with self.assertRaisesRegex(OSError, "directory sync failed"):
                    module.validate_ui_ir(root, source, "home")
            self.assertEqual(destination.read_bytes(), b"competitor")
            self.assertEqual(list(destination.parent.glob(".*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
