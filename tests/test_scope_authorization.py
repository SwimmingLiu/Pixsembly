import json
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.scope import (
    AuthorizationStale,
    ScopeError,
    authorize_command,
    build_authorization,
    load_authorization,
)
from skills.pixsembly.scripts.pixsembly.confirmations import confirm_project, create_confirmation_request
from skills.pixsembly.scripts.pixsembly.contracts import sha256_file
from skills.pixsembly.scripts.pixsembly.state import claim_action, init_project, next_action


class ScopeAuthorizationTests(unittest.TestCase):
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
                }
            ),
            encoding="utf-8",
        )
        init_project(root, descriptor)
        return pages

    def _build(self, root: Path, pages: Path, *, page_server=None) -> dict:
        return build_authorization(
            root,
            pages,
            commands=[
                {
                    "argv": ["npm", "test"],
                    "cwd": ".",
                    "env_names": [],
                    "network": "none",
                }
            ],
            allowed_write_paths=["src"],
            allowed_create_paths=["src", "public"],
            isolation={"runtime": "docker", "image": "runner@sha256:" + "a" * 64},
            network={"mode": "none", "destinations": []},
            env_names=[],
            secret_names=[],
            assurance="declared_user_response",
            page_server=page_server,
        )

    def _confirm_scope(self, root: Path) -> None:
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

    def test_authorization_is_saved_and_commands_are_checked_from_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = self._project(root)
            authorization = self._build(root, pages)

            self.assertEqual(authorization["commands"][0]["argv"], ["npm", "test"])
            with self.assertRaises(AuthorizationStale):
                load_authorization(root)
            self._confirm_scope(root)
            self.assertEqual(load_authorization(root)["project_id"], "project-1")
            authorize_command(root, ["npm", "test"], cwd=".", env_names=[], network="none")
            with self.assertRaisesRegex(ScopeError, "not authorized"):
                authorize_command(root, ["npm", "install"], cwd=".", env_names=[], network="none")

    def test_sensitive_paths_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = self._project(root)
            with self.assertRaisesRegex(ScopeError, "path"):
                build_authorization(
                    root,
                    pages,
                    commands=[],
                    allowed_write_paths=[".git/hooks"],
                    allowed_create_paths=[],
                    isolation={"runtime": "docker", "image": "runner@sha256:" + "a" * 64},
                    network={"mode": "none", "destinations": []},
                    env_names=[],
                    secret_names=[],
                    assurance="declared_user_response",
                )

    def test_changed_pages_make_authorization_stale(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = self._project(root)
            self._build(root, pages)
            self._confirm_scope(root)
            pages.write_text(json.dumps({"pages": ["changed"]}), encoding="utf-8")

            with self.assertRaises(AuthorizationStale):
                load_authorization(root)

    def test_rebuilding_scope_after_confirmation_creates_a_new_confirmation_task(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = self._project(root)
            self._build(root, pages)
            self._confirm_scope(root)
            before = json.loads((root / ".pixsembly/actions/queue.json").read_text(encoding="utf-8"))

            pages.write_text(json.dumps({"pages": ["changed"]}), encoding="utf-8")
            self._build(root, pages)
            after = json.loads((root / ".pixsembly/actions/queue.json").read_text(encoding="utf-8"))

            self.assertGreater(len(after), len(before))
            self.assertTrue(any(item["action_id"].startswith("project-1:scope-reconfirm-") and item["status"] == "ready" for item in after))
            with self.assertRaises(AuthorizationStale):
                load_authorization(root)

    def test_rebuilding_scope_does_not_replace_candidate_while_scope_action_is_running(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = self._project(root)
            self._build(root, pages)
            authorization_path = root / ".pixsembly/scope/authorization.json"
            before = authorization_path.read_bytes()
            claim_action(root, "project-1:scope")

            with self.assertRaisesRegex(ScopeError, "scope action is running"):
                self._build(root, pages)

            self.assertEqual(authorization_path.read_bytes(), before)

    def test_rebuilding_scope_does_not_replace_candidate_with_pending_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = self._project(root)
            self._build(root, pages)
            authorization_path = root / ".pixsembly/scope/authorization.json"
            before = authorization_path.read_bytes()
            create_confirmation_request(
                root,
                action_id="project-1:scope",
                confirmation_type="scope",
                content={"authorization_sha256": sha256_file(authorization_path)},
                files={".pixsembly/scope/authorization.json": sha256_file(authorization_path)},
            )

            with self.assertRaisesRegex(ScopeError, "confirmation is pending"):
                self._build(root, pages)

            self.assertEqual(authorization_path.read_bytes(), before)

    def test_non_scope_actions_cannot_be_claimed_before_scope_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = root / "pages.json"
            pages.write_text(json.dumps({"pages": ["home"]}), encoding="utf-8")
            source = root / "product.md"
            source.write_text("product", encoding="utf-8")
            descriptor = root / "project-input.json"
            descriptor.write_text(json.dumps({
                "project_id": "project-1",
                "inputs": [{"path": str(source), "kind": "product_material"}],
                "actions": [
                    {"action_id": "project-1:scope", "kind": "author_file"},
                    {"action_id": "project-1:design", "kind": "author_file"},
                ],
            }), encoding="utf-8")
            init_project(root, descriptor)
            self._build(root, pages)

            with self.assertRaisesRegex(Exception, "scope authorization"):
                claim_action(root, "project-1:design")

            self._confirm_scope(root)
            claimed = claim_action(root, "project-1:design")
            self.assertEqual(claimed["action_id"], "project-1:design")

    def test_default_project_materializes_the_full_action_chain_after_scope_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = self._project(root)
            self._build(root, pages)
            self._confirm_scope(root)

            queue = json.loads((root / ".pixsembly/actions/queue.json").read_text(encoding="utf-8"))
            by_id = {item["action_id"]: item for item in queue}
            expected = ["scope", "design", "assets", "frontend", "verification", "delivery"]
            self.assertEqual(
                [item["action_id"].split(":", 1)[1] for item in queue],
                expected,
            )
            for previous, current in zip(expected, expected[1:]):
                self.assertEqual(by_id[f"project-1:{current}"]["depends_on"], [f"project-1:{previous}"])
            self.assertEqual(next_action(root)["action_id"], "project-1:design")
            self.assertEqual(by_id["project-1:verification"]["command"]["argv"], ["npm", "test"])

    def test_page_server_is_part_of_confirmed_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = self._project(root)
            authorization = self._build(
                root,
                pages,
                page_server={"argv": ["python3", "-m", "http.server", "4173"], "cwd": ".", "env_names": [], "secret_names": [], "network": "none"},
            )
            self.assertEqual(authorization["page_server"]["argv"][-1], "4173")

    def test_command_purpose_is_preserved_and_must_match_authorization(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = self._project(root)
            authorization = build_authorization(
                root,
                pages,
                commands=[
                    {
                        "argv": ["npm", "ci"],
                        "cwd": ".",
                        "env_names": [],
                        "network": "none",
                        "purpose": "install",
                    }
                ],
                allowed_write_paths=["src"],
                allowed_create_paths=["src"],
                isolation={"runtime": "docker", "image": "runner@sha256:" + "a" * 64},
                network={"mode": "none", "destinations": []},
                env_names=[],
                secret_names=[],
                assurance="declared_user_response",
            )
            self.assertEqual(authorization["commands"][0]["purpose"], "install")
            self._confirm_scope(root)
            authorize_command(root, ["npm", "ci"], cwd=".", env_names=[], network="none", purpose="install")
            with self.assertRaisesRegex(ScopeError, "not authorized"):
                authorize_command(root, ["npm", "ci"], cwd=".", env_names=[], network="none", purpose="test")


if __name__ == "__main__":
    unittest.main()
