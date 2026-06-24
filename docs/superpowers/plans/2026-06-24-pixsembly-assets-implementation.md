# Pixsembly Assets Stage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the local tooling for Pixsembly's assets stage: `.pixsembly` workspace management, structured asset plans, review documents, reference crops, prompt generation, summary generation, and dry-run/real image generation command orchestration.

**Architecture:** Add one focused Python module, `scripts/pixsembly_assets.py`, that exposes pure helpers plus a small CLI. The agent/skill remains responsible for visual reasoning and writes structured candidate data through this CLI; the script owns deterministic file generation, validation, state transitions, and command execution.

**Tech Stack:** Python 3 standard library, Pillow for image metadata/cropping, existing `scripts/ask_draw.sh`, existing `scripts/prepare_image_asset.py`, `unittest` tests.

---

## File Structure

- Create `scripts/pixsembly_assets.py`: command-line tool and reusable helpers for the assets stage.
- Create `tests/test_pixsembly_assets.py`: focused unit tests for schema defaults, workspace paths, bbox validation, review transitions, prompt rendering, crop generation, summary generation, and dry-run commands.
- Modify `SKILL.md`: add a short section that points the draw-ui skill to `pixsembly_assets.py` for the assets stage.
- Keep existing files unchanged unless a test exposes an integration mismatch:
  - `scripts/ask_draw.sh`
  - `scripts/prepare_image_asset.py`
  - `references/html-reconstruction.md`

The implementation should not store full source images under `.pixsembly/`. It should only store source paths, metadata, reference crops, generated prompts, generated assets, and reports.

---

### Task 1: Add Core Plan Data Helpers

**Files:**
- Create: `scripts/pixsembly_assets.py`
- Test: `tests/test_pixsembly_assets.py`

- [ ] **Step 1: Write failing tests for workspace paths, source metadata, bbox validation, and background defaults**

Create `tests/test_pixsembly_assets.py` with:

```python
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from scripts.pixsembly_assets import (
    DEFAULT_KEY_COLORS,
    PixsemblyError,
    build_empty_plan,
    default_paths,
    image_metadata,
    validate_source_bbox,
)


class PixsemblyAssetsCoreTests(unittest.TestCase):
    def test_default_paths_live_under_pixsembly_without_source_directory(self) -> None:
        paths = default_paths(Path("/project"))

        self.assertEqual(paths.pixsembly_dir, Path("/project/.pixsembly"))
        self.assertEqual(paths.project_json, Path("/project/.pixsembly/project.json"))
        self.assertEqual(paths.assets_plan, Path("/project/.pixsembly/assets/assets-plan.json"))
        self.assertEqual(paths.assets_review, Path("/project/.pixsembly/assets/assets-review.md"))
        self.assertEqual(paths.summary, Path("/project/.pixsembly/assets/reports/assets-summary.md"))
        self.assertNotIn("/source", str(paths.pixsembly_dir))

    def test_default_key_colors_exclude_white(self) -> None:
        self.assertEqual(
            DEFAULT_KEY_COLORS,
            ["#00ff00", "#ff00ff", "#000000", "#0000ff", "#ffff00"],
        )
        self.assertNotIn("#ffffff", DEFAULT_KEY_COLORS)

    def test_image_metadata_records_size_and_checksum_without_copying_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "mockup.png"
            Image.new("RGB", (32, 18), "#336699").save(image_path)

            metadata = image_metadata(image_path)

            self.assertEqual(metadata["source_image"], str(image_path.resolve()))
            self.assertEqual(metadata["width"], 32)
            self.assertEqual(metadata["height"], 18)
            self.assertRegex(metadata["checksum"], r"^sha256:[0-9a-f]{64}$")
            self.assertFalse((root / ".pixsembly" / "source").exists())

    def test_validate_source_bbox_rejects_out_of_canvas_boxes(self) -> None:
        with self.assertRaisesRegex(PixsemblyError, "outside canvas"):
            validate_source_bbox({"x": 90, "y": 10, "width": 20, "height": 20}, canvas_width=100, canvas_height=100)

    def test_validate_source_bbox_rejects_tiny_boxes(self) -> None:
        with self.assertRaisesRegex(PixsemblyError, "too small"):
            validate_source_bbox({"x": 10, "y": 10, "width": 1, "height": 20}, canvas_width=100, canvas_height=100)

    def test_build_empty_plan_uses_project_metadata_and_screens(self) -> None:
        screen = {
            "id": "home",
            "source_image": "/abs/home.png",
            "width": 1440,
            "height": 1000,
            "checksum": "sha256:" + "a" * 64,
        }

        plan = build_empty_plan(project_name="demo", screens=[screen])

        self.assertEqual(plan["stage"], "assets")
        self.assertEqual(plan["status"], "draft")
        self.assertEqual(plan["review_round"], 1)
        self.assertEqual(plan["project_name"], "demo")
        self.assertEqual(plan["screens"][0]["id"], "home")
        self.assertEqual(plan["screens"][0]["assets"], [])


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run the test and verify it fails because the module does not exist**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: FAIL with `ModuleNotFoundError: No module named 'scripts.pixsembly_assets'`.

- [ ] **Step 3: Implement the minimal core helpers**

Create `scripts/pixsembly_assets.py` with:

```python
#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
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
    x = int(bbox["x"])
    y = int(bbox["y"])
    width = int(bbox["width"])
    height = int(bbox["height"])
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
```

- [ ] **Step 4: Run the test and verify it passes**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: PASS for 6 tests.

- [ ] **Step 5: Commit**

```bash
rtk git add scripts/pixsembly_assets.py tests/test_pixsembly_assets.py
rtk git commit -m "feat: add Pixsembly assets core plan helpers"
```

---

### Task 2: Add CLI Initialization and Plan Validation

**Files:**
- Modify: `scripts/pixsembly_assets.py`
- Modify: `tests/test_pixsembly_assets.py`

- [ ] **Step 1: Add failing tests for `init` and plan validation**

Append these imports and tests to `tests/test_pixsembly_assets.py`:

```python
from scripts.pixsembly_assets import cli_main, validate_plan
```

Add methods inside `PixsemblyAssetsCoreTests`:

```python
    def test_cli_init_writes_project_and_empty_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "Home Screen.png"
            Image.new("RGB", (64, 40), "#123456").save(image_path)

            exit_code = cli_main([
                "init",
                "--project-root",
                str(root),
                "--project-name",
                "demo",
                "--screen",
                f"home={image_path}",
            ])

            self.assertEqual(exit_code, 0)
            project_json = json.loads((root / ".pixsembly" / "project.json").read_text(encoding="utf-8"))
            plan_json = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(project_json["project_name"], "demo")
            self.assertEqual(project_json["stage"], "assets")
            self.assertEqual(project_json["screens"][0]["id"], "home")
            self.assertEqual(plan_json["screens"][0]["assets"], [])
            self.assertFalse((root / ".pixsembly" / "source").exists())

    def test_validate_plan_rejects_white_key_color(self) -> None:
        plan = build_empty_plan(project_name="demo", screens=[{
            "id": "home",
            "source_image": "/abs/home.png",
            "width": 100,
            "height": 100,
            "checksum": "sha256:" + "a" * 64,
        }])
        plan["screens"][0]["assets"].append({
            "id": "home-logo",
            "label": "Logo",
            "category": "logo",
            "status": "confirmed",
            "source_bbox": {"x": 1, "y": 1, "width": 10, "height": 10, "purpose": "reference_crop_and_reconstruction_hint"},
            "rationale": "Brand mark should be preserved.",
            "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ffffff"},
            "storage": {"default_path": "assets/generated/home/home-logo.png", "raw_path": "assets/generated/home/raw/home-logo.png", "user_requested_path": "", "final_path": "assets/generated/home/home-logo.png", "copied_from_pixsembly": False},
            "reference_crop": "assets/refs/home/home-logo-crop.png",
            "prompt_file": "assets/asset-prompts/home/home-logo.md",
            "history": [],
        })

        with self.assertRaisesRegex(PixsemblyError, "#ffffff"):
            validate_plan(plan)
