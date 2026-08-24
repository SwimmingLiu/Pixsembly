import json
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.state import (
    ActionUnavailable,
    InputChanged,
    claim_action,
    init_project,
    recover_project,
)


class ClaimRecoverTests(unittest.TestCase):
    def _project(self, root: Path) -> Path:
        source = root / "product.md"
        source.write_text("original", encoding="utf-8")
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

    def test_same_action_can_be_claimed_only_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            first = claim_action(root, "project-1:scope")

            with self.assertRaises(ActionUnavailable):
                claim_action(root, "project-1:scope")

            self.assertTrue(first["execution_id"].startswith("exec-"))
            execution = json.loads(
                (root / ".pixsembly/actions/executions" / first["execution_id"] / "execution.json").read_text(
                    encoding="utf-8"
                )
            )
            snapshot = root / execution["inputs"][0]["snapshot_path"]
            self.assertEqual(snapshot.read_text(encoding="utf-8"), "original")

    def test_claim_copies_the_project_files_into_the_execution_project_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            (root / "package.json").write_text('{"name":"fixture"}', encoding="utf-8")
            (root / "package-lock.json").write_text('{"lockfileVersion":3}', encoding="utf-8")
            (root / ".env").write_text("TOKEN=secret", encoding="utf-8")
            (root / ".npmrc").write_text("//registry.example/:_authToken=secret", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src/App.tsx").write_text("export default function App() {}", encoding="utf-8")

            claimed = claim_action(root, "project-1:scope")
            project_copy = Path(claimed["project_copy"])

            self.assertEqual((project_copy / "package.json").read_text(encoding="utf-8"), '{"name":"fixture"}')
            self.assertTrue((project_copy / "package-lock.json").is_file())
            self.assertTrue((project_copy / "src/App.tsx").is_file())
            self.assertFalse((project_copy / ".pixsembly").exists())
            self.assertFalse((project_copy / ".env").exists())
            self.assertFalse((project_copy / ".npmrc").exists())

    def test_record_rejects_changed_source_after_claim(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self._project(root)
            claimed = claim_action(root, "project-1:scope")
            source.write_text("changed", encoding="utf-8")

            with self.assertRaises(InputChanged):
                from skills.pixsembly.scripts.pixsembly.state import record_action

                record_action(
                    root,
                    claimed["execution_id"],
                    {"status": "completed"},
                )

    def test_recover_expires_execution_and_creates_new_action(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            claimed = claim_action(root, "project-1:scope", lease_seconds=0)

            recovered = recover_project(root)

            self.assertEqual(recovered["old_execution_id"], claimed["execution_id"])
            self.assertTrue(recovered["new_action_id"].startswith("project-1:scope-retry-"))
            self.assertEqual(recovered["status"], "ready")
            with self.assertRaises(ActionUnavailable):
                claim_action(root, "project-1:scope")

    def test_execution_id_cannot_escape_the_execution_directory(self) -> None:
        from skills.pixsembly.scripts.pixsembly.state import _execution_layout

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for execution_id in (".", "..", "exec-../other", "exec-other/path", "exec-"):
                with self.subTest(execution_id=execution_id):
                    with self.assertRaises(ActionUnavailable):
                        _execution_layout(root, execution_id)

    def test_execution_record_cannot_point_to_another_project_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            claimed = claim_action(root, "project-1:scope")
            execution_path = root / ".pixsembly/actions/executions" / claimed["execution_id"] / "execution.json"
            execution = json.loads(execution_path.read_text(encoding="utf-8"))
            execution["project_copy"] = ".pixsembly/actions/executions/exec-other/scratch/project"
            execution_path.write_text(json.dumps(execution), encoding="utf-8")

            from skills.pixsembly.scripts.pixsembly.execution import execute_action
            from skills.pixsembly.scripts.pixsembly.state import StateError

            with self.assertRaisesRegex(StateError, "paths"):
                execute_action(root, claimed["execution_id"], process_runner=lambda _argv: self.fail("must not run"))


if __name__ == "__main__":
    unittest.main()
