#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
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
    redact_secrets,
)

DEFAULT_MODEL = "gpt-image-2"
DEFAULT_OUTPUT_ROOT = Path.home() / ".local" / "share" / "draw" / "outputs"
SAFE_SCREEN_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def load_env_defaults(project_root: Path | None = None) -> None:
    cwd = (project_root or Path.cwd()).resolve()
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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return f"sha256:{digest}"


def _project_path(project_root: Path, path: Path) -> str:
    resolved = path.resolve()
    pixsembly = (project_root / ".pixsembly").resolve()
    try:
        return resolved.relative_to(pixsembly).as_posix()
    except ValueError:
        return str(resolved)


def generate_one(
    *,
    screen_id: str,
    prompt_path: Path,
    output_path: Path,
    references: list[Path],
    model: str,
    provider_hint: str,
    image_type: str = "wide",
    size_override: str = "",
    base_url_override: str = "",
) -> tuple[Path, Path]:
    """Generate one screen and persist provider metadata next to the image."""
    expected_metadata = metadata_path_for(output_path)
    conflicts = [path for path in (output_path, expected_metadata) if path.exists()]
    if conflicts:
        raise FileExistsError(f"refusing to overwrite existing mockup artifact: {conflicts[0]}")
    prompt = prompt_path.read_text(encoding="utf-8").strip()
    resolved = resolve_model(model, provider_hint=provider_hint)
    api_key = resolve_api_key(resolved.provider_id)
    if not api_key:
        raise RuntimeError(api_key_error(resolved.provider_id))
    base_url = resolve_base_url(resolved.provider_id, base_url_override)
    request = ImageGenerationRequest(
        prompt=prompt,
        refs=[Path(ref).resolve() for ref in references],
        image_type=image_type,
        aspect_ratio=ASPECT_RATIOS[image_type],
        output_path=output_path,
        size_override=size_override,
    )
    try:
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
    except Exception as exc:
        raise RuntimeError(redact_secrets(str(exc), [api_key, base_url])) from None

    metadata_path = metadata_path_for(final_path)
    metadata = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "screen_id": screen_id,
        "prompt_path": str(prompt_path.resolve()),
        "prompt_sha256": _sha256(prompt_path),
        "prompt": prompt,
        "refs": [str(path) for path in request.refs],
        "provider": resolved.provider_id,
        "model": resolved.display_model,
        "provider_model": resolved.model,
        "call_style": resolved.call_style,
        "base_url": redact_secrets(base_url, [api_key]),
        "type": image_type,
        "aspect_ratio": request.aspect_ratio,
        "size": request.output_size,
        "output_path": str(final_path.resolve()),
        "response_text": result.response_text,
    }
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return final_path, metadata_path


