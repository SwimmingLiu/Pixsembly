import json
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.execution import execute_action
from skills.pixsembly.scripts.pixsembly.confirmations import confirm_project, create_confirmation_request
from skills.pixsembly.scripts.pixsembly.contracts import sha256_file
from skills.pixsembly.scripts.pixsembly.scope import build_authorization
from skills.pixsembly.scripts.pixsembly.state import StateError, claim_action, init_project, record_action


class ExecuteFailClosedTests(unittest.TestCase):
    def test_execute_without_a_confirmed_command_does_not_start_a_host_process(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "product.md"
            source.write_text("product", encoding="utf-8")
            descriptor = root / "input.json"
            descriptor.write_text(json.dumps({"project_id": "project-1", "inputs": [{"path": str(source), "kind": "product"}]}), encoding="utf-8")
            init_project(root, descriptor)
            claimed = claim_action(root, "project-1:scope")
            result = execute_action(root, claimed["execution_id"], process_runner=lambda _argv: self.fail("host process"))
            self.assertEqual(result["status"], "runtime_unavailable")

    def test_execution_records_authorized_network_destinations_and_rejects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "product.md"
            source.write_text("product", encoding="utf-8")
            pages = root / "pages.json"
            pages.write_text(json.dumps({"pages": ["home"]}), encoding="utf-8")
            descriptor = root / "input.json"
            descriptor.write_text(
                json.dumps(
                    {
                        "project_id": "project-1",
                        "inputs": [{"path": str(source), "kind": "product"}],
                        "actions": [
                            {"action_id": "project-1:scope", "kind": "author_file", "phase": "scope"},
                            {
                                "action_id": "project-1:verification",
                                "kind": "execute",
                                "phase": "verification",
                                "depends_on": ["project-1:scope"],
                                "command": {
                                    "argv": ["npm", "test"],
                                    "cwd": ".",
                                    "env_names": [],
                                    "network": "isolated",
                                },
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            init_project(root, descriptor)
            build_authorization(
                root,
                pages,
                commands=[
                    {
                        "argv": ["npm", "test"],
                        "cwd": ".",
                        "env_names": [],
                        "network": "isolated",
                    }
                ],
                allowed_write_paths=["src"],
                allowed_create_paths=["src"],
                isolation={"runtime": "docker", "image": "runner@sha256:" + "a" * 64},
                network={
                    "mode": "isolated",
                    "name": "pixsembly-test",
                    "destinations": ["registry.npmjs.org:443", "api.example.test:443"],
                },
                env_names=[],
                secret_names=[],
                assurance="declared_user_response",
            )
            authorization_path = root / ".pixsembly/scope/authorization.json"
            request = create_confirmation_request(
                root,
                action_id="project-1:scope",
                confirmation_type="scope",
                content={"authorization_sha256": sha256_file(authorization_path)},
                files={".pixsembly/scope/authorization.json": sha256_file(authorization_path)},
            )
            event = root / "scope-event.json"
            event.write_text(
                json.dumps(
                    {
                        "event_id": "scope-event",
                        "action_id": request["action_id"],
                        "nonce": request["nonce"],
                        "assurance": "declared_user_response",
                        "content_sha256": request["content_sha256"],
                        "response_text": "确认范围。",
                        "host_message_id": "scope-event",
                    }
                ),
                encoding="utf-8",
            )
            confirm_project(root, request["action_id"], event)
            claimed = claim_action(root, "project-1:verification")
            scratch = Path(claimed["scratch"])
            for invalid_receipt in (
                {
                    "source": "other-controller",
                    "execution_id": claimed["execution_id"],
                    "enforced": True,
                    "destinations": ["api.example.test:443", "registry.npmjs.org:443"],
                },
                {
                    "source": "pixsembly-network-controller",
                    "execution_id": "exec-other",
                    "enforced": True,
                    "destinations": ["api.example.test:443", "registry.npmjs.org:443"],
                },
                {
                    "source": "pixsembly-network-controller",
                    "execution_id": claimed["execution_id"],
                    "enforced": True,
                    "destinations": ["attacker.example:443"],
                },
            ):
                unavailable = execute_action(
                    root,
                    claimed["execution_id"],
                    _executor_worker=True,
                    _network_policy_receipt=invalid_receipt,
                )
                self.assertEqual(unavailable["status"], "runtime_unavailable")
                self.assertIn("network destination", unavailable["reason"])
            evidence = scratch / "pre-execute-evidence.json"
            evidence.write_text(json.dumps({"status": "passed"}), encoding="utf-8")
            pre_execute_result = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "action_id": "project-1:verification",
                "kind": "execute",
                "status": "completed",
                "outputs": [
                    {
                        "path": ".pixsembly/verification/pre-execute-evidence.json",
                        "source_path": "pre-execute-evidence.json",
                        "sha256": sha256_file(evidence),
                    }
                ],
                "evidence": [
                    {
                        "kind": "browser",
                        "path": ".pixsembly/verification/pre-execute-evidence.json",
                        "source_path": "pre-execute-evidence.json",
                        "sha256": sha256_file(evidence),
                    }
                ],
                "runtime": {},
            }
            pre_execute_result_path = scratch / "pre-execute-result.json"
            pre_execute_result_path.write_text(json.dumps(pre_execute_result), encoding="utf-8")
            with self.assertRaisesRegex(StateError, "runtime receipt"):
                record_action(root, claimed["execution_id"], pre_execute_result_path)
            executed = execute_action(
                root,
                claimed["execution_id"],
                process_runner=lambda _argv: {"returncode": 0},
                runtime_detector=lambda: "docker",
            )
            self.assertEqual(
                executed["runtime"]["network_destinations"],
                ["api.example.test:443", "registry.npmjs.org:443"],
            )
            evidence = scratch / "evidence.json"
            evidence.write_text(json.dumps({"status": "passed"}), encoding="utf-8")
            result = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "action_id": "project-1:verification",
                "kind": "execute",
                "status": "completed",
                "outputs": [
                    {
                        "path": ".pixsembly/verification/evidence.json",
                        "source_path": "evidence.json",
                        "sha256": sha256_file(evidence),
                    }
                ],
                "evidence": [
                    {
                        "kind": "browser",
                        "path": ".pixsembly/verification/evidence.json",
                        "source_path": "evidence.json",
                        "sha256": sha256_file(evidence),
                    }
                ],
                "runtime": {**executed["runtime"], "network_destinations": ["attacker.example:443"]},
            }
            result_path = scratch / "result.json"
            result_path.write_text(json.dumps(result), encoding="utf-8")
            receipt_path = scratch / "runtime-receipt.json"
            original_receipt = receipt_path.read_bytes()
            receipt_path.write_text(json.dumps({"tampered": True}), encoding="utf-8")
            with self.assertRaisesRegex(StateError, "runtime receipt"):
                record_action(root, claimed["execution_id"], result_path)
            receipt_path.write_bytes(original_receipt)
            with self.assertRaisesRegex(StateError, "network destinations"):
                record_action(root, claimed["execution_id"], result_path)


if __name__ == "__main__":
    unittest.main()
