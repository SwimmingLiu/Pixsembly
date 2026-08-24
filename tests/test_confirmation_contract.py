import json
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.confirmations import (
    ConfirmationStateError,
    confirm_project,
    create_confirmation_request,
    reject_project,
)
from skills.pixsembly.scripts.pixsembly.scope import build_authorization
from skills.pixsembly.scripts.pixsembly.contracts import sha256_file
from skills.pixsembly.scripts.pixsembly.state import init_project


class ConfirmationContractTests(unittest.TestCase):
    def _project(self, root: Path) -> Path:
        pages = root / "pages.json"
        pages.write_text(json.dumps({"pages": ["home"]}), encoding="utf-8")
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
                        {"action_id": "project-1:design", "kind": "author_file"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        init_project(root, descriptor)
        build_authorization(
            root,
            pages,
            commands=[],
            allowed_write_paths=["src"],
            allowed_create_paths=["src"],
            isolation={"runtime": "docker", "image": "runner@sha256:" + "a" * 64},
            network={"mode": "none", "destinations": []},
            env_names=[],
            secret_names=[],
            assurance="declared_user_response",
        )
        return pages

    def test_confirm_consumes_matching_event_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            request = create_confirmation_request(
                root,
                action_id="project-1:scope",
                confirmation_type="scope",
                content={"allowed": ["src"]},
                files={".pixsembly/scope/authorization.json": sha256_file(root / ".pixsembly/scope/authorization.json")},
            )
            event = root / "event.json"
            event.write_text(
                json.dumps(
                    {
                        "event_id": "message-1",
                        "action_id": request["action_id"],
                        "nonce": request["nonce"],
                        "assurance": "declared_user_response",
                        "content_sha256": request["content_sha256"],
                        "response_text": "确认范围。",
                        "host_message_id": "message-1",
                    }
                ),
                encoding="utf-8",
            )

            result = confirm_project(root, request["action_id"], event)

            self.assertEqual(result["assurance"], "declared_user_response")
            self.assertTrue((root / ".pixsembly/confirmations/project-1:scope.confirmation.json").is_file())
            with self.assertRaises(ConfirmationStateError):
                confirm_project(root, request["action_id"], event)

    def test_reject_records_reason_without_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            request = create_confirmation_request(
                root,
                action_id="project-1:scope",
                confirmation_type="scope",
                content={"version": 1},
                files={".pixsembly/scope/authorization.json": sha256_file(root / ".pixsembly/scope/authorization.json")},
            )
            event = root / "reject.json"
            event.write_text(
                json.dumps(
                    {
                        "event_id": "message-2",
                        "action_id": request["action_id"],
                        "nonce": request["nonce"],
                        "assurance": "declared_user_response",
                        "content_sha256": request["content_sha256"],
                        "response_text": "设计稿需要修改。",
                        "host_message_id": "message-2",
                        "reason": "设计稿需要修改。",
                    }
                ),
                encoding="utf-8",
            )

            result = reject_project(root, request["action_id"], event)

            self.assertEqual(result["reason"], "设计稿需要修改。")
            self.assertFalse((root / ".pixsembly/confirmations/project-1:scope.confirmation.json").exists())
            self.assertTrue((root / ".pixsembly/confirmations/project-1:scope.rejection.json").is_file())
            queue = json.loads((root / ".pixsembly/actions/queue.json").read_text(encoding="utf-8"))
            self.assertTrue(any(item["action_id"].startswith("project-1:scope-retry-") and item["status"] == "ready" for item in queue))


if __name__ == "__main__":
    unittest.main()