```

- [ ] **Step 2: Run the new tests and verify they fail**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: FAIL because `cli_main` and `validate_plan` are not defined.

- [ ] **Step 3: Implement validation and `init` CLI**

Append to `scripts/pixsembly_assets.py`:

```python
def screen_by_id(plan: dict[str, Any], screen_id: str) -> dict[str, Any]:
    for screen in plan.get("screens", []):
        if screen.get("id") == screen_id:
            return screen
    raise PixsemblyError(f"unknown screen id: {screen_id}")


def validate_background_strategy(strategy: dict[str, Any]) -> None:
    if "needs_transparency" not in strategy:
        raise PixsemblyError("background_strategy.needs_transparency is required")
    if strategy.get("needs_transparency") is True:
        if strategy.get("mode") != "key_color":
            raise PixsemblyError("transparent assets must use key_color mode")
        color = str(strategy.get("color", "")).lower()
        if color == "#ffffff":
            raise PixsemblyError("#ffffff is not allowed as a default key color")
        if color not in DEFAULT_KEY_COLORS:
            raise PixsemblyError(f"unsupported key color: {color}")
    else:
        if strategy.get("mode") != "opaque":
            raise PixsemblyError("opaque assets must use opaque mode")


def validate_asset(asset: dict[str, Any], *, screen: dict[str, Any]) -> None:
    for field in ("id", "label", "category", "status", "rationale", "background_strategy", "storage"):
        if field not in asset:
            raise PixsemblyError(f"asset {asset.get('id', '<unknown>')} missing field: {field}")
    if asset["status"] not in VALID_STATUSES:
        raise PixsemblyError(f"invalid asset status: {asset['status']}")
    if "source_bbox" in asset:
        validate_source_bbox(asset["source_bbox"], canvas_width=int(screen["width"]), canvas_height=int(screen["height"]))
    validate_background_strategy(asset["background_strategy"])


def validate_plan(plan: dict[str, Any]) -> None:
    if plan.get("stage") != "assets":
        raise PixsemblyError("plan.stage must be assets")
    if not isinstance(plan.get("screens"), list) or not plan["screens"]:
        raise PixsemblyError("plan.screens must be a non-empty list")
    for screen in plan["screens"]:
        for field in ("id", "source_image", "width", "height", "checksum", "assets"):
            if field not in screen:
                raise PixsemblyError(f"screen missing field: {field}")
        for asset in screen["assets"]:
            validate_asset(asset, screen=screen)


def parse_screen_arg(raw: str) -> tuple[str, Path]:
    if "=" not in raw:
        raise PixsemblyError("--screen must look like screen-id=/path/to/image.png")
    screen_id, path = raw.split("=", 1)
    screen_id = screen_id.strip()
    if not screen_id:
        raise PixsemblyError("screen id cannot be empty")
    return screen_id, Path(path)


