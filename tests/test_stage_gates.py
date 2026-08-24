import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skills.pixsembly.scripts.pixsembly.workflow import WorkflowError, build_delivery_manifest
from skills.pixsembly.scripts.pixsembly.stage_gates import (
    STAGE_GATE_PATH,
    StageGateError,
    build_stage_gates,
    stage_gate_reference,
    verify_stage_gates,
)


class StageGateTests(unittest.TestCase):
    def _root(self) -> Path:
        root = Path(tempfile.mkdtemp())
        for relative in (
            ".pixsembly/scope/pages.json",
            ".pixsembly/design/version.json",
            ".pixsembly/assets/registry.json",
            ".pixsembly/frontend/manifest.json",
            ".pixsembly/verification/criteria.json",
            ".pixsembly/verification/entrypoints.json",
            ".pixsembly/verification/acceptance.json",
            ".pixsembly/verification/cases.json",
        ):
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}\n", encoding="utf-8")
        return root

    def _report(self) -> dict:
        return {
            "project_id": "project-1",
            "revision": 2,
            "status": "passed",
            "errors": [],
            "verification_complete": True,
            "install_status": "passed",
            "install_replacement_status": None,
        }

    def test_stage_gates_bind_inputs_and_report_status(self) -> None:
        root = self._root()
        report = self._report()
        record = build_stage_gates(root, report)
        self.assertEqual([stage["status"] for stage in record["stages"]], ["passed"] * 4)
        result = verify_stage_gates(
            root,
            project_id="project-1",
            revision=2,
            report=report,
            expected=stage_gate_reference(root),
        )
        self.assertEqual(result["stages"], ["A", "B", "C", "D"])

    def test_stage_gate_rejects_changed_input(self) -> None:
        root = self._root()
        report = self._report()
        build_stage_gates(root, report)
        (root / ".pixsembly/verification/cases.json").write_text("changed\n", encoding="utf-8")
        with self.assertRaisesRegex(StageGateError, "input files changed"):
            verify_stage_gates(root, project_id="project-1", revision=2, report=report)

    def test_build_manifest_rechecks_stage_gates(self) -> None:
        root = self._root()
        project_path = root / ".pixsembly/project.json"
        project_path.write_text('{"project_id":"project-1","revision":2}\n', encoding="utf-8")
        report = self._report()
        report["stage_gates"] = {"path": STAGE_GATE_PATH, "sha256": "sha256:" + "0" * 64}
        (root / ".pixsembly/verification/final-report.json").write_text(
            json.dumps(report), encoding="utf-8"
        )
        with patch(
            "skills.pixsembly.scripts.pixsembly.workflow.verify_stage_gates",
            side_effect=StageGateError("stage gate changed"),
        ):
            with self.assertRaisesRegex(WorkflowError, "stage-gate evidence is missing or stale"):
                build_delivery_manifest(root)

    def test_initialized_project_cannot_pass_from_empty_records(self) -> None:
        root = self._root()
        (root / ".pixsembly/project.json").write_text(
            '{"project_id":"project-1","revision":2}\n', encoding="utf-8"
        )
        record = build_stage_gates(root, self._report())
        self.assertEqual([stage["status"] for stage in record["stages"]], ["not_run"] * 4)


if __name__ == "__main__":
    unittest.main()
