import tempfile
import unittest
import io
import hashlib
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from skills.pixsembly.scripts.pixsembly.image_tool import ImageServiceResponse, ImageTool, ImageToolError, ImageToolRequest


class ImageToolTests(unittest.TestCase):
    @staticmethod
    def _png() -> bytes:
        stream = io.BytesIO()
        Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(stream, format="PNG")
        return stream.getvalue()

    def test_generation_records_call_and_does_not_accept_secret_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "hero.png"

            def runner(request: ImageToolRequest) -> bytes:
                self.assertNotIn("api_key", request.__dict__)
                return self._png()

            tool = ImageTool(runner=runner, output_root=Path(directory))
            result = tool.generate(ImageToolRequest(prompt="A blue mark", output_path=output, action_id="action-1"))

            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["call_count"], 1)
            self.assertTrue(output.read_bytes().startswith(b"\x89PNG"))
            self.assertNotIn("secret", result)

            with self.assertRaises(ImageToolError):
                tool.generate(ImageToolRequest(prompt="OPENAI_API_KEY=bad", output_path=output, action_id="action-2"))

    def test_failed_retry_uses_a_new_action_id(self) -> None:
        calls = 0

        def runner(request: ImageToolRequest) -> bytes:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("provider unavailable")
            return self._png()

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "hero.png"
            tool = ImageTool(runner=runner, output_root=Path(directory))
            result = tool.generate(ImageToolRequest(prompt="A mark", output_path=output, action_id="action-1"), retries=1)

            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["attempts"], 2)
            self.assertNotEqual(result["attempt_action_ids"][0], result["attempt_action_ids"][1])

    def test_provider_error_is_redacted_in_the_record(self) -> None:
        def runner(request: ImageToolRequest) -> bytes:
            raise RuntimeError("OPENAI_API_KEY=sk-test-secret")

        with tempfile.TemporaryDirectory() as directory:
            result = ImageTool(runner=runner, output_root=Path(directory)).generate(
                ImageToolRequest(prompt="A mark", output_path=Path(directory) / "hero.png")
            )
            self.assertEqual(result["status"], "failed")
            self.assertNotIn("sk-test-secret", str(result))

    def test_replacement_after_publication_is_reported_as_failure(self) -> None:
        replacement = io.BytesIO()
        Image.new("RGBA", (1, 1), (255, 0, 0, 255)).save(replacement, format="PNG")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "hero.png"

            import skills.pixsembly.scripts.pixsembly.image_tool as image_tool_module

            original_link = image_tool_module.os.link

            def link_then_replace(source: Path, destination: Path, *args, **kwargs):
                result = original_link(source, destination, *args, **kwargs)
                replacement_path = output.with_name("replacement.png")
                replacement_path.write_bytes(replacement.getvalue())
                image_tool_module.os.replace(replacement_path, output)
                return result

            with patch.object(image_tool_module.os, "link", side_effect=link_then_replace):
                result = ImageTool(runner=lambda _request: self._png(), output_root=root).generate(
                    ImageToolRequest(prompt="A mark", output_path=output)
                )

            self.assertEqual(result["status"], "failed")
            self.assertTrue(any("replaced" in error or "changed" in error for error in result["errors"]))

    def test_invalid_production_receipt_does_not_publish_provider_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "hero.png"
            tool = ImageTool(
                runner=lambda _request: self._png(),
                output_root=Path(directory),
                production=True,
                service_receipt={"source": "pixsembly-image-service"},
            )

            result = tool.generate(ImageToolRequest(prompt="A mark", output_path=output, action_id="action-1"))

            self.assertEqual(result["status"], "failed")
            self.assertFalse(output.exists())

    def test_production_without_an_external_service_is_runtime_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "hero.png"
            result = ImageTool(production=True, output_root=Path(directory)).generate(
                ImageToolRequest(prompt="A mark", output_path=output, action_id="action-1")
            )

            self.assertEqual(result["status"], "runtime_unavailable")
            self.assertFalse(output.exists())

    def test_service_client_is_the_production_provider_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "hero.png"
            request = ImageToolRequest(prompt="A mark", output_path=output, action_id="action-1")

            def service(_request: ImageToolRequest) -> ImageServiceResponse:
                data = self._png()
                prompt_sha256 = "sha256:" + hashlib.sha256(request.prompt.encode("utf-8")).hexdigest()
                return ImageServiceResponse(
                    data=data,
                    receipt={
                        "schema_version": "2.0",
                        "kind": "image_service_receipt",
                        "source": "injected-image-provider",
                        "test_only": True,
                        "request_id": request.action_id,
                        "action_id": request.action_id,
                        "prompt_sha256": prompt_sha256,
                        "model": request.model,
                        "status": "passed",
                        "output_path": str(request.output_path),
                        "output_sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
                        "width": 1,
                        "height": 1,
                        "format": "png",
                        "has_alpha": True,
                        "created_at": "2026-08-17T00:00:00+00:00",
                    },
                )

            result = ImageTool(service_client=service, output_root=Path(directory)).generate(request)

            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["service_receipt"]["source"], "injected-image-provider")


if __name__ == "__main__":
    unittest.main()
