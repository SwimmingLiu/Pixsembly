import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class SkillLayoutTests(unittest.TestCase):
    def test_both_plugin_manifests_expose_skills_directory(self):
        for relative in (".codex-plugin/plugin.json", ".claude-plugin/plugin.json"):
            with self.subTest(path=relative):
                value = json.loads((ROOT / relative).read_text(encoding="utf-8"))
                self.assertEqual(value["skills"], "./skills/")

    def test_public_schemas_are_valid_json_schemas(self):
        for name in ("manifest", "design-brief", "assets-plan", "ui-ir"):
            with self.subTest(name=name):
                value = json.loads((ROOT / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))
                self.assertEqual(value["$schema"], "https://json-schema.org/draft/2020-12/schema")
                self.assertEqual(value["type"], "object")


if __name__ == "__main__":
    unittest.main()
