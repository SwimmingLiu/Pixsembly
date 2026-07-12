from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "generating-ui-mockups" / "scripts" / "generate_image.py"


def load_module():
    spec = importlib.util.spec_from_file_location("mockup_generate_image", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load canonical mockup generator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MockupGenerationTests(unittest.TestCase):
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
