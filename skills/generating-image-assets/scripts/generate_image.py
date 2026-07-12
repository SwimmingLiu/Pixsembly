#!/usr/bin/env python3
"""Narrow raw-image facade used by the asset batch generator."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_PROVIDER_PATH = Path(__file__).with_name("image_providers.py")
_SPEC = importlib.util.spec_from_file_location("pixsembly_asset_image_providers", _PROVIDER_PATH)
_PROVIDERS = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
sys.modules[_SPEC.name] = _PROVIDERS
_SPEC.loader.exec_module(_PROVIDERS)
def generate_raw(*, prompt: str, reference_path: Path, model: str, provider: str,
                 api_key: str = "", base_url: str = "") -> tuple[bytes, str, str, str]:
    resolved = _PROVIDERS.resolve_model(model, provider_hint=provider)
    key = api_key or _PROVIDERS.resolve_api_key(resolved.provider_id)
    if not key:
        raise RuntimeError(_PROVIDERS.api_key_error(resolved.provider_id))
    endpoint = _PROVIDERS.resolve_base_url(resolved.provider_id, base_url)
    request = _PROVIDERS.ImageGenerationRequest(
        prompt=prompt, refs=[reference_path.resolve()], image_type="square",
        aspect_ratio=_PROVIDERS.ASPECT_RATIOS["square"], output_path=None,
    )
    try:
        adapter = _PROVIDERS.create_provider(provider_id=resolved.provider_id, api_key=key,
            base_url=endpoint, timeout_seconds=300 if resolved.call_style == "generate_images" else 120)
        result = adapter.generate(request, resolved)
    except Exception as exc:
        raise RuntimeError(_PROVIDERS.redact_secrets(str(exc), [key, endpoint])) from None
    return result.image_bytes, result.mime_type, resolved.provider_id, resolved.display_model
