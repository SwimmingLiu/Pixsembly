from __future__ import annotations

import unittest
import sys
from pathlib import Path
from unittest.mock import patch

SKILL_SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "generating-ui-mockups" / "scripts"
sys.path.insert(0, str(SKILL_SCRIPTS))

from image_providers import (  # noqa: E402
    ASPECT_RATIO_SIZES,
    ImageGenerationRequest,
    right_code_generations_url,
    resolve_model,
)


class ImageProviderResolutionTests(unittest.TestCase):
    def test_asset_generator_defaults_to_one_provider_attempt(self) -> None:
        path = Path(__file__).resolve().parents[1] / "skills/generating-image-assets/scripts/generate_assets.py"
        spec = __import__("importlib.util").util.spec_from_file_location("single_call_asset_generator", path)
        module = __import__("importlib.util").util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module; spec.loader.exec_module(module)
        args = module.build_parser().parse_args(["generate-assets", "--project-root", "."])
        self.assertEqual(args.max_attempts, 1)

    def test_resolves_gpt_image_2_alias_to_zenmux_openai_provider(self) -> None:
        with patch.dict("os.environ", {"OPENAI_SUB_BASE_URL": "", "OPENAI_SUB_KEY": ""}, clear=False):
            resolved = resolve_model("gpt-image-2", provider_hint="")

        self.assertEqual(resolved.provider_id, "zenmux-openai")
        self.assertEqual(resolved.model, "openai/gpt-image-2")
        self.assertEqual(resolved.display_model, "gpt-image-2")
        self.assertEqual(resolved.call_style, "generate_images")

    def test_resolves_nano_banana_v2_alias_to_gemini_image_model(self) -> None:
        resolved = resolve_model("nano-banana-v2", provider_hint="")

        self.assertEqual(resolved.provider_id, "zenmux-gemini")
        self.assertEqual(resolved.model, "gemini-3.1-flash-image")
        self.assertEqual(resolved.display_model, "nano-banana-v2")
        self.assertEqual(resolved.call_style, "generate_content")

    def test_unregistered_future_provider_hints_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown provider 'future-provider'"):
            resolve_model("future-image-model", provider_hint="future-provider")

        with self.assertRaisesRegex(ValueError, "Unknown provider 'another-provider'"):
            resolve_model("another-image-model", provider_hint="another-provider")

    def test_zenmux_provider_hint_keeps_openai_model_on_openai_route(self) -> None:
        resolved = resolve_model("gpt-image-2", provider_hint="zenmux")

        self.assertEqual(resolved.provider_id, "zenmux-openai")
        self.assertEqual(resolved.model, "openai/gpt-image-2")
        self.assertEqual(resolved.call_style, "generate_images")

    def test_right_code_provider_uses_native_gpt_image_model_name(self) -> None:
        resolved = resolve_model("gpt-image-2", provider_hint="right-code")

        self.assertEqual(resolved.provider_id, "right-code")
        self.assertEqual(resolved.model, "gpt-image-2")
        self.assertEqual(resolved.call_style, "right_code_images")

    def test_openai_sub_env_routes_gpt_image_to_right_code_draw_protocol(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "OPENAI_SUB_BASE_URL": "https://example.test/draw",
                "OPENAI_SUB_KEY": "sk-test",
            },
            clear=False,
        ):
            resolved = resolve_model("gpt-image-2", provider_hint="")

        self.assertEqual(resolved.provider_id, "right-code")
        self.assertEqual(resolved.model, "gpt-image-2")
        self.assertEqual(resolved.call_style, "right_code_images")

    def test_provider_errors_redact_configured_secrets(self) -> None:
        from image_providers import redact_secrets

        secret = "super-secret-provider-token"
        message = redact_secrets(
            f"request failed for key={secret} at https://example.test?token={secret}",
            [secret],
        )

        self.assertNotIn(secret, message)
        self.assertEqual(message.count("******"), 2)

    def test_right_code_generations_url_appends_openai_image_endpoint(self) -> None:
        self.assertEqual(
            right_code_generations_url("https://example.test/draw"),
            "https://example.test/draw/v1/images/generations",
        )

    def test_conflicting_provider_hint_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "belongs to"):
            resolve_model("nano-banana-v2", provider_hint="openai")

    def test_request_exposes_output_size_for_openai_style_providers(self) -> None:
        request = ImageGenerationRequest(
            prompt="Draw a compact dashboard.",
            refs=[],
            image_type="wide",
            aspect_ratio="16:9",
            output_path=None,
        )

        self.assertEqual(request.output_size, ASPECT_RATIO_SIZES["wide"])

    def test_request_output_size_can_be_overridden_for_low_cost_smoke_tests(self) -> None:
        request = ImageGenerationRequest(
            prompt="Draw a compact dashboard.",
            refs=[],
            image_type="wide",
            aspect_ratio="16:9",
            output_path=None,
            size_override="1024x1024",
        )

        self.assertEqual(request.output_size, "1024x1024")


if __name__ == "__main__":
    unittest.main()
