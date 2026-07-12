#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageChops, ImageEnhance, ImageStat


def load_rgb(path: Path) -> Image.Image:
    return Image.open(path).convert("RGB")


def fit_to_reference(candidate: Image.Image, reference: Image.Image) -> Image.Image:
    if candidate.size == reference.size:
        return candidate
    return candidate.resize(reference.size, Image.Resampling.LANCZOS)


def rms(diff: Image.Image) -> float:
    values = ImageStat.Stat(diff).rms
    return math.sqrt(sum(value * value for value in values) / len(values))


def mean_abs(diff: Image.Image) -> float:
    values = ImageStat.Stat(diff).mean
    return sum(values) / len(values)


def make_heatmap(diff: Image.Image) -> Image.Image:
    mask = ImageEnhance.Brightness(
        ImageEnhance.Contrast(diff.convert("L")).enhance(2.2)
    ).enhance(1.5)
    heat = Image.new("RGB", diff.size, (255, 255, 255))
    heat.paste(Image.new("RGB", diff.size, (255, 55, 55)), mask=mask)
    return heat


def _corrections(score: float) -> list[dict]:
    if score == 1.0:
        return []
    return [
        {"category": "geometry", "action": "align component bounds with the reference"},
        {"category": "color", "action": "match fills, borders, and text colors"},
        {"category": "asset", "action": "verify asset choice, scale, crop, and position"},
    ]


def compare(reference: Path, candidate: Path, output_dir: Path | None = None) -> dict:
    """Measure candidate fidelity and write a self-contained verification run."""
    reference = Path(reference)
    candidate = Path(candidate)
    if output_dir is None:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        output_dir = Path(".pixsembly/verification/runs") / run_id
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    reference_image = load_rgb(reference)
    candidate_image = fit_to_reference(load_rgb(candidate), reference_image)
    difference = ImageChops.difference(reference_image, candidate_image)
    rms_diff = rms(difference)
    mean_abs_diff = mean_abs(difference)
    score = round(max(0.0, 1.0 - mean_abs_diff / 255.0), 6)

    paths = {
        "candidate": output_dir / "candidate.png",
        "diff": output_dir / "diff.png",
        "heatmap": output_dir / "heatmap.png",
        "report": output_dir / "report.json",
    }
    candidate_image.save(paths["candidate"])
    difference.save(paths["diff"])
    make_heatmap(difference).save(paths["heatmap"])

    result = {
        "reference": str(reference),
        "source_candidate": str(candidate),
        "score": score,
        "metrics": {
            "rms_diff": round(rms_diff, 3),
            "mean_abs_diff": round(mean_abs_diff, 3),
            "reference_size": list(reference_image.size),
            "candidate_size_compared": list(candidate_image.size),
        },
        "artifacts": {name: str(path) for name, path in paths.items()},
        "corrections": _corrections(score),
    }
    paths["report"].write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare a rendered page with a confirmed mockup")
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.reference, args.candidate, args.output_dir), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
