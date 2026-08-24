import unittest

from skills.pixsembly.scripts.pixsembly.entrypoints import (
    EntrypointError,
    validate_case_entrypoint_bindings,
    validate_entrypoints,
)
from skills.pixsembly.scripts.pixsembly.requirements import required_requirement_ids
from tests.test_requirements import valid_pages


class EntrypointTests(unittest.TestCase):
    def test_structured_scene_cases_use_their_own_binding(self) -> None:
        pages = valid_pages()
        pages["pages"].append({
            "id": "scene-page",
            "requirement_id": "req.page.scene",
            "name": "场景页",
            "route": "/scene",
            "entry": {"url": "/scene", "steps": []},
            "required": False,
            "viewports": ["desktop"],
            "states": [],
            "interactions": [],
            "motion": [],
            "render_mode": "webgl_3d",
        })
        entrypoints = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "entries": [
                {
                    "requirement_id": requirement_id,
                    "url": "/",
                    "fixture_id": "fixed",
                    "steps": ["navigate /"] ,
                    "locator": "main",
                }
                for requirement_id in required_requirement_ids(pages)
            ],
        }
        structured_case = {
            "case_id": "case-structured",
            "requirement_id": "entity-state:hero:idle",
            "route": "/scene",
            "browser_id": "chromium",
            "viewport_id": "desktop",
            "fixture_id": "fixed",
            "experience_records_sha256": "sha256:" + "a" * 64,
            "complex_input_sha256": "sha256:" + "b" * 64,
            "steps": [
                {"action": "navigate", "url": "/scene"},
                {"action": "scene_assert_state", "scene_id": "scene-home", "entity_id": "hero", "expected_state": "idle"},
            ],
            "locator": '[data-entity-id="hero"]',
            "scene_id": "scene-home",
            "entity_id": "hero",
            "state_id": "idle",
        }
        validate_case_entrypoint_bindings(
            {"cases": [structured_case]},
            entrypoints,
            pages,
        )

    def test_entrypoint_must_cover_required_requirement(self) -> None:
        pages = {"project_id": "project-1", "schema_version": "2.0", "revision": 1, "target_viewports": ["desktop"], "pages": [{"id": "home", "requirement_id": "req.page.home", "name": "Home", "route": "/", "entry": {"url": "/"}, "required": True, "viewports": ["desktop"], "states": [], "interactions": [], "motion": []}]}
        with self.assertRaisesRegex(EntrypointError, "requirement"):
            validate_entrypoints({"schema_version": "2.0", "project_id": "project-1", "revision": 1, "entries": []}, pages)

    def test_entrypoint_revision_and_url_are_bound_to_pages(self) -> None:
        pages = {
            "project_id": "project-1",
            "schema_version": "2.0",
            "revision": 1,
            "target_viewports": ["desktop"],
            "pages": [{
                "id": "home",
                "requirement_id": "req.page.home",
                "name": "Home",
                "route": "/",
                "entry": {"url": "/"},
                "required": True,
                "viewports": ["desktop"],
                "states": [],
                "interactions": [],
                "motion": [],
            }],
        }
        entry = {"requirement_id": "req.page.home", "url": "/", "fixture_id": "fixed", "steps": ["navigate /"], "locator": "main"}
        validate_entrypoints({"schema_version": "2.0", "project_id": "project-1", "revision": 1, "entries": [entry]}, pages)
        with self.assertRaisesRegex(EntrypointError, "revision"):
            validate_entrypoints({"schema_version": "2.0", "project_id": "project-1", "revision": 0, "entries": [entry]}, pages)
        with self.assertRaisesRegex(EntrypointError, "revision"):
            validate_entrypoints({"schema_version": "2.0", "project_id": "project-1", "revision": 2, "entries": [entry]}, pages)
        with self.assertRaisesRegex(EntrypointError, "does not match"):
            validate_entrypoints({"schema_version": "2.0", "project_id": "project-1", "revision": 1, "entries": [{**entry, "url": "/wrong"}]}, pages)

    def test_case_steps_fixture_locator_and_route_must_match_entrypoint(self) -> None:
        pages = {
            "project_id": "project-1",
            "schema_version": "2.0",
            "revision": 1,
            "target_viewports": ["desktop"],
            "pages": [{
                "id": "home",
                "requirement_id": "req.page.home",
                "name": "Home",
                "route": "/",
                "entry": {"url": "/"},
                "required": True,
                "viewports": ["desktop"],
                "states": [],
                "interactions": [],
                "motion": [],
            }],
        }
        entry = {
            "requirement_id": "req.page.home",
            "url": "/",
            "route": "/",
            "fixture_id": "fixed",
            "steps": ["navigate /"],
            "locator": "main",
        }
        cases = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "cases": [{
                "case_id": "case-1",
                "requirement_id": "req.page.home",
                "fixture_id": "fixed",
                "steps": ["navigate /"],
                "locator": "main",
                "route": "/",
            }],
        }
        validate_case_entrypoint_bindings(
            cases,
            {"schema_version": "2.0", "project_id": "project-1", "revision": 1, "entries": [entry]},
            pages,
        )
        for field, value, message in (
            ("steps", ["navigate /wrong"], "steps"),
            ("fixture_id", "other", "fixture"),
            ("locator", "#other", "locator"),
            ("route", "/other", "route"),
        ):
            broken = {**cases, "cases": [{**cases["cases"][0], field: value}]}
            with self.assertRaisesRegex(EntrypointError, message):
                validate_case_entrypoint_bindings(
                    broken,
                    {"schema_version": "2.0", "project_id": "project-1", "revision": 1, "entries": [entry]},
                    pages,
                )


if __name__ == "__main__":
    unittest.main()
