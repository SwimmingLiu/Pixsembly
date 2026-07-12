from __future__ import annotations

import base64
import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

DEFAULT_MIME = "image/png"
DEFAULT_ZENMUX_BASE_URL = "https://zenmux.ai/api/vertex-ai"

ASPECT_RATIOS = {
    "ultrawide": "21:9",
    "wide": "16:9",
    "square": "1:1",
    "portrait": "3:4",
    "classic": "4:3",
}

# OpenAI-style image APIs use pixel sizes rather than aspect-ratio labels.
ASPECT_RATIO_SIZES = {
    "ultrawide": "2016x864",
    "wide": "2048x1152",
    "square": "2048x2048",
    "portrait": "1536x2048",
    "classic": "1536x1152",
}


def redact_secrets(message: str, secrets: Iterable[str]) -> str:
    """Replace configured secret values before an error crosses the CLI boundary."""
    redacted = message
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "******")
    return redacted


@dataclass(frozen=True)
class ProviderSpec:
    provider_id: str
    display_name: str
    api_key_names: tuple[str, ...]
    base_url_env: str
    default_base_url: str
    default_call_style: str
    implemented: bool = True


@dataclass(frozen=True)
class ResolvedModel:
    provider_id: str
    model: str
    display_model: str
    call_style: str


@dataclass(frozen=True)
class ImageGenerationRequest:
    prompt: str
    refs: list[Path]
    image_type: str
    aspect_ratio: str
    output_path: Path | None
    size_override: str = ""

    @property
    def output_size(self) -> str:
        if self.size_override:
            return self.size_override
        return ASPECT_RATIO_SIZES[self.image_type]


@dataclass(frozen=True)
class ImageGenerationResult:
    image_bytes: bytes
    mime_type: str = DEFAULT_MIME
    response_text: str = ""


PROVIDER_SPECS: dict[str, ProviderSpec] = {
    "zenmux-openai": ProviderSpec(
        provider_id="zenmux-openai",
        display_name="ZenMux OpenAI image models",
        api_key_names=("ZENMUX_API_KEY",),
        base_url_env="ZENMUX_VERTEX_BASE_URL",
        default_base_url=DEFAULT_ZENMUX_BASE_URL,
        default_call_style="generate_images",
    ),
    "zenmux-gemini": ProviderSpec(
        provider_id="zenmux-gemini",
        display_name="ZenMux Gemini image models",
        api_key_names=("ZENMUX_API_KEY",),
        base_url_env="ZENMUX_VERTEX_BASE_URL",
        default_base_url=DEFAULT_ZENMUX_BASE_URL,
        default_call_style="generate_content",
    ),
    "openai": ProviderSpec(
        provider_id="openai",
        display_name="OpenAI Images API",
        api_key_names=("OPENAI_API_KEY",),
        base_url_env="OPENAI_BASE_URL",
        default_base_url="",
        default_call_style="openai_images",
    ),
    "right-code": ProviderSpec(
        provider_id="right-code",
        display_name="Right Code OpenAI Image 2 draw API",
        api_key_names=("OPENAI_SUB_KEY",),
        base_url_env="OPENAI_SUB_BASE_URL",
        default_base_url="",
        default_call_style="right_code_images",
    ),
    "gemini": ProviderSpec(
        provider_id="gemini",
        display_name="Gemini Interactions API",
        api_key_names=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        base_url_env="GEMINI_BASE_URL",
        default_base_url="",
        default_call_style="gemini_interactions",
    ),
}

PROVIDER_ALIASES = {
    "auto": "",
    "zenmux": "zenmux",
    "zenmux-openai": "zenmux-openai",
    "zenmux-gpt-image": "zenmux-openai",
    "zenmux-gemini": "zenmux-gemini",
    "openai": "openai",
    "gpt-image": "openai",
    "right-code": "right-code",
    "rightcode": "right-code",
    "openai-draw": "right-code",
    "openai-image-2": "right-code",
    "gemini": "gemini",
    "google": "gemini",
}

