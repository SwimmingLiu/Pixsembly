import json
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.requirements import validate_pages
from skills.pixsembly.scripts.pixsembly.verification import validate_acceptance_records


class IndependentAcceptanceFixtureTests(unittest.TestCase):
    def test_handwritten_records_cover_the_representative_requirements(self) -> None:
        root = Path(__file__).parent / "fixtures" / "acceptance"
        pages = json.loads((root / "representative-pages.json").read_text(encoding="utf-8"))
        records = json.loads((root / "representative-records.json").read_text(encoding="utf-8"))
        validate_pages(pages)
        self.assertEqual(records["project_id"], pages["project_id"])
        validate_acceptance_records(records["records"], pages)
        self.assertEqual(len(records["records"]), 6)


if __name__ == "__main__":
    unittest.main()
