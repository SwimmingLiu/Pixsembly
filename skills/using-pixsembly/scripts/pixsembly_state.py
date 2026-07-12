#!/usr/bin/env python3
"""Deterministic state routing for the Pixsembly workflow."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from scripts.pixsembly_contracts import atomic_write_json, read_json, validate_manifest


STAGES = ("design", "assets", "ui-ir", "frontend", "verification")


def _manifest_path(project_root: Path, stage: str) -> Path:
    return project_root / ".pixsembly" / stage / "manifest.json"


def _manifest(project_root: Path, stage: str) -> dict | None:
    path = _manifest_path(project_root, stage)
    if not path.exists():
        return None
    value = read_json(path)
    validate_manifest(value)
    return value


def _specialist(name: str, **extra: str) -> dict[str, str]:
    return {"action": "run_specialist", "skill": name, **extra}


def _correction_file(manifest: dict) -> str | None:
    for output in reversed(manifest["outputs"]):
        path = output.get("path")
        if isinstance(path, str) and "correction" in Path(path).name.lower():
            return path
    return None


def next_action(project_root: Path) -> dict[str, str]:
    """Return the one next workflow action from persisted manifests."""
    design = _manifest(project_root, "design")
    if design is None or design["status"] in {"not_started", "stale", "failed"}:
        return _specialist("writing-design-prompts")
    if design["status"] == "awaiting_approval":
        return {"action": "request_mockup_approval", "stage": "design"}
    if design["status"] != "completed":
        return _specialist("generating-ui-mockups")

    assets = _manifest(project_root, "assets")
    if assets is None or assets["status"] in {"not_started", "stale", "failed"}:
        return _specialist("planning-image-assets")
    if assets["status"] == "awaiting_approval":
        return {"action": "request_asset_plan_approval", "stage": "assets"}
    if assets["status"] != "completed":
        return _specialist("planning-image-assets")

    ui_ir = _manifest(project_root, "ui-ir")
    if ui_ir is None or ui_ir["status"] in {"not_started", "stale", "failed"}:
        return _specialist("extracting-ui-ir")
    if ui_ir["status"] != "completed":
        return _specialist("validating-ui-ir")

    frontend = _manifest(project_root, "frontend")
    if frontend is None or frontend["status"] != "completed":
        return _specialist("generating-frontend")

    verification = _manifest(project_root, "verification")
    if verification is None or verification["status"] in {"not_started", "running", "stale"}:
        return _specialist("verifying-visual-fidelity")
    if verification["status"] == "failed":
        correction = _correction_file(verification)
        if correction:
            return _specialist("generating-frontend", correction_file=correction)
        return _specialist("verifying-visual-fidelity")
    return {"action": "complete", "stage": "verification"}


def approve_stage(project_root: Path, stage: str, approved_by: str) -> None:
    """Approve a pending workflow gate and persist its provenance."""
    if stage not in {"design", "assets"}:
        raise ValueError(f"stage has no approval gate: {stage!r}")
    path = _manifest_path(project_root, stage)
    value = read_json(path)
    validate_manifest(value)
    if value["status"] != "awaiting_approval" or not value["approval"]["required"]:
        raise ValueError(f"stage is not awaiting required approval: {stage!r}")
    if approved_by not in {"user", "automation"}:
        raise ValueError("approved_by must be 'user' or 'automation'")
    value["approval"]["status"] = "approved"
    value["approval"]["approved_by"] = approved_by
    value["status"] = "completed"
    value["mode"] = "automatic" if approved_by == "automation" else "interactive"
    value["revision"] += 1
    validate_manifest(value)
    atomic_write_json(path, value)


def status(project_root: Path) -> dict[str, str]:
    return {
        stage: (_manifest(project_root, stage) or {"status": "not_started"})["status"]
        for stage in STAGES
    }


def _automatic(project_root: Path) -> dict[str, str]:
    action = next_action(project_root)
    if action["action"].startswith("request_"):
        stage = action["stage"]
        approve_stage(project_root, stage, "automation")
        return {"stage": stage, "approved_by": "automation", **next_action(project_root)}
    return action


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "next", "automatic"):
        command = subparsers.add_parser(name)
        command.add_argument("project_root", type=Path)
    approve = subparsers.add_parser("approve")
    approve.add_argument("project_root", type=Path)
    approve.add_argument("stage", choices=("design", "assets"))
    approve.add_argument("--approved-by", choices=("user", "automation"), default="user")
    args = parser.parse_args(argv)

    if args.command == "status":
        result = status(args.project_root)
    elif args.command == "next":
        result = next_action(args.project_root)
    elif args.command == "automatic":
        result = _automatic(args.project_root)
    else:
        approve_stage(args.project_root, args.stage, args.approved_by)
        result = {"stage": args.stage, "approved_by": args.approved_by}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
