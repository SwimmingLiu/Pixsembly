import json
import re
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.build_skill_bundle import (
    BundleError,
    build_public_skill_bundles,
    build_skill_bundle,
    verify_bundle,
    verify_public_skill_bundles,
)


class InstallationTests(unittest.TestCase):
    def test_two_public_skills_build_and_verify_outside_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "release"
            manifest = build_public_skill_bundles(
                {
                    "pixsembly": Path("skills/pixsembly"),
                    "pixsembly-cut": Path(".codex/skills/pixsembly-cut"),
                },
                destination,
            )
            self.assertEqual(manifest["public_skills"], ["pixsembly", "pixsembly-cut"])
            self.assertTrue(verify_public_skill_bundles(destination))
            self.assertTrue((destination / "pixsembly/manifest.json").is_file())
            self.assertTrue((destination / "pixsembly-cut/manifest.json").is_file())
            for skill_name in manifest["public_skills"]:
                skill_root = destination / skill_name
                self.assertFalse(any(path.is_symlink() for path in skill_root.rglob("*")))
                self.assertFalse(any(path.suffix in {".pyc", ".pyo"} for path in skill_root.rglob("*")))
            self.assertTrue((destination / "pixsembly/bin/pixsembly").is_file())
            self.assertTrue(os.access(destination / "pixsembly/bin/pixsembly", os.X_OK))
            self.assertTrue((destination / "pixsembly/runner/Dockerfile").is_file())
            self.assertTrue((destination / "pixsembly/runner/.dockerignore").is_file())

    def test_public_release_rejects_extra_skill_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "release"
            build_public_skill_bundles(
                {
                    "pixsembly": Path("skills/pixsembly"),
                    "pixsembly-cut": Path(".codex/skills/pixsembly-cut"),
                },
                destination,
            )
            (destination / "unexpected").mkdir()
            with self.assertRaisesRegex(BundleError, "unexpected public Skill"):
                verify_public_skill_bundles(destination)

    def test_public_release_rejects_hidden_extra_skill_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "release"
            build_public_skill_bundles(
                {
                    "pixsembly": Path("skills/pixsembly"),
                    "pixsembly-cut": Path(".codex/skills/pixsembly-cut"),
                },
                destination,
            )
            (destination / ".extra").mkdir()
            with self.assertRaisesRegex(BundleError, "unexpected public Skill"):
                verify_public_skill_bundles(destination)

    def test_public_skills_run_from_the_installed_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "release"
            build_public_skill_bundles(
                {
                    "pixsembly": Path("skills/pixsembly"),
                    "pixsembly-cut": Path(".codex/skills/pixsembly-cut"),
                },
                destination,
            )
            environment = {
                **os.environ,
                "PATH": f"{destination / 'pixsembly/bin'}{os.pathsep}{destination / 'pixsembly-cut/bin'}{os.pathsep}{os.environ.get('PATH', '')}",
            }
            pixsembly = subprocess.run(
                ["pixsembly", "--help"],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
            )
            self.assertEqual(pixsembly.returncode, 0, pixsembly.stderr)
            cut = subprocess.run(
                ["pixsembly-cut", "--help"],
                cwd=directory,
                env={**environment, "PYTHONPATH": str(destination / "pixsembly-cut/scripts")},
                capture_output=True,
                text=True,
            )
            self.assertEqual(cut.returncode, 0, cut.stderr)
            runner = subprocess.run(
                ["node", "--check", str(destination / "pixsembly/runner/webgl-runner.mjs")],
                cwd=directory,
                capture_output=True,
                text=True,
            )
            self.assertEqual(runner.returncode, 0, runner.stderr)
            preflight = subprocess.run(
                ["pixsembly", "runtime-preflight", "--project-root", directory],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
            )
            self.assertEqual(preflight.returncode, 0, preflight.stderr)
            self.assertIn('"status": "runtime_unavailable"', preflight.stdout)
            self.assertFalse(any(path.suffix in {".pyc", ".pyo"} for path in (destination / "pixsembly").rglob("*")))
            self.assertFalse(any(path.name == "__pycache__" for path in (destination / "pixsembly").rglob("*")))
            self.assertFalse(any(path.suffix in {".pyc", ".pyo"} for path in (destination / "pixsembly-cut").rglob("*")))
            self.assertFalse(any(path.name == "__pycache__" for path in (destination / "pixsembly-cut").rglob("*")))
            cut_skill = destination / "pixsembly-cut"
            self.assertTrue((cut_skill / "requirements.txt").is_file())
            cut_skill_text = (cut_skill / "SKILL.md").read_text(encoding="utf-8")
            for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", cut_skill_text):
                if target.startswith(("http://", "https://", "#")):
                    continue
                linked_path = (cut_skill / "SKILL.md").parent.joinpath(target.split("#", 1)[0]).resolve()
                self.assertTrue(linked_path.is_file(), f"installed pixsembly-cut has a broken local link: {target}")

    def test_each_public_skill_manifest_detects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "release"
            build_public_skill_bundles(
                {"pixsembly": Path("skills/pixsembly"), "pixsembly-cut": Path(".codex/skills/pixsembly-cut")},
                destination,
            )
            target = destination / "pixsembly-cut/SKILL.md"
            target.write_text(target.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
            with self.assertRaisesRegex(BundleError, "changed"):
                verify_public_skill_bundles(destination)

    def test_failed_release_does_not_leave_a_partial_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bad_cut = root / "bad-cut"
            (bad_cut / "scripts").mkdir(parents=True)
            (bad_cut / "SKILL.md").write_text("# bad", encoding="utf-8")
            destination = root / "release"
            with self.assertRaisesRegex(BundleError, "requirements"):
                build_public_skill_bundles(
                    {"pixsembly": Path("skills/pixsembly"), "pixsembly-cut": bad_cut},
                    destination,
                )
            self.assertFalse(destination.exists())

    def test_installed_skills_run_their_minimum_workflows_outside_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "release"
            build_public_skill_bundles(
                {"pixsembly": Path("skills/pixsembly"), "pixsembly-cut": Path(".codex/skills/pixsembly-cut")},
                destination,
            )
            project = root / "pixsembly-project"
            project.mkdir()
            product = project / "product.md"
            product.write_text("product", encoding="utf-8")
            descriptor = project / "project-input.json"
            descriptor.write_text(json.dumps({"project_id": "project-1", "inputs": [{"path": str(product), "kind": "product_material"}]}), encoding="utf-8")
            environment = {
                **os.environ,
                "PATH": f"{destination / 'pixsembly/bin'}{os.pathsep}{destination / 'pixsembly-cut/bin'}{os.pathsep}{os.environ.get('PATH', '')}",
            }
            init_result = subprocess.run(
                ["pixsembly", "init", "--project-root", str(project), "--project-file", str(descriptor)],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
            )
            self.assertEqual(init_result.returncode, 0, init_result.stderr)
            pages = project / ".pixsembly/scope/pages.json"
            criteria = project / ".pixsembly/verification/criteria.json"
            acceptance = project / ".pixsembly/verification/acceptance.json"
            pages.write_text(json.dumps({"schema_version": "2.0", "project_id": "project-1", "revision": 1, "target_viewports": ["desktop"], "pages": [{"id": "home", "requirement_id": "req.page.home", "name": "Home", "route": "/", "entry": {"url": "/", "steps": []}, "required": True, "viewports": ["desktop"], "states": [], "interactions": [], "motion": []}]}), encoding="utf-8")
            criteria.write_text(json.dumps({"schema_version": "2.0", "project_id": "project-1", "revision": 1, "browsers": ["chromium"], "viewports": ["desktop"], "fixtures": ["fixed"], "requirements": ["req.page.home"]}), encoding="utf-8")
            acceptance.write_text(json.dumps({"schema_version": "1.0", "project_id": "project-1", "revision": 1, "records": [{"requirement_id": "req.page.home", "requirement_type": "page", "required": True, "source_location": "pages.home", "expected_check_kinds": ["route", "responsive", "accessibility", "visual"], "route": "/", "fixture_id": "fixed", "steps": ["open page"], "locator": "main", "visible": ["Home"], "focus": "main", "url": "/", "data_changes": [], "browser_id": "chromium", "viewport_id": "desktop", "design_reference": "none"}]}), encoding="utf-8")
            cases_result = subprocess.run(
                ["pixsembly", "build-cases", "--project-root", str(project)],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
            )
            self.assertEqual(cases_result.returncode, 0, cases_result.stderr)
            cut_project = root / "cut-project"
            cut_project.mkdir()
            source = cut_project / "home.png"
            from PIL import Image

            Image.new("RGBA", (8, 8), (255, 0, 255, 255)).save(source)
            candidates = cut_project / "candidates.json"
            candidates.write_text(
                json.dumps(
                    {
                        "screen_id": "home",
                        "assets": [
                            {
                                "id": "home-logo",
                                "label": "Logo",
                                "category": "logo",
                                "source_bbox": {"x": 1, "y": 1, "width": 4, "height": 4},
                                "rationale": "Preserve the confirmed logo asset.",
                                "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#000000"},
                                "subject": "A small logo mark.",
                                "entity_id": "home-logo",
                                "states": [{"state_id": "idle", "frame_size": {"width": 4, "height": 4}}],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            cut_environment = {**environment, "PYTHONPATH": str(destination / "pixsembly-cut/scripts")}
            for command in (
                ["init", "--project-root", str(cut_project), "--project-name", "demo", "--screen", f"home={source}"],
                ["import-candidates", "--project-root", str(cut_project), "--candidates", str(candidates)],
                ["review", "--project-root", str(cut_project), "--confirm", "home-logo"],
                ["crop-refs", "--project-root", str(cut_project)],
                ["write-prompts", "--project-root", str(cut_project)],
                ["generate", "--project-root", str(cut_project), "--dry-run"],
            ):
                result = subprocess.run(["pixsembly-cut", *command], cwd=directory, env=cut_environment, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((cut_project / ".pixsembly/assets/assets-plan.json").is_file())
            self.assertTrue((cut_project / ".pixsembly/assets/reports/assets-summary.md").is_file())

    def test_bundle_is_self_contained_and_exposes_one_public_skill(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "install"
            manifest = build_skill_bundle(Path("skills/pixsembly"), destination)
            self.assertEqual(manifest["public_skills"], ["pixsembly"])
            self.assertTrue(verify_bundle(destination))
            self.assertTrue((destination / "pixsembly/SKILL.md").is_file())
            self.assertTrue((destination / "pixsembly/manifest.json").is_file())
            installed_files = [path for path in (destination / "pixsembly").rglob("*") if path.is_file()]
            self.assertFalse(any(path.suffix in {".pyc", ".pyo"} for path in installed_files))
            self.assertFalse(any(path.name == "__pycache__" for path in (destination / "pixsembly").rglob("*")))

            skill_path = destination / "pixsembly/SKILL.md"
            skill_text = skill_path.read_text(encoding="utf-8")
            for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", skill_text):
                if target.startswith(("http://", "https://", "#")):
                    continue
                linked_path = (skill_path.parent / target.split("#", 1)[0]).resolve()
                self.assertTrue(
                    linked_path.is_file(),
                    f"installed Skill has a broken local link: {target}",
                )

    def test_manifest_detects_a_changed_installed_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "install"
            build_skill_bundle(Path("skills/pixsembly"), destination)
            target = destination / "pixsembly/SKILL.md"
            target.write_text(target.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
            with self.assertRaisesRegex(BundleError, "changed"):
                verify_bundle(destination)

    def test_manifest_detects_a_changed_executable_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "install"
            build_skill_bundle(Path("skills/pixsembly"), destination)
            target = destination / "pixsembly/bin/pixsembly"
            target.chmod(0o644)
            with self.assertRaisesRegex(BundleError, "changed"):
                verify_bundle(destination)


if __name__ == "__main__":
    unittest.main()
