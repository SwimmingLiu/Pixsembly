import unittest
import tempfile
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.cases import (
    _experience_records_sha256,
    _page_scoped_digest,
    expand_cases,
    required_check_kinds,
)
from skills.pixsembly.scripts.pixsembly.input_digest import complex_input_sha256
from tests.test_requirements import valid_pages
from skills.pixsembly.scripts.pixsembly.design_records import criteria_covers_requirements


class VerificationCasesTests(unittest.TestCase):
    def test_complex_input_digest_changes_when_a_referenced_file_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference = root / "design" / "hero.png"
            reference.parent.mkdir()
            reference.write_bytes(b"first")
            design = {"prototypes": [{"path": "design/hero.png", "sha256": "sha256:" + "0" * 64}]}
            first = complex_input_sha256(
                root=root,
                pages={"pages": []},
                criteria={"requirements": []},
                design=design,
                assets={"assets": []},
                records={"scene_specs": []},
                scene_payloads={},
            )
            reference.write_bytes(b"second")
            second = complex_input_sha256(
                root=root,
                pages={"pages": []},
                criteria={"requirements": []},
                design=design,
                assets={"assets": []},
                records={"scene_specs": []},
                scene_payloads={},
            )
        self.assertNotEqual(first, second)

    def test_complex_input_digest_ignores_runtime_observations(self) -> None:
        base = {
            "scene_specs": [{
                "scene_id": "scene-home",
                "performance": {"target_fps": 60},
            }],
            "performance_observation": {
                "actual": {"fps": 60},
                "sampled_at_ms": 10,
            },
        }
        first = complex_input_sha256(
            root=None,
            pages={"pages": [{"id": "home"}]},
            criteria={"requirements": []},
            design={"design_version": "v1"},
            assets={"assets": []},
            records=base,
            scene_payloads={"home": {"scene": base["scene_specs"][0]}},
        )
        changed = {
            **base,
            "performance_observation": {
                "actual": {"fps": 12},
                "sampled_at_ms": 900,
                "renderer_receipt_path": ".pixsembly/verification/receipt.json",
            },
        }
        second = complex_input_sha256(
            root=None,
            pages={"pages": [{"id": "home"}]},
            criteria={"requirements": []},
            design={"design_version": "v1"},
            assets={"assets": []},
            records=changed,
            scene_payloads={"home": {"scene": base["scene_specs"][0], "performance_observation": changed["performance_observation"]}},
        )
        self.assertEqual(first, second)

    def test_complex_input_digest_ignores_assets_not_used_by_scene(self) -> None:
        scene_payload = {"home": {"assets": {"hero": {"key": "hero"}}}}
        first_assets = {
            "assets": [
                {"asset_key": "hero", "sha256": "sha256:" + "a" * 64},
                {"asset_key": "unused", "sha256": "sha256:" + "b" * 64},
            ]
        }
        second_assets = {
            "assets": [
                {"asset_key": "hero", "sha256": "sha256:" + "a" * 64},
                {"asset_key": "unused", "sha256": "sha256:" + "c" * 64},
            ]
        }
        kwargs = {
            "root": None,
            "pages": {"pages": [{"id": "home"}]},
            "criteria": {"requirements": []},
            "design": {"design_version": "v1"},
            "records": {"scene_specs": []},
            "scene_payloads": scene_payload,
        }
        self.assertEqual(
            complex_input_sha256(assets=first_assets, **kwargs),
            complex_input_sha256(assets=second_assets, **kwargs),
        )

    def test_page_scoped_digest_ignores_unrelated_page_changes(self) -> None:
        pages = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "target_viewports": ["desktop"],
            "pages": [
                {
                    "id": "home",
                    "requirement_id": "req.page.home",
                    "name": "Home",
                    "route": "/",
                    "entry": {"url": "/", "steps": []},
                    "required": True,
                    "viewports": ["desktop"],
                    "states": [],
                    "interactions": [],
                    "motion": [],
                },
                {
                    "id": "scene",
                    "requirement_id": "req.page.scene",
                    "name": "Scene",
                    "route": "/scene",
                    "entry": {"url": "/scene", "steps": []},
                    "required": True,
                    "viewports": ["desktop"],
                    "states": [],
                    "interactions": [],
                    "motion": [],
                },
            ],
        }
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "requirements": ["req.page.home", "req.page.scene"],
            "browsers": ["chromium"],
            "viewports": ["desktop"],
            "fixtures": ["fixed"],
        }
        records = {"scene_specs": [], "entity_specs": [], "timelines": [], "measurements": [], "state_matrices": []}
        first = _page_scoped_digest(
            root=None,
            pages=pages,
            criteria=criteria,
            design={"prototypes": []},
            assets={"assets": []},
            records=records,
            scene_payloads={"home": {"assets": {}}},
            page_id="home",
        )
        changed = {**pages, "pages": [pages["pages"][0], {**pages["pages"][1], "name": "Scene v2"}]}
        self.assertEqual(
            first,
            _page_scoped_digest(
                root=None,
                pages=changed,
                criteria=criteria,
                design={"prototypes": []},
                assets={"assets": []},
                records=records,
                scene_payloads={"home": {"assets": {}}},
                page_id="home",
            ),
        )

    def test_page_scoped_digest_changes_for_current_page_input(self) -> None:
        pages = valid_pages()
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "requirements": ["req.page.home", "req.state.home.ready", "req.state.home.dialog", "req.interaction.home.open-dialog", "req.keyboard.home.escape-dialog", "req.motion.home.dialog-in"],
            "browsers": ["chromium"],
            "viewports": ["desktop"],
            "fixtures": ["fixed"],
        }
        first = _page_scoped_digest(
            root=None,
            pages=pages,
            criteria=criteria,
            design={"prototypes": []},
            assets={"assets": []},
            records={"scene_specs": [], "entity_specs": [], "timelines": [], "measurements": [], "state_matrices": []},
            scene_payloads={"home": {"assets": {}}},
            page_id="home",
        )
        changed = {**pages, "pages": [{**pages["pages"][0], "name": "Home v2"}]}
        self.assertNotEqual(
            first,
            _page_scoped_digest(
                root=None,
                pages=changed,
                criteria=criteria,
                design={"prototypes": []},
                assets={"assets": []},
                records={"scene_specs": [], "entity_specs": [], "timelines": [], "measurements": [], "state_matrices": []},
                scene_payloads={"home": {"assets": {}}},
                page_id="home",
            ),
        )

    def test_design_observed_field_is_not_treated_as_runtime_observation(self) -> None:
        value = {"design": {"observed": "手工确认的设计事实"}, "lifecycle_observation": {"observed": "运行时"}}
        first = complex_input_sha256(
            root=None,
            pages={"pages": []},
            criteria={},
            design=value,
            assets={},
            records={},
            scene_payloads={},
        )
        changed = {"design": {"observed": "另一条设计事实"}, "lifecycle_observation": {"observed": "运行时"}}
        self.assertNotEqual(
            first,
            complex_input_sha256(
                root=None,
                pages={"pages": []},
                criteria={},
                design=changed,
                assets={},
                records={},
                scene_payloads={},
            ),
        )

    def test_design_evidence_field_is_preserved_as_input(self) -> None:
        first = complex_input_sha256(
            root=None,
            pages={"pages": []},
            criteria={},
            design={"evidence": {"reference": "design-confirmed"}},
            assets={},
            records={},
            scene_payloads={},
        )
        second = complex_input_sha256(
            root=None,
            pages={"pages": []},
            criteria={},
            design={"evidence": {"reference": "changed"}},
            assets={},
            records={},
            scene_payloads={},
        )
        self.assertNotEqual(first, second)

    def test_structured_record_digest_includes_state_matrix_and_design_index(self) -> None:
        records = {
            "scene_specs": [],
            "entity_specs": [],
            "timelines": [],
            "measurements": [],
            "state_matrices": [{"matrix_id": "matrix-home"}],
        }
        design = {
            "state_matrices": [{"path": "state-matrices/home.json", "sha256": "sha256:" + "a" * 64}],
            "design_index": {"page_ids": ["home"], "state_ids": ["hero/idle"]},
        }
        original = _experience_records_sha256(records, design)
        changed_matrix = _experience_records_sha256(
            {**records, "state_matrices": [{"matrix_id": "matrix-home-v2"}]}, design
        )
        changed_index = _experience_records_sha256(
            records,
            {**design, "design_index": {"page_ids": ["home"], "state_ids": ["hero/celebrate"]}},
        )
        self.assertNotEqual(original, changed_matrix)
        self.assertNotEqual(original, changed_index)

    def test_required_cases_expand_per_browser_viewport_fixture_and_keep_motion_separate(self) -> None:
        pages = valid_pages()
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "browsers": ["chromium"],
            "viewports": ["desktop"],
            "fixtures": ["fixed"],
            "requirements": [
                "req.page.home",
                "req.state.home.ready",
                "req.state.home.dialog",
                "req.interaction.home.open-dialog",
                "req.keyboard.home.escape-dialog",
                "req.motion.home.dialog-in",
            ],
        }
        criteria_covers_requirements(criteria, pages)
        self.assertEqual(required_check_kinds("req.motion.home.dialog-in", pages), ["motion", "reduced_motion"])
        cases = expand_cases(pages, criteria)
        motion_cases = [case for case in cases if case["requirement_id"] == "req.motion.home.dialog-in"]
        self.assertEqual({case["check_kind"] for case in motion_cases}, {"motion", "reduced_motion"})
        self.assertTrue(all(case["browser_id"] == "chromium" and case["fixture_id"] == "fixed" for case in cases))

    def test_non_applicable_is_not_allowed_for_required_business_checks(self) -> None:
        pages = valid_pages()
        criteria = {"schema_version": "2.0", "project_id": "project-1", "revision": 1, "browsers": ["chromium"], "viewports": ["desktop"], "fixtures": ["fixed"], "requirements": [item for item in {"req.page.home", "req.state.home.ready", "req.state.home.dialog", "req.interaction.home.open-dialog", "req.keyboard.home.escape-dialog", "req.motion.home.dialog-in"}]}
        cases = expand_cases(pages, criteria)
        with self.assertRaisesRegex(ValueError, "not_applicable"):
            from skills.pixsembly.scripts.pixsembly.cases import validate_case_result
            validate_case_result(
                {
                    "case_id": cases[0]["case_id"],
                    "status": "not_applicable",
                    "complex_input_sha256": cases[0]["complex_input_sha256"],
                },
                cases,
            )

    def test_cases_keep_every_browser_viewport_and_fixture_combination(self) -> None:
        pages = valid_pages()
        requirement_ids = [
            "req.page.home",
            "req.state.home.ready",
            "req.state.home.dialog",
            "req.interaction.home.open-dialog",
            "req.keyboard.home.escape-dialog",
            "req.motion.home.dialog-in",
        ]
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "browsers": ["chromium", "firefox"],
            "viewports": ["desktop", "mobile"],
            "fixtures": ["fixed", "empty"],
            "requirements": requirement_ids,
        }
        cases = expand_cases(pages, criteria)
        combinations = {
            (case["browser_id"], case["viewport_id"], case["fixture_id"])
            for case in cases
        }
        self.assertEqual(
            combinations,
            {
                (browser, viewport, fixture)
                for browser in criteria["browsers"]
                for viewport in criteria["viewports"]
                for fixture in criteria["fixtures"]
            },
        )
        kinds_per_requirement = {
            requirement_id: len(required_check_kinds(requirement_id, pages))
            for requirement_id in requirement_ids
        }
        self.assertEqual(
            len(cases),
            sum(kinds_per_requirement.values()) * len(combinations),
        )

    def test_complex_performance_result_must_keep_scene_binding(self) -> None:
        from skills.pixsembly.scripts.pixsembly.cases import validate_case_result

        case = {
            "case_id": "case-scene-performance",
            "check_kind": "performance",
            "scene_id": "scene-home",
            "scene_input_sha256": "sha256:" + "a" * 64,
            "scene_payload_sha256": "sha256:" + "b" * 64,
            "performance_budget": {
                "target_fps": 60,
                "max_draw_calls": 20,
                "max_texture_size": 2048,
                "max_frame_ms": 16.7,
                "max_texture_memory_mb": 256,
                "initial_ready_ms": 1500,
            },
        }
        observation = {
            "actual": {"fps": 60, "frame_ms": 16, "draw_calls": 1, "max_texture_size": 64, "texture_memory_mb": 1, "initial_ready_ms": 1},
            "budget": {key: float(value) for key, value in case["performance_budget"].items()},
            "passed": True,
            "failures": [],
            "measurement_source": "scene-renderer/test",
            "sampled_at_ms": 1,
            "execution_id": "exec-1",
            "run_id": "run-1",
            "scene_id": case["scene_id"],
            "scene_input_sha256": case["scene_input_sha256"],
            "scene_payload_sha256": case["scene_payload_sha256"],
        }
        result = {
            "case_id": case["case_id"],
            "status": "passed",
            "execution_id": "exec-1",
            "run_id": "run-1",
            "scene_id": case["scene_id"],
            "scene_input_sha256": case["scene_input_sha256"],
            "scene_payload_sha256": case["scene_payload_sha256"],
            "performance_observation": observation,
        }
        validate_case_result(result, [case])
        result["scene_input_sha256"] = "sha256:" + "c" * 64
        with self.assertRaisesRegex(ValueError, "scene input checksum"):
            validate_case_result(result, [case])

    def test_not_run_result_requires_an_explicit_reason(self) -> None:
        from skills.pixsembly.scripts.pixsembly.cases import validate_case_result

        case = {
            "case_id": "case-webgl-unavailable",
            "check_kind": "webgl_unavailable",
            "failure_path": "webgl_unavailable",
        }
        validate_case_result(
            {
                "case_id": case["case_id"],
                "status": "not_run",
                "error": "controlled capability injection is unavailable",
            },
            [case],
        )
        with self.assertRaisesRegex(ValueError, "execution-unavailable reason"):
            validate_case_result(
                {"case_id": case["case_id"], "status": "not_run"},
                [case],
            )

    def test_structured_scene_records_generate_state_timeline_and_failure_cases(self) -> None:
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
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "browsers": ["chromium"],
            "viewports": ["desktop"],
            "fixtures": ["fixed"],
            "requirements": [
                "req.page.home",
                "req.state.home.ready",
                "req.state.home.dialog",
                "req.interaction.home.open-dialog",
                "req.keyboard.home.escape-dialog",
                "req.motion.home.dialog-in",
            ],
            "viewports_by_id": {"desktop": {"width": 1440, "height": 900, "dpr": 1}},
        }
        records = {
            "scene_specs": [{
                "scene_id": "scene-home",
                "page_id": "scene-page",
                "fallback": {"trigger": "asset failure"},
                "capability_requirements": {"webgl": "webgl2"},
                "renderer": {"context_loss": "fallback"},
                "resource_lifecycle": {"release_on_route_leave": True, "cache": "release_on_route_leave"},
            }],
            "entity_specs": [{
                "entity_id": "hero",
                "page_id": "scene-page",
                "states": [{
                    "state_id": "idle",
                    "asset_key": "hero-idle",
                    "transparent_background": True,
                    "enter_when": "page ready",
                    "exit_when": "page leaves",
                }],
            }],
            "timelines": [{
                "timeline_id": "hero-loop",
                "page_id": "scene-page",
                "trigger": "page ready",
                "delay_ms": 0,
                "duration_ms": 1000,
                "end_state": "idle",
                "reduced_motion": {"mode": "no_animation"},
                "tracks": [{
                    "track_id": "hero-y",
                    "target": "hero",
                    "keyframes": [{"at_ms": 0}, {"at_ms": 1000}],
                }],
            }],
            "measurements": [],
            "state_matrices": [{
                "matrix_id": "matrix-scene",
                "page_id": "scene-page",
                "entries": [{
                    "entity_id": "hero",
                    "state_id": "idle",
                    "enter_when": "page ready",
                    "exit_when": "page leaves",
                    "observable": ["hero is idle"],
                    "acceptance_requirement_ids": ["entity-state:hero:idle"],
                }],
            }],
        }

        from skills.pixsembly.scripts.pixsembly.cases import expand_cases

        cases = expand_cases(pages, criteria, experience_records=records)
        structured = [case for case in cases if "experience_records_sha256" in case]
        state_cases = [case for case in structured if case["requirement_id"] == "entity-state:hero:idle"]
        self.assertTrue(state_cases)
        self.assertIn("scene_state", state_cases[0]["assertions"])
        self.assertTrue(state_cases[0]["requires_screenshot"])
        self.assertEqual(
            state_cases[0]["steps"][-1],
            {
                "action": "scene_assert_state",
                "scene_id": "scene-home",
                "entity_id": "hero",
                "expected_state": "idle",
            },
        )
        self.assertEqual(
            {case["check_kind"] for case in structured if case["requirement_id"] == "timeline:hero-loop"},
            {"motion", "reduced_motion"},
        )
        self.assertEqual(
            {case["failure_path"] for case in structured if case.get("scene_id") == "scene-home" and "failure_path" in case},
            {"resource_failure", "webgl_unavailable", "context_loss", "route_leave", "release"},
        )
        self.assertTrue(all(case["experience_records_sha256"].startswith("sha256:") for case in structured))

    def test_canvas_scene_does_not_generate_webgl_failure_cases_without_declared_lifecycle_behavior(self) -> None:
        pages = valid_pages()
        pages["pages"].append({
            "id": "canvas-page",
            "requirement_id": "req.page.canvas",
            "name": "Canvas 页",
            "route": "/canvas",
            "entry": {"url": "/canvas", "steps": []},
            "required": False,
            "viewports": ["desktop"],
            "states": [],
            "interactions": [],
            "motion": [],
            "render_mode": "canvas_2d",
        })
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "browsers": ["chromium"],
            "viewports": ["desktop"],
            "fixtures": ["fixed"],
            "requirements": [
                "req.page.home",
                "req.state.home.ready",
                "req.state.home.dialog",
                "req.interaction.home.open-dialog",
                "req.keyboard.home.escape-dialog",
                "req.motion.home.dialog-in",
                "req.page.canvas",
            ],
            "viewports_by_id": {"desktop": {"width": 1440, "height": 900, "dpr": 1}},
        }
        records = {
            "scene_specs": [{
                "scene_id": "scene-canvas",
                "page_id": "canvas-page",
                "render_mode": "canvas_2d",
                "fallback": {"trigger": "asset failure"},
                "capability_requirements": {"webgl": "not_required"},
                "renderer": {"context_loss": {"on_loss": "fallback"}},
                "resource_lifecycle": {"release_on_route_leave": False, "cache": "retain"},
            }],
            "entity_specs": [],
            "timelines": [],
            "measurements": [],
            "state_matrices": [],
        }

        from skills.pixsembly.scripts.pixsembly.cases import expand_cases

        cases = expand_cases(pages, criteria, experience_records=records)
        failure_paths = {
            case["failure_path"]
            for case in cases
            if case.get("scene_id") == "scene-canvas" and "failure_path" in case
        }
        self.assertEqual(failure_paths, {"resource_failure"})

    def test_timeline_sample_visuals_generate_pixel_comparison_cases(self) -> None:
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
            "render_mode": "canvas_2d",
        })
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "browsers": ["chromium"],
            "viewports": ["desktop"],
            "fixtures": ["fixed"],
            "requirements": [
                "req.page.home",
                "req.state.home.ready",
                "req.state.home.dialog",
                "req.interaction.home.open-dialog",
                "req.keyboard.home.escape-dialog",
                "req.motion.home.dialog-in",
            ],
            "viewports_by_id": {"desktop": {"width": 1440, "height": 900, "dpr": 1}},
        }
        records = {
            "scene_specs": [{
                "scene_id": "scene-home",
                "page_id": "scene-page",
                "renderer": {"context_loss": "fallback"},
            }],
            "entity_specs": [],
            "timelines": [{
                "timeline_id": "hero-loop",
                "page_id": "scene-page",
                "trigger": "page ready",
                "delay_ms": 0,
                "duration_ms": 1000,
                "end_state": "idle",
                "reduced_motion": {"mode": "no_animation"},
                "sample_points": {"start": 0, "trigger": 1, "mid": 500, "end": 1000, "reduced_motion": 0},
                "sample_points_ms": [0, 1, 500, 1000],
                "sample_visuals": {"start": "scene.start", "end": "scene.end"},
                "sample_visual_records": [
                    {
                        "sample_id": "start",
                        "reference_image_id": "scene.start",
                        "screenshot_mode": "element",
                        "screenshot_locator": "[data-scene-id=\"scene-home\"]",
                        "comparison": {"max_diff_ratio": 0.01, "hard_regions": ["hero"]},
                    }
                ],
                "tracks": [{
                    "track_id": "camera-x",
                    "target": "camera",
                    "property": "position.x",
                    "keyframes": [{"at_ms": 0, "value": 0}, {"at_ms": 1000, "value": 1}],
                }],
            }],
            "measurements": [],
            "state_matrices": [],
        }
        design = {
            "prototypes": [
                {"id": "scene.start", "path": "design/scene-start.png", "sha256": "sha256:" + "a" * 64},
                {"id": "scene.end", "path": "design/scene-end.png", "sha256": "sha256:" + "b" * 64},
            ]
        }

        cases = expand_cases(pages, criteria, experience_records=records, design=design)
        visual_cases = [
            case for case in cases
            if case.get("requirement_id") == "timeline:hero-loop" and case.get("check_kind") == "visual"
        ]
        self.assertEqual({case["sample_point"] for case in visual_cases}, {"start", "end"})
        self.assertTrue(all(case["requires_screenshot"] for case in visual_cases))
        self.assertTrue(all(case["design_path"].startswith("design/") for case in visual_cases))
        self.assertTrue(all(case["case_id"] in case["screenshot_path"] for case in visual_cases))
        start_case = next(case for case in visual_cases if case["sample_point"] == "start")
        self.assertEqual(start_case["screenshot_mode"], "element")
        self.assertEqual(start_case["screenshot_locator"], "[data-scene-id=\"scene-home\"]")
        self.assertEqual(start_case["visual_compare"]["max_diff_ratio"], 0.01)
        self.assertEqual(start_case["visual_compare"]["hard_regions"], ["hero"])

    def test_reference_image_lookup_requires_unique_stable_id(self) -> None:
        pages = valid_pages()
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "requirements": [
                "req.page.home",
                "req.state.home.ready",
                "req.state.home.dialog",
                "req.interaction.home.open-dialog",
                "req.keyboard.home.escape-dialog",
                "req.motion.home.dialog-in",
            ],
            "browsers": ["chromium"],
            "viewports": ["desktop"],
            "fixtures": ["fixed"],
        }
        records = {
            "scene_specs": [],
            "entity_specs": [],
            "timelines": [],
            "measurements": [],
            "state_matrices": [],
        }
        design = {
            "prototypes": [
                {"id": "same", "path": "design/one.png", "sha256": "sha256:" + "a" * 64},
                {"id": "same", "path": "design/two.png", "sha256": "sha256:" + "b" * 64},
            ]
        }
        with self.assertRaisesRegex(ValueError, "duplicate id"):
            expand_cases(pages, criteria, experience_records=records, design=design)

    def test_timeline_change_points_generate_structured_samples(self) -> None:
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
            "render_mode": "canvas_2d",
        })
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "browsers": ["chromium"],
            "viewports": ["desktop"],
            "fixtures": ["fixed"],
            "requirements": [
                item["requirement_id"]
                for page in pages["pages"]
                for item in [
                    page,
                    *(page.get("states", []) if isinstance(page.get("states"), list) else []),
                    *(page.get("interactions", []) if isinstance(page.get("interactions"), list) else []),
                    *(page.get("motion", []) if isinstance(page.get("motion"), list) else []),
                ]
                if item.get("required") is True
            ],
        }
        records = {
            "scene_specs": [{"scene_id": "scene-home", "page_id": "scene-page", "renderer": {"context_loss": "fallback"}}],
            "entity_specs": [],
            "timelines": [{
                "timeline_id": "hero-loop",
                "page_id": "scene-page",
                "trigger": "ready",
                "delay_ms": 0,
                "duration_ms": 1000,
                "loop": True,
                "end_state": "done",
                "reduced_motion": {"mode": "no_animation"},
                "sample_points": {"start": 0, "trigger": 1, "mid": 500, "end": 1000, "reduced_motion": 0},
                "sample_points_ms": [0, 1, 250, 500, 1000],
                "sample_point_records": [
                    {"sample_id": "keyframe:hero:250", "at_ms": 250, "kind": "keyframe", "environment": "normal"},
                    {"sample_id": "cancel:gesture:before", "at_ms": 250, "kind": "cancel", "environment": "normal"},
                ],
                "tracks": [{
                    "track_id": "hero-x",
                    "target": "hero",
                    "property": "x",
                    "keyframes": [{"at_ms": 0, "value": 0}, {"at_ms": 1000, "value": 1}],
                    "easing": "linear",
                }],
                "motion_policy": {
                    "attention_priority": "supporting",
                    "max_concurrent": 1,
                    "loop_condition": "until complete",
                    "interruptible": True,
                    "interruptions": ["cancel"],
                    "blocks_primary_interaction": False,
                },
            }],
            "measurements": [],
            "state_matrices": [],
        }
        cases = expand_cases(pages, criteria, experience_records=records)
        motion = next(case for case in cases if case.get("requirement_id") == "timeline:hero-loop" and case.get("check_kind") == "motion")
        sample_points = [step.get("sample_point") for step in motion["steps"] if isinstance(step, dict) and step.get("action") == "scene_seek"]
        self.assertIn("keyframe:hero:250", sample_points)
        self.assertIn("loop:start", sample_points)
        self.assertIn("loop:end", sample_points)
        self.assertIn("sample:2:250", sample_points)
        reduced = next(case for case in cases if case.get("requirement_id") == "timeline:hero-loop" and case.get("check_kind") == "reduced_motion")
        reduced_points = [
            step.get("sample_point")
            for step in reduced["steps"]
            if isinstance(step, dict) and step.get("action") == "scene_seek"
        ]
        self.assertIn("reduced_motion:start", reduced_points)
        self.assertIn("reduced_motion:keyframe:hero:250", reduced_points)
        self.assertEqual(reduced["capture_point_times"]["reduced_motion:keyframe:hero:250"], 250)


if __name__ == "__main__":
    unittest.main()
