from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from PIL import Image

from scripts.pixsembly_assets import (
    DEFAULT_KEY_COLORS,
    PixsemblyError,
    build_empty_plan,
    cli_main,
    default_paths,
    image_metadata,
    normalize_asset,
    verify_generated_asset,
    validate_plan,
    validate_source_bbox,
)


def valid_plan_with_asset() -> dict:
    plan = build_empty_plan(project_name="demo", screens=[{
        "id": "home",
        "source_image": "/abs/home.png",
        "width": 100,
        "height": 100,
        "checksum": "sha256:" + "a" * 64,
    }])
    plan["screens"][0]["assets"].append({
        "id": "home-logo",
        "label": "Logo",
        "category": "logo",
        "status": "confirmed",
        "source_bbox": {"x": 1, "y": 1, "width": 10, "height": 10, "purpose": "reference_crop_and_reconstruction_hint"},
        "rationale": "Brand mark should be preserved.",
        "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#00ff00"},
        "storage": {"default_path": "assets/generated/home/home-logo.png", "raw_path": "assets/generated/home/raw/home-logo.png", "user_requested_path": "", "final_path": "assets/generated/home/home-logo.png", "copied_from_pixsembly": False},
        "reference_crop": "assets/refs/home/home-logo-crop.png",
        "prompt_file": "assets/asset-prompts/home/home-logo.md",
        "history": [],
    })
    return plan


