#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

DEFAULT_KEY_COLORS = ["#00ff00", "#ff00ff", "#000000", "#0000ff", "#ffff00"]
VALID_STATUSES = {
    "proposed",
    "needs_review",
    "rejected",
    "confirmed",
    "prompt_ready",
    "generating",
    "generated_raw",
    "post_processed",
    "generated",
    "failed",
}


class PixsemblyError(RuntimeError):
    pass


@dataclass(frozen=True)
class WorkspacePaths:
    project_root: Path
    pixsembly_dir: Path
    project_json: Path
    assets_dir: Path
    assets_plan: Path
    assets_review: Path
    refs_dir: Path
    prompts_dir: Path
    generated_dir: Path
    reports_dir: Path
    summary: Path


def default_paths(project_root: Path) -> WorkspacePaths:
    root = project_root.resolve()
    pixsembly = root / ".pixsembly"
    assets = pixsembly / "assets"
    return WorkspacePaths(
        project_root=root,
        pixsembly_dir=pixsembly,
        project_json=pixsembly / "project.json",
        assets_dir=assets,
        assets_plan=assets / "assets-plan.json",
        assets_review=assets / "assets-review.md",
        refs_dir=assets / "refs",
        prompts_dir=assets / "asset-prompts",
        generated_dir=assets / "generated",
        reports_dir=assets / "reports",
        summary=assets / "reports" / "assets-summary.md",
    )


def ensure_workspace(paths: WorkspacePaths) -> None:
    for directory in (
        paths.pixsembly_dir,
        paths.assets_dir,
        paths.refs_dir,
        paths.prompts_dir,
        paths.generated_dir,
        paths.reports_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def image_metadata(path: Path) -> dict[str, Any]:
    source = path.expanduser().resolve()
    if not source.is_file():
        raise PixsemblyError(f"source image not found: {path}")
    try:
        with Image.open(source) as img:
            width, height = img.size
    except Exception as exc:
        raise PixsemblyError(f"unable to read image dimensions: {path}") from exc
    return {
        "id": source.stem.replace(" ", "-").lower(),
        "source_image": str(source),
        "width": width,
        "height": height,
        "checksum": sha256_file(source),
    }


def validate_source_bbox(bbox: dict[str, Any], *, canvas_width: int, canvas_height: int) -> None:
    required = ("x", "y", "width", "height")
    missing = [key for key in required if key not in bbox]
    if missing:
        raise PixsemblyError(f"source_bbox missing fields: {', '.join(missing)}")
    invalid = [key for key in required if not isinstance(bbox[key], int) or isinstance(bbox[key], bool)]
    if invalid:
        raise PixsemblyError(f"source_bbox fields must be integers: {', '.join(invalid)}")
    x = bbox["x"]
    y = bbox["y"]
    width = bbox["width"]
    height = bbox["height"]
    if width < 2 or height < 2:
        raise PixsemblyError("source_bbox is too small")
    if x < 0 or y < 0 or x + width > canvas_width or y + height > canvas_height:
        raise PixsemblyError("source_bbox is outside canvas")


def build_empty_plan(*, project_name: str, screens: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "stage": "assets",
        "status": "draft",
        "review_round": 1,
        "project_name": project_name,
        "screens": [{**screen, "assets": list(screen.get("assets", []))} for screen in screens],
    }
