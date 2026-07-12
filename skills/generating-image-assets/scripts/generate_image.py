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
generate_image = _PROVIDERS.generate_image


def generate_raw(*, prompt: str, reference_path: Path, model: str, provider: str,
                 api_key: str = "", base_url: str = "") -> tuple[bytes, str, str, str]:
    result = generate_image(prompt=prompt, reference_path=reference_path, model=model,
                            provider=provider, api_key=api_key, base_url=base_url)
    return result.image_bytes, result.mime_type, result.provider, result.model
