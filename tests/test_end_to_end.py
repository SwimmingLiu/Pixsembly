import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.frontend import detect_stack
from skills.pixsembly.scripts.pixsembly.react_adapter import ReactAdapter
from skills.pixsembly.scripts.pixsembly.static_html_adapter import StaticHtmlAdapter
from skills.pixsembly.scripts.pixsembly.vue_adapter import VueAdapter


PAGES = {
    "project_id": "fixture-project",
    "pages": [
        {"id": "home", "route": "/", "name": "Home", "requirement_id": "req.page.home"},
        {"id": "settings", "route": "/settings", "name": "Settings", "requirement_id": "req.page.settings"},
    ],
}


class EndToEndFixtureTests(unittest.TestCase):
    def test_three_production_adapters_generate_the_same_requirement_map_shape(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            react_root = root / "react"
            react_root.mkdir()
            (react_root / "package.json").write_text((Path("tests/fixtures/projects/react/package.json")).read_text(encoding="utf-8"), encoding="utf-8")
            (react_root / "package-lock.json").write_text("{}", encoding="utf-8")
            (react_root / "tsconfig.json").write_text("{}", encoding="utf-8")
            vue_root = root / "vue"
            vue_root.mkdir()
            (vue_root / "package.json").write_text(Path("tests/fixtures/projects/vue/package.json").read_text(encoding="utf-8"), encoding="utf-8")
            (vue_root / "package-lock.json").write_text("{}", encoding="utf-8")
            (vue_root / "tsconfig.json").write_text("{}", encoding="utf-8")
            html_root = root / "html"
            html_root.mkdir()

            self.assertEqual(detect_stack(react_root), "react")
            self.assertEqual(detect_stack(vue_root), "vue")
            self.assertEqual(detect_stack(html_root), "static-html")
            maps = [
                ReactAdapter().generate(react_root, pages=PAGES)["requirement_map"],
                VueAdapter().generate(vue_root, pages=PAGES)["requirement_map"],
                StaticHtmlAdapter().generate(html_root, pages=PAGES)["requirement_map"],
            ]
            self.assertEqual(set(maps[0]), set(maps[1]))
            self.assertEqual(set(maps[1]), set(maps[2]))


if __name__ == "__main__":
    unittest.main()
