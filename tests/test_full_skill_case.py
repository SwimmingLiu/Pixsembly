from __future__ import annotations

import json
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts/run_full_skill_case.py"


class FullSkillCaseTests(unittest.TestCase):
    def test_aurora_weather_exercises_every_public_skill_with_one_provider_call(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "case"
            result = subprocess.run(
                [sys.executable, str(RUNNER), "--output", str(output)],
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((output / "case-report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "passed")
            self.assertEqual(report["skills_verified"], 11)
            self.assertEqual(report["provider_calls"], 1)
            self.assertEqual(report["resume_provider_calls"], 0)
            self.assertTrue(report["internal_green_retained"])
            self.assertTrue(report["prepared_alpha_valid"])
            self.assertTrue(report["ui_ir_valid"])
            self.assertTrue(report["html_output_exists"])
            self.assertTrue(report["visual_exact_match"])
            self.assertTrue(report["shifted_corrections"])
            self.assertTrue(report["bounded_stop"])
            self.assertTrue(report["no_secret_like_output"])
            self.assertEqual(len(report["ledger"]), 11)
            self.assertEqual(len({entry["skill"] for entry in report["ledger"]}), 11)
            for entry in report["ledger"]:
                self.assertTrue(entry["artifacts"])
                for artifact in entry["artifacts"]:
                    self.assertTrue((output / artifact["path"]).is_file())
                    self.assertRegex(artifact["checksum"], r"^sha256:[0-9a-f]{64}$")
                    expected = "sha256:" + hashlib.sha256((output / artifact["path"]).read_bytes()).hexdigest()
                    self.assertEqual(artifact["checksum"], expected)


if __name__ == "__main__":
    unittest.main()
