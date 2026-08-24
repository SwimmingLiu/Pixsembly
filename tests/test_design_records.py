import hashlib
import json
import unittest

from skills.pixsembly.scripts.pixsembly.design_records import (
    DesignRecordError,
    criteria_covers_requirements,
    is_verification_current,
    validate_design_version,
    validate_reconciliation,
)
from tests.test_requirements import valid_pages


class DesignRecordTests(unittest.TestCase):
    def test_design_version_must_cover_required_requirements(self) -> None:
        pages = valid_pages()
        version = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "design_version": "design-1",
            "page_specs": [{"id": "home", "path": "pages/home.json", "sha256": "sha256:" + "a" * 64}],
            "prototypes": [{"id": "home.desktop", "path": "prototypes/home.desktop.png", "sha256": "sha256:" + "b" * 64}],
            "requirement_ids": ["req.page.home"],
        }

        with self.assertRaisesRegex(DesignRecordError, "requirement"):
            validate_design_version(version, pages)

    def test_unresolved_reconciliation_cannot_be_confirmed(self) -> None:
        with self.assertRaisesRegex(DesignRecordError, "unresolved"):
            validate_reconciliation(
                {
                    "schema_version": "2.0",
                    "project_id": "project-1",
                    "revision": 1,
                    "conflicts": [{"conflict_id": "c1", "status": "unresolved"}],
                }
            )

    def test_criteria_must_cover_requirement_ids_and_results_bind_to_its_hash(self) -> None:
        pages = valid_pages()
        required_ids = sorted(
            {
                "req.page.home",
                "req.state.home.ready",
                "req.state.home.dialog",
                "req.interaction.home.open-dialog",
                "req.keyboard.home.escape-dialog",
                "req.motion.home.dialog-in",
            }
        )
        criteria = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "browsers": ["chromium"],
            "viewports": ["desktop", "mobile"],
            "fixtures": ["fixed"],
            "requirements": required_ids,
        }
        criteria_covers_requirements(criteria, pages)
        encoded = json.dumps(criteria, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        result = {
            "criteria_sha256": "sha256:" + hashlib.sha256(encoded).hexdigest(),
            "status": "passed",
        }
        self.assertTrue(is_verification_current(result, criteria))
        criteria["revision"] = 2
        self.assertFalse(is_verification_current(result, criteria))


if __name__ == "__main__":
    unittest.main()
