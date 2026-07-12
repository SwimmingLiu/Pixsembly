#!/usr/bin/env python3
from __future__ import annotations

import argparse
import io
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageChops, ImageEnhance, ImageOps, ImageStat


BACKGROUND = (255, 255, 255, 255)
ARTIFACT_NAMES = ("candidate.png", "diff.png", "heatmap.png", "report.json", "corrections.json")


def load_rgb(path: Path) -> Image.Image:
    with Image.open(path) as source:
        if getattr(source, "n_frames", 1) != 1:
            raise ValueError(f"animated images are unsupported: {path}")
        oriented = ImageOps.exif_transpose(source)
        rgba = oriented.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, BACKGROUND)
        canvas.alpha_composite(rgba)
        return canvas.convert("RGB")


def fit_to_reference(candidate: Image.Image, reference: Image.Image) -> Image.Image:
    return candidate if candidate.size == reference.size else candidate.resize(reference.size, Image.Resampling.LANCZOS)


def rms(diff: Image.Image) -> float:
    values = ImageStat.Stat(diff).rms
    return math.sqrt(sum(value * value for value in values) / len(values))


def mean_abs(diff: Image.Image) -> float:
    return sum(ImageStat.Stat(diff).mean) / 3


def make_heatmap(diff: Image.Image) -> Image.Image:
    mask = ImageEnhance.Brightness(ImageEnhance.Contrast(diff.convert("L")).enhance(2.2)).enhance(1.5)
    heat = Image.new("RGB", diff.size, "white")
    heat.paste(Image.new("RGB", diff.size, (255, 55, 55)), mask=mask)
    return heat


def _mask(image: Image.Image) -> Image.Image:
    background = image.getpixel((0, 0))
    return Image.eval(
        ImageChops.difference(image, Image.new("RGB", image.size, background)).convert("L"),
        lambda value: 255 if value > 15 else 0,
    )


def _pixels(image: Image.Image):
    getter = getattr(image, "get_flattened_data", None)
    return getter() if getter else image.getdata()


def _measure_differences(reference: Image.Image, candidate: Image.Image, pixel_diff: Image.Image) -> list[dict]:
    ref_mask, cand_mask = _mask(reference), _mask(candidate)
    ref_box, cand_box = ref_mask.getbbox(), cand_mask.getbbox()
    ref_area = pixels = reference.width * reference.height
    ref_area -= ref_mask.histogram()[0]
    cand_area = pixels - cand_mask.histogram()[0]
    mask_delta = (pixels - ImageChops.difference(ref_mask, cand_mask).histogram()[0]) / pixels
    differences: list[dict] = []

    area_delta = abs(ref_area - cand_area) / max(ref_area, 1)
    if ref_box != cand_box:
        dx = (ref_box[0] if ref_box else 0) - (cand_box[0] if cand_box else 0)
        dy = (ref_box[1] if ref_box else 0) - (cand_box[1] if cand_box else 0)
        differences.append({"category": "geometry", "evidence": {"reference_bounds": ref_box, "candidate_bounds": cand_box, "area_delta": round(area_delta, 4)}, "styles": {"transform": f"translate({dx}px, {dy}px)"}})
    elif mask_delta > 0.01:
        differences.append({"category": "asset", "evidence": {"silhouette_pixel_ratio": round(mask_delta, 4)}, "styles": {"object-fit": "contain", "object-position": "center"}})
    elif mean_abs(pixel_diff) > 0:
        foreground = [pixel for pixel, marked in zip(_pixels(reference), _pixels(ref_mask)) if marked]
        sampled = foreground[len(foreground) // 2] if foreground else reference.getpixel((0, 0))
        color = "#%02x%02x%02x" % sampled
        differences.append({"category": "color", "evidence": {"mean_abs_diff": round(mean_abs(pixel_diff), 3), "reference_sample": color}, "styles": {"color": color}})
    return differences


def _correction_contract(differences: list[dict]) -> dict:
    styles: dict[str, dict[str, str]] = {}
    evidence: dict[str, dict] = {}
    if differences:
        declarations: dict[str, str] = {}
        for item in differences:
            category = item["category"]
            evidence[category] = item["evidence"]
            declarations.update(item["styles"])
        styles["page"] = declarations
    return {"schema_version": "1.0", "kind": "visual_corrections", "text": {}, "styles": styles, "evidence": evidence}


def _safe_run_dir(output_dir: Path) -> Path:
    cwd = Path.cwd().resolve()
    expected = cwd / ".pixsembly/verification/runs"
    current = cwd
    for part in (".pixsembly", "verification", "runs"):
        current /= part
        if current.is_symlink():
            raise ValueError("verification/runs path must not contain symlinks")
    expected.mkdir(parents=True, exist_ok=True)
    output = output_dir.absolute()
    if output.is_symlink():
        raise ValueError("verification run must not be a symlink")
    output = output.resolve(strict=False)
    if output.parent != expected or output.name in ("", ".", ".."):
        raise ValueError("output must be a direct child of .pixsembly/verification/runs")
    output.mkdir(exist_ok=True)
    for path in [output, *output.parents]:
        if path == cwd.parent:
            break
        if path.is_symlink():
            raise ValueError("verification output path contains a symlink")
    for name in ARTIFACT_NAMES:
        if (output / name).is_symlink():
            raise ValueError(f"artifact destination is a symlink: {name}")
    return output


def _atomic_write(path: Path, data: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _png_bytes(image: Image.Image) -> bytes:
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


def compare(reference: Path, candidate: Path, output_dir: Path | None = None) -> dict:
    reference, candidate = Path(reference), Path(candidate)
    if output_dir is None:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        output_dir = Path.cwd() / ".pixsembly/verification/runs" / run_id
    run = _safe_run_dir(Path(output_dir))
    reference_image = load_rgb(reference)
    candidate_image = fit_to_reference(load_rgb(candidate), reference_image)
    difference = ImageChops.difference(reference_image, candidate_image)
    score = round(max(0.0, 1.0 - mean_abs(difference) / 255.0), 6)
    differences = _measure_differences(reference_image, candidate_image, difference)
    paths = {"candidate": run / "candidate.png", "diff": run / "diff.png", "heatmap": run / "heatmap.png", "report": run / "report.json", "corrections": run / "corrections.json"}
    corrections = _correction_contract(differences)
    result = {
        "reference": str(reference), "source_candidate": str(candidate), "score": score,
        "metrics": {"rms_diff": round(rms(difference), 3), "mean_abs_diff": round(mean_abs(difference), 3), "reference_size": list(reference_image.size), "candidate_size_compared": list(candidate_image.size), "alpha_background": "#ffffff"},
        "differences": differences,
        "artifacts": {name: str(path) for name, path in paths.items()},
    }
    _atomic_write(paths["candidate"], _png_bytes(candidate_image))
    _atomic_write(paths["diff"], _png_bytes(difference))
    _atomic_write(paths["heatmap"], _png_bytes(make_heatmap(difference)))
    _atomic_write(paths["corrections"], (json.dumps(corrections, indent=2) + "\n").encode())
    _atomic_write(paths["report"], (json.dumps(result, indent=2) + "\n").encode())
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare a rendered page with a confirmed mockup")
    parser.add_argument("reference", type=Path); parser.add_argument("candidate", type=Path); parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.reference, args.candidate, args.output_dir), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