MODEL_ALIASES: dict[str, ResolvedModel] = {
    "gpt-image-2": ResolvedModel("zenmux-openai", "openai/gpt-image-2", "gpt-image-2", "generate_images"),
    "openai/gpt-image-2": ResolvedModel(
        "zenmux-openai", "openai/gpt-image-2", "openai/gpt-image-2", "generate_images"
    ),
    "nano-banana-v2": ResolvedModel(
        "zenmux-gemini", "gemini-3.1-flash-image", "nano-banana-v2", "generate_content"
    ),
    "nano-banana-2": ResolvedModel(
        "zenmux-gemini", "gemini-3.1-flash-image", "nano-banana-2", "generate_content"
    ),
    "gemini-3.1-flash-image": ResolvedModel(
        "zenmux-gemini", "gemini-3.1-flash-image", "gemini-3.1-flash-image", "generate_content"
    ),
    "nano-banana-pro": ResolvedModel(
        "zenmux-gemini", "gemini-3-pro-image", "nano-banana-pro", "generate_content"
    ),
    "gemini-3-pro-image": ResolvedModel(
        "zenmux-gemini", "gemini-3-pro-image", "gemini-3-pro-image", "generate_content"
    ),
    "nano-banana": ResolvedModel(
        "zenmux-gemini", "gemini-2.5-flash-image", "nano-banana", "generate_content"
    ),
    "gemini-2.5-flash-image": ResolvedModel(
        "zenmux-gemini", "gemini-2.5-flash-image", "gemini-2.5-flash-image", "generate_content"
    ),
}


def _key(value: str) -> str:
    return value.strip().lower()


def _normalize_provider(provider_hint: str, model_key: str) -> str:
    provider_key = _key(provider_hint)
    provider_id = PROVIDER_ALIASES.get(provider_key, provider_key)
    if provider_id == "zenmux":
        return "zenmux-openai" if model_key.startswith("openai/") or model_key.startswith("gpt-image") else "zenmux-gemini"
    return provider_id


def _provider_family(provider_id: str) -> str:
    if provider_id in {"zenmux-openai", "openai", "right-code"}:
        return "openai"
    if provider_id in {"zenmux-gemini", "gemini"}:
        return "gemini"
    return provider_id


def _provider_specific_model(provider_id: str, model: str, alias: ResolvedModel | None) -> tuple[str, str]:
    if alias:
        if provider_id in {"zenmux-openai", "zenmux-gemini"}:
            return alias.model, alias.call_style
        if provider_id == "openai":
            return alias.model.removeprefix("openai/"), PROVIDER_SPECS[provider_id].default_call_style
        if provider_id == "right-code":
            return alias.display_model.removeprefix("openai/"), PROVIDER_SPECS[provider_id].default_call_style
        if provider_id == "gemini":
            return alias.model, PROVIDER_SPECS[provider_id].default_call_style

    model_name = model.strip()
    call_style = PROVIDER_SPECS.get(provider_id, PROVIDER_SPECS["zenmux-gemini"]).default_call_style
    if provider_id == "zenmux-openai" and not model_name.startswith("openai/"):
        model_name = f"openai/{model_name}"
    return model_name, call_style


def resolve_model(model: str, provider_hint: str = "") -> ResolvedModel:
    model_name = model.strip()
    model_key = _key(model_name)
    alias = MODEL_ALIASES.get(model_key)

    if provider_hint.strip():
        provider_id = _normalize_provider(provider_hint, model_key)
        if provider_id not in PROVIDER_SPECS:
            known = ", ".join(sorted(PROVIDER_SPECS))
            raise ValueError(f"Unknown provider '{provider_hint}'. Known providers: {known}")
        if alias and _provider_family(provider_id) != _provider_family(alias.provider_id):
            raise ValueError(
                f"Model alias '{model_name}' belongs to {_provider_family(alias.provider_id)} "
                f"but provider '{provider_hint}' resolves to {_provider_family(provider_id)}."
            )
        provider_model, call_style = _provider_specific_model(provider_id, model_name, alias)
        return ResolvedModel(
            provider_id=provider_id,
            model=provider_model,
            display_model=alias.display_model if alias else model_name,
            call_style=call_style,
        )

    if alias:
        if (
            _provider_family(alias.provider_id) == "openai"
            and os.getenv("OPENAI_SUB_BASE_URL", "").strip()
            and os.getenv("OPENAI_SUB_KEY", "").strip()
        ):
            provider_model, call_style = _provider_specific_model("right-code", model_name, alias)
            return ResolvedModel("right-code", provider_model, alias.display_model, call_style)
        return alias
    if model_key.startswith("openai/"):
        return ResolvedModel("zenmux-openai", model_name, model_name, "generate_images")
    if model_key.startswith("gpt-image"):
        return ResolvedModel("zenmux-openai", f"openai/{model_name}", model_name, "generate_images")
    if model_key.startswith("gemini-") or "banana" in model_key:
        return ResolvedModel("zenmux-gemini", model_name, model_name, "generate_content")
    return ResolvedModel("zenmux-gemini", model_name, model_name, "generate_content")


