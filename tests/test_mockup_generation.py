from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "generating-ui-mockups" / "scripts" / "generate_image.py"


def load_module():
    script_directory = str(SCRIPT.parent)
    if script_directory not in sys.path:
        sys.path.insert(0, script_directory)
    spec = importlib.util.spec_from_file_location("mockup_generate_image", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load canonical mockup generator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MockupGenerationTests(unittest.TestCase):
    def test_cli_stderr_never_contains_unredacted_exception_cause(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prompts = root / ".pixsembly/design/prompts"
            prompts.mkdir(parents=True)
            (prompts / "dashboard.md").write_text("dashboard", encoding="utf-8")
            secret = "sentinel-secret-key"
            base_url = "sentinel-secret-url"
            env = os.environ.copy()
            env.update({
                "OPENAI_SUB_KEY": secret,
                "OPENAI_SUB_BASE_URL": base_url,
                "OPENAI_SUB_IMAGE_MODEL": "gpt-image-2",
            })
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "generate-set", "--project-root", str(root), "--screen", "dashboard", "--revision", "1"],
                text=True,
                capture_output=True,
                env=env,
                check=False,
            )

        self.assertNotEqual(completed.returncode, 0)
        self.assertNotIn(secret, completed.stderr)
        self.assertNotIn(base_url, completed.stderr)
        self.assertNotIn("Traceback", completed.stderr)
        self.assertIn("******", completed.stderr)

    def test_generate_set_runs_screens_serially_and_carries_previous_output_as_reference(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prompts = root / ".pixsembly/design/prompts"
            prompts.mkdir(parents=True)
            (prompts / "dashboard.md").write_text("dashboard prompt", encoding="utf-8")
            (prompts / "settings.md").write_text("settings prompt", encoding="utf-8")
            calls = []

            def fake_generate(**kwargs):
                calls.append(kwargs)
                kwargs["output_path"].parent.mkdir(parents=True, exist_ok=True)
                kwargs["output_path"].write_bytes(b"png")
                metadata = kwargs["output_path"].with_suffix(".png.json")
                metadata.write_text(json.dumps({"provider": "fake", "model": "fake-model"}), encoding="utf-8")
                return kwargs["output_path"], metadata

            with patch.object(module, "generate_one", side_effect=fake_generate):
                records = module.generate_set(
                    project_root=root,
                    screen_ids=["dashboard", "settings"],
                    revision=1,
                    references=[],
                    model="gpt-image-2",
                    provider_hint="",
                )

        self.assertEqual([call["screen_id"] for call in calls], ["dashboard", "settings"])
        self.assertEqual(calls[0]["references"], [])
        self.assertEqual(calls[1]["references"], [calls[0]["output_path"]])
        self.assertEqual([record["screen_id"] for record in records], ["dashboard", "settings"])

    def test_generate_set_persists_metadata_and_manifest_output_records(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prompts = root / ".pixsembly/design/prompts"
            prompts.mkdir(parents=True)
            (prompts / "dashboard.md").write_text("dashboard prompt", encoding="utf-8")

            def fake_generate(**kwargs):
                kwargs["output_path"].parent.mkdir(parents=True, exist_ok=True)
                kwargs["output_path"].write_bytes(b"png")
                metadata = kwargs["output_path"].with_suffix(".png.json")
                metadata.write_text(
                    json.dumps({"provider": "right-code", "model": "gpt-image-2", "output_path": str(kwargs["output_path"])}),
                    encoding="utf-8",
                )
                return kwargs["output_path"], metadata

            with patch.object(module, "generate_one", side_effect=fake_generate):
                module.generate_set(root, ["dashboard"], 3, [], "gpt-image-2", "")

            output = root / ".pixsembly/design/mockups/dashboard/3.png"
            metadata = output.with_suffix(".png.json")
            manifest = json.loads((root / ".pixsembly/design/manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(output.exists())
            self.assertTrue(metadata.exists())
            self.assertEqual(manifest["status"], "awaiting_approval")
            self.assertEqual(manifest["created_by"], "generating-ui-mockups")
            paths = [record["path"] for record in manifest["outputs"]]
            self.assertIn("design/mockups/dashboard/3.png", paths)
            self.assertIn("design/mockups/dashboard/3.png.json", paths)

    def test_existing_later_revision_output_aborts_before_any_provider_call_or_partial_write(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prompts = root / ".pixsembly/design/prompts"
            prompts.mkdir(parents=True)
            for screen in ("dashboard", "settings"):
                (prompts / f"{screen}.md").write_text(screen, encoding="utf-8")
            conflict = root / ".pixsembly/design/mockups/settings/2.png.json"
            conflict.parent.mkdir(parents=True)
            conflict.write_text("existing audit record", encoding="utf-8")

            with patch.object(module, "generate_one") as generate:
                with self.assertRaisesRegex(FileExistsError, "refusing to overwrite"):
                    module.generate_set(root, ["dashboard", "settings"], 2, [], "gpt-image-2", "")

            generate.assert_not_called()
            self.assertFalse((root / ".pixsembly/design/mockups/dashboard/2.png").exists())
            self.assertEqual(conflict.read_text(encoding="utf-8"), "existing audit record")
            self.assertFalse((root / ".pixsembly/design/manifest.json").exists())

    def test_manifest_output_conflict_aborts_before_provider_call(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prompts = root / ".pixsembly/design/prompts"
            prompts.mkdir(parents=True)
            (prompts / "dashboard.md").write_text("dashboard", encoding="utf-8")
            manifest = root / ".pixsembly/design/manifest.json"
            manifest.write_text(json.dumps({"outputs": [{"path": "design/mockups/dashboard/4.png"}]}), encoding="utf-8")

            with patch.object(module, "generate_one") as generate:
                with self.assertRaisesRegex(FileExistsError, "manifest already records"):
                    module.generate_set(root, ["dashboard"], 4, [], "gpt-image-2", "")

            generate.assert_not_called()
            self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["outputs"][0]["path"], "design/mockups/dashboard/4.png")

    def test_unsafe_or_duplicate_screen_ids_are_rejected_before_path_resolution(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(module, "generate_one") as generate:
                for screen_ids, pattern in [(["../escape"], "unsafe screen id"), (["dashboard", "dashboard"], "duplicate screen id")]:
                    with self.subTest(screen_ids=screen_ids):
                        with self.assertRaisesRegex(ValueError, pattern):
                            module.generate_set(root, screen_ids, 1, [], "gpt-image-2", "")
            generate.assert_not_called()

    def test_generate_set_loads_project_env_before_selecting_provider_defaults(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = "project-only-secret"
            base_url = "https://project.example/draw"
            (root / ".env.local").write_text(
                f"OPENAI_SUB_KEY={secret}\nOPENAI_SUB_BASE_URL={base_url}\nOPENAI_SUB_IMAGE_MODEL=gpt-image-2\n",
                encoding="utf-8",
            )
            clean_env = {key: value for key, value in os.environ.items() if not key.startswith("OPENAI_SUB_") and key not in {"DRAW_MODEL", "DRAW_PROVIDER"}}
            stdout = io.StringIO()
            with patch.dict(os.environ, clean_env, clear=True), patch.object(module, "generate_set", return_value=[]) as generate:
                with patch.object(sys, "stdout", stdout):
                    module._generate_set_cli(["--project-root", str(root), "--screen", "dashboard", "--revision", "1"])

            self.assertEqual(generate.call_args.args[4], "gpt-image-2")
            self.assertEqual(generate.call_args.args[5], "right-code")
            self.assertNotIn(secret, stdout.getvalue())
            self.assertNotIn(base_url, stdout.getvalue())

    def test_generate_one_redacts_secret_from_provider_exception(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prompt = root / "prompt.md"
            prompt.write_text("screen", encoding="utf-8")
            secret = "never-print-this-secret"

            with patch.object(module, "resolve_api_key", return_value=secret), patch.object(
                module, "create_provider", side_effect=RuntimeError(f"provider rejected {secret}")
            ):
                with self.assertRaises(RuntimeError) as caught:
                    module.generate_one(
                        screen_id="dashboard",
                        prompt_path=prompt,
                        output_path=root / "out.png",
                        references=[],
                        model="gpt-image-2",
                        provider_hint="right-code",
                    )

        self.assertNotIn(secret, str(caught.exception))
        self.assertIn("******", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
