from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from scripts.pixsembly_assets import (
    DEFAULT_KEY_COLORS,
    PixsemblyError,
    build_empty_plan,
    default_paths,
    image_metadata,
    validate_source_bbox,
)


class PixsemblyAssetsCoreTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