def list_known_models() -> list[str]:
    rows = []
    seen: set[tuple[str, str, str]] = set()
    for alias, resolved in MODEL_ALIASES.items():
        item = (alias, resolved.provider_id, resolved.model)
        if item in seen:
            continue
        seen.add(item)
        rows.append(f"{alias}\t{resolved.provider_id}\t{resolved.model}")
    return rows


def _read_env_value(path: Path, key: str) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        if name.strip() != key:
            continue
        return value.strip().strip('"').strip("'")
    return ""


def _resolve_dotenv_value(key: str) -> str:
    cwd = Path.cwd().resolve()
    for directory in [cwd, *cwd.parents]:
        for filename in (".env.local", ".env"):
            found = _read_env_value(directory / filename, key)
            if found:
                return found
    return ""


def _config_value(key: str) -> str:
    return os.getenv(key, "").strip() or _resolve_dotenv_value(key)


def resolve_api_key(provider_id: str) -> str:
    spec = PROVIDER_SPECS[provider_id]
    for name in spec.api_key_names:
        found = _config_value(name)
        if found:
            return found

    if provider_id in {"zenmux-openai", "zenmux-gemini"}:
        config_path = Path.home() / ".config" / "see" / "api_key"
        try:
            return config_path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return ""
    return ""


def api_key_error(provider_id: str) -> str:
    spec = PROVIDER_SPECS[provider_id]
    keys = " or ".join(spec.api_key_names)
    if provider_id in {"zenmux-openai", "zenmux-gemini"}:
        return f"No API key found for {spec.display_name}. Set {keys}, add it to .env/.env.local, or write it to ~/.config/see/api_key."
    return f"No API key found for {spec.display_name}. Set {keys} or add it to .env/.env.local."


def resolve_base_url(provider_id: str, override: str = "") -> str:
    if override:
        return override
    spec = PROVIDER_SPECS[provider_id]
    if spec.base_url_env:
        found = _config_value(spec.base_url_env)
        if found:
            return found
    return spec.default_base_url


def load_genai():
    try:
        from google import genai
        from google.genai import types
    except ModuleNotFoundError as exc:
        raise SystemExit(
            "[ERROR] Missing dependency `google-genai`. Re-run via scripts/ask_draw.sh so it can auto-install it."
        ) from exc
    return genai, types


def load_openai():
    try:
        from openai import OpenAI
    except ModuleNotFoundError as exc:
        raise SystemExit("[ERROR] Missing dependency `openai`. Re-run via scripts/ask_draw.sh so it can auto-install it.") from exc
    return OpenAI


def build_contents(*, prompt: str, types, refs: Iterable[Path]):
    parts = [types.Part.from_text(text=prompt)]
    for ref in refs:
        mime = mimetypes.guess_type(ref.name)[0] or DEFAULT_MIME
        parts.append(types.Part.from_bytes(data=ref.read_bytes(), mime_type=mime))
    return parts


def extract_parts(response) -> list:
    if getattr(response, "parts", None):
        return list(response.parts)
    candidates = getattr(response, "candidates", None) or []
    parts = []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        if content and getattr(content, "parts", None):
            parts.extend(content.parts)
    return parts


def extract_generate_content_result(response) -> ImageGenerationResult:
    text_parts: list[str] = []
    image_mime = DEFAULT_MIME
    pending_bytes: bytes | None = None

    for part in extract_parts(response):
        text = getattr(part, "text", None)
        if text:
            text_parts.append(text.strip())
        inline_data = getattr(part, "inline_data", None)
        if inline_data:
            data = inline_data.data
            pending_bytes = base64.b64decode(data) if isinstance(data, str) else data
            image_mime = getattr(inline_data, "mime_type", None) or DEFAULT_MIME

    if not pending_bytes:
        raise RuntimeError("Model returned no image data.")
    return ImageGenerationResult(
        image_bytes=pending_bytes,
        mime_type=image_mime,
        response_text="\n".join([t for t in text_parts if t]).strip(),
    )


def extract_generate_images_result(response) -> ImageGenerationResult:
    generated = getattr(response, "generated_images", None)
    if not generated:
        raise RuntimeError("Model returned no generated images.")

    image_obj = generated[0].image
    image_bytes = getattr(image_obj, "image_bytes", None)
    if image_bytes is None:
        raw = getattr(image_obj, "data", None)
        if isinstance(raw, str):
            image_bytes = base64.b64decode(raw)
        elif isinstance(raw, bytes):
            image_bytes = raw
    if not image_bytes:
        raise RuntimeError("Could not extract image bytes from generate_images response.")
    return ImageGenerationResult(image_bytes=image_bytes)


