#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageChops, ImageEnhance, ImageOps, ImageStat


BACKGROUND = (255, 255, 255, 255)
ARTIFACT_NAMES = ("candidate.png", "diff.png", "heatmap.png", "report.json", "corrections.json")
_TEST_AFTER_OPEN_HOOK = None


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
    if area_delta > 0.05 or (ref_box == cand_box and mask_delta > 0.01):
        differences.append({"category": "asset", "evidence": {"silhouette_pixel_ratio": round(mask_delta, 4)}, "styles": {"object-fit": "contain", "object-position": "center"}})
    ref_foreground = [pixel for pixel, marked in zip(_pixels(reference), _pixels(ref_mask)) if marked]
    cand_foreground = [pixel for pixel, marked in zip(_pixels(candidate), _pixels(cand_mask)) if marked]
    ref_sample = ref_foreground[len(ref_foreground) // 2] if ref_foreground else reference.getpixel((0, 0))
    cand_sample = cand_foreground[len(cand_foreground) // 2] if cand_foreground else candidate.getpixel((0, 0))
    if ref_sample != cand_sample:
        color = "#%02x%02x%02x" % ref_sample
        differences.append({"category": "color", "evidence": {"mean_abs_diff": round(mean_abs(pixel_diff), 3), "reference_sample": color, "candidate_sample": "#%02x%02x%02x" % cand_sample}, "styles": {"color": color}})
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
        styles["$root"] = declarations
    return {"schema_version": "1.0", "kind": "visual_corrections", "text": {}, "styles": styles, "evidence": evidence}


def _open_child(parent_fd: int, name: str) -> int:
    try:
        os.mkdir(name, mode=0o755, dir_fd=parent_fd)
    except FileExistsError:
        pass
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)


def _safe_run_dir(output_dir: Path) -> tuple[Path, int]:
    cwd = Path.cwd().resolve()
    expected = cwd / ".pixsembly/verification/runs"
    output = output_dir.absolute()
    if output.is_symlink():
        raise ValueError("verification run must not be a symlink")
    output = output.resolve(strict=False)
    if output.parent != expected or output.name in ("", ".", ".."):
        raise ValueError("output must be a direct child of .pixsembly/verification/runs")
    descriptors: list[int] = []
    try:
        descriptor = os.open(cwd, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(descriptor)
        for part in (".pixsembly", "verification", "runs", output.name):
            descriptor = _open_child(descriptor, part)
            descriptors.append(descriptor)
        for name in ARTIFACT_NAMES:
            try:
                info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode):
                raise ValueError(f"artifact destination is a symlink: {name}")
        for item in descriptors[:-1]:
            os.close(item)
        return output, descriptors[-1]
    except Exception:
        for item in descriptors:
            try:
                os.close(item)
            except OSError:
                pass
        raise


def _atomic_write(directory_fd: int, name: str, data: bytes) -> None:
    temporary = f".{name}.{os.getpid()}.{os.urandom(6).hex()}"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def _png_bytes(image: Image.Image) -> bytes:
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


def compare(reference: Path, candidate: Path, output_dir: Path | None = None) -> dict:
    reference, candidate = Path(reference), Path(candidate)
    if output_dir is None:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        output_dir = Path.cwd() / ".pixsembly/verification/runs" / run_id
    run, run_fd = _safe_run_dir(Path(output_dir))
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
    try:
        if _TEST_AFTER_OPEN_HOOK is not None:
            _TEST_AFTER_OPEN_HOOK(run)
        _atomic_write(run_fd, "candidate.png", _png_bytes(candidate_image))
        _atomic_write(run_fd, "diff.png", _png_bytes(difference))
        _atomic_write(run_fd, "heatmap.png", _png_bytes(make_heatmap(difference)))
        _atomic_write(run_fd, "corrections.json", (json.dumps(corrections, indent=2) + "\n").encode())
        _atomic_write(run_fd, "report.json", (json.dumps(result, indent=2) + "\n").encode())
        opened = os.fstat(run_fd)
        current = os.stat(run, follow_symlinks=False)
        if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
            raise RuntimeError("verification run directory changed during verification")
        return result
    finally:
        os.close(run_fd)


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare a rendered page with a confirmed mockup")
    parser.add_argument("reference", type=Path); parser.add_argument("candidate", type=Path); parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    result = compare(args.reference, args.candidate, args.output_dir)
    root = Path.cwd().resolve(); run = args.output_dir.resolve()
    outputs = []
    for kind, name in (("visual_report", "report.json"), ("visual_corrections", "corrections.json")):
        path = run / name
        outputs.append({"kind": kind, "status": "completed", "path": path.relative_to(root / ".pixsembly").as_posix(),
                        "checksum": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(), "schema_version": "1.0"})
    manifest = {"schema_version": "1.0", "stage": "verification", "status": "completed" if result["score"] == 1.0 else "failed",
        "mode": "interactive", "revision": 1, "inputs": [], "outputs": outputs,
        "approval": {"required": False, "status": "not_required", "approved_by": None},
        "errors": [], "created_by": "verifying-visual-fidelity"}
    _publish_manifest(root, manifest)
    print(json.dumps(result, indent=2))
    return 0


def _publish_manifest(root: Path, value: dict) -> None:
    descriptors = [os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)]; existing_identity = None
    temporary = f".manifest.{os.getpid()}.{id(value)}.tmp"
    try:
        current = descriptors[0]
        for part in (".pixsembly", "verification"):
            try: os.mkdir(part, 0o755, dir_fd=current)
            except FileExistsError: pass
            current = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current); descriptors.append(current)
        try: existing = os.open("manifest.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=current)
        except FileNotFoundError: existing = None
        if existing is not None:
            try:
                info = os.fstat(existing); old = b"".join(iter(lambda: os.read(existing, 1024 * 1024), b""))
                try: owned = json.loads(old).get("created_by") == "verifying-visual-fidelity"
                except (json.JSONDecodeError, UnicodeDecodeError, AttributeError): owned = False
                if not stat.S_ISREG(info.st_mode) or not owned:
                    raise ValueError("refusing to replace unowned verification manifest")
                existing_identity = (info.st_dev, info.st_ino)
            finally: os.close(existing)
        content = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=current)
        try:
            view = memoryview(content)
            while view: view = view[os.write(fd, view):]
            os.fsync(fd)
        finally: os.close(fd)
        try:
            now = os.stat("manifest.json", dir_fd=current, follow_symlinks=False)
            if existing_identity != (now.st_dev, now.st_ino): raise ValueError("verification manifest destination changed")
        except FileNotFoundError:
            if existing_identity is not None: raise ValueError("verification manifest disappeared")
        os.replace(temporary, "manifest.json", src_dir_fd=current, dst_dir_fd=current); os.fsync(current)
    finally:
        try: os.unlink(temporary, dir_fd=descriptors[-1])
        except FileNotFoundError: pass
        for descriptor in reversed(descriptors): os.close(descriptor)


if __name__ == "__main__":
    raise SystemExit(main())
