import unittest

from skills.pixsembly.scripts.pixsembly.requirements import RequirementError, collect_requirements, validate_pages


def valid_pages() -> dict:
    return {
        "schema_version": "2.0",
        "project_id": "project-1",
        "revision": 1,
        "target_viewports": ["desktop", "mobile"],
        "pages": [
            {
                "id": "home",
                "requirement_id": "req.page.home",
                "name": "首页",
                "route": "/",
                "entry": {"url": "/", "steps": []},
                "required": True,
                "viewports": ["desktop", "mobile"],
                "states": [
                    {
                        "id": "home.ready",
                        "requirement_id": "req.state.home.ready",
                        "required": True,
                        "kind": "page",
                        "entry": {"url": "/"},
                        "visible": ["欢迎"],
                        "focus": "main",
                        "data": {},
                        "viewports": ["desktop", "mobile"],
                    },
                    {
                        "id": "home.dialog",
                        "requirement_id": "req.state.home.dialog",
                        "required": True,
                        "kind": "dialog",
                        "entry": {"url": "/", "open": "open-dialog"},
                        "visible": ["设置"],
                        "focus": "dialog.close",
                        "data": {},
                        "viewports": ["desktop", "mobile"],
                    },
                ],
                "interactions": [
                    {
                        "id": "home.open-dialog",
                        "requirement_id": "req.interaction.home.open-dialog",
                        "required": True,
                        "from_state": "home.ready",
                        "event": "click",
                        "target": "open-dialog",
                        "steps": ["click open-dialog"],
                        "to_state": "home.dialog",
                        "changes": ["dialog visible"],
                    },
                    {
                        "id": "home.escape-dialog",
                        "requirement_id": "req.keyboard.home.escape-dialog",
                        "required": True,
                        "type": "keyboard",
                        "from_state": "home.dialog",
                        "event": "keydown",
                        "key": "Escape",
                        "target": "dialog",
                        "steps": ["press Escape"],
                        "to_state": "home.ready",
                        "changes": ["dialog hidden"],
                        "start_focus": "dialog.close",
                        "result_focus": "open-dialog",
                        "return_focus": "open-dialog",
                    }
                ],
                "motion": [
                    {
                        "id": "home.dialog-in",
                        "requirement_id": "req.motion.home.dialog-in",
                        "required": True,
                        "target": "dialog",
                        "from_state": "home.ready",
                        "to_state": "home.dialog",
                        "duration_ms": 180,
                        "delay_ms": 0,
                        "easing": "ease-out",
                        "keyframes": [{"opacity": 0}, {"opacity": 1}],
                        "intermediate": ["dialog half visible"],
                        "reduced_motion": {"mode": "none"},
                    }
                ],
            }
        ],
    }


class RequirementTests(unittest.TestCase):
    def test_pages_collects_every_required_requirement(self) -> None:
        pages = valid_pages()

        validate_pages(pages)
        requirements = collect_requirements(pages)

        self.assertEqual(
            set(requirements),
            {
                "req.page.home",
                "req.state.home.ready",
                "req.state.home.dialog",
                "req.interaction.home.open-dialog",
                "req.keyboard.home.escape-dialog",
                "req.motion.home.dialog-in",
            },
        )

    def test_duplicate_requirement_id_is_rejected(self) -> None:
        pages = valid_pages()
        pages["pages"][0]["states"][0]["requirement_id"] = "req.page.home"

        with self.assertRaisesRegex(RequirementError, "requirement_id"):
            validate_pages(pages)

    def test_interaction_must_reference_existing_states(self) -> None:
        pages = valid_pages()
        pages["pages"][0]["interactions"][0]["to_state"] = "missing"

        with self.assertRaisesRegex(RequirementError, "state"):
            validate_pages(pages)

    def test_interaction_and_motion_targets_must_be_declared_elements_when_elements_are_listed(self) -> None:
        pages = valid_pages()
        pages["pages"][0]["elements"] = ["open-dialog", "dialog"]
        validate_pages(pages)
        pages["pages"][0]["motion"][0]["target"] = "missing-element"
        with self.assertRaisesRegex(RequirementError, "element"):
            validate_pages(pages)

    def test_keyboard_and_motion_fields_are_required(self) -> None:
        pages = valid_pages()
        del pages["pages"][0]["interactions"][1]["return_focus"]
        with self.assertRaises(RequirementError):
            validate_pages(pages)

        pages = valid_pages()
        del pages["pages"][0]["motion"][0]["reduced_motion"]
        with self.assertRaises(RequirementError):
            validate_pages(pages)

    def test_required_pages_need_unique_routes_and_matching_entry_urls(self) -> None:
        pages = valid_pages()
        pages["pages"].append({
            "id": "duplicate",
            "requirement_id": "req.page.duplicate",
            "name": "Duplicate",
            "route": "/",
            "entry": {"url": "/"},
            "required": True,
            "viewports": ["desktop"],
            "states": [],
            "interactions": [],
            "motion": [],
        })
        with self.assertRaisesRegex(RequirementError, "routes must be unique"):
            validate_pages(pages)

        pages = valid_pages()
        pages["pages"][0]["entry"]["url"] = "/settings"
        with self.assertRaisesRegex(RequirementError, "entry.url"):
            validate_pages(pages)

    def test_required_page_without_viewports_is_rejected(self) -> None:
        pages = valid_pages()
        del pages["pages"][0]["viewports"]
        with self.assertRaisesRegex(RequirementError, "viewports"):
            validate_pages(pages)


if __name__ == "__main__":
    unittest.main()
