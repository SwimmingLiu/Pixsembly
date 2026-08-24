import json
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.state import (
    CandidateOutsideScratch,
    claim_action,
    init_project,
    record_action,
)
from skills.pixsembly.scripts.pixsembly.contracts import sha256_file


class TransactionTests(unittest.TestCase):
    def _project(self, root: Path) -> None:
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

    def test_record_publishes_candidate_and_completes_action(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            claimed = claim_action(root, "project-1:scope")
            execution = json.loads(
                (root / ".pixsembly/actions/executions" / claimed["execution_id"] / "execution.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertRegex(execution["action_spec_sha256"], r"^sha256:[0-9a-f]{64}$")
            scratch = Path(claimed["scratch"])
            result_path = scratch / "result.json"
            output = scratch / "scope-result.json"
            output.write_text(json.dumps({"status": "candidate"}), encoding="utf-8")
            result_path.write_text(json.dumps({
                "schema_version": "2.0",
                "project_id": "project-1",
                "action_id": "project-1:scope",
                "kind": "author_file",
                "status": "completed",
                "outputs": [{
                    "path": ".pixsembly/scope/result.json",
                    "source_path": "scope-result.json",
                    "sha256": sha256_file(output),
                }],
            }), encoding="utf-8")

            result = record_action(root, claimed["execution_id"], result_path)

            self.assertEqual(result["status"], "completed")
            self.assertTrue((root / ".pixsembly/actions/history/project-1:scope.result.json").is_file())
            self.assertTrue((root / ".pixsembly/scope/result.json").is_file())
            history = json.loads(
                (root / ".pixsembly/actions/history/project-1:scope.result.json").read_text(encoding="utf-8")
            )
            self.assertEqual(history["action_spec_sha256"], execution["action_spec_sha256"])

    def test_record_rejects_candidate_outside_execution_scratch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            claimed = claim_action(root, "project-1:scope")
            outside = root / "outside.json"
            outside.write_text(json.dumps({"status": "completed"}), encoding="utf-8")

            with self.assertRaises(CandidateOutsideScratch):
                record_action(root, claimed["execution_id"], outside)

    def test_record_binds_history_file_to_the_completed_action(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            claimed = claim_action(root, "project-1:scope")
            scratch = Path(claimed["scratch"])
            output = scratch / "scope-result.json"
            output.write_text(json.dumps({"status": "candidate"}), encoding="utf-8")
            result_path = scratch / "result.json"
            result_path.write_text(json.dumps({
                "schema_version": "2.0",
                "project_id": "project-1",
                "action_id": "project-1:scope",
                "kind": "author_file",
                "status": "completed",
                "outputs": [{
                    "path": ".pixsembly/scope/result.json",
                    "source_path": "scope-result.json",
                    "sha256": sha256_file(output),
                }],
            }), encoding="utf-8")
            record_action(root, claimed["execution_id"], result_path)

            history = root / ".pixsembly/actions/history/project-1:scope.result.json"
            queue = json.loads((root / ".pixsembly/actions/queue.json").read_text(encoding="utf-8"))
            action = next(item for item in queue if item["action_id"] == "project-1:scope")
            self.assertEqual(action["result_sha256"], sha256_file(history))
            history.write_text(history.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            self.assertNotEqual(action["result_sha256"], sha256_file(history))


if __name__ == "__main__":
    unittest.main()
