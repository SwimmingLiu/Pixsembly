import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/writing-design-prompts/scripts/design_prompts.py"


def load_module():
    spec = importlib.util.spec_from_file_location("design_prompts", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def valid_brief():
    return {
        "schema_version": "1.0",
        "project": {
            "name": "邻里鲜送",
            "purpose": "帮助回头客快速完成日常杂货购买",
            "style": "温暖、可信赖的社区生鲜服务；主色 #176B3A，强调色 #F6A623",
        },
        "screens": [
            {
                "id": "checkout",
                "name": "结算",
                "viewport": "mobile",
                "business_goal": "让回头客确认订单并快速付款",
                "real_content": {
                    "customer": "刘女士",
                    "address": "梧桐路 88 号 2 栋 602",
                    "delivery_slot": "今天 18:30–19:00",
                    "payment": "招商银行储蓄卡 •••• 2048",
                    "items": ["云南蓝莓 125g × 2", "鲜牛奶 950ml × 1"],
                    "total": "¥86.40",
                },
            }
        ],
        "mode": "interactive",
        "references": [
            {
                "id": "checkout-ref",
                "path": "references/checkout.png",
                "protected_regions": ["store logo/header", "licensed promotional banner"],
            }
        ],
    }


class DesignPipelineTests(unittest.TestCase):
    def test_skill_consistently_names_screen_real_content(self):
        skill = (ROOT / "skills/writing-design-prompts/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("`screen.real_content`", skill)
        self.assertNotIn("`screen.content`", skill)

    def test_validate_brief_requires_public_schema_fields(self):
        module = load_module()
        for field in ("project", "screens", "mode", "references"):
            with self.subTest(field=field):
                value = valid_brief()
                del value[field]
                with self.assertRaisesRegex(ValueError, field):
                    module.validate_brief(value)

    def test_validate_brief_requires_version_and_semantic_project_fields(self):
        module = load_module()
        value = valid_brief()
        value["schema_version"] = "2.0"
        with self.assertRaisesRegex(ValueError, "schema_version"):
            module.validate_brief(value)
        for field in ("name", "purpose", "style"):
            with self.subTest(field=field):
                value = valid_brief()
                del value["project"][field]
                with self.assertRaisesRegex(ValueError, f"project.{field}"):
                    module.validate_brief(value)
        value = valid_brief()
        value["project"]["style"] = "warm green"
        with self.assertRaisesRegex(ValueError, "project.style.*HEX"):
            module.validate_brief(value)

    def test_validate_brief_requires_semantic_screen_fields_and_real_content(self):
        module = load_module()
        for field in ("id", "viewport", "business_goal", "real_content"):
            with self.subTest(field=field):
                value = valid_brief()
                del value["screens"][0][field]
                with self.assertRaisesRegex(ValueError, re.escape(f"screens[0].{field}")):
                    module.validate_brief(value)
        value = valid_brief()
        value["screens"][0]["real_content"] = {"customer": "TBD"}
        with self.assertRaisesRegex(ValueError, re.escape("screens[0].real_content")):
            module.validate_brief(value)

    def test_validate_brief_requires_stable_reference_identity_and_protection(self):
        module = load_module()
        for field in ("id", "path", "protected_regions"):
            with self.subTest(field=field):
                value = valid_brief()
                del value["references"][0][field]
                with self.assertRaisesRegex(ValueError, re.escape(f"references[0].{field}")):
                    module.validate_brief(value)
        value = valid_brief()
        value["references"][0]["path"] = "../outside.png"
        with self.assertRaisesRegex(ValueError, re.escape("references[0].path")):
            module.validate_brief(value)
        value = valid_brief()
        value["references"][0]["protected_regions"] = []
        with self.assertRaisesRegex(ValueError, re.escape("references[0].protected_regions")):
            module.validate_brief(value)
        value = valid_brief()
        value["references"][0]["protected_regions"] = ["none"]
        module.validate_brief(value)
        value["references"].append(dict(value["references"][0]))
        with self.assertRaisesRegex(ValueError, re.escape("references[1].id")):
            module.validate_brief(value)

    def test_validate_brief_rejects_layout_directives_with_field_path(self):
        module = load_module()
        cases = (
            ("project.purpose", lambda value: value["project"].update(purpose="Place CTA at x=20, y=40")),
            ("project.style", lambda value: value["project"].update(style="#176B3A with 16px padding")),
            ("screens[0].business_goal", lambda value: value["screens"][0].update(business_goal="Use absolute positioning")),
            ("screens[0].real_content.total", lambda value: value["screens"][0]["real_content"].update(total="grid-column: 1 / 3")),
            ("screens[0].real_content.<key:16px label>", lambda value: value["screens"][0].update(real_content={"16px label": "刘女士"})),
            ("references[0].protected_regions[0]", lambda value: value["references"][0]["protected_regions"].__setitem__(0, "fixed at coordinates (2, 4)")),
        )
        for path, mutate in cases:
            with self.subTest(path=path):
                value = valid_brief()
                mutate(value)
                with self.assertRaisesRegex(ValueError, re.escape(path)):
                    module.validate_brief(value)

    def test_init_rejects_incomplete_brief_without_persisting_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            requirement = project / "requirement.json"
            value = valid_brief()
            del value["project"]["purpose"]
            requirement.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "init", str(requirement), "--project-root", str(project)],
                text=True, capture_output=True, check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((project / ".pixsembly/design/brief.json").exists())

    def test_validate_brief_rejects_unsafe_screen_ids(self):
        module = load_module()
        for unsafe in ("../checkout", "checkout/confirm", "has space", ".hidden"):
            with self.subTest(screen_id=unsafe):
                value = valid_brief()
                value["screens"][0]["id"] = unsafe
                with self.assertRaisesRegex(ValueError, "screen id"):
                    module.validate_brief(value)

    def test_renderer_uses_real_examples_and_bounded_prompt(self):
        module = load_module()
        brief = valid_brief()
        prompt = module.render_screen_prompt(brief, brief["screens"][0])
        for example in ("刘女士", "云南蓝莓 125g × 2", "¥86.40", "#176B3A"):
            self.assertIn(example, prompt)
        for placeholder in ("Lorem ipsum", "[商品名]", "示例内容", "待定", "TBD"):
            self.assertNotIn(placeholder, prompt)
        self.assertLessEqual(len(prompt), 800)

    def test_reference_protection_precedes_creative_instructions(self):
        module = load_module()
        brief = valid_brief()
        prompt = module.render_screen_prompt(brief, brief["screens"][0])
        protected = prompt.index("受保护参考区域")
        creative = prompt.index("创作说明")
        self.assertLess(protected, creative)
        self.assertIn("store logo/header", prompt[:creative])
        self.assertIn("licensed promotional banner", prompt[:creative])

    def test_renderer_rejects_placeholder_only_content(self):
        module = load_module()
        brief = valid_brief()
        brief["screens"][0]["real_content"] = {
            "customer": "[姓名]",
            "address": "TBD",
        }
        with self.assertRaisesRegex(ValueError, "real example content"):
            module.render_screen_prompt(brief, brief["screens"][0])

    def test_cli_writes_brief_before_screen_prompts(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            requirement = project / "requirement.json"
            requirement.write_text(json.dumps(valid_brief(), ensure_ascii=False), encoding="utf-8")

            result = subprocess.run(
                [sys.executable, str(SCRIPT), "init", str(requirement), "--project-root", str(project)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            brief_path = project / ".pixsembly/design/brief.json"
            self.assertTrue(brief_path.is_file())
            self.assertFalse((project / ".pixsembly/design/prompts/checkout.md").exists())

            result = subprocess.run(
                [sys.executable, str(SCRIPT), "write-prompts", "--project-root", str(project)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((project / ".pixsembly/design/prompts/checkout.md").is_file())


if __name__ == "__main__":
    unittest.main()
