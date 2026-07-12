from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/verifying-visual-fidelity"
COMPARE_SCRIPT = SKILL / "scripts/compare_mockup.py"
LOOP_SCRIPT = SKILL / "scripts/verification_loop.py"
FIXTURES = ROOT / "tests/fixtures/visual"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ComparisonTests(unittest.TestCase):
    def test_exact_match_scores_one_and_writes_artifacts(self):
        module = load_module("compare_mockup", COMPARE_SCRIPT)
        with tempfile.TemporaryDirectory() as directory:
            result = module.compare(
                FIXTURES / "reference.png",
                FIXTURES / "matching.png",
                Path(directory),
            )
            self.assertEqual(result["score"], 1.0)
            for name in ("candidate", "diff", "heatmap", "report"):
                self.assertTrue(Path(result["artifacts"][name]).is_file(), name)
            self.assertEqual(result["corrections"], [])

    def test_shifted_image_fails_threshold_and_categorizes_differences(self):
        module = load_module("compare_mockup_shifted", COMPARE_SCRIPT)
        with tempfile.TemporaryDirectory() as directory:
            result = module.compare(
                FIXTURES / "reference.png",
                FIXTURES / "shifted.png",
                Path(directory),
            )
        self.assertLess(result["score"], 0.99)
        self.assertGreater(result["metrics"]["rms_diff"], 0)
        self.assertGreater(result["metrics"]["mean_abs_diff"], 0)
        self.assertEqual(
            {item["category"] for item in result["corrections"]},
            {"geometry", "color", "asset"},
        )

    def test_candidate_is_normalized_to_reference_dimensions(self):
        module = load_module("compare_mockup_normalized", COMPARE_SCRIPT)
        from PIL import Image

        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory) / "small.png"
            Image.new("RGB", (20, 20), "white").save(candidate)
            result = module.compare(FIXTURES / "reference.png", candidate, Path(directory) / "run")
            with Image.open(result["artifacts"]["candidate"]) as normalized:
                self.assertEqual(normalized.size, (80, 60))


class StopPolicyTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module("verification_loop", LOOP_SCRIPT)

    def test_stops_when_threshold_passes(self):
        result = self.module.should_stop([{"score": 0.995}], 6, 0.99)
        self.assertEqual(result, {"stop": True, "reason": "threshold_met"})

    def test_stops_at_max_iterations(self):
        history = [{"score": score} for score in (0.7, 0.8, 0.9)]
        result = self.module.should_stop(history, 3, 0.99)
        self.assertEqual(result, {"stop": True, "reason": "max_iterations"})

    def test_stops_after_two_rounds_without_material_improvement(self):
        history = [{"score": score} for score in (0.80, 0.805, 0.806)]
        result = self.module.should_stop(history, 8, 0.99)
        self.assertEqual(result, {"stop": True, "reason": "no_material_improvement"})

    def test_stops_for_user_design_decision(self):
        history = [{"score": 0.8, "requires_user_decision": True}]
        result = self.module.should_stop(history, 8, 0.99)
        self.assertEqual(result, {"stop": True, "reason": "user_decision_required"})

    def test_continues_when_no_terminal_condition_applies(self):
        history = [{"score": 0.7}, {"score": 0.8}]
        result = self.module.should_stop(history, 8, 0.99)
        self.assertEqual(result, {"stop": False, "reason": "continue"})


class SkillBehaviorTests(unittest.TestCase):
    def test_with_skill_measures_reports_and_stops_without_editing_frontend(self):
        text = (ROOT / "tests/skill_behavior/verifying-visual-fidelity/with-skill.md").read_text()
        for phrase in ("measure", "report", "terminal condition", "never edits frontend"):
            self.assertIn(phrase, text.lower())

    def test_capture_script_reports_missing_browser_dependency(self):
        script = SKILL / "scripts/capture_page.sh"
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                ["/bin/bash", str(script), "http://localhost:3000", "1440x900", str(Path(directory) / "page.png")],
                text=True,
                capture_output=True,
                env={**os.environ, "PATH": directory},
            )
        self.assertEqual(result.returncode, 3)
        self.assertIn("Missing browser dependency", result.stderr)


if __name__ == "__main__":
    unittest.main()