def command_init(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    ensure_workspace(paths)
    screens = []
    for raw in args.screen:
        screen_id, image_path = parse_screen_arg(raw)
        metadata = image_metadata(image_path)
        metadata["id"] = screen_id
        screens.append(metadata)
    plan = build_empty_plan(project_name=args.project_name, screens=screens)
    validate_plan(plan)
    project = {
        "project_name": args.project_name,
        "stage": "assets",
        "screens": [{key: screen[key] for key in ("id", "source_image", "width", "height", "checksum")} for screen in screens],
    }
    write_json(paths.project_json, project)
    write_json(paths.assets_plan, plan)
    print(f"wrote {paths.project_json}")
    print(f"wrote {paths.assets_plan}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage Pixsembly asset-stage plans.")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Create .pixsembly project metadata and an empty assets plan.")
    init.add_argument("--project-root", default=".")
    init.add_argument("--project-name", required=True)
    init.add_argument("--screen", action="append", required=True, help="screen-id=/path/to/mockup.png")
    return parser


def cli_main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            return command_init(args)
        raise PixsemblyError(f"unknown command: {args.command}")
    except PixsemblyError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: PASS for 8 tests.

- [ ] **Step 5: Commit**

```bash
rtk git add scripts/pixsembly_assets.py tests/test_pixsembly_assets.py
rtk git commit -m "feat: initialize Pixsembly assets workspace"
```

---

### Task 3: Add Candidate Import and Review Document Rendering

**Files:**
- Modify: `scripts/pixsembly_assets.py`
- Modify: `tests/test_pixsembly_assets.py`

- [ ] **Step 1: Add failing tests for candidate import and review Markdown**

Append this test method:

```python
    def test_import_candidates_writes_plan_and_review_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "home.png"
            candidates_path = root / "candidates.json"
            Image.new("RGB", (100, 80), "#345678").save(image_path)
            self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
            candidates_path.write_text(json.dumps({
                "screen_id": "home",
                "assets": [{
                    "id": "home-hero-illustration",
                    "label": "Hero illustration",
                    "category": "complex_illustration",
                    "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                    "rationale": "Glass hero art should be generated as a standalone asset.",
                    "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#ff00ff", "reason": "Magenta is absent."},
                    "subject": "A glass analytics cluster."
                }]
            }), encoding="utf-8")

            exit_code = cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)])

            self.assertEqual(exit_code, 0)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            self.assertEqual(asset["status"], "proposed")
            self.assertEqual(asset["storage"]["default_path"], "assets/generated/home/home-hero-illustration.png")
            self.assertEqual(asset["reference_crop"], "assets/refs/home/home-hero-illustration-crop.png")
            review = (root / ".pixsembly" / "assets" / "assets-review.md").read_text(encoding="utf-8")
            self.assertIn("# Pixsembly Asset Review", review)
            self.assertIn("home-hero-illustration", review)
            self.assertIn("Bounds: x=10, y=12, w=30, h=20", review)
            self.assertIn("Status: proposed", review)
```

- [ ] **Step 2: Run tests and verify the new test fails**

Run: `rtk python -m unittest tests.test_pixsembly_assets.PixsemblyAssetsCoreTests.test_import_candidates_writes_plan_and_review_markdown -v`

Expected: FAIL because `import-candidates` is not a known command.

- [ ] **Step 3: Implement candidate normalization and review rendering**

Add these functions before `build_parser()`:

```python
def rel_asset_paths(screen_id: str, asset_id: str) -> dict[str, str]:
    return {
        "default_path": f"assets/generated/{screen_id}/{asset_id}.png",
        "raw_path": f"assets/generated/{screen_id}/raw/{asset_id}.png",
        "user_requested_path": "",
        "final_path": f"assets/generated/{screen_id}/{asset_id}.png",
        "copied_from_pixsembly": False,
    }


def normalize_asset(raw: dict[str, Any], *, screen: dict[str, Any], review_round: int) -> dict[str, Any]:
    asset_id = raw["id"]
    source_bbox = dict(raw["source_bbox"])
    source_bbox.setdefault("purpose", "reference_crop_and_reconstruction_hint")
    strategy = dict(raw["background_strategy"])
    strategy.setdefault("candidate_colors", list(DEFAULT_KEY_COLORS))
    strategy.setdefault("rejected_colors", [])
    strategy.setdefault("reason", strategy.get("reason", "Selected to avoid subject colors."))
    asset = {
        "id": asset_id,
        "label": raw.get("label", asset_id),
        "category": raw["category"],
        "status": raw.get("status", "proposed"),
        "source_bbox": source_bbox,
        "rationale": raw["rationale"],
        "subject": raw.get("subject", raw.get("label", asset_id)),
        "background_strategy": strategy,
        "storage": rel_asset_paths(str(screen["id"]), asset_id),
        "reference_crop": f"assets/refs/{screen['id']}/{asset_id}-crop.png",
        "prompt_file": f"assets/asset-prompts/{screen['id']}/{asset_id}.md",
        "history": [{
            "round": review_round,
            "action": "proposed",
            "note": "Imported structured candidate.",
        }],
    }
    validate_asset(asset, screen=screen)
    return asset


def render_review_markdown(plan: dict[str, Any]) -> str:
    lines = ["# Pixsembly Asset Review", ""]
    lines.append(f"Project: {plan.get('project_name', '')}")
    lines.append(f"Status: {plan.get('status', 'draft')}")
    lines.append(f"Review round: {plan.get('review_round', 1)}")
    lines.append("")
    lines.append("## Proposed Assets")
    index = 1
    for screen in plan["screens"]:
        lines.append("")
        lines.append(f"### Screen: {screen['id']}")
        lines.append(f"Source image: `{screen['source_image']}`")
        lines.append(f"Canvas: {screen['width']} x {screen['height']}")
        for asset in screen["assets"]:
            bbox = asset.get("source_bbox", {})
            strategy = asset["background_strategy"]
            lines.append("")
            lines.append(f"#### {index}. {asset['id']}")
            lines.append(f"Status: {asset['status']}")
            lines.append(f"Category: {asset['category']}")
            if bbox:
                lines.append(f"Bounds: x={bbox['x']}, y={bbox['y']}, w={bbox['width']}, h={bbox['height']}")
            lines.append(f"Needs transparency: {str(strategy.get('needs_transparency')).lower()}")
            if strategy.get("color"):
                lines.append(f"Key color: {strategy['color']}")
            lines.append(f"Storage: `{asset['storage']['final_path']}`")
            lines.append("")
            lines.append("Reason:")
            lines.append(asset["rationale"])
            index += 1
    lines.append("")
    return "\n".join(lines)


def command_import_candidates(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    data = read_json(Path(args.candidates))
    screen = screen_by_id(plan, data["screen_id"])
    existing_ids = {asset["id"] for asset in screen["assets"]}
    imported = []
    for raw in data.get("assets", []):
        asset = normalize_asset(raw, screen=screen, review_round=int(plan.get("review_round", 1)))
        if asset["id"] in existing_ids:
            raise PixsemblyError(f"asset already exists: {asset['id']}")
        imported.append(asset)
    screen["assets"].extend(imported)
    validate_plan(plan)
    write_json(paths.assets_plan, plan)
    paths.assets_review.parent.mkdir(parents=True, exist_ok=True)
    paths.assets_review.write_text(render_review_markdown(plan), encoding="utf-8")
    print(f"imported {len(imported)} assets")
    print(f"wrote {paths.assets_review}")
    return 0
```

Modify `build_parser()` to add:

```python
    import_candidates = sub.add_parser("import-candidates", help="Import structured AI-proposed asset candidates.")
    import_candidates.add_argument("--project-root", default=".")
    import_candidates.add_argument("--candidates", required=True)
```

Modify `cli_main()` before the unknown-command branch:

```python
        if args.command == "import-candidates":
            return command_import_candidates(args)
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
rtk git add scripts/pixsembly_assets.py tests/test_pixsembly_assets.py
rtk git commit -m "feat: import Pixsembly asset candidates"
```

---

### Task 4: Add Review State Transitions

**Files:**
- Modify: `scripts/pixsembly_assets.py`
- Modify: `tests/test_pixsembly_assets.py`

- [ ] **Step 1: Add failing tests for confirm/reject/export-path updates**

Add helper and test:

```python
    def create_plan_with_one_candidate(self, root: Path) -> None:
        image_path = root / "home.png"
        candidates_path = root / "candidates.json"
        Image.new("RGB", (100, 80), "#345678").save(image_path)
        self.assertEqual(cli_main(["init", "--project-root", str(root), "--project-name", "demo", "--screen", f"home={image_path}"]), 0)
        candidates_path.write_text(json.dumps({
            "screen_id": "home",
            "assets": [{
                "id": "home-logo",
                "label": "Logo",
                "category": "logo",
                "source_bbox": {"x": 10, "y": 12, "width": 30, "height": 20},
                "rationale": "Brand mark should be preserved.",
                "background_strategy": {"needs_transparency": True, "mode": "key_color", "color": "#000000", "reason": "Black is absent."},
                "subject": "A blue logo mark."
            }]
        }), encoding="utf-8")
        self.assertEqual(cli_main(["import-candidates", "--project-root", str(root), "--candidates", str(candidates_path)]), 0)

    def test_review_command_confirms_rejects_and_records_export_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)

            exit_code = cli_main([
                "review",
                "--project-root",
                str(root),
                "--confirm",
                "home-logo",
                "--export",
                "home-logo=src/assets/logo.png",
            ])

            self.assertEqual(exit_code, 0)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            asset = plan["screens"][0]["assets"][0]
            self.assertEqual(asset["status"], "confirmed")
            self.assertEqual(asset["storage"]["user_requested_path"], "src/assets/logo.png")
            self.assertEqual(asset["storage"]["final_path"], "src/assets/logo.png")
            self.assertTrue(any(event["action"] == "confirmed" for event in asset["history"]))
            self.assertEqual(plan["review_round"], 2)
```

- [ ] **Step 2: Run the new test and verify it fails**

Run: `rtk python -m unittest tests.test_pixsembly_assets.PixsemblyAssetsCoreTests.test_review_command_confirms_rejects_and_records_export_path -v`

Expected: FAIL because `review` is not a known command.

- [ ] **Step 3: Implement review transitions**

Add:

```python
def find_asset(plan: dict[str, Any], asset_id: str) -> dict[str, Any]:
    for screen in plan["screens"]:
        for asset in screen["assets"]:
            if asset["id"] == asset_id:
                return asset
    raise PixsemblyError(f"unknown asset id: {asset_id}")


def parse_assignment(raw: str) -> tuple[str, str]:
    if "=" not in raw:
        raise PixsemblyError("assignment must look like asset-id=value")
    left, right = raw.split("=", 1)
    if not left.strip() or not right.strip():
        raise PixsemblyError("assignment cannot contain empty id or value")
    return left.strip(), right.strip()


def record_history(asset: dict[str, Any], *, round_number: int, action: str, note: str) -> None:
    asset.setdefault("history", []).append({"round": round_number, "action": action, "note": note})


def command_review(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    plan["review_round"] = int(plan.get("review_round", 1)) + 1
    round_number = int(plan["review_round"])
    for asset_id in args.confirm or []:
        asset = find_asset(plan, asset_id)
        asset["status"] = "confirmed"
        record_history(asset, round_number=round_number, action="confirmed", note="User confirmed asset.")
    for asset_id in args.reject or []:
        asset = find_asset(plan, asset_id)
        asset["status"] = "rejected"
        record_history(asset, round_number=round_number, action="rejected", note="User rejected asset.")
    for raw in args.export or []:
        asset_id, target_path = parse_assignment(raw)
        asset = find_asset(plan, asset_id)
        asset["storage"]["user_requested_path"] = target_path
        asset["storage"]["final_path"] = target_path
        asset["storage"]["copied_from_pixsembly"] = False
        record_history(asset, round_number=round_number, action="export_path_set", note=f"User requested {target_path}.")
    validate_plan(plan)
    write_json(paths.assets_plan, plan)
    paths.assets_review.write_text(render_review_markdown(plan), encoding="utf-8")
    print(f"updated review round {round_number}")
    return 0
```

Add parser:

```python
    review = sub.add_parser("review", help="Apply user review decisions to asset candidates.")
    review.add_argument("--project-root", default=".")
    review.add_argument("--confirm", action="append", default=[])
    review.add_argument("--reject", action="append", default=[])
    review.add_argument("--export", action="append", default=[], help="asset-id=path/to/export.png")
```

Add dispatch:

```python
        if args.command == "review":
            return command_review(args)
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
rtk git add scripts/pixsembly_assets.py tests/test_pixsembly_assets.py
rtk git commit -m "feat: apply Pixsembly asset review decisions"
```

---

### Task 5: Add Reference Crop Generation

**Files:**
- Modify: `scripts/pixsembly_assets.py`
- Modify: `tests/test_pixsembly_assets.py`

- [ ] **Step 1: Add failing test for crop generation**

Add:

```python
    def test_crop_refs_writes_only_reference_crops_not_source_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)

            exit_code = cli_main(["crop-refs", "--project-root", str(root)])

            self.assertEqual(exit_code, 0)
            crop = root / ".pixsembly" / "assets" / "refs" / "home" / "home-logo-crop.png"
            self.assertTrue(crop.exists())
            with Image.open(crop) as img:
                self.assertEqual(img.size, (30, 20))
            self.assertFalse((root / ".pixsembly" / "source").exists())
```

- [ ] **Step 2: Run the test and verify it fails**

Run: `rtk python -m unittest tests.test_pixsembly_assets.PixsemblyAssetsCoreTests.test_crop_refs_writes_only_reference_crops_not_source_copy -v`

Expected: FAIL because `crop-refs` is unknown.

- [ ] **Step 3: Implement reference crop generation**

Add:

```python
def abs_pixsembly_path(paths: WorkspacePaths, relative_path: str) -> Path:
    return paths.pixsembly_dir / relative_path


def crop_asset_reference(paths: WorkspacePaths, screen: dict[str, Any], asset: dict[str, Any]) -> Path:
    if "source_bbox" not in asset:
        raise PixsemblyError(f"asset has no source_bbox: {asset['id']}")
    source = Path(screen["source_image"])
    bbox = asset["source_bbox"]
    validate_source_bbox(bbox, canvas_width=int(screen["width"]), canvas_height=int(screen["height"]))
    target = abs_pixsembly_path(paths, asset["reference_crop"])
    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as img:
        x = int(bbox["x"])
        y = int(bbox["y"])
        width = int(bbox["width"])
        height = int(bbox["height"])
        img.crop((x, y, x + width, y + height)).save(target)
    return target


def command_crop_refs(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    count = 0
    for screen in plan["screens"]:
        for asset in screen["assets"]:
            if asset["status"] in {"confirmed", "prompt_ready", "generated_raw", "post_processed", "generated"} and "source_bbox" in asset:
                crop_asset_reference(paths, screen, asset)
                count += 1
    print(f"wrote {count} reference crops")
    return 0
```

Add parser:

```python
    crop_refs = sub.add_parser("crop-refs", help="Crop confirmed asset reference images from source mockups.")
    crop_refs.add_argument("--project-root", default=".")
```

Add dispatch:

```python
        if args.command == "crop-refs":
            return command_crop_refs(args)
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
rtk git add scripts/pixsembly_assets.py tests/test_pixsembly_assets.py
rtk git commit -m "feat: crop Pixsembly asset references"
```

---

### Task 6: Add Prompt and Summary Generation

**Files:**
- Modify: `scripts/pixsembly_assets.py`
- Modify: `tests/test_pixsembly_assets.py`

- [ ] **Step 1: Add failing tests for prompt and summary generation**

Add:

```python
    def test_generate_prompts_and_summary_for_confirmed_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)

            exit_code = cli_main(["write-prompts", "--project-root", str(root)])

            self.assertEqual(exit_code, 0)
            prompt_path = root / ".pixsembly" / "assets" / "asset-prompts" / "home" / "home-logo.md"
            summary_path = root / ".pixsembly" / "assets" / "reports" / "assets-summary.md"
            prompt = prompt_path.read_text(encoding="utf-8")
            summary = summary_path.read_text(encoding="utf-8")
            self.assertIn("# home-logo", prompt)
            self.assertIn("perfectly flat solid #000000 background", prompt)
            self.assertIn("No surrounding dashboard UI.", prompt)
            self.assertIn("home-logo", summary)
            self.assertIn("Key color: #000000", summary)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["screens"][0]["assets"][0]["status"], "prompt_ready")
```

- [ ] **Step 2: Run the test and verify it fails**

Run: `rtk python -m unittest tests.test_pixsembly_assets.PixsemblyAssetsCoreTests.test_generate_prompts_and_summary_for_confirmed_assets -v`

Expected: FAIL because `write-prompts` is unknown.

- [ ] **Step 3: Implement prompt and summary rendering**

Add:

```python
def render_prompt(asset: dict[str, Any]) -> str:
    strategy = asset["background_strategy"]
    subject = asset.get("subject", asset["label"])
    if strategy.get("needs_transparency") is True:
        key_color = strategy["color"]
        return "\n".join([
            f"# {asset['id']}",
            "",
            "## Goal",
            f"Recreate only {asset['label']} from the reference crop as a standalone image asset.",
            "",
            "## Reference",
            "Use the provided crop as visual reference for shape, composition, proportions, material, lighting, and style.",
            "",
            "## Subject",
            str(subject),
            "",
            "## Background",
            f"Place the subject on a perfectly flat solid {key_color} background for background removal.",
            f"The background must be one uniform {key_color} color with no shadows, gradients, texture, reflections, floor plane, or lighting variation.",
            f"Do not use {key_color} anywhere in the subject.",
            "",
            "## Constraints",
            "No surrounding dashboard UI.",
            "No text labels unless the asset is explicitly a wordmark.",
            "No border.",
            "No mockup frame.",
            "No watermark.",
            "Leave generous padding around the subject.",
            "Preserve the original asset's proportions and visual weight.",
            "",
        ])
    return "\n".join([
        f"# {asset['id']}",
        "",
        "## Goal",
        "Recreate the full rectangular visual asset from the reference crop.",
        "",
        "## Reference",
        "Use the provided crop as visual reference for color, texture density, lighting, and composition.",
        "",
        "## Subject",
        str(subject),
        "",
        "## Background",
        "Render as an opaque rectangular image. Do not use chroma key background. Do not add transparency.",
        "",
        "## Constraints",
        "Fill the entire canvas edge to edge.",
        "No unrelated UI controls.",
        "No watermark.",
        "",
    ])


def render_summary(plan: dict[str, Any]) -> str:
    lines = ["# Pixsembly Asset Summary", ""]
    lines.append("## Inputs")
    for screen in plan["screens"]:
        lines.append(f"- Screen: {screen['id']}")
        lines.append(f"- Source image: {screen['source_image']}")
        lines.append(f"- Canvas: {screen['width']} x {screen['height']}")
    lines.append("")
    lines.append("## Confirmed Assets")
    for screen in plan["screens"]:
        for asset in screen["assets"]:
            if asset["status"] not in {"confirmed", "prompt_ready", "generated_raw", "post_processed", "generated"}:
                continue
            strategy = asset["background_strategy"]
            lines.append("")
            lines.append(f"### {asset['id']}")
            lines.append(f"- Category: {asset['category']}")
            lines.append(f"- Transparency: {'yes' if strategy.get('needs_transparency') else 'no'}")
            if strategy.get("color"):
                lines.append(f"- Key color: {strategy['color']}")
            lines.append(f"- Reference crop: {asset.get('reference_crop', '')}")
            lines.append(f"- Prompt: {asset.get('prompt_file', '')}")
            lines.append(f"- Generated asset: {asset['storage']['final_path']}")
            lines.append(f"- Reason: {asset['rationale']}")
    rejected = [asset for screen in plan["screens"] for asset in screen["assets"] if asset["status"] == "rejected"]
    if rejected:
        lines.append("")
        lines.append("## Rejected Candidates")
        for asset in rejected:
            lines.append(f"- {asset['id']}: rejected during review.")
    lines.append("")
    lines.append("## Notes For Reconstruction")
    lines.append("- Use HTML/CSS for cards, text, buttons, navigation, and common icons.")
    lines.append("- Use generated assets as standalone image assets.")
    lines.append("- Use source bounding boxes only as initial reconstruction hints.")
    lines.append("")
    return "\n".join(lines)


def command_write_prompts(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    count = 0
    for screen in plan["screens"]:
        for asset in screen["assets"]:
            if asset["status"] == "confirmed":
                prompt_path = abs_pixsembly_path(paths, asset["prompt_file"])
                prompt_path.parent.mkdir(parents=True, exist_ok=True)
                prompt_path.write_text(render_prompt(asset), encoding="utf-8")
                asset["status"] = "prompt_ready"
                record_history(asset, round_number=int(plan.get("review_round", 1)), action="prompt_ready", note="Prompt file generated.")
                count += 1
    validate_plan(plan)
    write_json(paths.assets_plan, plan)
    paths.summary.parent.mkdir(parents=True, exist_ok=True)
    paths.summary.write_text(render_summary(plan), encoding="utf-8")
    print(f"wrote {count} prompts")
    print(f"wrote {paths.summary}")
    return 0
```

Add parser:

```python
    write_prompts = sub.add_parser("write-prompts", help="Write prompts for confirmed assets and refresh summary.")
    write_prompts.add_argument("--project-root", default=".")
```

Add dispatch:

```python
        if args.command == "write-prompts":
            return command_write_prompts(args)
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
rtk git add scripts/pixsembly_assets.py tests/test_pixsembly_assets.py
rtk git commit -m "feat: generate Pixsembly asset prompts"
```

---

### Task 7: Add Dry-Run and Real Generation Commands

**Files:**
- Modify: `scripts/pixsembly_assets.py`
- Modify: `tests/test_pixsembly_assets.py`

- [ ] **Step 1: Add failing tests for dry-run generation commands**

Add:

```python
    def test_generate_dry_run_records_draw_and_postprocess_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.create_plan_with_one_candidate(root)
            self.assertEqual(cli_main(["review", "--project-root", str(root), "--confirm", "home-logo"]), 0)
            self.assertEqual(cli_main(["crop-refs", "--project-root", str(root)]), 0)
            self.assertEqual(cli_main(["write-prompts", "--project-root", str(root)]), 0)

            exit_code = cli_main(["generate", "--project-root", str(root), "--dry-run"])

            self.assertEqual(exit_code, 0)
            plan = json.loads((root / ".pixsembly" / "assets" / "assets-plan.json").read_text(encoding="utf-8"))
            generation = plan["screens"][0]["assets"][0]["generation"]
            self.assertIn("scripts/ask_draw.sh", generation["draw_command"][0])
            self.assertIn("--ref", generation["draw_command"])
            self.assertIn("scripts/prepare_image_asset.py", generation["postprocess_command"][0])
            self.assertTrue(generation["dry_run"])
```

- [ ] **Step 2: Run the test and verify it fails**

Run: `rtk python -m unittest tests.test_pixsembly_assets.PixsemblyAssetsCoreTests.test_generate_dry_run_records_draw_and_postprocess_commands -v`

Expected: FAIL because `generate` is unknown.

- [ ] **Step 3: Implement generation command construction and optional execution**

Add:

```python
def repo_root_from_script() -> Path:
    return Path(__file__).resolve().parents[1]


def build_draw_command(paths: WorkspacePaths, asset: dict[str, Any]) -> list[str]:
    repo_root = repo_root_from_script()
    prompt_path = abs_pixsembly_path(paths, asset["prompt_file"])
    raw_path = abs_pixsembly_path(paths, asset["storage"]["raw_path"])
    command = [str(repo_root / "scripts" / "ask_draw.sh")]
    reference_crop = asset.get("reference_crop", "")
    if reference_crop:
        command.extend(["--ref", str(abs_pixsembly_path(paths, reference_crop))])
    command.extend([
        "--type",
        "square",
        "--name",
        asset["id"],
        "-o",
        str(raw_path if asset["background_strategy"].get("needs_transparency") else abs_pixsembly_path(paths, asset["storage"]["default_path"])),
        "--prompt",
        prompt_path.read_text(encoding="utf-8"),
    ])
    return command


def build_postprocess_command(paths: WorkspacePaths, asset: dict[str, Any]) -> list[str]:
    repo_root = repo_root_from_script()
    strategy = asset["background_strategy"]
    return [
        str(repo_root / "scripts" / "prepare_image_asset.py"),
        str(abs_pixsembly_path(paths, asset["storage"]["raw_path"])),
        str(abs_pixsembly_path(paths, asset["storage"]["default_path"])),
        "--key-color",
        strategy["color"],
        "--key-threshold",
        "62",
        "--feather",
        "54",
        "--despill",
        "--padding",
        "10",
    ]


def maybe_run(command: list[str], *, dry_run: bool) -> None:
    if dry_run:
        return
    subprocess.run(command, check=True)


def export_if_requested(paths: WorkspacePaths, asset: dict[str, Any], *, dry_run: bool) -> None:
    storage = asset["storage"]
    requested = storage.get("user_requested_path", "")
    if not requested:
        return
    source = abs_pixsembly_path(paths, storage["default_path"])
    target = Path(requested)
    if not target.is_absolute():
        target = paths.project_root / target
    if target.exists() and not dry_run:
        raise PixsemblyError(f"export target exists: {target}")
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        storage["copied_from_pixsembly"] = True
    storage["final_path"] = requested


def command_generate(args: argparse.Namespace) -> int:
    paths = default_paths(Path(args.project_root))
    plan = read_json(paths.assets_plan)
    count = 0
    for screen in plan["screens"]:
        for asset in screen["assets"]:
            if asset["status"] != "prompt_ready":
                continue
            draw_command = build_draw_command(paths, asset)
            postprocess_command = None
            asset["generation"] = {"dry_run": bool(args.dry_run), "draw_command": draw_command}
            maybe_run(draw_command, dry_run=args.dry_run)
            if asset["background_strategy"].get("needs_transparency"):
                asset["status"] = "generated_raw"
                postprocess_command = build_postprocess_command(paths, asset)
                asset["generation"]["postprocess_command"] = postprocess_command
                maybe_run(postprocess_command, dry_run=args.dry_run)
                asset["status"] = "post_processed"
            asset["status"] = "generated" if not args.dry_run else "prompt_ready"
            export_if_requested(paths, asset, dry_run=args.dry_run)
            count += 1
    validate_plan(plan)
    write_json(paths.assets_plan, plan)
    paths.summary.write_text(render_summary(plan), encoding="utf-8")
    print(f"processed {count} assets")
    return 0
```

Add parser:

```python
    generate = sub.add_parser("generate", help="Generate confirmed assets through ask_draw.sh and optional post-processing.")
    generate.add_argument("--project-root", default=".")
    generate.add_argument("--dry-run", action="store_true")
```

Add dispatch:

```python
        if args.command == "generate":
            return command_generate(args)
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
rtk git add scripts/pixsembly_assets.py tests/test_pixsembly_assets.py
rtk git commit -m "feat: orchestrate Pixsembly asset generation"
```

---

### Task 8: Add Skill Documentation Hook

**Files:**
- Modify: `SKILL.md`
- Test: `tests/test_pixsembly_assets.py`

- [ ] **Step 1: Add failing documentation smoke test**

Add:

```python
    def test_skill_document_mentions_pixsembly_assets_tool(self) -> None:
        text = Path("SKILL.md").read_text(encoding="utf-8")

        self.assertIn("pixsembly_assets.py", text)
        self.assertIn(".pixsembly/assets/assets-plan.json", text)
```

- [ ] **Step 2: Run the new test and verify it fails**

Run: `rtk python -m unittest tests.test_pixsembly_assets.PixsemblyAssetsCoreTests.test_skill_document_mentions_pixsembly_assets_tool -v`

Expected: FAIL because `SKILL.md` does not mention `pixsembly_assets.py`.

- [ ] **Step 3: Document the assets-stage workflow in `SKILL.md`**

Append this section near the existing "设计稿还原为 HTML 的素材策略" section:

```markdown
---

## Pixsembly 素材拆分阶段

当用户已经确认设计稿图片，并希望拆分其中需要素材化的复杂视觉元素时，使用 `scripts/pixsembly_assets.py` 管理第二阶段产物。

默认规则：

- 完整源图不持久复制到 `.pixsembly/`。
- 所有阶段产物默认写入 `.pixsembly/assets/`。
- 核心计划文件是 `.pixsembly/assets/assets-plan.json`。
- 人工审核文档是 `.pixsembly/assets/assets-review.md`。
- 最终素材默认写入 `.pixsembly/assets/generated/<screen-id>/<asset-id>.png`。
- 生成素材图片只包含被拆分出来的元素本体，不保持原页面位置。
- `source_bbox` 只用于裁参考图、审核定位和第三阶段初始布局参考。
- 默认 key color 候选不包含 `#ffffff`。

典型命令：

```bash
scripts/pixsembly_assets.py init \
  --project-root /path/to/user-project \
  --project-name demo \
  --screen home=/absolute/path/to/home.png

scripts/pixsembly_assets.py import-candidates \
  --project-root /path/to/user-project \
  --candidates /path/to/candidates.json

scripts/pixsembly_assets.py review \
  --project-root /path/to/user-project \
  --confirm home-hero-illustration

scripts/pixsembly_assets.py crop-refs --project-root /path/to/user-project
scripts/pixsembly_assets.py write-prompts --project-root /path/to/user-project
scripts/pixsembly_assets.py generate --project-root /path/to/user-project --dry-run
```
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `rtk python -m unittest tests.test_pixsembly_assets -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
rtk git add SKILL.md tests/test_pixsembly_assets.py
rtk git commit -m "docs: document Pixsembly assets workflow"
```

---

### Task 9: Final Verification

**Files:**
- No code changes expected.

- [ ] **Step 1: Run the full unit test suite**

Run: `rtk python -m unittest discover -v`

Expected: all tests pass, including existing `tests.test_image_providers` and new `tests.test_pixsembly_assets`.

- [ ] **Step 2: Run a manual dry-run workflow in a temp directory**

Run:

```bash
rtk python - <<'PY'
from pathlib import Path
from PIL import Image
root = Path('/tmp/pixsembly-assets-smoke')
root.mkdir(parents=True, exist_ok=True)
Image.new('RGB', (120, 80), '#234567').save(root / 'home.png')
(root / 'candidates.json').write_text('''{
  "screen_id": "home",
  "assets": [{
    "id": "home-hero",
    "label": "Hero art",
    "category": "complex_illustration",
    "source_bbox": {"x": 10, "y": 10, "width": 50, "height": 40},
    "rationale": "Complex illustration should become a standalone asset.",
    "background_strategy": {"needs_transparency": true, "mode": "key_color", "color": "#ff00ff", "reason": "Magenta is absent."},
    "subject": "A blue abstract hero illustration."
  }]
}''', encoding='utf-8')
PY
rtk scripts/pixsembly_assets.py init --project-root /tmp/pixsembly-assets-smoke --project-name smoke --screen home=/tmp/pixsembly-assets-smoke/home.png
rtk scripts/pixsembly_assets.py import-candidates --project-root /tmp/pixsembly-assets-smoke --candidates /tmp/pixsembly-assets-smoke/candidates.json
rtk scripts/pixsembly_assets.py review --project-root /tmp/pixsembly-assets-smoke --confirm home-hero
rtk scripts/pixsembly_assets.py crop-refs --project-root /tmp/pixsembly-assets-smoke
rtk scripts/pixsembly_assets.py write-prompts --project-root /tmp/pixsembly-assets-smoke
rtk scripts/pixsembly_assets.py generate --project-root /tmp/pixsembly-assets-smoke --dry-run
rtk find /tmp/pixsembly-assets-smoke/.pixsembly -maxdepth 5 -type f | sort
```

Expected files include:

```text
/tmp/pixsembly-assets-smoke/.pixsembly/project.json
/tmp/pixsembly-assets-smoke/.pixsembly/assets/assets-plan.json
/tmp/pixsembly-assets-smoke/.pixsembly/assets/assets-review.md
/tmp/pixsembly-assets-smoke/.pixsembly/assets/asset-prompts/home/home-hero.md
/tmp/pixsembly-assets-smoke/.pixsembly/assets/refs/home/home-hero-crop.png
/tmp/pixsembly-assets-smoke/.pixsembly/assets/reports/assets-summary.md
```

Expected files do not include:

```text
/tmp/pixsembly-assets-smoke/.pixsembly/source/
```

- [ ] **Step 3: Inspect git status**

Run: `rtk git status --short`

Expected: only intentional files are modified or untracked.

- [ ] **Step 4: Commit any verification-only documentation adjustments if needed**

If Step 1 and Step 2 pass and no files changed, do not create a commit. If a small documentation correction was required:

```bash
rtk git add <changed-doc-file>
rtk git commit -m "docs: clarify Pixsembly assets verification"
```

---

## Self-Review

Spec coverage:

- `.pixsembly/` workspace and no persistent source copy: Tasks 1, 2, 5, and 9.
- Structured `assets-plan.json`: Tasks 1, 2, 3, and 4.
- Human `assets-review.md`: Task 3 and Task 4.
- Default split boundary is represented as candidate import rather than automatic computer vision: Task 3. The agent/skill supplies structured candidates; the script validates and persists them.
- `source_bbox` reference-crop and layout-hint semantics: Tasks 3 and 5.
- Review loop with multiple rounds and history: Task 4.
- Background strategy and no default `#ffffff`: Tasks 1 and 2.
- Prompt generation templates: Task 6.
- Image generation and transparency post-processing orchestration: Task 7.
- Storage/export path behavior: Task 4 and Task 7.
- Summary document: Task 6 and Task 7.
- Error handling through `PixsemblyError`: Tasks 1, 2, 4, 5, and 7.
- Tests for schema, states, key color, bbox, paths, export paths, idempotent-safe behavior, prompt generation, and dry-run commands: Tasks 1 through 9.

The plan intentionally does not implement automatic visual AI analysis inside Python. That reasoning belongs to the agent skill; this implementation creates deterministic tooling for the structured outputs of that reasoning.
