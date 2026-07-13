from __future__ import annotations

import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/verifying-visual-fidelity"
COMPARE_SCRIPT = SKILL / "scripts/compare_mockup.py"
LOOP_SCRIPT = SKILL / "scripts/verification_loop.py"
FRONTEND_SCRIPT = ROOT / "skills/generating-frontend/scripts/generate_frontend.py"
FIXTURES = ROOT / "tests/fixtures/visual"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def project_run():
    previous = Path.cwd()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        os.chdir(root)
        try:
            yield root, root / ".pixsembly/verification/runs/test-run"
        finally:
            os.chdir(previous)


def pair(root: Path, kind: str) -> tuple[Path, Path]:
    reference = Image.new("RGBA", (40, 40), "white")
    candidate = Image.new("RGBA", (40, 40), "white")
    rd, cd = ImageDraw.Draw(reference), ImageDraw.Draw(candidate)
    rd.rectangle((8, 8, 30, 30), fill="black")
    if kind == "geometry":
        cd.rectangle((12, 8, 34, 30), fill="black")
    elif kind == "color":
        cd.rectangle((8, 8, 30, 30), fill="red")
    elif kind == "asset":
        cd.ellipse((8, 8, 30, 30), fill="black")
    a, b = root / "reference.png", root / "candidate.png"
    reference.save(a)
    candidate.save(b)
    return a, b


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module(self.id(), COMPARE_SCRIPT)

    def test_exact_match_writes_separate_versioned_corrections_contract(self):
        with project_run() as (_, run):
            result = self.module.compare(FIXTURES / "reference.png", FIXTURES / "matching.png", run)
            self.assertEqual(result["score"], 1.0)
            self.assertEqual(set(result["artifacts"]), {"candidate", "diff", "heatmap", "report", "corrections"})
            corrections = json.loads(Path(result["artifacts"]["corrections"]).read_text())
            self.assertEqual(corrections["schema_version"], "1.0")
            self.assertEqual(corrections["kind"], "visual_corrections")
            self.assertEqual(corrections["text"], {})
            self.assertEqual(corrections["styles"], {})
            report = json.loads(Path(result["artifacts"]["report"]).read_text())
            self.assertNotIn("text", report)
            self.assertNotIn("styles", report)

    def test_cli_manifest_symlink_victim_is_preserved(self):
        with project_run() as (root, run):
            victim = root / "victim.json"; victim.write_text("owned")
            manifest = root / ".pixsembly/verification/manifest.json"; manifest.parent.mkdir(parents=True, exist_ok=True); manifest.symlink_to(victim)
            result = subprocess.run([sys.executable, str(COMPARE_SCRIPT), str(FIXTURES / "reference.png"),
                                     str(FIXTURES / "matching.png"), "--output-dir", str(run)], cwd=root,
                                    text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0); self.assertEqual(victim.read_text(), "owned")

    def test_isolated_differences_have_only_measured_category_and_targeted_map(self):
        for kind in ("geometry", "color", "asset"):
            with self.subTest(kind=kind), project_run() as (root, run):
                reference, candidate = pair(root, kind)
                result = self.module.compare(reference, candidate, run)
                self.assertEqual([item["category"] for item in result["differences"]], [kind])
                correction = json.loads(Path(result["artifacts"]["corrections"]).read_text())
                self.assertEqual(set(correction["styles"]), {"$root"})
                self.assertIn(kind, correction["evidence"])

    def test_combined_difference_emits_all_independently_measured_categories(self):
        with project_run() as (root, run):
            reference = Image.new("RGBA", (50, 50), "white")
            candidate = Image.new("RGBA", (50, 50), "white")
            ImageDraw.Draw(reference).rectangle((8, 8, 32, 32), fill="black")
            ImageDraw.Draw(candidate).ellipse((14, 8, 40, 34), fill="red")
            a, b = root / "reference.png", root / "candidate.png"
            reference.save(a); candidate.save(b)
            result = self.module.compare(a, b, run)
            self.assertEqual({item["category"] for item in result["differences"]}, {"geometry", "color", "asset"})

    def test_visual_corrections_root_selector_applies_to_real_ir_root_id(self):
        frontend = load_module("frontend_integration", FRONTEND_SCRIPT)
        with project_run() as (root, run):
            reference, candidate = pair(root, "geometry")
            result = self.module.compare(reference, candidate, run)
            corrections = json.loads(Path(result["artifacts"]["corrections"]).read_text())
            ir = {
                "screen": {"name": "Home"}, "design_tokens": {}, "breakpoints": [], "asset_bindings": [],
                "component_tree": {"id": "home-page", "type": "page", "children": []},
            }
            target = root / "frontend"
            frontend._generate_files(ir, target, "html", corrections)
            css = (target / "src/styles/pixsembly.css").read_text()
            self.assertIn('[data-component-id="home-page"]', css)
            self.assertIn("transform: translate(-4px, 0px)", css)

    def test_candidate_is_normalized_to_reference_dimensions(self):
        with project_run() as (root, run):
            candidate = root / "small.png"
            Image.new("RGB", (20, 20), "white").save(candidate)
            result = self.module.compare(FIXTURES / "reference.png", candidate, run)
            with Image.open(result["artifacts"]["candidate"]) as normalized:
                self.assertEqual(normalized.size, (80, 60))

    def test_transparent_hidden_rgb_is_equal_after_defined_composite(self):
        with project_run() as (root, run):
            a = Image.new("RGBA", (20, 20), (255, 0, 0, 0))
            b = Image.new("RGBA", (20, 20), (0, 255, 0, 0))
            reference, candidate = root / "a.png", root / "b.png"
            a.save(reference); b.save(candidate)
            result = self.module.compare(reference, candidate, run)
            self.assertEqual(result["score"], 1.0)
            self.assertEqual(result["metrics"]["alpha_background"], "#ffffff")

    def test_animated_input_is_rejected(self):
        with project_run() as (root, run):
            animated = root / "animated.gif"
            Image.new("RGB", (10, 10), "white").save(
                animated, save_all=True, append_images=[Image.new("RGB", (10, 10), "black")]
            )
            with self.assertRaisesRegex(ValueError, "animated"):
                self.module.compare(animated, animated, run)

    def test_output_must_be_beneath_runs_root(self):
        with project_run() as (root, _):
            with self.assertRaisesRegex(ValueError, "verification/runs"):
                self.module.compare(FIXTURES / "reference.png", FIXTURES / "matching.png", root / "outside")

    def test_symlink_victim_is_not_overwritten(self):
        with project_run() as (root, run):
            run.mkdir(parents=True)
            victim = root / "victim.json"
            victim.write_text("owned")
            (run / "report.json").symlink_to(victim)
            with self.assertRaisesRegex(ValueError, "symlink"):
                self.module.compare(FIXTURES / "reference.png", FIXTURES / "matching.png", run)
            self.assertEqual(victim.read_text(), "owned")

    def test_directory_substitution_race_uses_open_inode_and_rejects_publish(self):
        with project_run() as (root, run):
            moved = root / "opened-run"
            victim = root / "victim-dir"
            victim.mkdir()

            def substitute(path):
                path.rename(moved)
                path.symlink_to(victim, target_is_directory=True)

            self.module._TEST_AFTER_OPEN_HOOK = substitute
            with self.assertRaisesRegex(RuntimeError, "changed during verification"):
                self.module.compare(FIXTURES / "reference.png", FIXTURES / "matching.png", run)
            self.assertEqual(list(victim.iterdir()), [])
            self.assertTrue((moved / "candidate.png").is_file())


class StopPolicyTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module(self.id(), LOOP_SCRIPT)

    def test_threshold_has_precedence_over_user_decision(self):
        result = self.module.should_stop([{"score": .995, "requires_user_decision": True}], 6, .99)
        self.assertEqual(result, {"stop": True, "reason": "threshold_met"})

    def test_zero_max_stops_even_with_empty_history(self):
        self.assertEqual(self.module.should_stop([], 0, .99), {"stop": True, "reason": "max_iterations"})

    def test_stop_conditions_and_continue(self):
        cases = [
            ([{"score": .7}, {"score": .8}, {"score": .9}], 3, "max_iterations"),
            ([{"score": .8}, {"score": .805}, {"score": .806}], 8, "no_material_improvement"),
            ([{"score": .8, "requires_user_decision": True}], 8, "user_decision_required"),
        ]
        for history, limit, reason in cases:
            with self.subTest(reason=reason):
                self.assertEqual(self.module.should_stop(history, limit, .99), {"stop": True, "reason": reason})
        self.assertEqual(self.module.should_stop([{"score": .7}, {"score": .8}], 8, .99), {"stop": False, "reason": "continue"})

    def test_rejects_invalid_policy_and_scores(self):
        invalid = [
            ([], -1, .9), ([], 1, -0.1), ([], 1, 1.1), ([], 1, math.nan),
            ([{"score": math.inf}], 1, .9), ([{"score": -0.1}], 1, .9), ([{"score": 1.1}], 1, .9),
        ]
        for history, limit, threshold in invalid:
            with self.subTest(history=history, limit=limit, threshold=threshold), self.assertRaises(ValueError):
                self.module.should_stop(history, limit, threshold)


class SkillBehaviorTests(unittest.TestCase):
    def test_with_skill_measures_routes_corrections_and_stops_without_edits(self):
        text = (ROOT / "tests/skill_behavior/verifying-visual-fidelity/with-skill.md").read_text().lower()
        for phrase in ("measure", "report", "stalled improvement", "orchestrator", "15/15"):
            self.assertIn(phrase, text)
        baseline = (ROOT / "tests/skill_behavior/verifying-visual-fidelity/baseline.md").read_text().lower()
        baseline_ids = re.findall(r"## invocation `([^`]+)`", baseline)
        skill_ids = re.findall(r"## invocation `([^`]+)`", text)
        self.assertEqual(len(baseline_ids), 5)
        self.assertEqual(len(skill_ids), 5)
        self.assertEqual(len(set(baseline_ids + skill_ids)), 10)
        self.assertTrue(all("vf_base_" in identity for identity in baseline_ids))
        self.assertTrue(all("vf_skill_" in identity for identity in skill_ids))
        self.assertIn("7/15", baseline)

    def test_capture_reports_missing_cli_or_chromium(self):
        script = SKILL / "scripts/capture_page.sh"
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(["/bin/bash", str(script), "http://localhost", "100x100", f"{directory}/p.png"], text=True, capture_output=True, env={**os.environ, "PATH": directory})
            self.assertEqual(result.returncode, 3)
            self.assertIn("Missing browser dependency", result.stderr)

            fake = Path(directory) / "npx"
            fake.write_text("#!/bin/sh\n[ \"$3\" = --version ] && exit 0\necho 'Executable does not exist at chromium' >&2\nexit 1\n")
            fake.chmod(0o755)
            result = subprocess.run(["/bin/bash", str(script), "http://localhost", "100x100", f"{directory}/p.png"], text=True, capture_output=True, env={**os.environ, "PATH": f"{directory}:/bin:/usr/bin"})
            self.assertEqual(result.returncode, 3)
            self.assertIn("Chromium", result.stderr)


if __name__ == "__main__":
    unittest.main()
