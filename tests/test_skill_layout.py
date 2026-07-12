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

    def test_artifact_schemas_require_the_approved_top_level_contracts(self):
        expected = {
            "design-brief": {"schema_version", "project", "screens", "mode", "references"},
            "assets-plan": {"schema_version", "stage", "status", "review_round", "project_name", "screens"},
            "ui-ir": {
                "schema_version", "project", "screen", "viewport", "breakpoints",
                "design_tokens", "component_tree", "asset_bindings", "interactions",
                "confidence", "source_references",
            },
        }
        for name, required in expected.items():
            with self.subTest(name=name):
                schema = json.loads((ROOT / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))
                self.assertEqual(set(schema["required"]), required)
                self.assertIs(schema["additionalProperties"], False)

    def test_manifest_schema_matches_python_approval_contract(self):
        schema = json.loads((ROOT / "schemas/manifest.schema.json").read_text(encoding="utf-8"))
        approval = schema["properties"]["approval"]
        self.assertEqual(set(approval["required"]), {"required", "status", "approved_by"})
        self.assertIs(approval["additionalProperties"], False)
        self.assertIn("allOf", schema)

    def test_assets_plan_schema_requires_supported_schema_version(self):
        schema = json.loads((ROOT / "schemas/assets-plan.schema.json").read_text(encoding="utf-8"))
        self.assertIn("schema_version", schema["required"])
        self.assertEqual(schema["properties"]["schema_version"], {"const": "1.0"})


if __name__ == "__main__":
    unittest.main()
