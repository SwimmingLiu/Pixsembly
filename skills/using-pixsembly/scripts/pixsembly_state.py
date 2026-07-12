#!/usr/bin/env python3
"""Deterministic state routing for the Pixsembly workflow."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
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
SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
PALETTE = {"#00ff00", "#ff00ff", "#00ffff", "#0000ff", "#ff0000", "#ffff00"}
CONTRACT_KEYS = {"schema_version", "revision", "screen_id", "asset_id", "mode", "selected_color",
    "threshold_delta_e", "feather_delta_e", "edge_contract", "padding", "despill", "material_risks",
    "candidates", "reference_crop", "reference_checksum", "prompt_path", "prompt_checksum"}
CANDIDATE_KEYS = {"color", "minimum_delta_e", "edge_minimum_delta_e", "conflict_ratio",
    "minimum_required_delta_e", "dominant_minimum_delta_e", "protected_minimum_delta_e",
    "score", "decision", "reason"}
METADATA_KEYS = {"schema_version", "state", "attempts", "screen_id", "asset_id", "prompt_path",
    "prompt_checksum", "reference_crop", "reference_checksum", "provider", "model", "mime_type",
    "background_contract_path", "background_contract_checksum", "background_validation",
    "output_path", "output_checksum"}
VALIDATION_KEYS = {"status", "failure_code", "measurements", "raw_checksum", "prompt_checksum", "contract_checksum"}
MEASUREMENT_KEYS = {"border_coverage", "minimum_border_delta_e", "maximum_border_delta_e",
    "connected_background_ratio", "disconnected_key_pixels", "foreground_pixels", "largest_foreground_component"}
BASE_MEASUREMENTS = {"border_coverage", "minimum_border_delta_e", "maximum_border_delta_e"}
FULL_MEASUREMENTS = MEASUREMENT_KEYS
FAILURE_KEYS = {"schema_version", "screen_id", "asset_id", "contract_path", "contract_checksum",
    "contract_revision", "candidate", "raw_attempt_count", "failure_code", "raw_checksum", "details"}
FAILURE_CODES = {"provider_exhausted", "background_not_uniform", "key_color_absent", "subject_color_conflict", "ambiguous_boundary"}
# Conservative CIE76 ceiling for raw sRGB border measurements. Candidate
# evidence remains governed by its separate 0..200 public contract.
MAX_CIE76_SRGB = 300.0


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


def _safe_read(project_root: Path, relative: object) -> bytes | None:
    if not isinstance(relative, str):
        return None
    parts = Path(relative).parts
    if not parts or Path(relative).is_absolute() or ".." in parts or parts[0] != "assets":
        return None
    try:
        current = os.open(project_root / ".pixsembly", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for component in parts[:-1]:
                following = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                os.close(current); current = following
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=current)
            try:
                chunks = []
                while chunk := os.read(fd, 65536): chunks.append(chunk)
                return b"".join(chunks)
            finally: os.close(fd)
        finally: os.close(current)
    except OSError:
        return None


def _digest(content: bytes | None) -> str | None:
    return "sha256:" + hashlib.sha256(content).hexdigest() if content is not None else None


def _strict_contract(value: object, screen_id: str, asset_id: str) -> bool:
    if not isinstance(value, dict) or set(value) != CONTRACT_KEYS or value.get("schema_version") != "1.0" or value.get("mode") != "key_color": return False
    revision=value.get("revision")
    if not isinstance(revision,int) or isinstance(revision,bool) or revision < 1 or value.get("screen_id") != screen_id or value.get("asset_id") != asset_id: return False
    if value.get("selected_color") not in PALETTE: return False
    for field in ("threshold_delta_e","feather_delta_e"):
        number=value.get(field)
        if not isinstance(number,(int,float)) or isinstance(number,bool) or not math.isfinite(number) or not 0 <= number <= 200: return False
    if value["threshold_delta_e"] <= 0: return False
    if not isinstance(value.get("edge_contract"),int) or isinstance(value["edge_contract"],bool) or not 0 <= value["edge_contract"] <= 8: return False
    if not isinstance(value.get("padding"),int) or isinstance(value["padding"],bool) or not 0 <= value["padding"] <= 4096 or not isinstance(value.get("despill"),bool): return False
    risks=value.get("material_risks")
    if not isinstance(risks,list) or any(not isinstance(x,str) or not x.strip() for x in risks) or len(set(risks)) != len(risks): return False
    candidates=value.get("candidates")
    if not isinstance(candidates,list) or len(candidates)!=6 or any(not isinstance(x,dict) or set(x)!=CANDIDATE_KEYS for x in candidates): return False
    if {x.get("color") for x in candidates} != PALETTE: return False
    selected=[]
    for item in candidates:
        for field in ("minimum_delta_e","edge_minimum_delta_e","minimum_required_delta_e","dominant_minimum_delta_e","protected_minimum_delta_e"):
            number=item.get(field)
            if not isinstance(number,(int,float)) or isinstance(number,bool) or not math.isfinite(number) or not 0 <= number <= 200: return False
        score=item.get("score")
        if not isinstance(score,(int,float)) or isinstance(score,bool) or not math.isfinite(score): return False
        ratio=item.get("conflict_ratio")
        if not isinstance(ratio,(int,float)) or isinstance(ratio,bool) or not math.isfinite(ratio) or not 0 <= ratio <= 1: return False
        if item.get("decision") not in {"selected","rejected"} or not isinstance(item.get("reason"),str) or not item["reason"].strip(): return False
        if item["decision"] == "selected": selected.append(item["color"])
    return (selected == [value["selected_color"]]
        and value.get("reference_crop") == f"assets/refs/{screen_id}/{asset_id}-crop.png"
        and value.get("prompt_path") == f"assets/prompts/{screen_id}/{asset_id}.r{revision}.md"
        and all(isinstance(value.get(field),str) and CHECKSUM.fullmatch(value[field]) for field in ("reference_checksum","prompt_checksum")))


def _background_contracts(project_root: Path, manifest: dict) -> dict[tuple[str,str], dict] | None:
    grouped: dict[tuple[str,str], list[dict]] = {}
    for item in manifest["outputs"]:
        if item.get("kind") == "background_contract" and item.get("status") == "completed":
            key=(item.get("screen_id"),item.get("asset_id"))
            if not all(isinstance(x,str) and SAFE.fullmatch(x) for x in key): return None
            grouped.setdefault(key,[]).append(item)
    if not grouped or any(len(records)!=1 for records in grouped.values()): return None
    plan_record=_verified_output(project_root,manifest,"asset_plan")
    if plan_record is not None:
        try:
            plan=json.loads(_safe_read(project_root,plan_record["path"])); opaque={"full_bleed","full-bleed","background_image","full_bleed_background"}
            expected={(screen["id"],asset["id"]) for screen in plan["screens"] for asset in screen["assets"]
                      if asset.get("status")=="confirmed" and str(asset.get("category","")).lower() not in opaque}
        except (TypeError,KeyError,json.JSONDecodeError): return None
        if set(grouped)!=expected: return None
    result={}
    for (screen_id,asset_id), records in sorted(grouped.items()):
        record=records[0]; revision=record.get("revision")
        expected_path=f"assets/background-contracts/{screen_id}/{asset_id}.r{revision}.json"
        if not isinstance(revision,int) or isinstance(revision,bool) or revision < 1 or record.get("path") != expected_path or not CHECKSUM.fullmatch(str(record.get("checksum",""))): return None
        content=_safe_read(project_root,expected_path)
        if _digest(content) != record["checksum"]: return None
        try: value=json.loads(content)
        except (TypeError, json.JSONDecodeError): return None
        if not _strict_contract(value,screen_id,asset_id): return None
        prompt=_safe_read(project_root,value["prompt_path"]); reference=_safe_read(project_root,value["reference_crop"])
        if _digest(prompt)!=value["prompt_checksum"] or _digest(reference)!=value["reference_checksum"]: return None
        prompts=[x for x in manifest["outputs"] if x.get("kind")=="asset_prompt" and x.get("status")=="completed" and x.get("screen_id")==screen_id and x.get("asset_id")==asset_id]
        if len(prompts)!=1 or prompts[0].get("path")!=value["prompt_path"] or prompts[0].get("checksum")!=value["prompt_checksum"]: return None
        result[(screen_id,asset_id)]={"record":record,"value":value}
    return result


def _strict_validation(value: object, contract: dict, raw_checksum: str) -> str | None:
    if not isinstance(value,dict) or set(value)!=VALIDATION_KEYS or value.get("status") not in {"passed","failed"}: return None
    if value.get("failure_code") not in ({None} if value["status"]=="passed" else FAILURE_CODES-{"provider_exhausted"}): return None
    measurements=value.get("measurements")
    if not isinstance(measurements,dict): return None
    keys=set(measurements)
    if value["status"]=="passed": allowed_shapes={frozenset(FULL_MEASUREMENTS)}
    elif value["failure_code"] in {"key_color_absent","background_not_uniform"}: allowed_shapes={frozenset(BASE_MEASUREMENTS)}
    elif value["failure_code"]=="subject_color_conflict": allowed_shapes={frozenset(FULL_MEASUREMENTS)}
    else: allowed_shapes={frozenset(),frozenset(FULL_MEASUREMENTS)}
    if frozenset(keys) not in allowed_shapes: return None
    for field in keys & {"border_coverage","connected_background_ratio"}:
        number=measurements[field]
        if not isinstance(number,(int,float)) or isinstance(number,bool) or not math.isfinite(number) or not 0 <= number <= 1: return None
    for field in keys & {"minimum_border_delta_e","maximum_border_delta_e"}:
        number=measurements[field]
        if not isinstance(number,(int,float)) or isinstance(number,bool) or not math.isfinite(number) or not 0 <= number <= MAX_CIE76_SRGB: return None
    for field in keys & {"disconnected_key_pixels","foreground_pixels","largest_foreground_component"}:
        number=measurements[field]
        if not isinstance(number,int) or isinstance(number,bool) or number < 0: return None
    if value.get("raw_checksum")!=raw_checksum or value.get("prompt_checksum")!=contract["value"]["prompt_checksum"] or value.get("contract_checksum")!=contract["record"]["checksum"]: return None
    return value["status"]


def _raw_states(project_root: Path, manifest: dict, contracts: dict) -> dict[tuple[str,str], str]:
    states={key:"missing" for key in contracts}
    for key,contract in contracts.items():
        raws=[x for x in manifest["outputs"] if x.get("kind") in {"asset_raw","raw_asset"} and x.get("status")=="completed" and (x.get("screen_id"),x.get("asset_id"))==key]
        if len(raws)!=1: states[key]="unbound" if raws else "missing"; continue
        raw=raws[0]; expected_path=f"assets/raw/{key[0]}/{key[1]}.png"
        if raw.get("path")!=expected_path or _digest(_safe_read(project_root,expected_path))!=raw.get("checksum"): states[key]="unbound"; continue
        metadata_path=expected_path+".json"; content=_safe_read(project_root,metadata_path)
        if raw.get("metadata_path",metadata_path)!=metadata_path or (raw.get("metadata_checksum") is not None and _digest(content)!=raw["metadata_checksum"]): states[key]="unbound"; continue
        try: metadata=json.loads(content)
        except (TypeError,json.JSONDecodeError): states[key]="unbound"; continue
        value=contract["value"]
        if (not isinstance(metadata,dict) or set(metadata)!=METADATA_KEYS or metadata.get("schema_version")!="1.0" or metadata.get("state")!="generated_raw"
            or not isinstance(metadata.get("attempts"),int) or isinstance(metadata["attempts"],bool) or metadata["attempts"]<1
            or metadata.get("screen_id")!=key[0] or metadata.get("asset_id")!=key[1] or metadata.get("prompt_path")!=value["prompt_path"]
            or metadata.get("prompt_checksum")!=value["prompt_checksum"] or metadata.get("reference_crop")!=value["reference_crop"]
            or metadata.get("reference_checksum")!=value["reference_checksum"] or metadata.get("background_contract_path")!=contract["record"]["path"]
            or metadata.get("background_contract_checksum")!=contract["record"]["checksum"] or metadata.get("output_path")!=expected_path
            or metadata.get("output_checksum")!=raw.get("checksum") or any(not isinstance(metadata.get(x),str) or not metadata[x] for x in ("provider","model","mime_type"))): states[key]="unbound"; continue
        states[key]=_strict_validation(metadata["background_validation"],contract,raw["checksum"]) or "unbound"
    return states


def _retry_authorized(project_root: Path, manifest: dict, asset_id: str | None, contract: dict | None) -> bool:
    expected_actor = "automation" if manifest["mode"] == "automatic" else "user"
    records = [item for item in manifest["outputs"] if item.get("kind") == "background_retry_authorization"
               and item.get("asset_id") == asset_id]
    if len(records) != 1:
        return False
    record = records[0]
    budget, consumed = record.get("additional_attempt_budget"), record.get("consumed_count")
    integers = ("prior_attempt_count", "prior_contract_revision", "next_contract_revision",
                "additional_attempt_budget", "consumed_count")
    if contract is None: return False
    base = (set(record) == RETRY_AUTHORIZATION_KEYS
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
    if not base: return False
    screen_id=contract["value"]["screen_id"]
    if (record.get("screen_id")!=screen_id or record.get("prior_contract_checksum")!=contract["record"]["checksum"]
        or record.get("prior_contract_revision")!=contract["value"]["revision"] or record.get("next_candidate")==contract["value"]["selected_color"]
        or record.get("failure_path")!=f"assets/raw-failures/{screen_id}/{asset_id}.a{record['prior_attempt_count']}."+Path(record["failure_path"]).stem.rsplit(".",1)[-1]+".json"
        or not re.fullmatch(rf"assets/raw-failures/{re.escape(screen_id)}/{re.escape(str(asset_id))}\.a{record['prior_attempt_count']}\.[0-9a-f]{{32}}\.json",record["failure_path"])
        or record.get("next_contract_path")!=f"assets/background-contracts/{screen_id}/{asset_id}.r{record['next_contract_revision']}.json"): return False
    failure_content=_safe_read(project_root,record["failure_path"]); next_content=_safe_read(project_root,record["next_contract_path"])
    if _digest(failure_content)!=record["failure_checksum"] or _digest(next_content)!=record["next_contract_checksum"]: return False
    failures=[x for x in manifest["outputs"] if x.get("kind")=="raw_generation_failure" and x.get("status")=="completed" and x.get("screen_id")==screen_id and x.get("asset_id")==asset_id]
    if len(failures)!=1 or failures[0].get("path")!=record["failure_path"] or failures[0].get("checksum")!=record["failure_checksum"]: return False
    try: failure=json.loads(failure_content); next_contract=json.loads(next_content)
    except (TypeError,json.JSONDecodeError): return False
    if (not isinstance(failure,dict) or set(failure)!=FAILURE_KEYS or failure.get("schema_version")!="1.0" or failure.get("screen_id")!=screen_id
        or failure.get("asset_id")!=asset_id or failure.get("contract_path")!=contract["record"]["path"] or failure.get("contract_checksum")!=contract["record"]["checksum"]
        or failure.get("contract_revision")!=contract["value"]["revision"] or failure.get("candidate")!=contract["value"]["selected_color"]
        or failure.get("raw_attempt_count")!=record["prior_attempt_count"] or failure.get("failure_code") not in FAILURE_CODES
        or (failure.get("raw_checksum") is not None and not CHECKSUM.fullmatch(str(failure["raw_checksum"]))) or failure.get("details")!="details redacted"): return False
    if not _strict_contract(next_contract,screen_id,str(asset_id)) or next_contract["revision"]!=record["next_contract_revision"] or next_contract["selected_color"]!=record["next_candidate"]: return False
    if _digest(_safe_read(project_root,next_contract["prompt_path"]))!=next_contract["prompt_checksum"] or _digest(_safe_read(project_root,next_contract["reference_crop"]))!=next_contract["reference_checksum"]: return False
    attempts=max([failure["raw_attempt_count"]]+[x.get("attempts",0) for x in manifest["outputs"] if x.get("kind")=="asset_raw" and x.get("asset_id")==asset_id and isinstance(x.get("attempts"),int)])
    return record["prior_attempt_count"]+record["consumed_count"]==attempts


def _failed_background_asset(manifest: dict) -> str | None:
    failures = [item for item in manifest["outputs"] if item.get("kind") == "raw_generation_failure"
                and item.get("status") == "completed" and isinstance(item.get("asset_id"), str)]
    return failures[-1]["asset_id"] if failures else None


def _asset_contract_action(project_root: Path, manifest: dict) -> dict[str, str] | None:
    contracts=_background_contracts(project_root,manifest)
    if contracts is None: return _specialist("writing-asset-prompts")
    states=_raw_states(project_root,manifest,contracts)
    failure_assets=sorted({item.get("asset_id") for item in manifest["outputs"] if item.get("kind")=="raw_generation_failure" and item.get("status")=="completed" and isinstance(item.get("asset_id"),str)})
    failed_asset=next((asset_id for asset_id in failure_assets if any(key[1]==asset_id and states[key]=="missing" for key in states)),None)
    if failed_asset is not None:
        key=next((key for key in sorted(contracts) if key[1]==failed_asset and states[key]=="missing"),None)
        contract=contracts.get(key) if key else None
        if _retry_authorized(project_root,manifest,failed_asset,contract): return _specialist("generating-image-assets")
        if manifest["mode"]=="interactive": return {"action":"request_background_retry_approval","stage":"assets","asset_id":failed_asset}
        return {"action":"invalid_state","stage":"assets","reason":"background retry requires explicit valid unspent authority"}
    for key in sorted(states):
        state=states[key]
        if state=="failed":
            if _retry_authorized(project_root,manifest,key[1],contracts[key]): return _specialist("generating-image-assets")
            if manifest["mode"]=="interactive": return {"action":"request_background_retry_approval","stage":"assets","asset_id":key[1]}
            return {"action":"invalid_state","stage":"assets","reason":"background retry requires explicit valid unspent authority"}
        if state=="unbound": return {"action":"invalid_state","stage":"assets","reason":f"raw background validation is stale, malformed, or unbound: {key[0]}/{key[1]}"}
    return None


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
        bound_ok=False
        if expected in {actual, f"sha256:{actual}" if actual else None}:
            content=_safe_read(project_root,item.get("path"))
            try: contract=json.loads(content)
            except (TypeError,json.JSONDecodeError): contract=None
            if isinstance(contract,dict):
                bound_ok=(_digest(_safe_read(project_root,contract.get("prompt_path")))==contract.get("prompt_checksum")
                          and _digest(_safe_read(project_root,contract.get("reference_crop")))==contract.get("reference_checksum"))
        if not bound_ok:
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
    if (entry_assets is not None and _invalid_manifest("assets", entry_assets) is None
            and _approved_assets_entry(entry_assets) and _transparent_assets(project_root, entry_assets)):
        action=_asset_contract_action(project_root,entry_assets)
        if action is not None: return action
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
        contract_action = _asset_contract_action(project_root,assets) if transparent else None
        if contract_action is not None: return contract_action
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
