#!/usr/bin/env python3
"""Deterministic state routing for the Pixsembly workflow."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from scripts.pixsembly_contracts import atomic_write_json, read_json, sha256_file, validate_manifest


STAGES = ("design", "assets", "ui-ir", "frontend", "verification")
RETRY_AUTHORIZATION_KEYS = {"kind", "status", "schema_version", "screen_id", "asset_id", "mode", "actor",
    "prior_attempt_count", "prior_contract_checksum", "prior_contract_revision", "failure_path", "failure_checksum",
    "next_candidate", "next_contract_path", "next_contract_checksum", "next_contract_revision",
    "additional_attempt_budget", "consumed_count"}
CHECKSUM = re.compile(r"^sha256:[0-9a-f]{64}$")


def _manifest_path(project_root: Path, stage: str) -> Path:
    return project_root / ".pixsembly" / stage / "manifest.json"


def _manifest(project_root: Path, stage: str) -> dict | None:
    path = _manifest_path(project_root, stage)
    if not path.exists():
        return None
    value = read_json(path)
    try:
        validate_manifest(value)
        if value["schema_version"] != "1.0" or value["stage"] != stage:
            raise ValueError(f"manifest identity does not match stage {stage}")
    except ValueError as error:
        value["__invalid__"] = str(error)
    return value


def _specialist(name: str, **extra: str) -> dict[str, str]:
    return {"action": "run_specialist", "skill": name, **extra}


def _output_ready(manifest: dict, kind: str) -> bool:
    matching = [item for item in manifest["outputs"] if item.get("kind") == kind]
    return bool(matching) and matching[-1].get("status") == "completed"


def _artifact_path(project_root: Path, value: object) -> Path | None:
    if not isinstance(value, str):
        return None
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    base = project_root if relative.parts[:1] == (".pixsembly",) else project_root / ".pixsembly"
    candidate = (base / relative).resolve()
    boundary = (project_root / ".pixsembly").resolve()
    return candidate if candidate.is_relative_to(boundary) else None


def _verified_output(project_root: Path, manifest: dict, kind: str) -> dict | None:
    for item in reversed(manifest["outputs"]):
        if item.get("kind") != kind or item.get("status") != "completed":
            continue
        path = _artifact_path(project_root, item.get("path"))
        expected = item.get("checksum") or item.get("sha256")
        if path is not None and path.is_file() and expected in {sha256_file(path), f"sha256:{sha256_file(path)}"}:
            return item
    return None


def _transparent_assets(project_root: Path, manifest: dict) -> bool:
    if any(item.get("kind") == "asset_prompt" and item.get("status") == "completed"
           and item.get("transparency_required") is True for item in manifest["outputs"]):
        return True
    plan_record = _verified_output(project_root, manifest, "asset_plan")
    if plan_record is None:
        return False
    try:
        plan = read_json(_artifact_path(project_root, plan_record["path"]))
        assets = [asset for screen in plan["screens"] for asset in screen["assets"] if asset.get("status") == "confirmed"]
    except (OSError, ValueError, TypeError, KeyError):
        return False
    opaque = {"full_bleed", "full-bleed", "background_image", "full_bleed_background"}
    return any(str(asset.get("category", "")).lower() not in opaque for asset in assets)


def _background_contract(project_root: Path, manifest: dict) -> dict | None:
    records = [item for item in manifest["outputs"] if item.get("kind") == "background_contract"
               and item.get("status") == "completed"]
    if len(records) != 1:
        return None
    record = records[0]
    path = _artifact_path(project_root, record.get("path"))
    expected = record.get("checksum")
    if path is None or not path.is_file() or expected not in {sha256_file(path), f"sha256:{sha256_file(path)}"}:
        return None
    try:
        contract = read_json(path)
    except (OSError, ValueError, TypeError):
        return None
    if (contract.get("schema_version") != "1.0" or contract.get("mode") != "key_color"
            or contract.get("screen_id") != record.get("screen_id")
            or contract.get("asset_id") != record.get("asset_id")
            or contract.get("revision") != record.get("revision")
            or contract.get("prompt_checksum") is None):
        return None
    return {"record": record, "value": contract}


def _raw_background_validation(project_root: Path, manifest: dict, contract: dict) -> tuple[str, str | None]:
    raw = _verified_output(project_root, manifest, "asset_raw") or _verified_output(project_root, manifest, "raw_asset")
    if raw is None:
        return "missing", None
    raw_path = _artifact_path(project_root, raw.get("path"))
    metadata_path = _artifact_path(project_root, raw.get("metadata_path") or f"{raw.get('path')}.json")
    if raw_path is None or metadata_path is None or not metadata_path.is_file():
        return "unbound", raw.get("asset_id")
    expected_metadata = raw.get("metadata_checksum")
    if expected_metadata is not None and expected_metadata not in {sha256_file(metadata_path), f"sha256:{sha256_file(metadata_path)}"}:
        return "unbound", raw.get("asset_id")
    try:
        metadata = read_json(metadata_path)
    except (OSError, ValueError, TypeError):
        return "unbound", raw.get("asset_id")
    validation = metadata.get("background_validation")
    record = contract["record"]
    raw_checksum = raw.get("checksum") or raw.get("sha256")
    if (not isinstance(validation, dict) or metadata.get("schema_version") != "1.0"
            or metadata.get("screen_id") != record.get("screen_id")
            or metadata.get("asset_id") != record.get("asset_id")
            or metadata.get("background_contract_checksum") != record.get("checksum")
            or metadata.get("output_checksum") != raw_checksum
            or validation.get("raw_checksum") != raw_checksum
            or validation.get("contract_checksum") != record.get("checksum")
            or validation.get("prompt_checksum") != contract["value"].get("prompt_checksum")):
        return "unbound", raw.get("asset_id")
    return str(validation.get("status")), str(raw.get("asset_id") or record.get("asset_id"))


def _retry_authorized(manifest: dict, asset_id: str | None) -> bool:
    expected_actor = "automation" if manifest["mode"] == "automatic" else "user"
    records = [item for item in manifest["outputs"] if item.get("kind") == "background_retry_authorization"
               and item.get("asset_id") == asset_id]
    if len(records) != 1:
        return False
    record = records[0]
    budget, consumed = record.get("additional_attempt_budget"), record.get("consumed_count")
    integers = ("prior_attempt_count", "prior_contract_revision", "next_contract_revision",
                "additional_attempt_budget", "consumed_count")
    return (set(record) == RETRY_AUTHORIZATION_KEYS
            and record.get("schema_version") == "1.0" and record.get("status") == "approved"
            and record.get("mode") == manifest["mode"] and record.get("actor") == expected_actor
            and all(isinstance(record.get(field), int) and not isinstance(record[field], bool) for field in integers)
            and record["prior_attempt_count"] >= 1 and record["prior_contract_revision"] >= 1
            and record["next_contract_revision"] > record["prior_contract_revision"]
            and isinstance(record.get("failure_path"), str) and ".." not in Path(record["failure_path"]).parts
            and isinstance(record.get("next_contract_path"), str) and ".." not in Path(record["next_contract_path"]).parts
            and all(isinstance(record.get(field), str) and CHECKSUM.fullmatch(record[field])
                    for field in ("prior_contract_checksum", "failure_checksum", "next_contract_checksum"))
            and isinstance(record.get("next_candidate"), str) and re.fullmatch(r"#[0-9a-f]{6}", record["next_candidate"])
            and isinstance(budget, int) and not isinstance(budget, bool) and budget > 0
            and isinstance(consumed, int) and not isinstance(consumed, bool) and 0 <= consumed < budget)


def _failed_background_asset(manifest: dict) -> str | None:
    failures = [item for item in manifest["outputs"] if item.get("kind") == "raw_generation_failure"
                and item.get("status") == "completed" and isinstance(item.get("asset_id"), str)]
    return failures[-1]["asset_id"] if failures else None


def _invalidate_asset_contract_drift(project_root: Path) -> None:
    path = _manifest_path(project_root, "assets")
    if not path.exists():
        return
    value = read_json(path)
    try:
        validate_manifest(value)
    except ValueError:
        return
    changed = False
    for item in value["outputs"]:
        if item.get("kind") != "background_contract" or item.get("status") != "completed":
            continue
        artifact = _artifact_path(project_root, item.get("path"))
        expected = item.get("checksum")
        actual = sha256_file(artifact) if artifact is not None and artifact.is_file() else None
        if expected not in {actual, f"sha256:{actual}" if actual else None}:
            item["status"] = "stale"
            changed = True
    if changed:
        for item in value["outputs"]:
            if item.get("kind") in {"asset_raw", "raw_asset", "prepared_asset", "raw_background_validation"}:
                item["status"] = "stale"
        value["revision"] += 1
        atomic_write_json(path, value)
        from scripts.pixsembly_contracts import invalidate_downstream
        invalidate_downstream(project_root, "assets")


def _validated_ui_ir_entry(project_root: Path, manifest: dict) -> bool:
    if manifest["status"] != "completed":
        return False
    ir = _verified_output(project_root, manifest, "ui_ir")
    validation = _verified_output(project_root, manifest, "ui_ir_validation")
    if ir is None or validation is None:
        return False
    try:
        report = read_json(_artifact_path(project_root, validation["path"]))
    except (OSError, ValueError, TypeError):
        return False
    ir_path = _artifact_path(project_root, ir["path"])
    return report.get("schema_version") == "1.0" and report.get("valid") is True and report.get("source_checksum") == f"sha256:{sha256_file(ir_path)}"


def _approved_assets_entry(manifest: dict) -> bool:
    expected_actor = "automation" if manifest["mode"] == "automatic" else "user"
    return manifest["status"] == "completed" and manifest["approval"] == {
        "required": True,
        "status": "approved",
        "approved_by": expected_actor,
    }


def _invalidate_changed_mockup(project_root: Path) -> None:
    path = _manifest_path(project_root, "design")
    if not path.exists():
        return
    value = read_json(path)
    try:
        validate_manifest(value)
    except ValueError:
        return
    changed = False
    for item in value["outputs"]:
        if item.get("kind") != "ui_mockup" or item.get("status") != "completed":
            continue
        artifact = _artifact_path(project_root, item.get("path"))
        expected = item.get("checksum") or item.get("sha256")
        if expected is None:
            continue
        actual = sha256_file(artifact) if artifact is not None and artifact.is_file() else None
        if expected not in {actual, f"sha256:{actual}" if actual else None}:
            item["status"] = "stale"
            changed = True
    if changed:
        value["revision"] += 1
        atomic_write_json(path, value)
        from scripts.pixsembly_contracts import invalidate_downstream
        invalidate_downstream(project_root, "design")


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
        candidate = _artifact_path(project_root, path)
        if candidate is None:
            continue
        if not candidate.is_relative_to(allowed_root) or candidate.parent == allowed_root:
            continue
        if not candidate.is_file():
            continue
        expected = output.get("checksum") or output.get("sha256")
        if expected is not None and expected not in {sha256_file(candidate), f"sha256:{sha256_file(candidate)}"}:
            continue
        return candidate.relative_to(project_root.resolve()).as_posix()
    return None


def _route_frontend_and_verification(project_root: Path) -> dict[str, str]:
    frontend = _manifest(project_root, "frontend")
    if frontend is not None:
        invalid = _invalid_manifest("frontend", frontend)
        if invalid:
            return invalid
    if frontend is None or frontend["status"] in {"not_started", "stale", "failed"} or not _output_ready(frontend, "frontend_source"):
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
        return _specialist("generating-frontend", correction_file=correction) if correction else _specialist("verifying-visual-fidelity")
    return {"action": "complete", "stage": "verification"}


def next_action(project_root: Path) -> dict[str, str]:
    """Return the one next workflow action from persisted manifests."""
    _invalidate_changed_mockup(project_root)
    _invalidate_asset_contract_drift(project_root)
    entry_assets = _manifest(project_root, "assets")
    entry_ui_ir = _manifest(project_root, "ui-ir")
    if entry_assets is not None and _invalid_manifest("assets", entry_assets) is None and _transparent_assets(project_root, entry_assets):
        entry_contract = _background_contract(project_root, entry_assets)
        if entry_contract is None:
            return _specialist("writing-asset-prompts")
        failed_asset = _failed_background_asset(entry_assets)
        if failed_asset is not None and not (_verified_output(project_root, entry_assets, "asset_raw") or _verified_output(project_root, entry_assets, "raw_asset")):
            if _retry_authorized(entry_assets, failed_asset):
                return _specialist("generating-image-assets")
            if entry_assets["mode"] == "interactive":
                return {"action": "request_background_retry_approval", "stage": "assets", "asset_id": failed_asset}
            return {"action": "invalid_state", "stage": "assets", "reason": "background retry requires explicit unspent authority"}
        if _verified_output(project_root, entry_assets, "asset_raw") or _verified_output(project_root, entry_assets, "raw_asset"):
            validation, asset_id = _raw_background_validation(project_root, entry_assets, entry_contract)
            if validation != "passed":
                if validation == "failed" and _retry_authorized(entry_assets, asset_id):
                    return _specialist("generating-image-assets")
                if validation == "failed" and entry_assets["mode"] == "interactive":
                    return {"action": "request_background_retry_approval", "stage": "assets", "asset_id": asset_id}
                return {"action": "invalid_state", "stage": "assets", "reason": "raw background validation is missing, stale, or unbound"}
    if (
        entry_assets is not None
        and entry_ui_ir is not None
        and _invalid_manifest("assets", entry_assets) is None
        and _invalid_manifest("ui-ir", entry_ui_ir) is None
        and _approved_assets_entry(entry_assets)
        and _verified_output(project_root, entry_assets, "prepared_asset") is not None
        and _validated_ui_ir_entry(project_root, entry_ui_ir)
    ):
        return _route_frontend_and_verification(project_root)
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
    if not _output_ready(design, "design_prompt") and _verified_output(project_root, design, "ui_mockup") is None:
        return _specialist("writing-design-prompts")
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
        and _validated_ui_ir_entry(project_root, ui_ir)
    )
    prepared_entry = _verified_output(project_root, assets, "prepared_asset") is not None
    if not (prepared_entry and ui_ir_ready):
        if not _output_ready(assets, "asset_plan"):
            return _specialist("planning-image-assets")
        gate = _approval_gate(assets, "assets", "request_asset_plan_approval")
        if gate:
            return gate
        if not _output_ready(assets, "asset_prompt"):
            return _specialist("writing-asset-prompts")
        transparent = _transparent_assets(project_root, assets)
        contract = _background_contract(project_root, assets) if transparent else None
        if transparent and contract is None:
            return _specialist("writing-asset-prompts")
        if not (_output_ready(assets, "raw_asset") or _output_ready(assets, "asset_raw")):
            failed_asset = _failed_background_asset(assets)
            if failed_asset is not None:
                if _retry_authorized(assets, failed_asset):
                    return _specialist("generating-image-assets")
                if assets["mode"] == "interactive":
                    return {"action": "request_background_retry_approval", "stage": "assets", "asset_id": failed_asset}
                return {"action": "invalid_state", "stage": "assets", "reason": "background retry requires explicit unspent authority"}
            return _specialist("generating-image-assets")
        if contract is not None:
            validation, asset_id = _raw_background_validation(project_root, assets, contract)
            if validation != "passed":
                if validation == "failed":
                    if _retry_authorized(assets, asset_id):
                        return _specialist("generating-image-assets")
                    if assets["mode"] == "interactive":
                        return {"action": "request_background_retry_approval", "stage": "assets", "asset_id": asset_id}
                return {"action": "invalid_state", "stage": "assets", "reason": "raw background validation is missing, stale, or unbound"}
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
    if not _validated_ui_ir_entry(project_root, ui_ir):
        return _specialist("validating-ui-ir")

    return _route_frontend_and_verification(project_root)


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
