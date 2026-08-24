import json
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.frontend import FrontendError
from skills.pixsembly.scripts.pixsembly.scope import build_authorization
from skills.pixsembly.scripts.pixsembly.confirmations import confirm_project, create_confirmation_request
from skills.pixsembly.scripts.pixsembly.contracts import sha256_file
from skills.pixsembly.scripts.pixsembly.state import init_project
from skills.pixsembly.scripts.pixsembly.write_plan import WriteConflict, apply_write_plan, create_write_plan


class SafeProjectWriteTests(unittest.TestCase):
    def _project(self, root: Path) -> None:
        pages = root / "pages.json"
        pages.write_text(json.dumps({"pages": ["home"]}), encoding="utf-8")
        source = root / "product.md"
        source.write_text("product", encoding="utf-8")
        descriptor = root / "project.json"
        descriptor.write_text(json.dumps({"project_id": "project-1", "inputs": [{"path": str(source), "kind": "product"}]}), encoding="utf-8")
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
        auth_path = root / ".pixsembly/scope/authorization.json"
        request = create_confirmation_request(
            root,
            action_id="project-1:scope",
            confirmation_type="scope",
            content={"authorization_sha256": sha256_file(auth_path)},
            files={".pixsembly/scope/authorization.json": sha256_file(auth_path)},
        )
        event = root / "scope-event.json"
        event.write_text(json.dumps({
            "event_id": "scope-event",
            "action_id": request["action_id"],
            "nonce": request["nonce"],
            "assurance": "declared_user_response",
            "content_sha256": request["content_sha256"],
            "response_text": "确认范围。",
            "host_message_id": "scope-event",
        }), encoding="utf-8")
        confirm_project(root, request["action_id"], event)

    def test_plan_rejects_changed_file_and_does_not_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            target = root / "src/App.tsx"
            target.parent.mkdir()
            target.write_text("old", encoding="utf-8")
            plan = create_write_plan(root, {"src/App.tsx": "new"})
            target.write_text("user change", encoding="utf-8")

            with self.assertRaises(WriteConflict):
                apply_write_plan(root, plan)
            self.assertEqual(target.read_text(encoding="utf-8"), "user change")

    def test_plan_writes_only_authorized_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            with self.assertRaises(FrontendError):
                create_write_plan(root, {"public/index.html": "no"})
            plan = create_write_plan(root, {"src/App.tsx": "new"})
            result = apply_write_plan(root, plan)
            self.assertEqual(result["status"], "passed")
            self.assertEqual((root / "src/App.tsx").read_text(encoding="utf-8"), "new")

    def test_plan_cannot_be_replaced_with_unplanned_content(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            plan = create_write_plan(root, {"src/App.tsx": "new"})
            with self.assertRaises(WriteConflict):
                apply_write_plan(root, plan, {"src/App.tsx": "different"})
            self.assertFalse((root / "src/App.tsx").exists())

    def test_forged_in_memory_plan_cannot_escape_authorized_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            plan = create_write_plan(root, {"src/App.tsx": "new"})
            forged = json.loads(json.dumps(plan))
            forged["files"][0]["path"] = "public/index.html"
            with self.assertRaises(WriteConflict):
                apply_write_plan(root, forged)
            self.assertFalse((root / "public/index.html").exists())

    def test_disk_plan_is_the_authoritative_write_intent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._project(root)
            plan = create_write_plan(root, {"src/App.tsx": "new"})
            forged = json.loads(json.dumps(plan))
            forged["files"][0]["content"] = "different"
            forged["files"][0]["content_sha256"] = "sha256:" + ("f" * 64)
            with self.assertRaises(WriteConflict):
                apply_write_plan(root, forged)
            self.assertFalse((root / "src/App.tsx").exists())


if __name__ == "__main__":
    unittest.main()
