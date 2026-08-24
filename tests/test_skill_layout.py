import argparse
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly import build_parser


ROOT = Path(__file__).resolve().parents[1]


class SkillLayoutTests(unittest.TestCase):
    def test_only_pixsembly_is_public_and_has_skill_file(self) -> None:
        skill_dirs = sorted(
            path for path in (ROOT / "skills").iterdir() if path.is_dir() and path.name != "__pycache__"
        )
        self.assertEqual([path.name for path in skill_dirs], ["pixsembly"])
        skill_file = ROOT / "skills" / "pixsembly" / "SKILL.md"
        self.assertTrue(skill_file.is_file())
        self.assertIn("name: pixsembly", skill_file.read_text(encoding="utf-8"))

    def test_cli_exposes_the_documented_commands(self) -> None:
        parser = build_parser()
        command_arguments = {
            "init": ["--project-file", "/tmp/project.json"],
            "next": [],
            "claim": ["--action-id", "project:action"],
            "execute": ["--execution-id", "exec-1"],
            "record": ["--execution-id", "exec-1", "--result", "/tmp/result.json"],
            "confirm": ["--action-id", "project:action", "--event", "/tmp/event.json"],
            "reject": ["--action-id", "project:action", "--event", "/tmp/event.json"],
            "status": [],
            "recover": [],
        }
        for command, extra in command_arguments.items():
            parsed = parser.parse_args([command, "--project-root", "/tmp/project", *extra])
            self.assertEqual(parsed.command, command)

    def test_cli_does_not_accept_actor_identity_argument(self) -> None:
        parser = build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(
                [
                    "confirm",
                    "--project-root",
                    "/tmp/project",
                    "--action-id",
                    "project:action",
                    "--event",
                    "/tmp/event.json",
                    "--actor",
                    "user",
                ]
            )


if __name__ == "__main__":
    unittest.main()
