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

from scripts.pixsembly_contracts import atomic_write_json, read_json, sha256_file, validate_manifest


STAGES = ("design", "assets", "ui-ir", "frontend", "verification")


def _manifest_path(project_root: Path, stage: str) -> Path:
    return project_root / ".pixsembly" / stage / "manifest.json"


def _manifest(project_root: Path, stage: str) -> dict | None:
    path = _manifest_path(project_root, stage)
    if not path.exists():
        return None
    value = read_json(path)
    try:
        validate_manifest(value)
    except ValueError as error:
        value["__invalid__"] = str(error)
    return value


def _specialist(name: str, **extra: str) -> dict[str, str]:
    return {"action": "run_specialist", "skill": name, **extra}


def _output_ready(manifest: dict, kind: str) -> bool:
    matching = [item for item in manifest["outputs"] if item.get("kind") == kind]
    return bool(matching) and matching[-1].get("status") == "completed"


def _invalid_manifest(stage: str, manifest: dict) -> dict[str, str] | None:
    reason = manifest.get("__invalid__")
    if reason:
        return {"action": "invalid_state", "stage": stage, "reason": reason}
    return None


def _approval_gate(manifest: dict, stage: str, request_action: str) -> dict[str, str] | None:
    approval = manifest["approval"]
    expected_approver = "automation" if manifest["mode"] == "automatic" else "user"
    if (
        approval["required"] is True
        and approval["status"] == "approved"
        and approval["approved_by"] == expected_approver
    ):
        return None
    if approval["required"] is True and approval["status"] == "pending":
        return {"action": request_action, "stage": stage}
    return {
        "action": "invalid_state",
        "stage": stage,
        "reason": f"approval gate requires approved_by {expected_approver}",
    }


def _correction_file(project_root: Path, manifest: dict) -> str | None:
    allowed_root = (project_root / ".pixsembly" / "verification" / "runs").resolve()
    for output in reversed(manifest["outputs"]):
        if (
            output.get("kind") != "visual_corrections"
            or output.get("status") != "completed"
            or output.get("schema_version") != "1.0"
        ):
            continue
        path = output.get("path")
        if not isinstance(path, str):
            continue
        candidate = (project_root / path).resolve()
        if not candidate.is_relative_to(allowed_root) or candidate.parent == allowed_root:
            continue
        if not candidate.is_file():
            continue
        expected = output.get("sha256")
        if expected is not None and expected != f"sha256:{sha256_file(candidate)}":
            continue
        return path
    return None


def next_action(project_root: Path) -> dict[str, str]:
    """Return the one next workflow action from persisted manifests."""
    design = _manifest(project_root, "design")
    if design is None:
        return _specialist("writing-design-prompts")
    invalid = _invalid_manifest("design", design)
    if invalid:
        return invalid
    if design["status"] in {"not_started", "stale", "failed"}:
        return _specialist("writing-design-prompts")
    if not _output_ready(design, "ui_mockup"):
        if not _output_ready(design, "design_prompt"):
            return _specialist("writing-design-prompts")
        return _specialist("generating-ui-mockups")
    gate = _approval_gate(design, "design", "request_mockup_approval")
    if gate:
        return gate

    assets = _manifest(project_root, "assets")
    if assets is None:
        return _specialist("planning-image-assets")
    invalid = _invalid_manifest("assets", assets)
    if invalid:
        return invalid
    if assets["status"] in {"not_started", "stale", "failed"}:
        return _specialist("planning-image-assets")
    ui_ir = _manifest(project_root, "ui-ir")
    ui_ir_ready = (
        ui_ir is not None
        and _invalid_manifest("ui-ir", ui_ir) is None
        and ui_ir["status"] == "completed"
        and _output_ready(ui_ir, "ui_ir")
        and _output_ready(ui_ir, "ui_ir_validation")
    )
    if not (_output_ready(assets, "prepared_asset") and ui_ir_ready):
        if not _output_ready(assets, "asset_plan"):
            return _specialist("planning-image-assets")
        gate = _approval_gate(assets, "assets", "request_asset_plan_approval")
        if gate:
            return gate
        if not _output_ready(assets, "asset_prompt"):
            return _specialist("writing-asset-prompts")
        if not (_output_ready(assets, "raw_asset") or _output_ready(assets, "asset_raw")):
            return _specialist("generating-image-assets")
        if not _output_ready(assets, "prepared_asset"):
            return _specialist("preparing-transparent-assets")

    if ui_ir is None:
        return _specialist("extracting-ui-ir")
    invalid = _invalid_manifest("ui-ir", ui_ir)
    if invalid:
        return invalid
    if ui_ir["status"] in {"not_started", "stale", "failed"}:
        return _specialist("extracting-ui-ir")
    if not _output_ready(ui_ir, "ui_ir"):
        return _specialist("extracting-ui-ir")
    if not _output_ready(ui_ir, "ui_ir_validation"):
        return _specialist("validating-ui-ir")

    frontend = _manifest(project_root, "frontend")
    if frontend is not None:
        invalid = _invalid_manifest("frontend", frontend)
        if invalid:
            return invalid
    if (
        frontend is None
        or frontend["status"] in {"not_started", "stale", "failed"}
        or not _output_ready(frontend, "frontend_source")
    ):
        return _specialist("generating-frontend")

    verification = _manifest(project_root, "verification")
    if verification is not None:
        invalid = _invalid_manifest("verification", verification)
        if invalid:
            return invalid
    if verification is None or verification["status"] in {"not_started", "running", "stale"}:
        return _specialist("verifying-visual-fidelity")
    if verification["status"] == "failed":
        correction = _correction_file(project_root, verification)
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
        return {"action": "approval_recorded", "stage": stage, "approved_by": "automation"}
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