def generate_set(
    project_root: Path,
    screen_ids: list[str],
    revision: int,
    references: list[Path],
    model: str,
    provider_hint: str,
    continuity: bool = True,
) -> list[dict]:
    """Generate screens strictly in list order, optionally carrying the prior output forward."""
    project_root = project_root.resolve()
    if revision < 1:
        raise ValueError("revision must be at least 1")
    if not screen_ids:
        raise ValueError("at least one screen id is required")

    seen: set[str] = set()
    for screen_id in screen_ids:
        if not SAFE_SCREEN_ID.fullmatch(screen_id):
            raise ValueError(f"unsafe screen id: {screen_id!r}")
        if screen_id in seen:
            raise ValueError(f"duplicate screen id: {screen_id!r}")
        seen.add(screen_id)

    planned: list[tuple[str, Path, Path, Path]] = []
    for screen_id in screen_ids:
        prompt_path = project_root / ".pixsembly/design/prompts" / f"{screen_id}.md"
        output_path = project_root / ".pixsembly/design/mockups" / screen_id / f"{revision}.png"
        planned.append((screen_id, prompt_path, output_path, metadata_path_for(output_path)))

    manifest_path = project_root / ".pixsembly/design/manifest.json"
    recorded_outputs: set[str] = set()
    if manifest_path.exists():
        try:
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ValueError(f"cannot safely inspect existing design manifest: {exc}") from None
        recorded_outputs = {
            record.get("path") for record in existing_manifest.get("outputs", []) if isinstance(record, dict)
        }

    for _, prompt_path, output_path, metadata_path in planned:
        if not prompt_path.is_file():
            raise FileNotFoundError(f"Design prompt not found: {prompt_path}")
        for artifact in (output_path, metadata_path):
            if artifact.exists():
                raise FileExistsError(f"refusing to overwrite existing mockup artifact: {artifact}")
            relative = _project_path(project_root, artifact)
            if relative in recorded_outputs:
                raise FileExistsError(f"manifest already records mockup output: {relative}")

    records: list[dict] = []
    prior_output: Path | None = None
    manifest_inputs: list[dict] = []
    manifest_outputs: list[dict] = []
    for screen_id, prompt_path, output_path, _ in planned:
        screen_refs = [Path(ref).resolve() for ref in references]
        if continuity and prior_output is not None:
            screen_refs.append(prior_output)
        final_path, metadata_path = generate_one(
            screen_id=screen_id,
            prompt_path=prompt_path,
            output_path=output_path,
            references=screen_refs,
            model=model,
            provider_hint=provider_hint,
        )
        prior_output = final_path
        record = {
            "screen_id": screen_id,
            "revision": revision,
            "image": _project_path(project_root, final_path),
            "metadata": _project_path(project_root, metadata_path),
        }
        records.append(record)
        manifest_inputs.append({"path": _project_path(project_root, prompt_path), "sha256": _sha256(prompt_path)})
        manifest_outputs.append({"kind": "design_prompt", "status": "completed",
            "path": _project_path(project_root, prompt_path), "checksum": _sha256(prompt_path)})
        for artifact in (final_path, metadata_path):
            manifest_outputs.append({"path": _project_path(project_root, artifact), "sha256": _sha256(artifact)})
        manifest_outputs.append({"kind": "ui_mockup", "status": "completed", "screen_id": screen_id,
            "revision": revision, "path": _project_path(project_root, final_path), "checksum": _sha256(final_path)})

    manifest = {
        "schema_version": "1.0",
        "stage": "design",
        "status": "awaiting_approval",
        "mode": "interactive",
        "revision": revision,
        "inputs": manifest_inputs,
        "outputs": manifest_outputs,
        "approval": {"required": True, "status": "pending", "approved_by": None},
        "errors": [],
        "created_by": "generating-ui-mockups",
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return records


def _generate_set_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Generate a visually consistent set of UI mockups serially.")
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--screen", action="append", dest="screens", required=True)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--ref", action="append", type=Path, default=[])
    parser.add_argument("--model")
    parser.add_argument("--provider")
    parser.add_argument("--no-continuity", action="store_true")
    args = parser.parse_args(argv)
    load_env_defaults(args.project_root)
    model = args.model or default_model()
    provider = args.provider if args.provider is not None else default_provider()
    records = generate_set(
        args.project_root,
        args.screens,
        args.revision,
        args.ref,
        model,
        provider,
        continuity=not args.no_continuity,
    )
    print(json.dumps(records, ensure_ascii=False))
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "generate-set":
        return _generate_set_cli(sys.argv[2:])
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


def _cli_redaction_values() -> list[str]:
    sensitive_names = {
        "OPENAI_SUB_KEY", "OPENAI_SUB_BASE_URL", "OPENAI_API_KEY", "OPENAI_BASE_URL",
        "ZENMUX_API_KEY", "ZENMUX_VERTEX_BASE_URL", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_BASE_URL",
    }
    return [os.getenv(name, "") for name in sensitive_names]


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"[ERROR] {redact_secrets(str(exc), _cli_redaction_values())}", file=sys.stderr)
        raise SystemExit(1) from None
