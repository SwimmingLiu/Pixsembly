import unittest

from skills.pixsembly.scripts.pixsembly.verification import VerificationError, validate_acceptance_records
from tests.test_requirements import valid_pages


class VerificationRecordTests(unittest.TestCase):
    def test_required_page_and_state_records_need_visible_content(self) -> None:
        pages = valid_pages()
        records = []
        for requirement_id, requirement_type, focus in (
            ("req.page.home", "page", "main"),
            ("req.state.home.ready", "state", "main"),
        ):
            records.append(
                {
                    "requirement_id": requirement_id,
                    "requirement_type": requirement_type,
                    "required": True,
                    "source_location": requirement_id,
                    "expected_check_kinds": ["route", "responsive", "accessibility", "visual"] if requirement_type == "page" else ["state", "visual"],
                    "route": "/",
                    "fixture_id": "fixed",
                    "steps": ["navigate /"],
                    "locator": "main",
                    "visible": [],
                    "focus": focus,
                    "url": "/",
                    "data_changes": [],
                    "browser_id": "chromium",
                    "viewport_id": "desktop",
                    "design_reference": "prototype-1",
                }
            )

        with self.assertRaisesRegex(VerificationError, r"visible.*non-empty"):
            validate_acceptance_records(records, pages)

    def test_motion_acceptance_record_contains_the_full_motion_contract(self) -> None:
        pages = valid_pages()
        pages["pages"][0]["required"] = False
        pages["pages"][0]["states"][0]["required"] = False
        pages["pages"][0]["states"][1]["required"] = False
        pages["pages"][0]["interactions"][0]["required"] = False
        pages["pages"][0]["interactions"][1]["required"] = False
        record = {
            "requirement_id": "req.motion.home.dialog-in",
            "requirement_type": "motion",
            "required": True,
            "source_location": "pages.home.motion[0]",
            "expected_check_kinds": ["motion", "reduced_motion"],
            "route": "/",
            "fixture_id": "fixed",
            "steps": ["open dialog"],
            "locator": "[data-testid=dialog]",
            "visible": ["Settings"],
            "focus": "dialog.close",
            "url": "/",
            "data_changes": [],
            "browser_id": "chromium",
            "viewport_id": "desktop",
            "design_reference": "prototype-1",
            "duration_ms": 180,
            "delay_ms": 0,
            "easing": "ease-out",
            "keyframes": [{"opacity": 0}, {"opacity": 1}],
            "intermediate": ["dialog half visible"],
            "reduced_motion": {"mode": "none"},
            "no_animation_pass_condition": "无动画时直接显示 dialog",
        }
        validate_acceptance_records([record], pages)
        del record["intermediate"]
        with self.assertRaises(VerificationError):
            validate_acceptance_records([record], pages)

    def test_complex_page_acceptance_requires_coordinate_entity_and_timeline_contracts(self) -> None:
        pages = valid_pages()
        pages["pages"][0]["render_mode"] = "webgl_3d"
        pages["pages"][0]["required"] = False
        pages["pages"][0]["states"][0]["required"] = False
        pages["pages"][0]["states"][1]["required"] = False
        pages["pages"][0]["interactions"][0]["required"] = False
        pages["pages"][0]["interactions"][1]["required"] = False
        record = {
            "requirement_id": "req.motion.home.dialog-in",
            "requirement_type": "motion",
            "required": True,
            "source_location": "pages.home.motion[0]",
            "expected_check_kinds": ["motion", "reduced_motion"],
            "route": "/",
            "fixture_id": "fixed",
            "steps": ["open dialog"],
            "locator": "dialog",
            "visible": ["dialog half visible"],
            "focus": "main",
            "url": "/",
            "data_changes": [],
            "browser_id": "chromium",
            "viewport_id": "desktop",
            "design_reference": "home.desktop",
            "layout_contract": {"reference_canvas": {"width": 1440, "height": 900, "dpr": 1}, "scale_mode": "contain"},
            "entity_contract": {
                "entity_ids": ["hero"],
                "z_layers": {"hero": 1},
                "asset_keys": {"hero": "hero-model"},
                "data_bindings": {"hero": "fixture.status"},
                "interaction_orientation": {"hero": "pointer"},
            },
            "duration_ms": 180,
            "delay_ms": 0,
            "easing": "ease-out",
            "keyframes": [{"opacity": 0}, {"opacity": 1}],
            "intermediate": ["dialog half visible"],
            "reduced_motion": {"mode": "no_animation"},
            "no_animation_pass_condition": "dialog appears without animation",
            "timeline_contract": {
                "timeline_id": "hero-loop",
                "trigger": "page ready",
                "delay_ms": 0,
                "duration_ms": 1000,
                "keyframe_ids": ["hero-y:0", "hero-y:1000"],
                "end_state": "idle",
                "reduced_motion": {"mode": "no_animation"},
            },
            "capture_points": ["start", "trigger", "mid", "end", "reduced_motion"],
        }
        validate_acceptance_records([record], pages)
        del record["capture_points"]
        with self.assertRaisesRegex(VerificationError, "capture_points"):
            validate_acceptance_records([record], pages)
        record["capture_points"] = ["start", "trigger", "mid", "end", "reduced_motion"]
        del record["timeline_contract"]["end_state"]
        with self.assertRaisesRegex(VerificationError, "timeline_contract.*end_state"):
            validate_acceptance_records([record], pages)


if __name__ == "__main__":
    unittest.main()
