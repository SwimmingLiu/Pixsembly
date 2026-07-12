#!/usr/bin/env python3
"""Self-contained image provider adapter for raw Pixsembly assets."""
from __future__ import annotations

import base64
import json
import os
import urllib.request
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProviderResult:
    image_bytes: bytes
    mime_type: str
    provider: str
    model: str


def _data_url(path: Path) -> str:
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def generate_image(*, prompt: str, reference_path: Path, model: str, provider: str,
                   api_key: str = "", base_url: str = "", timeout: int = 120) -> ProviderResult:
    """Call an OpenAI-compatible images endpoint without importing sibling skills."""
    provider_id = provider or "openai"
    key = api_key or os.getenv("OPENAI_API_KEY", "") or os.getenv("OPENAI_SUB_KEY", "")
    endpoint = (base_url or os.getenv("OPENAI_BASE_URL", "") or os.getenv("OPENAI_SUB_BASE_URL", "")).rstrip("/")
    if not key:
        raise RuntimeError("image provider API key is not configured")
    if not endpoint:
        endpoint = "https://api.openai.com/v1"
    body = json.dumps({"model": model, "prompt": prompt, "image": _data_url(reference_path), "response_format": "b64_json"}).encode()
    request = urllib.request.Request(endpoint + "/images/generations", data=body,
                                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read())
    encoded = payload["data"][0]["b64_json"]
    return ProviderResult(base64.b64decode(encoded), "image/png", provider_id, model)
