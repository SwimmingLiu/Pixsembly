import json
import hashlib
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skills.pixsembly.scripts.pixsembly import execution as execution_module
from skills.pixsembly.scripts.pixsembly.contracts import sha256_file, validate_document
from skills.pixsembly.scripts.pixsembly.execution import _submit_to_executor
from skills.pixsembly.scripts.pixsembly.isolated import IsolationSpec, RuntimeUnavailable, build_container_argv
from skills.pixsembly.scripts.pixsembly.state import StateError, _read_executor_receipt, _verify_executor_output_bindings
from skills.pixsembly.scripts.pixsembly.workflow import (
    WorkflowError,
    _browser_execution_context,
    _copy_browser_evidence,
    _run_status_evidence,
)


class ExecutorProtocolTests(unittest.TestCase):
    _ACTION_SPEC_SHA256 = "sha256:" + "a" * 64

    def _execution(self, root: Path | None = None) -> dict[str, object]:
        return {
            "execution_id": "exec-protocol",
            "action_spec_sha256": self._ACTION_SPEC_SHA256,
            "project_copy": ".pixsembly/actions/executions/exec-protocol/scratch/project",
            "expires_at": 4102444800,
            "project_root": str(root or Path("/tmp/pixsembly-protocol")),
        }

    def _completed_process(self, command: list[str], response: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, json.dumps(response), "")

    def test_worker_turns_execution_error_into_a_structured_response(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            request = {
                "schema_version": "2.0",
                "kind": "execute_request",
                "execution_id": "exec-missing",
                "action_spec_sha256": self._ACTION_SPEC_SHA256,
                "project_root": directory,
                "project_copy": ".pixsembly/actions/executions/exec-missing/scratch/project",
            }
            completed = subprocess.run(
                [sys.executable, "-m", "skills.pixsembly.scripts.pixsembly.executor_worker"],
                input=json.dumps(request) + "\n",
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(completed.returncode, 0)
        self.assertNotIn("Traceback", completed.stdout)
        self.assertNotIn("Traceback", completed.stderr)
        response = json.loads(completed.stdout)
        validate_document(response, "executor-response.schema.json")
        self.assertEqual(response["status"], "runtime_unavailable")
        self.assertEqual(response["execution_id"], request["execution_id"])
        self.assertEqual(response["action_spec_sha256"], request["action_spec_sha256"])

    def test_missing_executor_is_fail_closed(self) -> None:
        with patch.dict(os.environ, {"PIXSEMBLY_EXECUTOR_COMMAND": ""}):
            result = _submit_to_executor(Path("/tmp/pixsembly-protocol"), self._execution())

        self.assertEqual(result["status"], "runtime_unavailable")
        self.assertIn("not configured", result["reason"])

    def test_invalid_executor_command_is_a_structured_unavailable_result(self) -> None:
        with patch.dict(os.environ, {"PIXSEMBLY_EXECUTOR_COMMAND": 'executor-helper "unterminated'}):
            result = _submit_to_executor(Path("/tmp/pixsembly-protocol"), self._execution())

        self.assertEqual(result["status"], "runtime_unavailable")
        self.assertIn("invalid", result["reason"])

    def test_worker_converts_runtime_unavailable_to_a_response(self) -> None:
        from skills.pixsembly.scripts.pixsembly import executor_worker

        request = {
            "schema_version": "2.0",
            "kind": "execute_request",
            "execution_id": "exec-runtime-error",
            "action_spec_sha256": self._ACTION_SPEC_SHA256,
            "project_root": "/tmp/pixsembly-protocol",
            "project_copy": ".pixsembly/actions/executions/exec-runtime-error/scratch/project",
        }
        with patch.object(executor_worker, "_load_request", return_value=request), patch.object(
            executor_worker,
            "execute_action",
            side_effect=RuntimeUnavailable("container runtime unavailable"),
        ), patch("skills.pixsembly.scripts.pixsembly.executor_worker._response") as response:
            self.assertEqual(executor_worker.main(), 0)

        payload = response.call_args.args[0]
        self.assertEqual(payload["status"], "runtime_unavailable")
        self.assertEqual(payload["execution_id"], request["execution_id"])

    def test_worker_rejects_a_project_copy_that_does_not_match_execution_id(self) -> None:
        from skills.pixsembly.scripts.pixsembly import executor_worker

        with tempfile.TemporaryDirectory() as directory:
            request = {
                "schema_version": "2.0",
                "kind": "execute_request",
                "execution_id": "exec-runtime-error",
                "action_spec_sha256": self._ACTION_SPEC_SHA256,
                "project_root": directory,
                "project_copy": ".pixsembly/actions/executions/exec-other/scratch/project",
            }
            with patch.object(executor_worker, "_load_request", return_value=request), patch.object(
                executor_worker, "_response"
            ) as response:
                self.assertEqual(executor_worker.main(), 0)

        payload = response.call_args.args[0]
        self.assertEqual(payload["status"], "runtime_unavailable")
        self.assertIn("project_copy", payload["reason"])

    def test_request_contains_only_execution_identity_and_copy_reference(self) -> None:
        captured: dict[str, object] = {}
        captured_env: dict[str, str] = {}
        response = {
            "schema_version": "2.0",
            "kind": "execute_response",
            "status": "runtime_unavailable",
            "execution_id": "exec-protocol",
            "action_spec_sha256": self._ACTION_SPEC_SHA256,
            "reason": "runtime unavailable",
        }

        def fake_run(command, **kwargs):
            captured.update(json.loads(kwargs["input"]))
            captured_env.update(kwargs["env"])
            return self._completed_process(command, response)

        with patch.dict(
            os.environ,
            {
                "PIXSEMBLY_EXECUTOR_COMMAND": "executor-helper --stdio",
                "PIXSEMBLY_EXECUTOR_PRIVATE_KEY": "private-key-must-not-cross-process",
                "PIXSEMBLY_EXECUTOR_PRIVATE_KEY_FILE": "/secure/executor.key",
                "PIXSEMBLY_NETWORK_POLICY_RECEIPT_FILE": "/caller/network-policy.json",
            },
        ), patch.object(
            execution_module.subprocess, "run", fake_run
        ):
            result = _submit_to_executor(Path("/tmp/pixsembly-protocol"), self._execution())

        self.assertEqual(result["status"], "runtime_unavailable")
        self.assertEqual(
            set(captured),
            {"schema_version", "kind", "execution_id", "action_spec_sha256", "project_root", "project_copy"},
        )
        self.assertNotIn("command", captured)
        self.assertNotIn("env_values", captured)
        self.assertNotIn("secret", captured)
        self.assertNotIn("PIXSEMBLY_EXECUTOR_PRIVATE_KEY", captured_env)
        self.assertNotIn("PIXSEMBLY_EXECUTOR_PRIVATE_KEY_FILE", captured_env)
        self.assertNotIn("PIXSEMBLY_NETWORK_POLICY_RECEIPT_FILE", captured_env)
        self.assertEqual(
            captured["project_copy"],
            ".pixsembly/actions/executions/exec-protocol/scratch/project",
        )

    def test_invalid_executor_responses_are_rejected(self) -> None:
        invalid_responses = (
            "not json",
            {
                "schema_version": "2.0",
                "kind": "execute_response",
                "status": "runtime_unavailable",
                "execution_id": "exec-other",
                "action_spec_sha256": self._ACTION_SPEC_SHA256,
                "reason": "wrong execution",
            },
            {
                "schema_version": "2.0",
                "kind": "execute_response",
                "status": "executed",
                "execution_id": "exec-protocol",
                "action_spec_sha256": self._ACTION_SPEC_SHA256,
                "runtime": {},
            },
        )
        for invalid in invalid_responses:
            with self.subTest(invalid=invalid):
                def fake_run(command, **kwargs):
                    return self._completed_process(command, invalid)

                with patch.dict(os.environ, {"PIXSEMBLY_EXECUTOR_COMMAND": "executor-helper --stdio"}), patch.object(
                    execution_module.subprocess, "run", fake_run
                ):
                    with self.assertRaisesRegex(Exception, "executor"):
                        _submit_to_executor(Path("/tmp/pixsembly-protocol"), self._execution())

    def test_missing_environment_snapshot_value_is_not_emitted_as_empty_assignment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory)
            argv = build_container_argv(
                runtime="docker",
                spec=IsolationSpec(
                    image="runner@sha256:" + "a" * 64,
                    command=["npm", "test"],
                    project_copy=copy,
                    env_names=("NODE_ENV", "UNSET_VALUE"),
                    env_values={"NODE_ENV": "test"},
                ),
            )

        self.assertIn("NODE_ENV=test", argv)
        self.assertNotIn("UNSET_VALUE=", argv)

    def test_signed_output_details_bind_size_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            output = scratch / "outputs" / "dist" / "app.js"
            output.parent.mkdir(parents=True)
            output.write_text("app", encoding="utf-8")
            os.chmod(output, 0o750)
            checksum = sha256_file(output)
            runtime = {
                "output_files": {"dist/app.js": checksum},
                "output_file_details": [
                    {
                        "path": "dist/app.js",
                        "size": output.stat().st_size,
                        "mode": stat.S_IMODE(output.stat().st_mode),
                        "sha256": checksum,
                    }
                ],
            }
            result_outputs = [
                {
                    "path": ".pixsembly/verification/app.js",
                    "source_path": "outputs/dist/app.js",
                    "project_copy_path": "dist/app.js",
                    "sha256": checksum,
                }
            ]
            _verify_executor_output_bindings(scratch, result_outputs, runtime)
            os.chmod(output, 0o640)
            with self.assertRaisesRegex(StateError, "checksum"):
                _verify_executor_output_bindings(scratch, result_outputs, runtime)

    def test_browser_context_uses_the_claimed_copy_and_action_specification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project_copy = root / ".pixsembly/actions/executions/exec-browser/scratch/project"
            project_copy.mkdir(parents=True)
            (project_copy / "index.html").write_text("page", encoding="utf-8")
            execution_dir = project_copy.parent.parent
            execution_dir.mkdir(exist_ok=True)
            execution = {
                "status": "running",
                "action_id": "project-1:verification",
                "action_spec_sha256": self._ACTION_SPEC_SHA256,
                "project_copy": ".pixsembly/actions/executions/exec-browser/scratch/project",
                "project_copy_files": {"index.html": sha256_file(project_copy / "index.html")},
            }
            execution_path = root / ".pixsembly/actions/executions/exec-browser/execution.json"
            execution_path.parent.mkdir(parents=True, exist_ok=True)
            execution_path.write_text(json.dumps(execution), encoding="utf-8")
            (root / ".pixsembly/actions/queue.json").write_text(
                json.dumps([{"action_id": "project-1:verification", "kind": "execute", "action_spec_sha256": self._ACTION_SPEC_SHA256}]),
                encoding="utf-8",
            )
            resolved, action_spec = _browser_execution_context(root, "exec-browser", None)

        self.assertEqual(resolved, project_copy)
        self.assertEqual(action_spec, self._ACTION_SPEC_SHA256)

    def test_browser_context_rejects_a_changed_project_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project_copy = root / ".pixsembly/actions/executions/exec-browser/scratch/project"
            project_copy.mkdir(parents=True)
            file_path = project_copy / "index.html"
            file_path.write_text("changed", encoding="utf-8")
            execution_path = root / ".pixsembly/actions/executions/exec-browser/execution.json"
            execution_path.parent.mkdir(parents=True, exist_ok=True)
            execution_path.write_text(
                json.dumps(
                    {
                        "status": "completed",
                        "action_id": "project-1:verification",
                        "action_spec_sha256": self._ACTION_SPEC_SHA256,
                        "project_copy": ".pixsembly/actions/executions/exec-browser/scratch/project",
                        "project_copy_files": {"index.html": "sha256:" + "b" * 64},
                    }
                ),
                encoding="utf-8",
            )
            (root / ".pixsembly/actions/queue.json").write_text(
                json.dumps([{"action_id": "project-1:verification", "kind": "execute", "action_spec_sha256": self._ACTION_SPEC_SHA256}]),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(WorkflowError, "changed"):
                _browser_execution_context(root, "exec-browser", self._ACTION_SPEC_SHA256)

    def test_browser_context_uses_the_post_execution_project_copy_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            execution_id = "exec-browser"
            execution_dir = root / ".pixsembly/actions/executions" / execution_id
            scratch = execution_dir / "scratch"
            project_copy = scratch / "project"
            project_copy.mkdir(parents=True)
            (project_copy / "index.html").write_text("page", encoding="utf-8")
            (project_copy / "dist").mkdir()
            (project_copy / "dist/app.js").write_text("built", encoding="utf-8")
            baseline = {"index.html": sha256_file(project_copy / "index.html")}
            final_files = {
                "index.html": sha256_file(project_copy / "index.html"),
                "dist/app.js": sha256_file(project_copy / "dist/app.js"),
            }
            receipt = {
                "schema_version": "2.0",
                "kind": "isolated_execution_receipt",
                "source": "injected-executor",
                "test_only": True,
                "execution_id": execution_id,
                "action_spec_sha256": self._ACTION_SPEC_SHA256,
                "runtime": {
                    "execution_id": execution_id,
                    "action_spec_sha256": self._ACTION_SPEC_SHA256,
                    "project_copy": ".pixsembly/actions/executions/exec-browser/scratch/project",
                    "project_copy_files_after": final_files,
                },
            }
            receipt_path = scratch / "runtime-receipt.json"
            receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
            (execution_dir / "execution.json").write_text(
                json.dumps(
                    {
                        "execution_id": execution_id,
                        "status": "completed",
                        "action_id": "project-1:verification",
                        "action_spec_sha256": self._ACTION_SPEC_SHA256,
                        "project_copy": ".pixsembly/actions/executions/exec-browser/scratch/project",
                        "project_copy_files": baseline,
                        "runtime_receipt": {
                            "path": "runtime-receipt.json",
                            "sha256": "sha256:" + hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
                        },
                    }
                ),
                encoding="utf-8",
            )
            (root / ".pixsembly/actions/queue.json").write_text(
                json.dumps(
                    [
                        {
                            "action_id": "project-1:verification",
                            "kind": "execute",
                            "action_spec_sha256": self._ACTION_SPEC_SHA256,
                        }
                    ]
                ),
                encoding="utf-8",
            )

            resolved, action_spec = _browser_execution_context(root, execution_id, self._ACTION_SPEC_SHA256)

        self.assertEqual(resolved, project_copy)
        self.assertEqual(action_spec, self._ACTION_SPEC_SHA256)

    def test_real_execution_rejects_an_injected_executor_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory) / "scratch"
            scratch.mkdir()
            receipt = {
                "schema_version": "2.0",
                "kind": "isolated_execution_receipt",
                "source": "injected-executor",
                "test_only": True,
                "execution_id": "exec-protocol",
                "action_spec_sha256": self._ACTION_SPEC_SHA256,
                "runtime": {},
            }
            receipt_path = scratch / "runtime-receipt.json"
            receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
            execution = {
                "execution_id": "exec-protocol",
                "action_spec_sha256": self._ACTION_SPEC_SHA256,
                "claimed_at": "2026-08-17T00:00:00+00:00",
                "inputs": [],
                "runtime_receipt": {
                    "path": "runtime-receipt.json",
                    "sha256": "sha256:" + hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
                },
            }
            with self.assertRaisesRegex(StateError, "not signed"):
                _read_executor_receipt(execution, scratch, "exec-protocol", require_signed=True)

    def test_browser_context_rejects_a_non_execute_action(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project_copy = root / ".pixsembly/actions/executions/exec-browser/scratch/project"
            project_copy.mkdir(parents=True)
            file_path = project_copy / "index.html"
            file_path.write_text("page", encoding="utf-8")
            execution_path = root / ".pixsembly/actions/executions/exec-browser/execution.json"
            execution_path.parent.mkdir(parents=True, exist_ok=True)
            execution_path.write_text(
                json.dumps(
                    {
                        "status": "completed",
                        "action_id": "project-1:assets",
                        "action_spec_sha256": self._ACTION_SPEC_SHA256,
                        "project_copy": ".pixsembly/actions/executions/exec-browser/scratch/project",
                        "project_copy_files": {"index.html": sha256_file(file_path)},
                    }
                ),
                encoding="utf-8",
            )
            (root / ".pixsembly/actions/queue.json").write_text(
                json.dumps([{"action_id": "project-1:assets", "kind": "generate_image", "action_spec_sha256": self._ACTION_SPEC_SHA256}]),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(WorkflowError, "execute action"):
                _browser_execution_context(root, "exec-browser", self._ACTION_SPEC_SHA256)

    def test_browser_unavailable_status_evidence_can_be_copied_from_execution_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project_copy = root / ".pixsembly/actions/executions/exec-browser/scratch/project"
            project_copy.mkdir(parents=True)
            evidence = _run_status_evidence(
                project_copy,
                "case-unavailable",
                "not_run",
                "container runtime unavailable",
                self._ACTION_SPEC_SHA256,
            )
            source = project_copy / evidence["path"]
            self.assertTrue(source.is_file())

            _copy_browser_evidence(root, project_copy, [{"evidence": [evidence]}])

            target = root / evidence["path"]
            self.assertTrue(target.is_file())
            self.assertEqual(sha256_file(target), evidence["sha256"])


if __name__ == "__main__":
    unittest.main()
