import json
import importlib.util
import re
import stat
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APPROVED_SKILLS = {
    "using-pixsembly",
    "writing-design-prompts",
    "generating-ui-mockups",
    "planning-image-assets",
    "writing-asset-prompts",
    "generating-image-assets",
    "preparing-transparent-assets",
    "extracting-ui-ir",
    "validating-ui-ir",
    "generating-frontend",
    "verifying-visual-fidelity",
}


def load_verifier():
    spec = importlib.util.spec_from_file_location("verify_plugin", ROOT / "scripts/verify_plugin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SkillLayoutTests(unittest.TestCase):
    def test_canonical_directory_contains_exactly_approved_skills(self):
        discovered = {path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md")}
        self.assertEqual(discovered, APPROVED_SKILLS)
        self.assertNotIn("draw-ui", discovered)

    def test_both_plugin_manifests_expose_skills_directory(self):
        for relative in (".codex-plugin/plugin.json", ".claude-plugin/plugin.json"):
            with self.subTest(path=relative):
                value = json.loads((ROOT / relative).read_text(encoding="utf-8"))
                self.assertEqual(value["skills"], "./skills/")

    def test_every_skill_has_valid_discovery_frontmatter(self):
        for name in sorted(APPROVED_SKILLS):
            with self.subTest(skill=name):
                text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
                match = re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)
                self.assertIsNotNone(match)
                fields = {}
                for line in match.group(1).splitlines():
                    key, separator, value = line.partition(":")
                    if separator:
                        fields[key.strip()] = value.strip()
                self.assertEqual(fields.get("name"), name)
                self.assertTrue(fields.get("description", "").startswith("Use when"))
                self.assertLessEqual(len(match.group(1)), 1024)

    def test_skill_document_script_references_exist_and_are_executable(self):
        reference = re.compile(r"(?<![\w/.-])((?:scripts/)?[\w.-]+\.(?:py|sh))(?![\w/.-])")
        for name in sorted(APPROVED_SKILLS):
            skill_dir = ROOT / "skills" / name
            text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
            for relative in sorted(set(reference.findall(text))):
                path = skill_dir / relative
                with self.subTest(skill=name, script=relative):
                    self.assertTrue(path.is_file(), f"missing referenced script: {path}")
                    self.assertTrue(path.stat().st_mode & stat.S_IXUSR, f"script is not executable: {path}")
            for path in sorted((skill_dir / "scripts").glob("*")):
                if path.is_file() and path.read_bytes().startswith(b"#!"):
                    with self.subTest(skill=name, executable=str(path.relative_to(ROOT))):
                        self.assertTrue(path.stat().st_mode & stat.S_IXUSR, f"CLI script is not executable: {path}")

    def test_skills_do_not_import_or_reference_sibling_skill_scripts(self):
        verifier = load_verifier()
        for name in sorted(APPROVED_SKILLS):
            skill_dir = ROOT / "skills" / name
            for path in sorted(skill_dir.rglob("*")):
                if path.suffix not in {".py", ".sh"}:
                    continue
                with self.subTest(skill=name, path=str(path.relative_to(ROOT))):
                    self.assertEqual(verifier.sibling_script_references(name, path), [])

    def test_isolation_scanner_rejects_adversarial_python_and_shell_references(self):
        verifier = load_verifier()
        cases = {
            "relative.py": "from pathlib import Path\np = Path('../writing-design-prompts/scripts') / 'tool.py'\n",
            "absolute.py": "import skills.writing_design_prompts.scripts.tool\np = 'skills/writing-design-prompts/scripts/tool.py'\n",
            "dynamic.py": "from pathlib import Path\nparts = ('skills', 'writing-design-prompts', 'scripts')\np = Path(*parts)\n",
            "relative.sh": "#!/bin/sh\npython3 ../../writing-design-prompts/scripts/tool.py\n",
            "absolute.sh": "#!/bin/sh\nexec skills/writing-design-prompts/scripts/tool.py\n",
            "path_division.py": "from pathlib import Path\np = Path('skills') / 'writing-design-prompts' / 'scripts' / 'tool.py'\n",
            "file_parents.py": "from pathlib import Path\np = Path(__file__).parents[2] / 'writing-design-prompts' / 'scripts' / 'tool.py'\n",
            "constant_concat.py": "OTHER = 'writing-design-prompts'\nBASE = 'skills/' + OTHER\np = BASE + '/scripts/tool.py'\n",
            "constant_fstring.py": "from pathlib import Path\nOTHER = 'writing-design-prompts'\np = Path(f'skills/{OTHER}/scripts/tool.py')\n",
            "unresolved_but_explicit.py": "from pathlib import Path\np = unknown / 'writing-design-prompts' / 'scripts' / filename\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for filename, source in cases.items():
                path = root / filename
                path.write_text(source, encoding="utf-8")
                with self.subTest(filename=filename):
                    self.assertTrue(verifier.sibling_script_references("using-pixsembly", path))

    def test_isolation_scanner_allows_own_scripts_and_shared_schemas(self):
        verifier = load_verifier()
        cases = {
            "safe_paths.py": "from pathlib import Path\np = Path('scripts/tool.py')\ns = Path('../../schemas/ui-ir.schema.json')\n",
            "print_labels.py": "print('writing-design-prompts', 'scripts')\n",
            "tuple_labels.py": "labels = ('writing-design-prompts', 'scripts')\n",
            "list_labels.py": "labels = ['writing-design-prompts', 'scripts']\n",
            "set_labels.py": "labels = {'writing-design-prompts', 'scripts'}\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for filename, source in cases.items():
                path = Path(directory) / filename
                path.write_text(source, encoding="utf-8")
                with self.subTest(filename=filename):
                    self.assertEqual(verifier.sibling_script_references("using-pixsembly", path), [])

    def test_installation_surface_is_documented_and_verifiable(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        contracts = ROOT / "docs" / "artifact-contracts.md"
        verifier = ROOT / "scripts" / "verify_plugin.py"
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for phrase in (
            "Installation", "Interactive mode", "Automatic mode", "Arbitrary-stage entry",
            "Provider configuration", "Frontend generation", "Visual verification", ".pixsembly/",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, readme)
        self.assertTrue(contracts.is_file())
        contract_text = contracts.read_text(encoding="utf-8")
        self.assertIn(".pixsembly/design/brief.json", contract_text)
        self.assertIn(".pixsembly/ui-ir/screens/<screen-id>.json", contract_text)
        self.assertIn(".pixsembly/assets/background-contracts/<screen-id>/<asset-id>.r<revision>.json", contract_text)
        self.assertIn("raw_background_validation", contract_text)
        self.assertIn("exactly one provider image-generation request", readme)
        self.assertIn("local image processing", readme)
        self.assertNotIn("and timestamps", contract_text)
        self.assertTrue(verifier.is_file())
        self.assertIn(".superpowers/", ignore)
        self.assertIn(".pixsembly/", ignore)

    def test_public_schemas_are_valid_json_schemas(self):
        for name in ("manifest", "design-brief", "assets-plan", "ui-ir", "background-contract"):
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
