"""Deterministic same-size image comparison for visual verification."""

from __future__ import annotations

from pathlib import Path
import hashlib
from typing import Any

from PIL import Image, ImageChops


def _image(value: Image.Image | Path | str) -> Image.Image:
    if isinstance(value, Image.Image):
        return value.convert("RGBA")
    return Image.open(Path(value)).convert("RGBA")


def _file_sha256(value: Image.Image | Path | str) -> str | None:
    if isinstance(value, Image.Image):
        return None
    digest = hashlib.sha256()
    with Path(value).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _region(value: Any) -> tuple[int, int, int, int]:
    if isinstance(value, dict):
        value = (value.get("left"), value.get("top"), value.get("right"), value.get("bottom"))
    if not isinstance(value, (tuple, list)) or len(value) != 4 or any(not isinstance(item, int) or isinstance(item, bool) for item in value):
        raise ValueError("image region must contain four integers")
    left, top, right, bottom = value
    if right <= left or bottom <= top:
        raise ValueError("image region must have positive dimensions")
    return left, top, right, bottom


def compare_images(
    reference: Image.Image | Path | str,
    actual: Image.Image | Path | str,
    *,
    threshold: int = 3,
    allowed_ratio: float = 0.0,
    ignore_regions: list[tuple[int, int, int, int]] | None = None,
    hard_regions: list[tuple[int, int, int, int] | dict[str, int]] | None = None,
    diff_path: Path | str | None = None,
    environment: dict[str, Any] | None = None,
    expected_environment: dict[str, Any] | None = None,
    design_version: str | None = None,
) -> dict[str, Any]:
    first = _image(reference)
    second = _image(actual)
    if first.size != second.size:
        return {"status": "failed", "reason": "dimensions differ", "reference_size": first.size, "actual_size": second.size}
    if threshold < 0 or threshold > 255 or allowed_ratio < 0 or allowed_ratio > 1:
        raise ValueError("threshold or allowed_ratio is outside its range")
    if expected_environment is not None and environment != expected_environment:
        return {"status": "failed", "reason": "comparison environment differs", "environment": environment, "expected_environment": expected_environment}
    diff = ImageChops.difference(first, second)
    pixels = diff.load()
    ignored: set[tuple[int, int]] = set()
    normalized_ignore = [_region(region) for region in (ignore_regions or [])]
    for region in normalized_ignore:
        left, top, right, bottom = region
        ignored.update((x, y) for y in range(max(0, top), min(first.height, bottom)) for x in range(max(0, left), min(first.width, right)))
    changed = 0
    for y in range(first.height):
        for x in range(first.width):
            if (x, y) in ignored:
                continue
            if max(pixels[x, y]) > threshold:
                changed += 1
    total = first.width * first.height - len(ignored)
    ratio = changed / total if total else 0.0
    hard_failures: list[dict[str, Any]] = []
    for raw_region in hard_regions or []:
        left, top, right, bottom = _region(raw_region)
        region_total = max(0, min(first.width, right) - max(0, left)) * max(0, min(first.height, bottom) - max(0, top))
        region_changed = 0
        for y in range(max(0, top), min(first.height, bottom)):
            for x in range(max(0, left), min(first.width, right)):
                if max(pixels[x, y]) > threshold:
                    region_changed += 1
        if region_changed:
            hard_failures.append({"region": [left, top, right, bottom], "changed_pixels": region_changed, "compared_pixels": region_total})
    if diff_path is not None:
        path = Path(diff_path)
        if path.is_symlink():
            raise ValueError("diff_path must not be a symbolic link")
        path.parent.mkdir(parents=True, exist_ok=True)
        visual = Image.new("RGBA", first.size, (0, 0, 0, 0))
        visual_pixels = visual.load()
        for y in range(first.height):
            for x in range(first.width):
                if (x, y) in ignored:
                    continue
                magnitude = max(pixels[x, y])
                if magnitude > threshold:
                    visual_pixels[x, y] = (255, 0, 0, min(255, max(64, magnitude)))
        visual.save(path, format="PNG")
    return {
        "status": "passed" if ratio <= allowed_ratio and not hard_failures else "failed",
        "width": first.width,
        "height": first.height,
        "changed_pixels": changed,
        "compared_pixels": total,
        "changed_ratio": ratio,
        "threshold": threshold,
        "allowed_ratio": allowed_ratio,
        "ignored_regions": [list(region) for region in normalized_ignore],
        "hard_failures": hard_failures,
        "diff_path": str(diff_path) if diff_path is not None else None,
        "reference_sha256": _file_sha256(reference),
        "actual_sha256": _file_sha256(actual),
        "environment": environment,
        "design_version": design_version,
    }


compare_files = compare_images


__all__ = ["compare_files", "compare_images"]
