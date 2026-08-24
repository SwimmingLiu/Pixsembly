import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skills.pixsembly.scripts.pixsembly.runtime_preflight import evaluate_runtime_preflight


class RuntimePreflightTests(unittest.TestCase):
    def test_missing_production_services_are_reported_without_starting_project_code(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict(os.environ, {}, clear=True):
                report = evaluate_runtime_preflight(root)
        self.assertEqual(report["status"], "runtime_unavailable")
        self.assertFalse(report["production_ready"])
        self.assertIn("registration", report["missing"])
        self.assertIn("network_policy_receipt", report["missing"])
        self.assertIn("gpu_capabilities", report["missing"])
        self.assertIn("browser_driver_identity", report["missing"])
        self.assertIn("browser_image_identity", report["missing"])
        self.assertIn("renderer_image_identity", report["missing"])

    def test_symbolic_project_root_returns_a_structured_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target"
            target.mkdir()
            link = root / "link"
            link.symlink_to(target, target_is_directory=True)
            with patch.dict(os.environ, {}, clear=True):
                report = evaluate_runtime_preflight(link)
        self.assertEqual(report["status"], "runtime_unavailable")
        self.assertFalse(report["production_ready"])
        self.assertEqual(report["checks"]["project_root"]["status"], "failed")
        self.assertIn("project_root", report["missing"])

    def test_private_key_file_requires_a_protected_absolute_regular_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            key = root / "executor.key"
            key.write_text("private", encoding="utf-8")
            key.chmod(stat.S_IRUSR | stat.S_IWUSR)
            with patch.dict(
                os.environ,
                {"PIXSEMBLY_EXECUTOR_PRIVATE_KEY_FILE": str(key)},
                clear=True,
            ):
                report = evaluate_runtime_preflight(root)
            self.assertEqual(report["checks"]["executor_key"]["status"], "runtime_unavailable")

            with patch.dict(
                os.environ,
                {"PIXSEMBLY_EXECUTOR_PRIVATE_KEY": "garbage"},
                clear=True,
            ):
                report = evaluate_runtime_preflight(root)
            self.assertEqual(report["checks"]["executor_key"]["status"], "runtime_unavailable")

            key.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP)
            with patch.dict(
                os.environ,
                {"PIXSEMBLY_EXECUTOR_PRIVATE_KEY_FILE": str(key)},
                clear=True,
            ):
                report = evaluate_runtime_preflight(root)
            self.assertEqual(report["checks"]["executor_key"]["status"], "runtime_unavailable")
            self.assertIn("executor_key", report["missing"])

            link = root / "executor-link.key"
            link.symlink_to(key)
            with patch.dict(
                os.environ,
                {"PIXSEMBLY_EXECUTOR_PRIVATE_KEY_FILE": str(link)},
                clear=True,
            ):
                report = evaluate_runtime_preflight(root)
            self.assertEqual(report["checks"]["executor_key"]["status"], "runtime_unavailable")

    def test_handoff_files_require_non_writable_files_and_parent_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            handoff = root / "handoff"
            handoff.mkdir()
            paths = {name: handoff / f"{name}.json" for name in ("registration", "network", "gpu")}
            for path in paths.values():
                path.write_text("{}", encoding="utf-8")
                path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IROTH | stat.S_IWOTH)
            with patch.dict(os.environ, {}, clear=True):
                report = evaluate_runtime_preflight(
                    root,
                    registration_path=paths["registration"],
                    network_policy_receipt_path=paths["network"],
                    gpu_capabilities_path=paths["gpu"],
                )
            for name in ("registration", "network_policy_receipt", "gpu_capabilities"):
                self.assertEqual(report["checks"][name]["status"], "runtime_unavailable")

            for path in paths.values():
                path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            handoff.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR | stat.S_IWGRP | stat.S_IXGRP)
            with patch.dict(os.environ, {}, clear=True):
                report = evaluate_runtime_preflight(
                    root,
                    registration_path=paths["registration"],
                    network_policy_receipt_path=paths["network"],
                    gpu_capabilities_path=paths["gpu"],
                )
            for name in ("registration", "network_policy_receipt", "gpu_capabilities"):
                self.assertEqual(report["checks"][name]["status"], "runtime_unavailable")


if __name__ == "__main__":
    unittest.main()
