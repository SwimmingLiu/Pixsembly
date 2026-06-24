#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from image_providers import (
    ASPECT_RATIOS,
    DEFAULT_MIME,
    ImageGenerationRequest,
    api_key_error,
    create_provider,
    list_known_models,
    resolve_api_key,
    resolve_base_url,
    resolve_model,
)

DEFAULT_MODEL = "gpt-image-2"
DEFAULT_OUTPUT_ROOT = Path.home() / ".local" / "share" / "draw" / "outputs"


def load_env_defaults() -> None:
    cwd = Path.cwd().resolve()
    for directory in reversed([cwd, *cwd.parents]):
        for filename in (".env", ".env.local"):
            path = directory / filename
            try:
                text = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                continue
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                name, value = stripped.split("=", 1)
                name = name.strip()
                if not name or name in os.environ:
                    continue
                os.environ[name] = value.strip().strip('"').strip("'")


def default_model() -> str:
    return os.getenv("DRAW_MODEL") or os.getenv("OPENAI_SUB_IMAGE_MODEL") or DEFAULT_MODEL


def default_provider() -> str:
    if os.getenv("DRAW_PROVIDER"):
        return os.getenv("DRAW_PROVIDER", "")
    if os.getenv("OPENAI_SUB_BASE_URL") and os.getenv("OPENAI_SUB_KEY"):
        return "right-code"
    return ""


def sanitize_name(value: str, fallback: str = "image") -> str:
    value = value.strip()
    value = re.sub(r"[\\/:*?\"<>|]+", "-", value)
    value = re.sub(r"\s+", "-", value)
    value = re.sub(r"-+", "-", value).strip("-_.")
    if not value:
        return fallback
    return value[:80]


def build_output_path(*, output_arg: str, image_type: str, topic: str, explicit_name: str, ext: str) -> Path:
    if output_arg:
        out = Path(output_arg).expanduser().resolve()
        if out.suffix:
            return out
        return out.with_suffix(ext)
    now = datetime.now()
    day_dir = DEFAULT_OUTPUT_ROOT / now.strftime("%Y-%m-%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    base_name = sanitize_name(explicit_name or topic, fallback=image_type)
    return day_dir / f"{now.strftime('%Y%m%d-%H%M%S')}__{image_type}__{base_name}{ext}"


def metadata_path_for(image_path: Path) -> Path:
    return image_path.with_suffix(image_path.suffix + ".json")


def guess_extension(mime_type: str | None) -> str:
    if not mime_type:
        return ".png"
    guessed = mimetypes.guess_extension(mime_type)
    if guessed == ".jpe":
        return ".jpg"
    return guessed or ".png"


def download_file(url: str, dest: Path, timeout: int = 120) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        dest.write_bytes(response.read())


def resolve_ref(raw: str, tmp_dir: Path) -> Path:
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme in {"http", "https"}:
        suffix = Path(parsed.path).suffix or ".png"
        dest = tmp_dir / f"ref-{len(list(tmp_dir.iterdir())) + 1}{suffix}"
        download_file(raw, dest)
        return dest
    path = Path(raw).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Reference not found: {raw}")
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate images through an extensible provider registry."
    )
    parser.add_argument("--type", choices=sorted(ASPECT_RATIOS.keys()), default="wide", help="Aspect ratio preset.")
    parser.add_argument("--prompt", help="Full prompt for image generation.")
    parser.add_argument("--ref", action="append", default=[], help="Reference image path or URL (repeatable).")
    parser.add_argument("--name", default="", help="Optional short output name.")
    parser.add_argument("-o", "--output", default="", help="Output image path.")
    parser.add_argument("--size", default="", help="Explicit provider size override, for example 1024x1024.")
    parser.add_argument("--model", default=default_model(), help="Model alias or provider model ID.")
    parser.add_argument(
        "--provider",
        default=default_provider(),
        help="Provider override: auto, zenmux, zenmux-openai, zenmux-gemini, right-code, openai, gemini.",
    )
    parser.add_argument("--list-models", action="store_true", help="Print known model aliases and exit.")
    parser.add_argument("--base-url", default="", help=argparse.SUPPRESS)
    return parser.parse_args()


def print_known_models() -> None:
    print("alias\tprovider\tprovider_model")
    for row in list_known_models():
        print(row)


def write_image_result(*, image_bytes: bytes, mime_type: str, output_path: Path) -> Path:
    final_path = output_path
    if not final_path.suffix:
        final_path = final_path.with_suffix(guess_extension(mime_type))
    final_path.parent.mkdir(parents=True, exist_ok=True)
    final_path.write_bytes(image_bytes)
    return final_path


def main() -> int:
    load_env_defaults()
    args = parse_args()
    if args.list_models:
        print_known_models()
        return 0
    if not args.prompt:
        print("[ERROR] --prompt is required unless --list-models is used.", file=sys.stderr)
        return 2

    try:
        resolved = resolve_model(args.model, provider_hint=args.provider)
    except ValueError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    api_key = resolve_api_key(resolved.provider_id)
    if not api_key:
        print(f"[ERROR] {api_key_error(resolved.provider_id)}", file=sys.stderr)
        return 1

    aspect_ratio = ASPECT_RATIOS[args.type]

    with tempfile.TemporaryDirectory(prefix="draw-refs-") as tmp:
        tmp_dir = Path(tmp)
        refs = [resolve_ref(raw, tmp_dir) for raw in args.ref]
        output_path = build_output_path(
            output_arg=args.output,
            image_type=args.type,
            topic=args.name or "image",
            explicit_name=args.name,
            ext=".png",
        )

        request = ImageGenerationRequest(
            prompt=args.prompt,
            refs=refs,
            image_type=args.type,
            aspect_ratio=aspect_ratio,
            output_path=output_path,
            size_override=args.size,
        )
        base_url = resolve_base_url(resolved.provider_id, args.base_url)
        timeout = 300 if resolved.call_style == "generate_images" else 120
        provider = create_provider(
            provider_id=resolved.provider_id,
            api_key=api_key,
            base_url=base_url,
            timeout_seconds=timeout,
        )
        result = provider.generate(request, resolved)
        final_path = write_image_result(
            image_bytes=result.image_bytes,
            mime_type=result.mime_type or DEFAULT_MIME,
            output_path=output_path,
        )

        meta_path = metadata_path_for(final_path)
        metadata = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "type": args.type,
            "aspect_ratio": aspect_ratio,
            "size": request.output_size,
            "prompt": args.prompt,
            "refs": [str(path) for path in refs],
            "provider": resolved.provider_id,
            "model": resolved.display_model,
            "provider_model": resolved.model,
            "call_style": resolved.call_style,
            "base_url": base_url,
            "output_path": str(final_path),
            "response_text": result.response_text,
        }
        meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"output_path={final_path}")
    print(f"metadata_path={meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