class ImageProvider:
    def generate(self, request: ImageGenerationRequest, resolved: ResolvedModel) -> ImageGenerationResult:
        raise NotImplementedError


class ZenMuxGenAIProvider(ImageProvider):
    def __init__(self, *, api_key: str, base_url: str, timeout_seconds: int) -> None:
        genai, types = load_genai()
        self.types = types
        self.client = genai.Client(
            api_key=api_key,
            vertexai=True,
            http_options=types.HttpOptions(api_version="v1", base_url=base_url, timeout=timeout_seconds * 1000),
        )

    def generate(self, request: ImageGenerationRequest, resolved: ResolvedModel) -> ImageGenerationResult:
        if resolved.call_style == "generate_images":
            return self._generate_images(request, resolved)
        if resolved.call_style == "generate_content":
            return self._generate_content(request, resolved)
        raise RuntimeError(f"Unsupported ZenMux call style: {resolved.call_style}")

    def _generate_images(self, request: ImageGenerationRequest, resolved: ResolvedModel) -> ImageGenerationResult:
        if request.refs:
            reference_images = []
            for i, ref_path in enumerate(request.refs, start=1):
                ref_mime = mimetypes.guess_type(ref_path.name)[0] or DEFAULT_MIME
                ref_img = self.types.Image(image_bytes=ref_path.read_bytes(), mime_type=ref_mime)
                reference_images.append(self.types.RawReferenceImage(reference_id=i, reference_image=ref_img))
            response = self.client.models.edit_image(
                model=resolved.model,
                prompt=request.prompt,
                reference_images=reference_images,
            )
        else:
            response = self.client.models.generate_images(
                model=resolved.model,
                prompt=request.prompt,
            )
        return extract_generate_images_result(response)

    def _generate_content(self, request: ImageGenerationRequest, resolved: ResolvedModel) -> ImageGenerationResult:
        response = self.client.models.generate_content(
            model=resolved.model,
            contents=build_contents(prompt=request.prompt, types=self.types, refs=request.refs),
            config=self.types.GenerateContentConfig(
                response_modalities=["TEXT", "IMAGE"],
                image_config=self.types.ImageConfig(aspect_ratio=request.aspect_ratio),
            ),
        )
        return extract_generate_content_result(response)


class OpenAIImagesProvider(ImageProvider):
    def __init__(self, *, api_key: str, base_url: str) -> None:
        OpenAI = load_openai()
        kwargs = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        self.client = OpenAI(**kwargs)

    def generate(self, request: ImageGenerationRequest, resolved: ResolvedModel) -> ImageGenerationResult:
        with ExitStack() as stack:
            if request.refs:
                images = [stack.enter_context(path.open("rb")) for path in request.refs]
                response = self.client.images.edit(
                    model=resolved.model,
                    image=images,
                    prompt=request.prompt,
                    size=request.output_size,
                )
            else:
                response = self.client.images.generate(
                    model=resolved.model,
                    prompt=request.prompt,
                    size=request.output_size,
                )
        data = response.data[0]
        b64 = getattr(data, "b64_json", None)
        if b64:
            return ImageGenerationResult(image_bytes=base64.b64decode(b64))
        url = getattr(data, "url", None)
        if not url:
            raise RuntimeError("OpenAI Images API returned neither b64_json nor url image data.")
        with urllib.request.urlopen(url, timeout=120) as image_response:
            return ImageGenerationResult(image_bytes=image_response.read())


def right_code_generations_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.path.rstrip("/").endswith("/v1/images/generations"):
        return base
    if parsed.path.rstrip("/").endswith("/draw"):
        return f"{base}/v1/images/generations"
    return f"{base}/draw/v1/images/generations"


def _right_code_ref_payload(ref: Path) -> str:
    return base64.b64encode(ref.read_bytes()).decode("utf-8")


def _read_json_response(response) -> dict:
    raw = response.read()
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        excerpt = text[:500].replace("\n", " ")
        raise RuntimeError(f"Provider returned non-JSON response: {excerpt}") from exc