class PixsemblyAssetsCoreTests(unittest.TestCase):
    def create_plan_with_one_candidate(self, root: Path) -> None:
        image_path = root / "home.png"
        candidates_path = root / "candidates.json"
        Image.new("RGB", (100, 80), "#345678").save(image_path)
        self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
        candidates_path.write_text(json.dumps({
            "screen_id": "home",
            "assets": [{
                "id": "home-logo",
                "label": "Logo",
                "category": "logo",
                "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                "rationale": "Brand mark should be preserved.",
                "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#000000", "reason": "Black is absent."},
                "subject": "A blue logo mark.",
            }],
        }), encoding="utf-8")
        self.assertEqual(cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)]), 0)

    def test_skill_document_mentions_pixsembly_assets_tool(self) -> None:
        text = Path("SKILL.md").read_text(encoding="utf-8")

        self.assertIn("pixsembly_assets.py", text)
        self.assertIn(".pixsembly/assets/assets-plan.json", text)
        self.assertIn("完整源图不持久复制到 `.pixsembly/`", text)
        self.assertIn("生成素材图片只包含被拆分出来的元素本体", text)
        self.assertIn("默认 key color 候选不包含 `#ffffff`", text)

    def test_project_skill_installs_pixsembly_cut_as_standalone_skill(self) -> None:
        skill_path = Path(".codex/skills/pixsembly-cut/SKILL.md")
        scripts_dir = skill_path.parent / "scripts"
        text = skill_path.read_text(encoding="utf-8")

        self.assertFalse(Path(".codex/skills/draw-ui/SKILL.md").exists())
        self.assertIn("name: pixsembly-cut", text)
        self.assertIn("Use when a confirmed UI mockup or design screenshot needs complex visual elements separated", text)
        self.assertIn("scripts/pixsembly_assets.py", text)
        self.assertIn("This skill is self-contained.", text)
        self.assertIn("<skill-dir>/scripts/pixsembly_assets.py", text)
        self.assertIn(".pixsembly/assets/assets-plan.json", text)
        self.assertIn("No `.pixsembly/source/` directory should be created.", text)
        self.assertIn("Generated asset images must contain only the split element body", text)
        self.assertIn("Do not paste the raw `.pixsembly/assets/assets-review.md` body to the user.", text)
        self.assertIn("numbered list", text)
        self.assertIn("avoid `#ffffff`", text)
        for script_name in (
            "pixsembly_assets.py",
            "ask_draw.sh",
            "generate_image.py",
            "image_providers.py",
            "prepare_image_asset.py",
        ):
            self.assertTrue((scripts_dir / script_name).is_file(), script_name)
        self.assertTrue(os.access(scripts_dir / "pixsembly_assets.py", os.X_OK))
        self.assertTrue(os.access(scripts_dir / "ask_draw.sh", os.X_OK))
        self.assertTrue(os.access(scripts_dir / "prepare_image_asset.py", os.X_OK))
        help_result = subprocess.run(
            [str(scripts_dir / "pixsembly_assets.py"), "--help"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("Manage Pixsembly asset-stage plans", help_result.stdout)

    def test_default_paths_live_under_pixsembly_without_source_directory(self) -> None:
        paths = default_paths(Path("/project"))

        self.assertEqual(paths.pixsembly_dir, Path("/project/.pixsembly"))
        self.assertEqual(paths.project_json, Path("/project/.pixsembly/project.json"))
        self.assertEqual(paths.assets_plan, Path("/project/.pixsembly/assets/assets-plan.json"))
        self.assertEqual(paths.assets_review, Path("/project/.pixsembly/assets/assets-review.md"))
        self.assertEqual(paths.summary, Path("/project/.pixsembly/assets/reports/assets-summary.md"))
        self.assertNotIn("/source", str(paths.pixsembly_dir))

    def test_default_key_colors_exclude_white(self) -> None:
        self.assertEqual(
            DEFAULT_KEY_COLORS,
            ["#00ff00", "#ff00ff", "#000000", "#0000ff", "#ffff00"],
        )
        self.assertNotIn("#ffffff", DEFAULT_KEY_COLORS)

    def test_image_metadata_records_size_and_checksum_without_copying_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "mockup.png"
            Image.new("RGB", (32, 18), "#336699").save(image_path)

            metadata = image_metadata(image_path)

            self.assertEqual(metadata["source_image"], str(image_path.resolve()))
            self.assertEqual(metadata["width"], 32)
            self.assertEqual(metadata["height"], 18)
            self.assertRegex(metadata["checksum"], r"^sha256:[0-9a-f]{64}$")
            self.assertFalse((root / ".pixsembly" / "source").exists())

    def test_validate_source_bbox_rejects_out_of_canvas_boxes(self) -> None:
        with self.assertRaisesRegex(PixsemblyError, "outside canvas"):
            validate_source_bbox({"x": 90, "y": 10, "width": 20, "height": 20}, canvas_width=100, canvas_height=100)

    def test_validate_source_bbox_rejects_tiny_boxes(self) -> None:
        with self.assertRaisesRegex(PixsemblyError, "too small"):
            validate_source_bbox({"x": 10, "y": 10, "width": 1, "height": 20}, canvas_width=100, canvas_height=100)

    def test_validate_source_bbox_rejects_malformed_values(self) -> None:
        for x_value in ("bad", 10.9, True, "10"):
            with self.subTest(x_value=x_value):
                with self.assertRaisesRegex(PixsemblyError, "integers"):
                    validate_source_bbox(
                        {"x": x_value, "y": 1, "width": 10, "height": 10},
                        canvas_width=100,
                        canvas_height=100,
                    )

    def test_build_empty_plan_uses_project_metadata_and_screens(self) -> None:
        screen = {
            "id": "home",
            "source_image": "/abs/home.png",
            "width": 1440,
            "height": 1000,
            "checksum": "sha256:" + "a" * 64,
        }

        plan = build_empty_plan(project_name="demo", screens=[screen])

        self.assertEqual(plan["stage"], "assets")
        self.assertEqual(plan["status"], "draft")
        self.assertEqual(plan["review_round"], 1)
        self.assertEqual(plan["project_name"], "demo")
        self.assertEqual(plan["screens"][0]["id"], "home")
        self.assertEqual(plan["screens"][0]["assets"], [])

    def test_dynamic_handoff_fields_are_preserved_and_unknown_fields_are_rejected(self) -> None:
        screen = {"id": "home", "width": 100, "height": 100}
        raw = {
            "id": "hero",
            "label": "Hero",
            "category": "character",
            "rationale": "Dynamic character.",
            "entity_id": "hero",
            "states": [{"state_id": "idle", "frame_size": {"width": 16, "height": 16}}],
            "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff"},
            "source_bbox": {"x": 1, "y": 1, "width": 10, "height": 10},
        }
        asset = normalize_asset(raw, screen=screen, review_round=1)
        self.assertEqual(asset["entity_id"], "hero")
        self.assertEqual(asset["states"][0]["state_id"], "idle")
        with self.assertRaisesRegex(PixsemblyError, "unsupported candidate fields"):
            normalize_asset({**raw, "untracked_field": True}, screen=screen, review_round=1)

    def test_generated_asset_validation_requires_png_alpha_for_transparent_assets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            opaque = root / "opaque.png"
            Image.new("RGB", (16, 16), "#ff00ff").save(opaque)
            asset = {
                "background_strategy": {"needs_transparency": True},
                "states": [{"state_id": "idle", "frame_size": {"width": 16, "height": 16}}],
            }
            with self.assertRaisesRegex(PixsemblyError, "alpha"):
                verify_generated_asset(opaque, asset)
            transparent = root / "transparent.png"
            Image.new("RGBA", (16, 16), (255, 0, 255, 0)).save(transparent)
            result = verify_generated_asset(transparent, asset)
            self.assertTrue(result["has_alpha"])
            self.assertEqual(result["width"], 16)

    def test_cli_init_writes_project_and_empty_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "Home Screen.png"
            Image.new("RGB", (64, 40), "#123456").save(image_path)

            with contextlib.redirect_stdout(io.StringIO()):
                exit_code = cli_main([
                    "init",
                    "--project-root",
                    str(root),
                    "--project-name",
                    "demo",
                    "--screen",
                    f"home={image_path}",
                ])

            self.assertEqual(exit_code, 0)
            project_json = json.loads((root / ".pixsembly" / "project.json").read_text(encoding="utf-8"))
            plan_json = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(project_json["project_name"], "demo")
            self.assertEqual(project_json["stage"], "assets")
            self.assertEqual(project_json["screens"][0]["id"], "home")
            self.assertEqual(plan_json["screens"][0]["assets"], [])
            self.assertFalse((root / ".pixsembly" / "source").exists())

    def test_import_candidates_writes_plan_and_review_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            candidates_path = root / "candidates.json"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            candidates_path.write_text(json.dumps({
                "screen_id": "home",
                "assets": [{
                    "id": "home-hero-illustration",
                    "label": "Hero illustration",
                    "category": "complex_illustration",
                    "status": "confirmed",
                    "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                    "rationale": "Glass hero art should be generated as a standalone asset.",
                    "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff", "reason": "Magenta is absent."},
                    "subject": "A glass analytics cluster."
                }]
            }), encoding="utf-8")

            exit_code = cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)])

            self.assertEqual(exit_code, 0)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            self.assertEqual(asset["status"], "proposed")
            self.assertEqual(asset["storage"]["default_path"], "assets/generated/home/home-hero-illustration.png")
            self.assertEqual(asset["reference_crop"], "assets/refs/home/home-hero-illustration-crop.png")
            review = (root / ".pixsembly" / "assets" / "assets-review.md").read_text(encoding="utf-8")
            self.assertIn("# Pixsembly Asset Review", review)
            self.assertIn("home-hero-illustration", review)
            self.assertIn("Bounds: x=10, y=12, w=30, h=20", review)
            self.assertIn("Status: proposed", review)

    def test_import_candidates_prints_numbered_user_review_list_not_markdown_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            candidates_path = root / "candidates.json"
            Image.new("RGB", (120, 90), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            candidates_path.write_text(json.dumps({
                "screen_id": "home",
                "assets": [
                    {
                        "id": "hero-illustration",
                        "label": "Hero illustration",
                        "category": "complex_illustration",
                        "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                        "rationale": "Glass hero art should be generated.",
                        "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff", "reason": "Magenta is absent."},
                        "subject": "A glass analytics cluster.",
                    },
                    {
                        "id": "logo-mark",
                        "label": "Logo mark",
                        "category": "logo",
                        "source_bbox": {"x": 60, "y": 12, "width": 20, "height": 20},
                        "rationale": "Brand mark should stay precise.",
                        "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#00ff00", "reason": "Green is absent."},
                        "subject": "A small brand mark.",
                    },
                ],
            }), encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)])

            self.assertEqual(exit_code, 0)
            output = stdout.getvalue()
            self.assertIn("Proposed assets for human review:", output)
            self.assertIn("1. hero-illustration - Hero illustration", output)
            self.assertIn("2. logo-mark - Logo mark", output)
            self.assertIn("bbox x=10, y=12, w=30, h=20", output)
            self.assertIn("transparency yes, key color #ff00ff", output)
            self.assertNotIn("# Pixsembly Asset Review", output)
            self.assertNotIn("### hero-illustration", output)

    def test_import_candidates_rejects_unsafe_asset_ids(self) -> None:
        for asset_id in ("../bad", "hero/art"):
            with self.subTest(asset_id=asset_id):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    image_path = root / "home.png"
                    candidates_path = root / "candidates.json"
                    Image.new("RGB", (100, 80), "#345678").save(image_path)
                    self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
                    candidates_path.write_text(json.dumps({
                        "screen_id": "home",
                        "assets": [{
                            "id": asset_id,
                            "label": "Hero illustration",
                            "category": "complex_illustration",
                            "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                            "rationale": "Glass hero art should be generated as a standalone asset.",
                            "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff"},
                        }],
                    }), encoding="utf-8")

                    with contextlib.redirect_stderr(io.StringIO()):
                        exit_code = cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)])

                    self.assertEqual(exit_code, 1)

    def test_import_candidates_rejects_duplicate_asset_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            candidates_path = root / "candidates.json"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            candidates_path.write_text(json.dumps({
                "screen_id": "home",
                "assets": [
                    {
                        "id": "hero-art",
                        "label": "Hero illustration",
                        "category": "complex_illustration",
                        "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                        "rationale": "Glass hero art should be generated as a standalone asset.",
                        "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff"},
                    },
                    {
                        "id": "hero-art",
                        "label": "Hero illustration",
                        "category": "complex_illustration",
                        "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                        "rationale": "Glass hero art should be generated as a standalone asset.",
                        "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff"},
                    },
                ],
            }), encoding="utf-8")

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)])

            self.assertEqual(exit_code, 1)

    def test_import_candidates_rejects_existing_asset_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            first_candidates = root / "first-candidates.json"
            second_candidates = root / "second-candidates.json"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            payload = {
                "screen_id": "home",
                "assets": [{
                    "id": "hero-art",
                    "label": "Hero illustration",
                    "category": "complex_illustration",
                    "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                    "rationale": "Glass hero art should be generated as a standalone asset.",
                    "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff"},
                }],
            }
            first_candidates.write_text(json.dumps(payload), encoding="utf-8")
            second_candidates.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(first_candidates)]), 0)

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(second_candidates)])

            self.assertEqual(exit_code, 1)

    def test_import_candidates_rejects_non_dict_candidate_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            candidates_path = root / "candidates.json"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            candidates_path.write_text("[]", encoding="utf-8")

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)])

            self.assertEqual(exit_code, 1)

    def test_import_candidates_rejects_null_candidate_colors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            candidates_path = root / "candidates.json"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            candidates_path.write_text(json.dumps({
                "screen_id": "home",
                "assets": [{
                    "id": "hero-art",
                    "label": "Hero illustration",
                    "category": "complex_illustration",
                    "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                    "rationale": "Glass hero art should be generated as a standalone asset.",
                    "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff", "candidate_colors": None},
                }],
            }), encoding="utf-8")

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)])

            self.assertEqual(exit_code, 1)

    def test_import_candidates_rejects_malformed_candidate_color_items(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            candidates_path = root / "candidates.json"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            candidates_path.write_text(json.dumps({
                "screen_id": "home",
                "assets": [{
                    "id": "hero-art",
                    "label": "Hero illustration",
                    "category": "complex_illustration",
                    "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                    "rationale": "Glass hero art should be generated as a standalone asset.",
                    "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff", "candidate_colors": [None, 3]},
                }],
            }), encoding="utf-8")

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)])

            self.assertEqual(exit_code, 1)

    def test_import_candidates_flattens_review_markdown_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            candidates_path = root / "candidates.json"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            candidates_path.write_text(json.dumps({
                "screen_id": "home",
                "assets": [{
                    "id": "hero-art",
                    "label": "Hero\nLabel",
                    "category": "complex_illustration",
                    "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                    "rationale": "Glass hero art.\n## Injected",
                    "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff"},
                    "subject": "Subject\n## Injected Subject",
                }],
            }), encoding="utf-8")

            self.assertEqual(cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)]), 0)

            review = (root / ".pixsembly" / "assets" / "assets-review.md").read_text(encoding="utf-8")
            self.assertNotIn("\n## Injected\n", review)
            self.assertNotIn("\n## Injected Subject\n", review)
            self.assertIn(r"Rationale: Glass hero art. \#\# Injected", review)

    def test_review_command_confirms_rejects_and_records_export_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)

            exit_code = cli_main([
                "review",
                "--project-root",
                str(root),
                "--confirm",
                "home-logo",
                "--export",
                "home-logo=src/assets/logo.png",
            ])

            self.assertEqual(exit_code, 0)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            self.assertEqual(asset["status"], "confirmed")
            self.assertEqual(asset["storage"]["user_requested_path"], "src/assets/logo.png")
            self.assertEqual(asset["storage"]["final_path"], "src/assets/logo.png")
            self.assertTrue(any(event["action"] == "confirmed" for event in asset["history"]))
            self.assertEqual(plan["review_round"], 2)

    def test_review_command_rejects_asset_and_records_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)

            exit_code = cli_main([
                "review",
                "--project-root",
                str(root),
                "--reject",
                "home-logo",
            ])

            self.assertEqual(exit_code, 0)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            self.assertEqual(asset["status"], "rejected")
            self.assertTrue(any(event["action"] == "rejected" for event in asset["history"]))
            self.assertEqual(plan["review_round"], 2)

    def test_review_command_rejects_unknown_asset_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main([
                    "review",
                    "--project-root",
                    str(root),
                    "--confirm",
                    "missing-logo",
                ])

            self.assertEqual(exit_code, 1)

    def test_review_command_rejects_unsafe_export_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main([
                    "review",
                    "--project-root",
                    str(root),
                    "--export",
                    "home-logo=../outside.png",
                ])

            self.assertEqual(exit_code, 1)

    def test_review_command_rejects_absolute_export_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main([
                    "review",
                    "--project-root",
                    str(root),
                    "--export",
                    "home-logo=/tmp/logo.png",
                ])

            self.assertEqual(exit_code, 1)

    def test_review_command_allows_absolute_export_path_under_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.create_plan_with_one_candidate(root)
            export_path = root / "src" / "assets" / "logo.png"

            exit_code = cli_main([
                "review",
                "--project-root",
                str(root),
                "--export",
                f"home-logo={export_path}",
            ])

            self.assertEqual(exit_code, 0)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            self.assertEqual(asset["storage"]["user_requested_path"], str(export_path))
            self.assertEqual(asset["storage"]["final_path"], str(export_path))

    def test_review_command_rejects_absolute_export_path_outside_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.create_plan_with_one_candidate(root)
            export_path = Path("/tmp/outside-logo.png")

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main([
                    "review",
                    "--project-root",
                    str(root),
                    "--export",
                    f"home-logo={export_path}",
                ])

            self.assertEqual(exit_code, 1)

    def test_review_command_rejects_conflicting_actions_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            original_plan = json.loads(plan_path.read_text(encoding="utf-8"))
            original_asset = original_plan["screens"][0]["assets"][0]

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main([
                    "review",
                    "--project-root",
                    str(root),
                    "--confirm",
                    "home-logo",
                    "--reject",
                    "home-logo",
                ])

            self.assertEqual(exit_code, 1)
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            self.assertEqual(asset["status"], original_asset["status"])
            self.assertEqual(asset["history"], original_asset["history"])
            self.assertEqual(plan["review_round"], original_plan["review_round"])

    def test_review_command_rejects_confirm_and_reject_on_non_review_statuses_without_mutation(self) -> None:
        guarded_statuses = ("prompt_ready", "generating", "generated_raw", "post_processed", "generated", "failed")
        for action in ("confirm", "reject"):
            for status in guarded_statuses:
                with self.subTest(action=action, status=status):
                    with tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        self.create_plan_with_one_candidate(root)
                        plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
                        plan = json.loads(plan_path.read_text(encoding="utf-8"))
                        plan["screens"][0]["assets"][0]["status"] = status
                        plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                        original_history = list(plan["screens"][0]["assets"][0]["history"])

                        with contextlib.redirect_stderr(io.StringIO()):
                            exit_code = cli_main([
                                "review",
                                "--project-root",
                                str(root),
                                f"--{action}",
                                "home-logo",
                            ])

                        self.assertEqual(exit_code, 1)
                        updated_plan = json.loads(plan_path.read_text(encoding="utf-8"))
                        asset = updated_plan["screens"][0]["assets"][0]
                        self.assertEqual(asset["status"], status)
                        self.assertEqual(asset["history"], original_history)
                        self.assertEqual(updated_plan["review_round"], plan["review_round"])

    def test_review_command_rejects_export_on_non_review_statuses_without_mutation(self) -> None:
        guarded_statuses = ("prompt_ready", "generating", "generated_raw", "post_processed", "generated", "failed")
        for status in guarded_statuses:
            with self.subTest(status=status):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    self.create_plan_with_one_candidate(root)
                    plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
                    plan = json.loads(plan_path.read_text(encoding="utf-8"))
                    asset = plan["screens"][0]["assets"][0]
                    asset["status"] = status
                    original_final_path = asset["storage"]["final_path"]
                    original_user_requested_path = asset["storage"]["user_requested_path"]
                    original_history = list(asset["history"])
                    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

                    with contextlib.redirect_stderr(io.StringIO()):
                        exit_code = cli_main([
                            "review",
                            "--project-root",
                            str(root),
                            "--export",
                            "home-logo=src/assets/logo.png",
                        ])

                    self.assertEqual(exit_code, 1)
                    updated_plan = json.loads(plan_path.read_text(encoding="utf-8"))
                    updated_asset = updated_plan["screens"][0]["assets"][0]
                    self.assertEqual(updated_asset["status"], status)
                    self.assertEqual(updated_asset["storage"]["final_path"], original_final_path)
                    self.assertEqual(updated_asset["storage"]["user_requested_path"], original_user_requested_path)
                    self.assertEqual(updated_asset["history"], original_history)

    def test_review_command_rejects_pixsembly_export_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main([
                    "review",
                    "--project-root",
                    str(root),
                    "--export",
                    "home-logo=.pixsembly/assets/logo.png",
                ])

            self.assertEqual(exit_code, 1)

    def test_review_command_rejects_git_export_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main([
                    "review",
                    "--project-root",
                    str(root),
                    "--export",
                    "home-logo=.git/hooks/post-commit",
                ])

            self.assertEqual(exit_code, 1)

    def test_review_command_rejects_nested_hidden_export_paths(self) -> None:
        for export_path in ("src/.git/hooks/post-commit", "dist/.pixsembly/logo.png"):
            with self.subTest(export_path=export_path):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    self.create_plan_with_one_candidate(root)

                    with contextlib.redirect_stderr(io.StringIO()):
                        exit_code = cli_main([
                            "review",
                            "--project-root",
                            str(root),
                            "--export",
                            f"home-logo={export_path}",
                        ])

                    self.assertEqual(exit_code, 1)

    def test_review_command_rejects_no_actions_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            original_plan = json.loads(plan_path.read_text(encoding="utf-8"))

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["review", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            updated_plan = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual(updated_plan, original_plan)

    def test_crop_refs_writes_only_reference_crops_not_source_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)

            exit_code = cli_main(["crop-refs", "--project-root", str(root)])

            self.assertEqual(exit_code, 0)
            crop = root / ".pixsembly" / "assets" / "refs" / "home" / "home-logo-crop.png"
            self.assertTrue(crop.exists())
            with Image.open(crop) as img:
                self.assertEqual(img.size, (30, 20))
            self.assertFalse((root / ".pixsembly" / "source").exists())

    def test_crop_refs_skips_proposed_and_rejected_assets(self) -> None:
        crop_statuses = ("confirmed", "prompt_ready", "generated_raw", "post_processed", "generated")
        skipped_statuses = ("proposed", "rejected")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            template = plan["screens"][0]["assets"][0]
            plan["screens"][0]["assets"] = []
            for index, status in enumerate(crop_statuses + skipped_statuses):
                asset = json.loads(json.dumps(template))
                asset["id"] = f"asset-{index}"
                asset["label"] = f"Asset {index}"
                asset["status"] = status
                asset["reference_crop"] = f"assets/refs/home/asset-{index}-crop.png"
                asset["storage"]["default_path"] = f"assets/generated/home/asset-{index}.png"
                asset["storage"]["raw_path"] = f"assets/generated/home/raw/asset-{index}.png"
                asset["storage"]["final_path"] = f"assets/generated/home/asset-{index}.png"
                asset["prompt_file"] = f"assets/asset-prompts/home/asset-{index}.md"
                plan["screens"][0]["assets"].append(asset)
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            exit_code = cli_main(["crop-refs", "--project-root", str(root)])

            self.assertEqual(exit_code, 0)
            for index, status in enumerate(crop_statuses + skipped_statuses):
                with self.subTest(status=status):
                    crop = root / ".pixsembly" / "assets" / "refs" / "home" / f"asset-{index}-crop.png"
                    self.assertEqual(crop.exists(), status in crop_statuses)

    def test_crop_refs_returns_one_for_missing_source_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            (root / "home.png").unlink()

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["crop-refs", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            self.assertFalse((root / ".pixsembly" / "assets" / "refs" / "home" / "home-logo-crop.png").exists())

    def test_crop_refs_returns_one_for_invalid_persisted_bbox_without_crop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            plan["screens"][0]["assets"][0]["source_bbox"]["width"] = 200
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["crop-refs", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            self.assertFalse((root / ".pixsembly" / "assets" / "refs" / "home" / "home-logo-crop.png").exists())

    def test_crop_refs_returns_one_when_source_image_checksum_changes_without_crop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            Image.new("RGB", (100, 80), "#ffffff").save(root / "home.png")

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["crop-refs", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            self.assertFalse((root / ".pixsembly" / "assets" / "refs" / "home" / "home-logo-crop.png").exists())

    def test_crop_refs_returns_one_when_source_image_dimensions_change_without_crop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            Image.new("RGB", (120, 80), "#345678").save(root / "home.png")

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main(["crop-refs", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            self.assertFalse((root / ".pixsembly" / "assets" / "refs" / "home" / "home-logo-crop.png").exists())

    def test_generate_prompts_and_summary_for_confirmed_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)

            exit_code = cli_main(["write-prompts", "--project-root", str(root)])

            self.assertEqual(exit_code, 0)
            prompt_path = root / ".pixsembly" / "assets" / "asset-prompts" / "home" / "home-logo.md"
            summary_path = root / ".pixsembly" / "assets" / "reports" / "assets-summary.md"
            prompt = prompt_path.read_text(encoding="utf-8")
            summary = summary_path.read_text(encoding="utf-8")
            self.assertIn("# home-logo", prompt)
            self.assertIn("perfectly flat solid #000000 background", prompt)
            self.assertIn("No surrounding dashboard UI.", prompt)
            self.assertIn("home-logo", summary)
            self.assertIn("Key color: #000000", summary)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["screens"][0]["assets"][0]["status"], "prompt_ready")

    def test_write_prompts_skips_proposed_and_rejected_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            rejected = json.loads(json.dumps(plan["screens"][0]["assets"][0]))
            rejected["id"] = "rejected-logo"
            rejected["status"] = "rejected"
            rejected["storage"]["default_path"] = "assets/generated/home/rejected-logo.png"
            rejected["storage"]["raw_path"] = "assets/generated/home/raw/rejected-logo.png"
            rejected["storage"]["final_path"] = "assets/generated/home/rejected-logo.png"
            rejected["reference_crop"] = "assets/refs/home/rejected-logo-crop.png"
            rejected["prompt_file"] = "assets/asset-prompts/home/rejected-logo.md"
            plan["screens"][0]["assets"].append(rejected)
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            exit_code = cli_main(["write-prompts", "--project-root", str(root)])

            self.assertEqual(exit_code, 0)
            self.assertFalse((root / ".pixsembly" / "assets" / "asset-prompts" / "home" / "home-logo.md").exists())
            self.assertFalse((root / ".pixsembly" / "assets" / "asset-prompts" / "home" / "rejected-logo.md").exists())
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual([asset["status"] for asset in plan["screens"][0]["assets"]], ["proposed", "rejected"])

    def test_write_prompts_handles_opaque_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            asset["status"] = "confirmed"
            asset["background_strategy"] = {"needs_transparency": False, "mode": "opaque", "color": "#000000", "reason": "The asset is a full rectangular panel."}
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            exit_code = cli_main(["write-prompts", "--project-root", str(root)])

            self.assertEqual(exit_code, 0)
            prompt = (root / ".pixsembly" / "assets" / "asset-prompts" / "home" / "home-logo.md").read_text(encoding="utf-8")
            for heading in ("## Goal", "## Reference", "## Subject", "## Background", "## Constraints"):
                self.assertIn(heading, prompt)
            self.assertIn("Render as an opaque rectangular image", prompt)
            self.assertIn("Do not add transparency", prompt)

    def test_write_prompts_uses_spec_template_for_transparent_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)

            exit_code = cli_main(["write-prompts", "--project-root", str(root)])

            self.assertEqual(exit_code, 0)
            prompt = (root / ".pixsembly" / "assets" / "asset-prompts" / "home" / "home-logo.md").read_text(encoding="utf-8")
            for heading in ("## Goal", "## Reference", "## Subject", "## Background", "## Constraints"):
                self.assertIn(heading, prompt)
            for expected in (
                "perfectly flat solid #000000 background",
                "one uniform #000000 color with no shadows, gradients, texture, reflections, floor plane, or lighting variation",
                "Do not use #000000 anywhere in the subject",
                "Do not add any white sticker outline, outer white border, halo, glow, matting fringe, or cutout rim around the subject",
                "Keep white highlights inside the subject only",
                "The visible outer edge should belong to the subject itself, not a separate white outline",
                "No surrounding dashboard UI",
                "No text labels unless the asset is explicitly a wordmark",
                "No border",
                "No mockup frame",
                "No watermark",
                "Leave generous padding around the subject",
                "Preserve original proportions and visual weight",
            ):
                self.assertIn(expected, prompt)

    def test_write_prompts_does_not_add_transparency_fringe_rules_to_opaque_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            asset["status"] = "confirmed"
            asset["background_strategy"] = {"needs_transparency": False, "mode": "opaque", "color": "#000000"}
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)

            prompt = (root / ".pixsembly" / "assets" / "asset-prompts" / "home" / "home-logo.md").read_text(encoding="utf-8")
            self.assertNotIn("white sticker outline", prompt)
            self.assertNotIn("matting fringe", prompt)

    def test_write_prompts_is_idempotent_for_prompt_ready_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"

            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)
            first_plan = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)
            second_plan = json.loads(plan_path.read_text(encoding="utf-8"))

            self.assertEqual(second_plan, first_plan)
            history = second_plan["screens"][0]["assets"][0]["history"]
            self.assertEqual(sum(1 for event in history if event["action"] == "prompt_ready"), 1)

    def test_write_prompts_flattens_multiline_summary_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            asset["status"] = "confirmed"
            asset["rationale"] = "Preserve brand.\n## Fake Heading"
            asset["subject"] = "A logo.\n# Fake Subject"
            asset["background_strategy"]["reason"] = "Black is absent.\n### Fake Reason"
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)

            summary = (root / ".pixsembly" / "assets" / "reports" / "assets-summary.md").read_text(encoding="utf-8")
            self.assertNotIn("\n## Fake Heading\n", summary)
            self.assertNotIn("\n# Fake Subject\n", summary)
            self.assertNotIn("\n### Fake Reason\n", summary)
            self.assertIn(r"Reason: Black is absent. \#\#\# Fake Reason", summary)

    def test_generate_dry_run_records_draw_and_postprocess_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            self.assertEqual(cli_main(["crop-refs", "--project-root", str(root)]), 0)
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)

            exit_code = cli_main(["generate", "--project-root", str(root), "--dry-run"])

            self.assertEqual(exit_code, 0)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            generation = plan["screens"][0]["assets"][0]["generation"]
            self.assertIn("scripts/ask_draw.sh", generation["draw_command"][0])
            self.assertIn("--ref", generation["draw_command"])
            self.assertIn("scripts/prepare_image_asset.py", generation["postprocess_command"][0])
            self.assertTrue(generation["dry_run"])

            summary = (root / ".pixsembly" / "assets" / "reports" / "assets-summary.md").read_text(encoding="utf-8")
            for expected in (
                "Generation Commands",
                "scripts/ask_draw.sh",
                "scripts/prepare_image_asset.py",
                "--key-threshold",
                "62",
                "--feather",
                "54",
                "--despill",
                "--padding",
                "10",
                "Use HTML/CSS for cards, text, buttons, navigation, and common icons.",
                "Use generated assets as standalone image assets.",
                "Use source_bbox only as an initial layout hint.",
            ):
                self.assertIn(expected, summary)

    def test_generate_opaque_dry_run_uses_default_output_without_postprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            asset["status"] = "confirmed"
            asset["background_strategy"] = {
                "needs_transparency": False,
                "mode": "opaque",
                "color": "#000000",
                "reason": "The asset is a complete opaque rectangle.",
            }
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)

            exit_code = cli_main(["generate", "--project-root", str(root), "--dry-run"])

            self.assertEqual(exit_code, 0)
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            generation = plan["screens"][0]["assets"][0]["generation"]
            draw_command = generation["draw_command"]
            output_path = Path(draw_command[draw_command.index("-o") + 1])
            self.assertEqual(output_path, (root / ".pixsembly" / "assets" / "generated" / "home" / "home-logo.png").resolve())
            self.assertNotIn("postprocess_command", generation)

    def test_generate_dry_run_keeps_prompt_ready_and_does_not_require_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)

            exit_code = cli_main(["generate", "--project-root", str(root), "--dry-run"])

            self.assertEqual(exit_code, 0)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            self.assertEqual(asset["status"], "prompt_ready")
            self.assertFalse((root / ".pixsembly" / "assets" / "generated" / "home" / "raw" / "home-logo.png").exists())
            self.assertFalse((root / ".pixsembly" / "assets" / "generated" / "home" / "home-logo.png").exists())

    def test_generate_real_opaque_asset_exports_when_final_asset_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            asset["status"] = "confirmed"
            asset["background_strategy"] = {
                "needs_transparency": False,
                "mode": "opaque",
                "color": "#000000",
                "reason": "The asset is a complete opaque rectangle.",
            }
            asset["storage"]["user_requested_path"] = "src/assets/logo.png"
            asset["storage"]["final_path"] = "src/assets/logo.png"
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)

            def fake_run(command: list[str], *, check: bool) -> None:
                self.assertTrue(check)
                output_path = Path(command[command.index("-o") + 1])
                output_path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (16, 16), "#abcdef").save(output_path)

            with mock.patch("scripts.pixsembly_assets.subprocess.run", side_effect=fake_run) as run_mock:
                exit_code = cli_main(["generate", "--project-root", str(root)])

            self.assertEqual(exit_code, 0)
            self.assertEqual(run_mock.call_count, 1)
            updated = json.loads(plan_path.read_text(encoding="utf-8"))
            updated_asset = updated["screens"][0]["assets"][0]
            self.assertEqual(updated_asset["status"], "generated")
            self.assertTrue(updated_asset["storage"]["copied_from_pixsembly"])
            self.assertTrue((root / "src" / "assets" / "logo.png").exists())

    def test_generate_real_export_requires_existing_internal_final_asset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            asset["status"] = "confirmed"
            asset["background_strategy"] = {
                "needs_transparency": False,
                "mode": "opaque",
                "color": "#000000",
                "reason": "The asset is a complete opaque rectangle.",
            }
            asset["storage"]["user_requested_path"] = "src/assets/logo.png"
            asset["storage"]["final_path"] = "src/assets/logo.png"
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)

            with mock.patch("scripts.pixsembly_assets.subprocess.run", return_value=None):
                with contextlib.redirect_stderr(io.StringIO()):
                    exit_code = cli_main(["generate", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            self.assertFalse((root / "src" / "assets" / "logo.png").exists())
            updated = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertFalse(updated["screens"][0]["assets"][0]["storage"]["copied_from_pixsembly"])

    def test_generate_real_transparent_asset_persists_failed_status_when_postprocess_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            self.assertEqual(cli_main(["crop-refs", "--project-root", str(root)]), 0)
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"

            def fake_run(command: list[str], *, check: bool) -> None:
                if "prepare_image_asset.py" in command[0]:
                    raise subprocess.CalledProcessError(2, command)
                output_path = Path(command[command.index("-o") + 1])
                output_path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (16, 16), "#000000").save(output_path)

            with mock.patch("scripts.pixsembly_assets.subprocess.run", side_effect=fake_run):
                with contextlib.redirect_stderr(io.StringIO()):
                    exit_code = cli_main(["generate", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            updated = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = updated["screens"][0]["assets"][0]
            self.assertEqual(asset["status"], "failed")
            self.assertIn("error", asset["generation"])
            self.assertIn("prepare_image_asset.py", asset["generation"]["error"])
            self.assertTrue((root / ".pixsembly" / "assets" / "generated" / "home" / "raw" / "home-logo.png").exists())
            summary = (root / ".pixsembly" / "assets" / "reports" / "assets-summary.md").read_text(encoding="utf-8")
            self.assertIn("Status: failed", summary)

    def test_generate_missing_prompt_file_marks_asset_failed_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            (root / ".pixsembly" / "assets" / "asset-prompts" / "home" / "home-logo.md").unlink()

            with mock.patch("scripts.pixsembly_assets.subprocess.run") as run_mock:
                with contextlib.redirect_stderr(io.StringIO()):
                    exit_code = cli_main(["generate", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            run_mock.assert_not_called()
            updated = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = updated["screens"][0]["assets"][0]
            self.assertEqual(asset["status"], "failed")
            self.assertIn("prompt file not found", asset["generation"]["error"])

    def test_generate_rejects_existing_export_target_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            asset["status"] = "confirmed"
            asset["background_strategy"] = {
                "needs_transparency": False,
                "mode": "opaque",
                "color": "#000000",
                "reason": "The asset is a complete opaque rectangle.",
            }
            asset["storage"]["user_requested_path"] = "src/assets/logo.png"
            asset["storage"]["final_path"] = "src/assets/logo.png"
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)
            existing_target = root / "src" / "assets" / "logo.png"
            existing_target.parent.mkdir(parents=True)
            existing_target.write_text("existing", encoding="utf-8")

            def fake_run(command: list[str], *, check: bool) -> None:
                output_path = Path(command[command.index("-o") + 1])
                output_path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (16, 16), "#abcdef").save(output_path)

            with mock.patch("scripts.pixsembly_assets.subprocess.run", side_effect=fake_run):
                with contextlib.redirect_stderr(io.StringIO()):
                    exit_code = cli_main(["generate", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            self.assertEqual(existing_target.read_text(encoding="utf-8"), "existing")

    def test_generate_rejects_corrupt_export_path_before_running_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            plan_path = root / ".pixsembly" / "assets" / "assets-plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            asset["status"] = "prompt_ready"
            asset["storage"]["user_requested_path"] = "../outside.png"
            asset["storage"]["final_path"] = "../outside.png"
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            with mock.patch("scripts.pixsembly_assets.subprocess.run") as run_mock:
                with contextlib.redirect_stderr(io.StringIO()):
                    exit_code = cli_main(["generate", "--project-root", str(root)])

            self.assertEqual(exit_code, 1)
            run_mock.assert_not_called()
            self.assertFalse((root.parent / "outside.png").exists())

    def test_review_and_summary_escape_markdown_sequences_in_free_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            candidates_path = root / "candidates.json"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            injected_text = "Logo [x](url) <script> ![](bad.png)"
            candidates_path.write_text(json.dumps({
                "screen_id": "home",
                "assets": [{
                    "id": "home-logo",
                    "label": injected_text,
                    "category": "logo",
                    "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                    "rationale": injected_text,
                    "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#000000", "reason": injected_text},
                    "subject": injected_text,
                }],
            }), encoding="utf-8")

            self.assertEqual(cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)]), 0)
            review = (root / ".pixsembly" / "assets" / "assets-review.md").read_text(encoding="utf-8")
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)
            summary = (root / ".pixsembly" / "assets" / "reports" / "assets-summary.md").read_text(encoding="utf-8")

            for rendered in (review, summary):
                with self.subTest(rendered=rendered[:20]):
                    self.assertNotIn("[x](url)", rendered)
                    self.assertNotIn("<script>", rendered)
                    self.assertNotIn("![](bad.png)", rendered)
                    self.assertIn(r"\[x\]\(url\)", rendered)
                    self.assertIn(r"\<script\>", rendered)
                    self.assertIn(r"\!\[\]\(bad.png\)", rendered)

    def test_review_and_summary_escape_project_source_and_output_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            injected = "[x](url) <script> ![](bad.png)"
            image_path = root / f"home {injected}.png"
            candidates_path = root / "candidates.json"
            export_path = f"dist/home-logo {injected}.png"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", f"demo {injected}", "--screen", f"home={image_path}"]), 0)
            candidates_path.write_text(json.dumps({
                "screen_id": "home",
                "assets": [{
                    "id": "home-logo",
                    "label": "Logo",
                    "category": "logo",
                    "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                    "rationale": "Brand mark should be preserved.",
                    "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#000000", "reason": "Black is absent."},
                }],
            }), encoding="utf-8")

            self.assertEqual(cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)]), 0)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo", "--export", f"home-logo={export_path}"]), 0)
            review = (root / ".pixsembly" / "assets" / "assets-review.md").read_text(encoding="utf-8")
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)
            summary = (root / ".pixsembly" / "assets" / "reports" / "assets-summary.md").read_text(encoding="utf-8")

            for rendered in (review, summary):
                with self.subTest(rendered=rendered[:20]):
                    self.assertNotIn("[x](url)", rendered)
                    self.assertNotIn("<script>", rendered)
                    self.assertNotIn("![](bad.png)", rendered)
                    self.assertIn(r"\[x\]\(url\)", rendered)
                    self.assertIn(r"\<script\>", rendered)
                    self.assertIn(r"\!\[\]\(bad.png\)", rendered)

    def test_cli_init_rejects_unsafe_screen_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "mockup.png"
            Image.new("RGB", (64, 40), "#123456").save(image_path)

            with contextlib.redirect_stderr(io.StringIO()):
                exit_code = cli_main([
                    "init",
                    "--project-root",
                    str(root),
                    "--project-name",
                    "demo",
                    "--screen",
                    f"../out={image_path}",
                ])

            self.assertEqual(exit_code, 1)
            self.assertFalse((root / ".pixsembly" / "assets" / "assets-plan.json").exists())

    def test_validate_plan_rejects_duplicate_screen_ids(self) -> None:
        plan = build_empty_plan(project_name="demo", screens=[
            {
                "id": "home",
                "source_image": "/abs/home.png",
                "width": 100,
                "height": 100,
                "checksum": "sha256:" + "a" * 64,
            },
            {
                "id": "home",
                "source_image": "/abs/home-2.png",
                "width": 100,
                "height": 100,
                "checksum": "sha256:" + "b" * 64,
            },
        ])

        with self.assertRaisesRegex(PixsemblyError, "duplicate screen id"):
            validate_plan(plan)

    def test_validate_plan_rejects_invalid_asset_storage(self) -> None:
        required_storage_keys = ("default_path", "raw_path", "user_requested_path", "final_path", "copied_from_pixsembly")
        for key in required_storage_keys:
            with self.subTest(missing=key):
                plan = valid_plan_with_asset()
                del plan["screens"][0]["assets"][0]["storage"][key]

                with self.assertRaisesRegex(PixsemblyError, "storage"):
                    validate_plan(plan)

        plan = valid_plan_with_asset()
        plan["screens"][0]["assets"][0]["storage"]["copied_from_pixsembly"] = "false"
        with self.assertRaisesRegex(PixsemblyError, "copied_from_pixsembly"):
            validate_plan(plan)

    def test_validate_plan_rejects_unsafe_default_storage_paths(self) -> None:
        for default_path in ("../x.png", "/tmp/x.png"):
            with self.subTest(default_path=default_path):
                plan = valid_plan_with_asset()
                plan["screens"][0]["assets"][0]["storage"]["default_path"] = default_path

                with self.assertRaisesRegex(PixsemblyError, "default_path"):
                    validate_plan(plan)

    def test_validate_plan_rejects_raw_storage_outside_screen_raw_directory(self) -> None:
        plan = valid_plan_with_asset()
        plan["screens"][0]["assets"][0]["storage"]["raw_path"] = "assets/generated/home/home-logo.png"

        with self.assertRaisesRegex(PixsemblyError, "raw_path"):
            validate_plan(plan)

    def test_validate_plan_rejects_unsafe_user_requested_storage_path(self) -> None:
        for user_requested_path in (".git/hooks/x", "../x.png", "src/.git/hooks/post-commit", "dist/.pixsembly/logo.png"):
            with self.subTest(user_requested_path=user_requested_path):
                plan = valid_plan_with_asset()
                storage = plan["screens"][0]["assets"][0]["storage"]
                storage["user_requested_path"] = user_requested_path
                storage["final_path"] = user_requested_path

                with self.assertRaisesRegex(PixsemblyError, "user_requested_path"):
                    validate_plan(plan)

    def test_validate_plan_rejects_duplicate_asset_ids_across_screens(self) -> None:
        plan = valid_plan_with_asset()
        second_screen = {
            "id": "settings",
            "source_image": "/abs/settings.png",
            "width": 100,
            "height": 100,
            "checksum": "sha256:" + "b" * 64,
            "assets": [json.loads(json.dumps(plan["screens"][0]["assets"][0]))],
        }
        asset = second_screen["assets"][0]
        asset["reference_crop"] = "assets/refs/settings/home-logo-crop.png"
        asset["prompt_file"] = "assets/asset-prompts/settings/home-logo.md"
        asset["storage"]["default_path"] = "assets/generated/settings/home-logo.png"
        asset["storage"]["raw_path"] = "assets/generated/settings/raw/home-logo.png"
        asset["storage"]["final_path"] = "assets/generated/settings/home-logo.png"
        plan["screens"].append(second_screen)

        with self.assertRaisesRegex(PixsemblyError, "duplicate asset id"):
            validate_plan(plan)

    def test_validate_plan_rejects_malformed_rejected_colors(self) -> None:
        plan = valid_plan_with_asset()
        plan["screens"][0]["assets"][0]["background_strategy"]["rejected_colors"] = [{}]
        with self.assertRaisesRegex(PixsemblyError, "rejected_colors"):
            validate_plan(plan)

        plan = valid_plan_with_asset()
        plan["screens"][0]["assets"][0]["background_strategy"]["rejected_colors"] = [{"color": "#00ff00", "reason": 7}]
        with self.assertRaisesRegex(PixsemblyError, "rejected_colors"):
            validate_plan(plan)

    def test_validate_plan_rejects_malformed_screen_and_asset_shapes(self) -> None:
        malformed_cases = []

        plan = valid_plan_with_asset()
        plan["screens"][0]["width"] = "100"
        malformed_cases.append(("width", plan))

        plan = valid_plan_with_asset()
        plan["screens"][0]["height"] = True
        malformed_cases.append(("height", plan))

        plan = valid_plan_with_asset()
        plan["screens"][0]["assets"] = {}
        malformed_cases.append(("assets", plan))

        plan = valid_plan_with_asset()
        plan["screens"][0]["assets"] = ["not-a-dict"]
        malformed_cases.append(("asset", plan))

        plan = valid_plan_with_asset()
        plan["screens"][0]["assets"][0]["background_strategy"] = "transparent"
        malformed_cases.append(("background_strategy", plan))

        for expected_message, plan in malformed_cases:
            with self.subTest(expected_message=expected_message):
                with self.assertRaisesRegex(PixsemblyError, expected_message):
                    validate_plan(plan)

    def test_validate_plan_rejects_unsafe_reference_crop_paths(self) -> None:
        for reference_crop in ("assets/refs/home/../outside.png", "/tmp/outside.png", "assets/refs/other/home-logo-crop.png"):
            with self.subTest(reference_crop=reference_crop):
                plan = valid_plan_with_asset()
                plan["screens"][0]["assets"][0]["reference_crop"] = reference_crop

                with self.assertRaisesRegex(PixsemblyError, "reference_crop"):
                    validate_plan(plan)

    def test_validate_plan_rejects_prompt_file_outside_screen_prompt_directory(self) -> None:
        for prompt_file in ("assets/asset-prompts/home/../outside.md", "/tmp/home-logo.md", "assets/refs/home/home-logo.md", "assets/asset-prompts/other/home-logo.md"):
            with self.subTest(prompt_file=prompt_file):
                plan = valid_plan_with_asset()
                plan["screens"][0]["assets"][0]["prompt_file"] = prompt_file

                with self.assertRaisesRegex(PixsemblyError, "prompt_file"):
                    validate_plan(plan)

    def test_validate_plan_rejects_white_key_color(self) -> None:
        plan = build_empty_plan(project_name="demo", screens=[{
            "id": "home",
            "source_image": "/abs/home.png",
            "width": 100,
            "height": 100,
            "checksum": "sha256:" + "a" * 64,
        }])
        plan["screens"][0]["assets"].append({
            "id": "home-logo",
            "label": "Logo",
            "category": "logo",
            "status": "confirmed",
            "source_bbox": {"x": 1, "y": 1, "width": 10, "height": 10, "purpose": "reference_crop_and_reconstruction_hint"},
            "rationale": "Brand mark should be preserved.",
            "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ffffff"},
            "storage": {"default_path": "assets/generated/home/home-logo.png", "raw_path": "assets/generated/home/raw/home-logo.png", "user_requested_path": "", "final_path": "assets/generated/home/home-logo.png", "copied_from_pixsembly": False},
            "reference_crop": "assets/refs/home/home-logo-crop.png",
            "prompt_file": "assets/asset-prompts/home/home-logo.md",
            "history": [],
        })

        with self.assertRaisesRegex(PixsemblyError, "#ffffff"):
            validate_plan(plan)


if __name__ == "__main__":
    unittest.main()
