import unittest
import tempfile
from pathlib import Path

from PIL import Image

from skills.pixsembly.scripts.pixsembly.contracts import sha256_file
from skills.pixsembly.scripts.pixsembly.delivery import DeliveryError, _verify_visual_evidence
from skills.pixsembly.scripts.pixsembly.visual_compare import compare_images


class VisualCompareTests(unittest.TestCase):
    def test_matching_and_shifted_images_are_distinguished(self) -> None:
        reference = Image.new("RGB", (8, 8), "white")
        shifted = reference.copy()
        shifted.putpixel((0, 0), (0, 0, 0))
        self.assertEqual(compare_images(reference, reference)["status"], "passed")
        self.assertEqual(compare_images(reference, shifted, threshold=0)["status"], "failed")

    def test_visual_evidence_cannot_change_comparison_parameters(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            design_path = root / ".pixsembly/design/prototypes/home.png"
            screenshot_path = root / ".pixsembly/verification/screenshots/home.png"
            design_path.parent.mkdir(parents=True)
            screenshot_path.parent.mkdir(parents=True)
            Image.new("RGB", (8, 8), "white").save(design_path, format="PNG")
            Image.new("RGB", (8, 8), "white").save(screenshot_path, format="PNG")
            design = {
                "design_version": "design-1",
                "prototypes": [
                    {
                        "id": "home",
                        "path": ".pixsembly/design/prototypes/home.png",
                        "sha256": sha256_file(design_path),
                    }
                ],
            }
            case = {
                "case_id": "visual-home",
                "dpr": 1,
                "design_reference": "home",
                "design_path": ".pixsembly/design/prototypes/home.png",
                "visual_compare": {
                    "threshold": 3,
                    "allowed_ratio": 0.0,
                    "ignore_regions": [],
                    "hard_regions": [],
                },
            }
            screenshot = {
                "path": ".pixsembly/verification/screenshots/home.png",
                "dimensions": {"width": 8, "height": 8},
                "dpr": 1,
                "design_reference": "home",
                "design_path": ".pixsembly/design/prototypes/home.png",
                "design_sha256": sha256_file(design_path),
                "compare": {
                    "threshold": 999,
                    "allowed_ratio": 1.0,
                    "ignore_regions": [],
                    "hard_regions": [],
                },
                "diff_path": ".pixsembly/verification/diffs/home.png",
            }
            with self.assertRaisesRegex(DeliveryError, "comparison parameters"):
                _verify_visual_evidence(root, design, case, screenshot)


if __name__ == "__main__":
    unittest.main()
