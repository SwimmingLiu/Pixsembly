"""Validate independent acceptance records before browser execution."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from .cases import required_check_kinds
from .contracts import read_json, validate_document
from .requirements import collect_requirements, required_requirement_ids, validate_pages


class VerificationError(ValueError):
    """Raised when an acceptance record omits an observable assertion."""


def latest_case_results(
    project_root: Path,
    *,
    project_id: str,
    revision: int,
) -> dict[str, dict[str, Any]]:
    """Return one current result per case for a project revision.

    Runs are immutable. The ordering uses the recorded creation time, run id,
    and filename so report generation and completion checks make the same
    decision after a case is rerun.
    """

    runs_dir = Path(project_root) / ".pixsembly" / "verification" / "runs"
    if runs_dir.is_symlink() or not runs_dir.is_dir():
        return {}
    latest: dict[str, tuple[tuple[str, str, str], dict[str, Any]]] = {}
    for path in sorted(runs_dir.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            raise VerificationError(f"verification run is not a regular file: {path.name}")
        try:
            value = read_json(path)
            validate_document(value, "verification.schema.json")
        except Exception as exc:
            raise VerificationError(f"verification run is invalid: {path.name}") from exc
        if not isinstance(value, Mapping) or value.get("project_id") != project_id:
            raise VerificationError(f"verification run belongs to another project: {path.name}")
        if value.get("revision") != revision:
            continue
        production_run = value.get("kind") == "verification_run"
        if production_run:
            if not all(
                isinstance(value.get(field), str) and value.get(field)
                for field in ("run_id", "execution_id", "action_spec_sha256", "project_copy", "project_copy_files_sha256")
            ):
                raise VerificationError(f"verification run is missing execution binding: {path.name}")
        raw_results = value.get("results")
        if not isinstance(raw_results, list):
            raise VerificationError(f"verification run has no results: {path.name}")
        run_key = (
            str(value.get("created_at", "")),
            str(value.get("run_id", "")),
            path.name,
        )
        for item in raw_results:
            if not isinstance(item, Mapping) or not isinstance(item.get("case_id"), str):
                raise VerificationError(f"verification run contains an invalid result: {path.name}")
            if item.get("current") is not True:
                continue
            if production_run:
                if item.get("run_id") != value.get("run_id") or item.get("execution_id") != value.get("execution_id"):
                    raise VerificationError(f"verification result is not bound to its run: {path.name}")
                if item.get("project_copy") != value.get("project_copy"):
                    raise VerificationError(f"verification result project copy does not match its run: {path.name}")
                observation = item.get("performance_observation")
                if isinstance(observation, Mapping):
                    if observation.get("execution_id") not in {None, value.get("execution_id")}:
                        raise VerificationError(f"performance observation execution does not match its run: {path.name}")
                    if observation.get("run_id") not in {None, value.get("run_id")}:
                        raise VerificationError(f"performance observation run does not match its run: {path.name}")
                if item.get("status") == "passed":
                    receipt = item.get("session_receipt")
                    if not isinstance(receipt, Mapping):
                        raise VerificationError(f"verification result has no browser session receipt: {path.name}")
                    if receipt.get("run_id") != value.get("run_id") or receipt.get("execution_id") != value.get("execution_id"):
                        raise VerificationError(f"browser session receipt is not bound to its run: {path.name}")
            case_id = str(item["case_id"])
            previous = latest.get(case_id)
            if previous is None or run_key > previous[0]:
                latest[case_id] = (run_key, dict(item))
    return {case_id: item for case_id, (_key, item) in latest.items()}


_COMMON_FIELDS = {
    "requirement_id",
    "requirement_type",
    "required",
    "source_location",
    "original_requirement_location",
    "expected_check_kinds",
    "route",
    "fixture_id",
    "steps",
    "locator",
    "visible",
    "expected_visible",
    "focus",
    "expected_focus",
    "url",
    "data_changes",
    "browser_id",
    "viewport_id",
    "design_reference",
    "scene_id",
    "scene_input_sha256",
    "scene_payload_sha256",
    "state_id",
    "action",
    "notes",
    "duration_ms",
    "delay_ms",
    "duration",
    "delay",
    "easing",
    "target",
    "from_state",
    "to_state",
    "keyframes",
    "intermediate",
    "reduced_motion",
    "no_animation_pass_condition",
    "visual_contract",
    "layout_contract",
    "typography",
    "interaction_contract",
    "timeline_contract",
    "entity_contract",
    "performance_budget",
    "capture_points",
}


def _strings(value: Any, location: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or (not allow_empty and not value):
        raise VerificationError(f"{location} must be a non-empty array")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise VerificationError(f"{location} must contain non-empty strings")
    return value


def _required(value: Mapping[str, Any], fields: set[str], location: str) -> None:
    missing = sorted(fields - set(value))
    if missing:
        raise VerificationError(f"{location} is missing {', '.join(missing)}")


def validate_acceptance_records(records: list[Mapping[str, Any]], pages: Mapping[str, Any]) -> None:
    """Check independent records without trusting generated expected fields."""

    if not isinstance(records, list):
        raise VerificationError("acceptance records must be an array")
    validate_pages(pages)
    requirements = collect_requirements(pages)
    required_ids = required_requirement_ids(pages)
    seen: set[tuple[str, str, str, str]] = set()
    seen_requirements: set[str] = set()
    for index, raw in enumerate(records):
        location = f"acceptance[{index}]"
        if not isinstance(raw, Mapping):
            raise VerificationError(f"{location} must be an object")
        unknown = sorted(set(raw) - _COMMON_FIELDS)
        if unknown:
            raise VerificationError(f"{location} has unknown fields: {', '.join(unknown)}")
        _required(
            raw,
            {
                "requirement_id",
                "requirement_type",
                "required",
                "source_location",
                "expected_check_kinds",
                "route",
                "fixture_id",
                "steps",
                "locator",
                "visible",
                "focus",
                "url",
                "data_changes",
                "browser_id",
                "viewport_id",
                "design_reference",
            },
            location,
        )
        requirement_id = raw["requirement_id"]
        if requirement_id not in requirements:
            raise VerificationError(f"{location} references unknown requirement_id: {requirement_id}")
        record_key = (
            requirement_id,
            str(raw.get("browser_id", "")),
            str(raw.get("viewport_id", "")),
            str(raw.get("fixture_id", "")),
        )
        if record_key in seen:
            raise VerificationError(f"acceptance contains duplicate requirement/environment: {requirement_id}")
        seen.add(record_key)
        seen_requirements.add(requirement_id)
        metadata = requirements[requirement_id]
        if raw["requirement_type"] != metadata["type"]:
            raise VerificationError(f"{location}.requirement_type does not match requirement")
        if not isinstance(raw["required"], bool) or raw["required"] != metadata["required"]:
            raise VerificationError(f"{location}.required does not match requirement")
        expected = _strings(raw["expected_check_kinds"], f"{location}.expected_check_kinds")
        minimum = required_check_kinds(requirement_id, pages)
        if expected != minimum:
            raise VerificationError(f"{location}.expected_check_kinds does not match the minimum checks")
        for field in ("route", "fixture_id", "locator", "browser_id", "viewport_id", "design_reference"):
            if not isinstance(raw[field], str) or not raw[field].strip():
                raise VerificationError(f"{location}.{field} must be a non-empty string")
        source_page = next(
            (
                page
                for page in pages.get("pages", [])
                if isinstance(page, Mapping)
                and (
                    page.get("requirement_id") == requirement_id
                    or any(
                        isinstance(item, Mapping) and item.get("requirement_id") == requirement_id
                        for field in ("states", "interactions", "motion")
                        for item in page.get(field, [])
                    )
                )
            ),
            None,
        )
        if not isinstance(source_page, Mapping) or raw["route"] != source_page.get("route"):
            raise VerificationError(f"{location}.route does not match the page route")
        complex_page = isinstance(source_page, Mapping) and source_page.get("render_mode", "dom") in {"canvas_2d", "webgl_3d", "mixed"}
        contract_requirements = {
            "layout_contract": complex_page,
            "entity_contract": complex_page,
            "visual_contract": complex_page and "visual" in expected,
            "typography": complex_page and "visual" in expected,
            "interaction_contract": complex_page and any(kind in expected for kind in ("interaction", "keyboard_focus")),
            "timeline_contract": complex_page and any(kind in expected for kind in ("motion", "reduced_motion")),
            "performance_budget": complex_page and "performance" in expected,
        }
        for field, required in contract_requirements.items():
            if required and not isinstance(raw.get(field), Mapping):
                raise VerificationError(f"{location}.{field} is required for a complex page")
            if field in raw and not isinstance(raw[field], Mapping):
                raise VerificationError(f"{location}.{field} must be an object")
        if isinstance(raw.get("layout_contract"), Mapping):
            _required(raw["layout_contract"], {"reference_canvas", "scale_mode"}, f"{location}.layout_contract")
        if isinstance(raw.get("entity_contract"), Mapping):
            _required(
                raw["entity_contract"],
                {"entity_ids", "z_layers", "asset_keys", "data_bindings", "interaction_orientation"},
                f"{location}.entity_contract",
            )
        if isinstance(raw.get("interaction_contract"), Mapping):
            _required(
                raw["interaction_contract"],
                {"hot_zones", "coordinate_space", "keyboard"},
                f"{location}.interaction_contract",
            )
        if isinstance(raw.get("typography"), Mapping):
            for field in ("font_family", "font_size_px", "line_height_px", "weight", "letter_spacing_px"):
                if field not in raw["typography"]:
                    raise VerificationError(f"{location}.typography is missing {field}")
        if isinstance(raw.get("timeline_contract"), Mapping):
            for field in ("timeline_id", "trigger", "delay_ms", "duration_ms", "keyframe_ids", "end_state", "reduced_motion"):
                if field not in raw["timeline_contract"]:
                    raise VerificationError(f"{location}.timeline_contract is missing {field}")
            timeline = raw["timeline_contract"]
            if (
                not isinstance(timeline["timeline_id"], str)
                or not timeline["timeline_id"].strip()
                or not isinstance(timeline["trigger"], str)
                or not timeline["trigger"].strip()
                or not isinstance(timeline["end_state"], str)
                or not timeline["end_state"].strip()
            ):
                raise VerificationError(f"{location}.timeline_contract has invalid identifiers")
            for field in ("delay_ms", "duration_ms"):
                if not isinstance(timeline[field], int) or timeline[field] < 0:
                    raise VerificationError(f"{location}.timeline_contract.{field} must be a non-negative integer")
            if (
                not isinstance(timeline["keyframe_ids"], list)
                or not timeline["keyframe_ids"]
                or any(not isinstance(item, str) or not item.strip() for item in timeline["keyframe_ids"])
            ):
                raise VerificationError(f"{location}.timeline_contract.keyframe_ids must be a non-empty array")
            if "capture_points" in raw:
                points = _strings(raw["capture_points"], f"{location}.capture_points")
                if complex_page:
                    required_points = {"start", "trigger", "mid", "end", "reduced_motion"}
                    missing_points = sorted(required_points - set(points))
                    if missing_points:
                        raise VerificationError(
                            f"{location}.capture_points is missing {', '.join(missing_points)}"
                        )
            elif complex_page:
                raise VerificationError(f"{location}.capture_points is required for a complex motion record")
        elif "capture_points" in raw:
            _strings(raw["capture_points"], f"{location}.capture_points")
        if isinstance(raw.get("performance_budget"), Mapping):
            _required(
                raw["performance_budget"],
                {
                    "target_fps",
                    "max_draw_calls",
                    "max_texture_size",
                    "max_frame_ms",
                    "max_texture_memory_mb",
                    "initial_ready_ms",
                },
                f"{location}.performance_budget",
            )
            for field in ("target_fps", "max_frame_ms", "max_texture_memory_mb"):
                if (
                    not isinstance(raw["performance_budget"][field], (int, float))
                    or isinstance(raw["performance_budget"][field], bool)
                    or raw["performance_budget"][field] <= 0
                ):
                    raise VerificationError(f"{location}.performance_budget.{field} must be positive")
            for field in ("max_draw_calls", "max_texture_size", "initial_ready_ms"):
                if (
                    not isinstance(raw["performance_budget"][field], (int, float))
                    or isinstance(raw["performance_budget"][field], bool)
                    or raw["performance_budget"][field] < 0
                ):
                    raise VerificationError(f"{location}.performance_budget.{field} must be a non-negative number")
        if complex_page and "performance" in expected:
            scene_id = raw.get("scene_id")
            scene_input_sha256 = raw.get("scene_input_sha256")
            if not isinstance(scene_id, str) or not scene_id.strip():
                raise VerificationError(f"{location}.scene_id is required for a complex performance check")
            if not isinstance(scene_input_sha256, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", scene_input_sha256) is None:
                raise VerificationError(f"{location}.scene_input_sha256 is required for a complex performance check")
            if "scene_payload_sha256" in raw and (
                not isinstance(raw["scene_payload_sha256"], str)
                or re.fullmatch(r"sha256:[0-9a-f]{64}", raw["scene_payload_sha256"]) is None
            ):
                raise VerificationError(f"{location}.scene_payload_sha256 is invalid")
            points = raw.get("capture_points")
            if not isinstance(points, list) or set(points) != {"start", "trigger", "mid", "end", "reduced_motion"}:
                raise VerificationError(
                    f"{location}.capture_points must contain start, trigger, mid, end and reduced_motion"
                )
        if not (urlsplit(raw["url"]).path or "/").startswith("/"):
            raise VerificationError(f"{location}.url is invalid")
        _strings(raw["steps"], f"{location}.steps")
        # A required page or state must have a visible result that a browser
        # can observe.  Interactions and keyboard checks may legitimately
        # leave the visible text unchanged, so their records can stay empty.
        _strings(
            raw["visible"],
            f"{location}.visible",
            allow_empty=not (raw["required"] and metadata["type"] in {"page", "state"}),
        )
        if not isinstance(raw["focus"], str) or not raw["focus"].strip():
            raise VerificationError(f"{location}.focus must be a non-empty string")
        if not isinstance(raw["url"], str) or not raw["url"].strip():
            raise VerificationError(f"{location}.url must be a non-empty string")
        if not isinstance(raw["data_changes"], list):
            raise VerificationError(f"{location}.data_changes must be an array")
        if metadata["type"] == "motion":
            duration_key = "duration_ms" if "duration_ms" in raw else "duration"
            delay_key = "delay_ms" if "delay_ms" in raw else "delay"
            _required(raw, {duration_key, delay_key, "easing", "keyframes", "intermediate", "reduced_motion"}, location)
            if not isinstance(raw[duration_key], int) or raw[duration_key] < 0:
                raise VerificationError(f"{location}.{duration_key} must be a non-negative integer")
            if not isinstance(raw[delay_key], int) or raw[delay_key] < 0:
                raise VerificationError(f"{location}.{delay_key} must be a non-negative integer")
            if not isinstance(raw["easing"], str) or not raw["easing"]:
                raise VerificationError(f"{location}.easing must be a non-empty string")
            if not isinstance(raw["keyframes"], list) or not raw["keyframes"]:
                raise VerificationError(f"{location}.keyframes must be a non-empty array")
            if not isinstance(raw["intermediate"], list) or any(
                (not isinstance(item, str) or not item.strip())
                and (not isinstance(item, Mapping) or not item)
                for item in raw["intermediate"]
            ):
                raise VerificationError(f"{location}.intermediate must contain non-empty descriptions")
            reduced = raw["reduced_motion"]
            if not isinstance(reduced, Mapping) or reduced.get("mode") not in {"none", "alternative", "no_animation", "reduced"}:
                raise VerificationError(f"{location}.reduced_motion has an unsupported mode")
            if reduced.get("mode") in {"none", "no_animation"} and (
                not isinstance(raw.get("no_animation_pass_condition"), str)
                or not raw["no_animation_pass_condition"].strip()
            ):
                raise VerificationError(f"{location} must state the no-animation pass condition")
    missing = sorted(required_ids - seen_requirements)
    if missing:
        raise VerificationError(f"acceptance is missing requirement_id: {', '.join(missing)}")


__all__ = ["VerificationError", "latest_case_results", "validate_acceptance_records"]
