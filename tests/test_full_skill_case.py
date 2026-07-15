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
import time
from unittest import mock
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

    def test_output_refuses_nonempty_sentinel_and_symlink_ancestor_without_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); output = root / "case"; output.mkdir()
            (output / ".pixsembly-aurora-case-owned").write_text("aurora-weather-v1\n")
            (output / "user.txt").write_text("preserve")
            result, _ = self.run_case(output)
            self.assertNotEqual(result.returncode, 0); self.assertEqual((output / "user.txt").read_text(), "preserve")
            real = root / "real"; real.mkdir(); link = root / "link"; link.symlink_to(real, target_is_directory=True)
            result, _ = self.run_case(link / "case")
            self.assertNotEqual(result.returncode, 0); self.assertEqual(list(real.iterdir()), [])

    def test_network_guard_denies_external_connect_ex_and_audit_rejects_endpoint(self):
        guard = ROOT / "tests/fakes/sitecustomize.py"
        code = "import socket; s=socket.socket(); print(s.connect_ex(('203.0.113.1',80)))"
        env = {**os.environ, "PYTHONPATH": str(guard.parent)}
        result = subprocess.run([sys.executable, "-c", code], env=env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0); self.assertIn("external sockets denied", result.stderr)
        spec = importlib.util.spec_from_file_location("case_runner", RUNNER)
        runner = importlib.util.module_from_spec(spec); assert spec.loader is not None; spec.loader.exec_module(runner)
        with self.assertRaisesRegex(RuntimeError, "non-loopback"):
            runner.audit_chrome_netlog({"events": [{"params": {"remote_endpoint": "203.0.113.1:443"}}]})
        real_netlog = json.loads((ROOT / "tests/fixtures/chrome-netlog-external-ipv6.json").read_text())
        self.assertEqual(runner.audit_chrome_netlog(real_netlog), [
            {"address": "[2001:4860:4860::8888]:443", "net_error": -102, "blocked_by": "os_network_sandbox"}
        ])

    @unittest.skipUnless(Path("/usr/bin/sandbox-exec").is_file(), "requires macOS sandbox-exec")
    def test_chrome_sandbox_denies_external_socket(self):
        spec = importlib.util.spec_from_file_location("case_runner_sandbox", RUNNER)
        runner = importlib.util.module_from_spec(spec); assert spec.loader is not None; spec.loader.exec_module(runner)
        result = subprocess.run(["/usr/bin/sandbox-exec", "-p", runner.CHROME_SANDBOX_PROFILE, sys.executable,
            "-c", "import socket; socket.create_connection(('2001:4860:4860::8888',443),.2)"], text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0); self.assertIn("Operation not permitted", result.stderr)

    def test_chrome_resource_contexts_cleanup_after_injected_failures(self):
        spec = importlib.util.spec_from_file_location("case_runner_resources", RUNNER)
        runner = importlib.util.module_from_spec(spec); assert spec.loader is not None; spec.loader.exec_module(runner)
        for stage in ("capture", "audit", "compare"):
            with self.subTest(stage=stage):
                proxy = None
                with self.assertRaisesRegex(RuntimeError, f"injected {stage}"):
                    with runner.deny_proxy() as resource:
                        proxy = resource
                        with runner.chrome_profile(resource.address) as chrome:
                            profile = Path(chrome["PIXSEMBLY_CHROME_PROFILE"])
                            self.assertTrue(profile.is_dir())
                            raise RuntimeError(f"injected {stage}")
                self.assertFalse(profile.exists())
                self.assertEqual(proxy.server.socket.fileno(), -1)

    def test_workflow_timeout_kills_and_reaps_child_process_group(self):
        spec = importlib.util.spec_from_file_location("case_runner_timeout", RUNNER)
        runner = importlib.util.module_from_spec(spec); assert spec.loader is not None; spec.loader.exec_module(runner)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve(); child_pid = root / "child.pid"; grandchild_pid = root / "grandchild.pid"
            code = (
                "import pathlib,subprocess,sys,time,os; "
                f"pathlib.Path({str(child_pid)!r}).write_text(str(os.getpid())); "
                "p=subprocess.Popen([sys.executable,'-c',"
                f"\"import pathlib,os,time; pathlib.Path({str(grandchild_pid)!r}).write_text(str(os.getpid())); time.sleep(60)\"]); "
                "time.sleep(60)"
            )
            flow = runner.Workflow(root, command_timeout=0.4, terminate_grace=0.2)
            started = time.monotonic()
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                flow.command("using-pixsembly", [sys.executable, "-c", code], [])
            self.assertLess(time.monotonic() - started, 3.0)
            self.assertTrue(child_pid.is_file()); self.assertTrue(grandchild_pid.is_file())
            pids = (int(child_pid.read_text()), int(grandchild_pid.read_text()))
            for _ in range(40):
                alive = []
                for pid in pids:
                    try: os.kill(pid, 0); alive.append(pid)
                    except ProcessLookupError: pass
                if not alive: break
                time.sleep(0.05)
            self.assertEqual(alive, [])
            command = flow.ledger["using-pixsembly"]["commands"][0]
            self.assertTrue(command["timed_out"])

    @unittest.skipUnless(Path("/tmp").exists(), "requires /tmp")
    def test_trusted_tmp_alias_is_accepted_but_other_symlink_ancestors_are_rejected(self):
        output = Path(f"/tmp/pixsembly-aurora-case-{os.getpid()}")
        try:
            result, report = self.run_case(output)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(report["provider_accounting"]["provider_calls_total"], 2)
        finally:
            # The runner never cleans; this test owns this unique output.
            if output.exists(): import shutil; shutil.rmtree(output.resolve())

    def test_output_ancestor_swap_cannot_create_in_victim(self):
        spec = importlib.util.spec_from_file_location("case_runner_swap", RUNNER)
        runner = importlib.util.module_from_spec(spec); assert spec.loader is not None; spec.loader.exec_module(runner)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve(); safe = root / "safe"; safe.mkdir(); moved = root / "moved"; victim = root / "victim"; victim.mkdir()
            real_open = runner.os.open; swapped = False
            def racing_open(path, flags, *args, **kwargs):
                nonlocal swapped
                fd = real_open(path, flags, *args, **kwargs)
                if path == "safe" and kwargs.get("dir_fd") is not None and not swapped:
                    safe.rename(moved); safe.symlink_to(victim, target_is_directory=True); swapped = True
                return fd
            with mock.patch.object(runner.os, "open", side_effect=racing_open):
                with self.assertRaises(RuntimeError): runner.prepare_output(safe / "case")
            self.assertEqual(list(victim.iterdir()), [])

    def test_authentic_case_has_command_provenance_and_independently_valid_artifacts(self):
        spec = importlib.util.spec_from_file_location("case_runner_authentic", RUNNER)
        runner = importlib.util.module_from_spec(spec); assert spec.loader is not None; spec.loader.exec_module(runner)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory).resolve() / "case"
            result, report = self.run_case(output)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual({entry["skill"] for entry in report["ledger"]}, {
                "orchestration-input",
                "using-pixsembly", "writing-design-prompts", "generating-ui-mockups",
                "planning-image-assets", "writing-asset-prompts", "generating-image-assets",
                "preparing-transparent-assets", "extracting-ui-ir", "validating-ui-ir",
                "generating-frontend", "verifying-visual-fidelity"})
            for entry in report["ledger"]:
                if entry["skill"] == "orchestration-input":
                    self.assertTrue(entry["artifacts"])
                    continue
                self.assertTrue(entry["commands"])
                for command in entry["commands"]:
                    self.assertEqual(command["exit_code"], 0)
                    self.assertTrue(command["argv"])
                    for produced in command["produced"]:
                        self.assertNotIn(produced["path"], {"requirement.json", "candidates.json", "shift-input.json", "ui-ir-candidate.json", ".pixsembly-aurora-case-owned"})
                        snapshot = output / produced["snapshot_path"]
                        self.assertTrue(snapshot.is_file())
                        self.assertEqual(produced["snapshot_checksum"], "sha256:" + hashlib.sha256(snapshot.read_bytes()).hexdigest())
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
            accounting = report["provider_accounting"]
            self.assertEqual(accounting, {"provider_calls_total": 2, "asset_provider_calls": 1,
                                          "mockup_provider_calls": 1, "resume_provider_calls": 0})
            self.assertTrue(report["network_accounting"]["sandbox_enforced"])
            self.assertEqual(report["network_accounting"]["successful_external_connections"], 0)
            for attempt in report["network_accounting"]["blocked_external_attempts"]:
                self.assertLess(attempt["net_error"], 0)
            self.assertEqual(report["skills_verified"], 11)
            self.assertEqual(report["status"], "passed")
            frontend_ledger = next(entry for entry in report["ledger"] if entry["skill"] == "generating-frontend")
            self.assertEqual(len(frontend_ledger["commands"]), 3)
            for expected_revision, command in enumerate(frontend_ledger["commands"], 1):
                manifest_item = next(item for item in command["produced"]
                    if item["path"] == f".pixsembly/frontend/history/{expected_revision}/manifest.json")
                revision_manifest = json.loads((output / manifest_item["snapshot_path"]).read_text())
                self.assertEqual(revision_manifest["revision"], expected_revision)
                self.assertEqual({item["kind"] for item in revision_manifest["inputs"]}, {"ui_ir", "ui_ir_validation"})
                manifest_paths = {".pixsembly/" + item["path"] for item in revision_manifest["outputs"]}
                snap_paths = {item["path"] for item in command["produced"]
                    if item["path"].startswith(f".pixsembly/frontend/history/{expected_revision}/generated/")}
                self.assertEqual(snap_paths, manifest_paths)
            frontend_manifest = json.loads((output / ".pixsembly/frontend/manifest.json").read_text())
            self.assertEqual(frontend_manifest["revision"], 3)
            self.assertEqual(frontend_manifest["mode"], json.loads(
                (output / ".pixsembly/ui-ir/manifest.json").read_text())["mode"])
            broken = json.loads(json.dumps(report)); broken["ledger"] = broken["ledger"][:-1]
            with self.assertRaises(RuntimeError): runner.validate_case_report(output, broken)
            self.assertNotEqual(broken["status"], "passed")
            broken = json.loads(json.dumps(report)); broken["provider_accounting"]["provider_calls_total"] = 3
            with self.assertRaises(RuntimeError): runner.validate_case_report(output, broken)
            self.assertNotEqual(broken["status"], "passed")
            for field, forged in (("path", "../victim"), ("snapshot_path", ".pixsembly-audit/0001/../victim")):
                broken = json.loads(json.dumps(report))
                frontend = next(entry for entry in broken["ledger"] if entry["skill"] == "generating-frontend")
                frontend["commands"][0]["produced"][0][field] = forged
                with self.assertRaises(RuntimeError): runner.validate_case_report(output, broken)
                self.assertEqual(broken["status"], "failed")
            for mutation in ("true", "missing", "non-boolean"):
                broken = json.loads(json.dumps(report))
                command = next(entry for entry in broken["ledger"] if entry["skill"] == "generating-frontend")["commands"][0]
                if mutation == "true": command["timed_out"] = True
                elif mutation == "missing": command.pop("timed_out")
                else: command["timed_out"] = 0
                with self.assertRaises(RuntimeError): runner.validate_case_report(output, broken)
                self.assertEqual(broken["status"], "failed")
            first_command = frontend_ledger["commands"][0]
            manifest_item = next(item for item in first_command["produced"]
                if item["path"] == ".pixsembly/frontend/history/1/manifest.json")
            snapshot_path = output / manifest_item["snapshot_path"]
            original_snapshot = snapshot_path.read_bytes()
            for mutation in ("malformed", "forged checksum"):
                with self.subTest(frontend_history_mutation=mutation):
                    mutated_report = json.loads(json.dumps(report))
                    mutated_frontend = next(entry for entry in mutated_report["ledger"]
                        if entry["skill"] == "generating-frontend")
                    mutated_item = next(item for item in mutated_frontend["commands"][0]["produced"]
                        if item["path"] == ".pixsembly/frontend/history/1/manifest.json")
                    value = json.loads(original_snapshot)
                    if mutation == "malformed": value["unexpected"] = True
                    else: value["outputs"][0]["checksum"] = "sha256:" + "0" * 64
                    snapshot_path.write_text(json.dumps(value))
                    mutated_item["snapshot_checksum"] = "sha256:" + hashlib.sha256(snapshot_path.read_bytes()).hexdigest()
                    with self.assertRaises(RuntimeError): runner.validate_case_report(output, mutated_report)
                    self.assertEqual(mutated_report["status"], "failed")
                    snapshot_path.write_bytes(original_snapshot)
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