def _raise_right_code_error(exc: urllib.error.HTTPError) -> None:
    try:
        payload = json.loads(exc.read().decode("utf-8", errors="replace"))
    except Exception:
        raise RuntimeError(f"Right Code draw API request failed with status {exc.code}.") from exc
    error = payload.get("error") or payload
    if isinstance(error, dict):
        message = error.get("message") or json.dumps(error, ensure_ascii=False)
    else:
        message = str(error)
    raise RuntimeError(f"Right Code draw API request failed with status {exc.code}: {message}") from exc


class RightCodeDrawProvider(ImageProvider):
    def __init__(self, *, api_key: str, base_url: str, timeout_seconds: int) -> None:
        self.api_key = api_key
        self.url = right_code_generations_url(base_url)
        self.timeout_seconds = timeout_seconds

    def generate(self, request: ImageGenerationRequest, resolved: ResolvedModel) -> ImageGenerationResult:
        payload = {
            "model": resolved.model,
            "prompt": request.prompt,
            "image": [_right_code_ref_payload(ref) for ref in request.refs],
            "size": request.output_size,
            "response_format": "url",
        }
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as response:
                response_payload = _read_json_response(response)
        except urllib.error.HTTPError as exc:
            _raise_right_code_error(exc)

        error = response_payload.get("error")
        if error:
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise RuntimeError(f"Right Code draw API request failed: {message}")
        items = response_payload.get("data") or []
        if not items:
            raise RuntimeError("Right Code draw API returned no image data.")
        first = items[0]
        b64 = first.get("b64_json")
        if b64:
            return ImageGenerationResult(image_bytes=base64.b64decode(b64))
        url = first.get("url")
        if not url:
            raise RuntimeError("Right Code draw API returned neither b64_json nor url image data.")
        with urllib.request.urlopen(url, timeout=120) as image_response:
            mime_type = image_response.headers.get_content_type() or DEFAULT_MIME
            return ImageGenerationResult(
                image_bytes=image_response.read(),
                mime_type=mime_type,
                response_text=first.get("revised_prompt") or "",
            )


class GeminiInteractionsProvider(ImageProvider):
    def __init__(self, *, api_key: str, base_url: str) -> None:
        genai, types = load_genai()
        kwargs = {"api_key": api_key}
        if base_url:
            kwargs["http_options"] = types.HttpOptions(base_url=base_url)
        self.client = genai.Client(**kwargs)

    def generate(self, request: ImageGenerationRequest, resolved: ResolvedModel) -> ImageGenerationResult:
        interaction_input: str | list[dict[str, str]]
        if request.refs:
            interaction_input = [{"type": "text", "text": request.prompt}]
            for ref in request.refs:
                mime = mimetypes.guess_type(ref.name)[0] or DEFAULT_MIME
                interaction_input.append(
                    {
                        "type": "image",
                        "data": base64.b64encode(ref.read_bytes()).decode("utf-8"),
                        "mime_type": mime,
                    }
                )
        else:
            interaction_input = request.prompt

        interaction = self.client.interactions.create(
            model=resolved.model,
            input=interaction_input,
            response_format={
                "type": "image",
                "aspect_ratio": request.aspect_ratio,
                "image_size": "2K",
            },
        )
        output_image = getattr(interaction, "output_image", None)
        if not output_image or not getattr(output_image, "data", None):
            raise RuntimeError("Gemini Interactions API returned no output_image data.")
        mime_type = getattr(output_image, "mime_type", None) or DEFAULT_MIME
        response_text = getattr(interaction, "output_text", "") or ""
        return ImageGenerationResult(
            image_bytes=base64.b64decode(output_image.data),
            mime_type=mime_type,
            response_text=response_text,
        )


def create_provider(*, provider_id: str, api_key: str, base_url: str, timeout_seconds: int) -> ImageProvider:
    spec = PROVIDER_SPECS[provider_id]
    if not spec.implemented:
        raise RuntimeError(
            f"Provider '{provider_id}' is registered but has no runtime adapter yet. "
            "Add an ImageProvider implementation in scripts/image_providers.py and wire it in create_provider()."
        )
    if provider_id in {"zenmux-openai", "zenmux-gemini"}:
        return ZenMuxGenAIProvider(api_key=api_key, base_url=base_url, timeout_seconds=timeout_seconds)
    if provider_id == "openai":
        return OpenAIImagesProvider(api_key=api_key, base_url=base_url)
    if provider_id == "right-code":
        return RightCodeDrawProvider(api_key=api_key, base_url=base_url, timeout_seconds=timeout_seconds)
    if provider_id == "gemini":
        return GeminiInteractionsProvider(api_key=api_key, base_url=base_url)
    raise RuntimeError(f"No provider factory registered for '{provider_id}'.")
