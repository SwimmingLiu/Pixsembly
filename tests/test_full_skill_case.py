from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import importlib.util
import ipaddress
import re
from urllib.parse import urlparse
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts/run_full_skill_case.py"


class FullSkillCaseTests(unittest.TestCase):
    def run_case(self, output: Path) -> tuple[subprocess.CompletedProcess[str], dict]:
        result = subprocess.run([sys.executable, str(RUNNER), "--output", str(output)], text=True, capture_output=True)
        report = json.loads((output / "case-report.json").read_text()) if (output / "case-report.json").is_file() else {}
        return result, report

    def test_runner_uses_owner_commands_and_never_writes_stage_manifests(self):
        source = RUNNER.read_text(encoding="utf-8")
        self.assertNotIn("def manifest(", source)
        self.assertNotIn("write_json(design_manifest", source)
        self.assertNotIn("write_json(assets_manifest", source)
        self.assertNotIn("approved deterministic case choice", source)
        for public in ("generate-set", "asset_plan.py", "asset_prompts.py", "generate_assets.py",
                       "prepare_image_asset.py", "write_ui_ir.py", "validate_ui_ir.py",
                       "generate_frontend.py", "capture_page.sh", "compare_mockup.py", "pixsembly_state.py"):
            self.assertIn(public, source)

    def test_output_refuses_nonempty_unowned_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "case"; output.mkdir(); (output / "user.txt").write_text("keep")
            result, _ = self.run_case(output)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((output / "user.txt").read_text(), "keep")

    def test_authentic_case_has_command_provenance_and_independently_valid_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "case"
            result, report = self.run_case(output)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual({entry["skill"] for entry in report["ledger"]}, {
                "using-pixsembly", "writing-design-prompts", "generating-ui-mockups",
                "planning-image-assets", "writing-asset-prompts", "generating-image-assets",
                "preparing-transparent-assets", "extracting-ui-ir", "validating-ui-ir",
                "generating-frontend", "verifying-visual-fidelity"})
            for entry in report["ledger"]:
                self.assertTrue(entry["commands"])
                for command in entry["commands"]:
                    self.assertEqual(command["exit_code"], 0)
                    self.assertTrue(command["argv"])
                for item in entry["artifacts"]:
                    path = output / item["path"]
                    self.assertTrue(path.is_file(), item)
                    self.assertEqual(item["checksum"], "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest())
            contract = json.loads(next(output.glob(".pixsembly/assets/background-contracts/home/*.json")).read_text())
            self.assertEqual(contract["selected_color"], "#ff00ff")
            calls = json.loads((output / "provider-calls.json").read_text())
            self.assertEqual(len(calls["asset_generation"]), 1)
            self.assertIn("#ff00ff", calls["asset_generation"][0]["prompt"].lower())
            self.assertEqual(calls["resume"], [])
            self.assertEqual(json.loads((output / ".pixsembly/design/manifest.json").read_text())["approval"]["approved_by"], "user")
            self.assertEqual(json.loads((output / ".pixsembly/assets/manifest.json").read_text())["approval"]["approved_by"], "automation")
            contract_spec = importlib.util.spec_from_file_location("case_contracts", ROOT / "scripts/pixsembly_contracts.py")
            contracts = importlib.util.module_from_spec(contract_spec); assert contract_spec.loader is not None; contract_spec.loader.exec_module(contracts)
            for manifest_path in output.glob(".pixsembly/*/manifest.json"):
                manifest = json.loads(manifest_path.read_text()); contracts.validate_manifest(manifest)
                for item in manifest["outputs"]:
                    if not isinstance(item, dict) or "path" not in item: continue
                    artifact_path = output / ".pixsembly" / item["path"]
                    self.assertTrue(artifact_path.is_file(), (manifest_path, item))
                    checksum = item.get("checksum", item.get("sha256"))
                    expected = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
                    self.assertIn(checksum, (expected, "sha256:" + expected))
            self.assertTrue((output / ".pixsembly/verification/runs/render/candidate.png").is_file())
            self.assertEqual(json.loads((output / ".pixsembly/verification/runs/baseline/report.json").read_text())["score"], 1.0)
            verifier = next(entry for entry in report["ledger"] if entry["skill"] == "verifying-visual-fidelity")
            self.assertTrue(any("capture_page.sh" in command["argv"][0] for command in verifier["commands"]))
            prepared = Image.open(output / ".pixsembly/assets/prepared/home/aurora-hero.png").convert("RGBA")
            pixels = list(prepared.get_flattened_data())
            self.assertTrue(any(pixel[:3] == (0, 255, 0) and pixel[3] == 255 for pixel in pixels))
            self.assertEqual(min(pixel[3] for pixel in pixels), 0)
            shifted = json.loads((output / ".pixsembly/verification/runs/shift/corrections.json").read_text())
            self.assertTrue(shifted["styles"])
            stop = json.loads((output / ".pixsembly/verification/loop-decision.json").read_text())
            self.assertEqual(stop["reason"], "max_iterations")
            self.assertEqual(len(stop["history"]), 2)
            serialized = json.dumps(report)
            self.assertNotIn("sk-", serialized)
            self.assertNotIn("local-fixture-key", serialized)
            for path in output.rglob("*"):
                if path.is_file():
                    text = path.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn("local-fixture-key", text, path)
                    self.assertNotIn("sk-", text, path)
            for url in re.findall(r"https?://[^\s'\"]+", serialized):
                self.assertTrue(ipaddress.ip_address(urlparse(url).hostname).is_loopback, url)


if __name__ == "__main__": unittest.main()
