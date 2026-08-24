import json
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly import COMMANDS, build_parser, main
from tests.test_requirements import valid_pages


class CliTests(unittest.TestCase):
    def test_parser_exposes_the_public_commands(self) -> None:
        self.assertEqual(
            set(COMMANDS),
            {"init", "next", "claim", "execute", "record", "confirm", "reject", "status", "recover", "generate", "publish", "build-cases", "run-cases", "report", "build-manifest", "renderer-admission", "renderer-attach-receipt", "runtime-preflight", "check", "complete"},
        )
        parsed = build_parser().parse_args(["build-cases", "--project-root", "/tmp/pixsembly"])
        self.assertEqual(parsed.command, "build-cases")

    def test_build_cases_command_dispatches_and_writes_cases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = valid_pages()
            pages_path = root / ".pixsembly/scope/pages.json"
            criteria_path = root / ".pixsembly/verification/criteria.json"
            pages_path.parent.mkdir(parents=True)
            criteria_path.parent.mkdir(parents=True)
            pages_path.write_text(json.dumps(pages), encoding="utf-8")
            criteria_path.write_text(
                json.dumps({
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
                }),
                encoding="utf-8",
            )

            self.assertEqual(main(["build-cases", "--project-root", str(root)]), 0)
            cases = json.loads((root / ".pixsembly/verification/cases.json").read_text(encoding="utf-8"))
            self.assertTrue(cases["cases"])
            self.assertEqual(cases["project_id"], "project-1")


if __name__ == "__main__":
    unittest.main()
