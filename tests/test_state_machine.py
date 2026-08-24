import json
import os
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.state import (
    StateError,
    init_project,
    next_action,
)


class StateMachineTests(unittest.TestCase):
    def _project(self, root: Path) -> Path:
        source = root / "product.md"
        source.write_text("product", encoding="utf-8")
        descriptor = root / "project-input.json"
        descriptor.write_text(
            json.dumps(
                {
                    "project_id": "project-1",
                    "inputs": [{"path": str(source), "kind": "product_material"}],
                }
            ),
            encoding="utf-8",
        )
        init_project(root, descriptor)
        return source

    def test_init_records_input_bytes_and_creates_project_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self._project(root)
            project = json.loads((root / ".pixsembly/project.json").read_text(encoding="utf-8"))

            self.assertEqual(project["project_id"], "project-1")
            self.assertEqual(project["status"], "ready")
            self.assertEqual(project["inputs"][0]["path"], str(source))
            self.assertTrue(project["inputs"][0]["sha256"].startswith("sha256:"))
            self.assertTrue((root / ".pixsembly/actions/current.json").is_file())
            self.assertTrue((root / ".pixsembly/locks/project.lock").is_file())

    def test_next_returns_one_action_without_changing_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            before = (root / ".pixsembly/actions/current.json").read_bytes()

            action = next_action(root)

            self.assertEqual(action["kind"], "author_file")
            self.assertEqual(action["status"], "ready")
            self.assertEqual(before, (root / ".pixsembly/actions/current.json").read_bytes())

    def test_directory_input_and_symlink_input_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir = root / "materials"
            source_dir.mkdir()
            descriptor = root / "directory.json"
            descriptor.write_text(
                json.dumps(
                    {
                        "project_id": "project-1",
                        "inputs": [{"path": str(source_dir), "kind": "product_material"}],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(StateError, "regular file"):
                init_project(root, descriptor)

            target = root / "real.txt"
            target.write_text("real", encoding="utf-8")
            link = root / "link.txt"
            os.symlink(target, link)
            descriptor.write_text(
                json.dumps(
                    {
                        "project_id": "project-1",
                        "inputs": [{"path": str(link), "kind": "product_material"}],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(StateError, "symbolic link"):
                init_project(root, descriptor)

    def test_verification_phase_cannot_be_declared_as_a_file_authoring_task(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "product.md"
            source.write_text("product", encoding="utf-8")
            descriptor = root / "project-input.json"
            descriptor.write_text(
                json.dumps(
                    {
                        "project_id": "project-1",
                        "inputs": [{"path": str(source), "kind": "product_material"}],
                        "actions": [
                            {"action_id": "project-1:scope", "kind": "author_file"},
                            {"action_id": "project-1:verification", "kind": "author_file", "phase": "verification"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(StateError, "invalid.*verification"):
                init_project(root, descriptor)

    def test_changed_action_definition_is_rejected_before_claim(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            queue_path = root / ".pixsembly/actions/queue.json"
            queue = json.loads(queue_path.read_text(encoding="utf-8"))
            queue[0]["output_contract"]["required_files"] = [".pixsembly/scope/authorization.json"]
            queue_path.write_text(json.dumps(queue), encoding="utf-8")

            with self.assertRaisesRegex(StateError, "changed action specification"):
                next_action(root)


if __name__ == "__main__":
    unittest.main()
