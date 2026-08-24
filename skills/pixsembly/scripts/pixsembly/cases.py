"""Expand page requirements into independent browser-check cases."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import canonical_json
from .input_digest import complex_input_sha256
from .requirements import collect_requirements, required_requirement_ids, validate_pages


def _record_by_requirement(pages: Mapping[str, Any], requirement_id: str) -> Mapping[str, Any]:
    for page in pages["pages"]:
        if page["requirement_id"] == requirement_id:
            return page
        for state in page["states"]:
            if state["requirement_id"] == requirement_id:
                return state
        for interaction in page["interactions"]:
            if interaction["requirement_id"] == requirement_id:
                return interaction
        for motion in page["motion"]:
            if motion["requirement_id"] == requirement_id:
                return motion
    raise ValueError(f"unknown requirement_id: {requirement_id}")


def required_check_kinds(requirement_id: str, pages: Mapping[str, Any]) -> list[str]:
    """Return the minimum checks required for one requirement type."""

    record = _record_by_requirement(pages, requirement_id)
    if requirement_id == record.get("requirement_id"):
        if "route" in record:
            kinds = ["route", "responsive", "accessibility"]
            if record.get("viewports"):
                kinds.append("visual")
            if record.get("render_mode", "dom") in {"canvas_2d", "webgl_3d", "mixed"}:
                kinds.append("performance")
            return kinds
        if "duration_ms" in record or "duration" in record:
            return ["motion", "reduced_motion"]
        if "from_state" in record and record.get("type") == "keyboard":
            return ["interaction", "keyboard_focus"]
        if "from_state" in record:
            return ["interaction"]
        if "kind" in record:
            kinds = ["state"]
            if record.get("viewports"):
                kinds.append("visual")
            return kinds
    raise ValueError(f"cannot determine requirement type: {requirement_id}")


def _targets(criteria: Mapping[str, Any], requirement_id: str) -> tuple[list[str], list[str], list[str]]:
    matrix = criteria.get("requirement_targets", criteria.get("requirements_by_target", {}))
    if isinstance(matrix, Mapping) and isinstance(matrix.get(requirement_id), Mapping):
        selected = matrix[requirement_id]
    else:
        selected = criteria
    return (
        list(selected.get("browsers", criteria.get("browsers", []))),
        list(selected.get("viewports", criteria.get("viewports", []))),
        list(selected.get("fixtures", criteria.get("fixtures", []))),
    )


def _target_detail(criteria: Mapping[str, Any], kind: str, identifier: str) -> Any:
    """Read optional environment details without changing the stable id."""

    for key in (f"{kind}_configs", f"{kind}_by_id", kind):
        values = criteria.get(key)
        if isinstance(values, Mapping) and identifier in values:
            return values[identifier]
    return None


def _case_id(fields: Mapping[str, Any]) -> str:
    return "case-" + hashlib.sha256(canonical_json(dict(fields))).hexdigest()[:20]


def _state_transition_path(
    states: list[Mapping[str, Any]], target_state: str, initial_state_id: str | None = None
) -> list[str]:
    """Find the declared event path from the first state to a target state."""

    by_id = {
        str(state.get("state_id")): state
        for state in states
        if isinstance(state.get("state_id"), str) and state.get("state_id")
    }
    if target_state not in by_id or not by_id:
        raise ValueError(f"state target is not declared: {target_state}")
    declared_start = initial_state_id if initial_state_id in by_id else None
    if declared_start is None:
        declared_start = next(
            (
                str(state.get("initial_state_id"))
                for state in states
                if isinstance(state.get("initial_state_id"), str) and state.get("initial_state_id") in by_id
            ),
            None,
        )
    start = declared_start or next(iter(by_id))
    queue: list[tuple[str, list[str]]] = [(start, [])]
    visited = {start}
    while queue:
        current, path = queue.pop(0)
        if current == target_state:
            return path
        state = by_id[current]
        transitions = state.get("transitions")
        if transitions is None:
            transitions = [state.get("transition")]
        if not isinstance(transitions, list):
            continue
        for transition in transitions:
            if not isinstance(transition, Mapping):
                continue
            event = transition.get("event")
            next_state = transition.get("to_state")
            if not isinstance(event, str) or not event or next_state not in by_id or next_state in visited:
                continue
            visited.add(next_state)
            queue.append((next_state, [*path, event]))
    raise ValueError(f"state is unreachable from the initial state: {target_state}")


def _acceptance_record(
    records: list[Mapping[str, Any]] | None,
    requirement_id: str,
    browser_id: str,
    viewport_id: str,
    fixture_id: str,
) -> Mapping[str, Any] | None:
    if not records:
        return None
    exact = [
        record
        for record in records
        if record.get("requirement_id") == requirement_id
        and record.get("browser_id") == browser_id
        and record.get("viewport_id") == viewport_id
        and record.get("fixture_id") == fixture_id
    ]
    if exact:
        return exact[0]
    # Independent records may describe one representative environment while
    # criteria expands the same requirement to additional targets.  In that
    # case the record remains authoritative for the observable contract.
    return next((record for record in records if record.get("requirement_id") == requirement_id), None)


def _experience_records_sha256(
    records: Mapping[str, Any],
    design: Mapping[str, Any] | None,
    *,
    pages: Mapping[str, Any] | None = None,
    assets: Mapping[str, Any] | None = None,
    scene_payloads: Mapping[str, Any] | None = None,
    criteria: Mapping[str, Any] | None = None,
    root: Path | None = None,
) -> str:
    """Hash every input that can change a structured acceptance case."""

    return complex_input_sha256(
        root=root,
        pages=pages,
        criteria=criteria,
        design=design,
        assets=assets,
        records=records,
        scene_payloads=scene_payloads,
    )


def _timeline_value(track: Mapping[str, Any], at_ms: int, delay_ms: int = 0) -> Any:
    at_ms = max(0, at_ms - max(0, delay_ms))
    frames = [frame for frame in track.get("keyframes", []) if isinstance(frame, Mapping)]
    if not frames:
        return None
    if at_ms <= frames[0].get("at_ms", 0):
        return frames[0].get("value")
    for previous, current in zip(frames, frames[1:]):
        current_at = current.get("at_ms")
        previous_at = previous.get("at_ms")
        if not isinstance(current_at, int) or not isinstance(previous_at, int):
            continue
        if at_ms <= current_at:
            span = max(1, current_at - previous_at)
            ratio = max(0.0, min(1.0, (at_ms - previous_at) / span))
            previous_value = previous.get("value")
            current_value = current.get("value")
            if isinstance(previous_value, (int, float)) and not isinstance(previous_value, bool) and isinstance(current_value, (int, float)) and not isinstance(current_value, bool):
                return previous_value + (current_value - previous_value) * ratio
            return previous_value if ratio < 1 else current_value
    return frames[-1].get("value")


def _scene_input_sha256(scene: Mapping[str, Any]) -> str:
    """Hash a scene without its runtime observation, matching scene records."""

    value = dict(scene)
    value.pop("performance_observation", None)
    return "sha256:" + hashlib.sha256(canonical_json(value)).hexdigest()


def _state_visual_reference(
    design: Mapping[str, Any] | None,
    state: Mapping[str, Any],
    page_id: str,
    *,
    required: bool,
) -> Mapping[str, Any] | None:
    """Resolve one checked-in reference image for a dynamic state."""

    if not isinstance(design, Mapping):
        return None
    reference_ids = state.get("reference_image_ids")
    if not isinstance(reference_ids, list) or not reference_ids:
        if required:
            raise ValueError(
                f"dynamic state has no reference_image_ids: {page_id}/{state.get('state_id')}"
            )
        return None
    prototypes = _design_reference_index(design)
    for reference_id in reference_ids:
        if not isinstance(reference_id, str) or not reference_id.strip():
            raise ValueError(f"state reference image id is invalid: {page_id}/{state.get('state_id')}")
        reference = prototypes.get(reference_id)
        if reference is None:
            continue
        if not isinstance(reference.get("path"), str) or not isinstance(reference.get("sha256"), str):
            raise ValueError("state reference image is incomplete")
        return reference
    raise ValueError(
        f"state reference image is not declared in design prototypes: {page_id}/{state.get('state_id')}"
    )


def _timeline_visual_reference(
    design: Mapping[str, Any] | None,
    timeline: Mapping[str, Any],
    sample_point: str,
) -> Mapping[str, Any] | None:
    """Resolve an optional reference image for one timeline sample point."""

    references = timeline.get("sample_visuals")
    visual_record: Mapping[str, Any] | None = None
    if isinstance(timeline.get("sample_visual_records"), list):
        matches = [
            record
            for record in timeline["sample_visual_records"]
            if isinstance(record, Mapping) and record.get("sample_id") == sample_point
        ]
        if len(matches) > 1:
            raise ValueError(
                f"timeline sample visual reference is duplicated: {timeline.get('timeline_id')}/{sample_point}"
            )
        if matches:
            visual_record = matches[0]
            references = {sample_point: visual_record.get("reference_image_id")}
    if not isinstance(references, Mapping):
        point_matches = [
            record
            for record in timeline.get("sample_point_records", [])
            if isinstance(record, Mapping)
            and record.get("sample_id") == sample_point
            and isinstance(record.get("reference_image_id"), str)
        ] if isinstance(timeline.get("sample_point_records"), list) else []
        if len(point_matches) > 1:
            raise ValueError(
                f"timeline sample reference is duplicated: {timeline.get('timeline_id')}/{sample_point}"
            )
        if point_matches:
            references = {sample_point: point_matches[0]["reference_image_id"]}
    if not isinstance(references, Mapping):
        return None
    if not isinstance(design, Mapping):
        raise ValueError(
            f"timeline sample visuals require a design version: {timeline.get('timeline_id')}"
        )
    reference_id = references.get(sample_point)
    if reference_id is None:
        return None
    if not isinstance(reference_id, str) or not reference_id.strip():
        raise ValueError(
            f"timeline sample visual reference is invalid: {timeline.get('timeline_id')}/{sample_point}"
        )
    prototypes = _design_reference_index(design)
    reference = prototypes.get(reference_id)
    if reference is not None:
        if not isinstance(reference.get("path"), str) or not isinstance(reference.get("sha256"), str):
            raise ValueError("timeline sample reference image is incomplete")
        return reference
    raise ValueError(
        f"timeline sample reference image is not declared in design prototypes: "
        f"{timeline.get('timeline_id')}/{sample_point}"
    )


def _design_reference_index(design: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Index reference images by their required stable id only."""

    prototypes = design.get("prototypes", [])
    if not isinstance(prototypes, list):
        raise ValueError("design prototypes are invalid")
    indexed: dict[str, Mapping[str, Any]] = {}
    for index, reference in enumerate(prototypes):
        if not isinstance(reference, Mapping):
            raise ValueError(f"design prototype {index} is invalid")
        reference_id = reference.get("id")
        if not isinstance(reference_id, str) or not reference_id.strip():
            raise ValueError(f"design prototype {index} has no stable id")
        if reference_id in indexed:
            raise ValueError(f"design prototypes contain duplicate id: {reference_id}")
        indexed[reference_id] = reference
    return indexed


def _timeline_visual_contract(
    timeline: Mapping[str, Any], sample_point: str, sample: Mapping[str, Any]
) -> dict[str, Any]:
    """Expand one sample's local comparison rules into the generated case."""

    contract: dict[str, Any] = {}
    if isinstance(sample.get("comparison"), Mapping):
        contract.update(dict(sample["comparison"]))
    records = timeline.get("sample_visual_records")
    if isinstance(records, list):
        matches = [
            record
            for record in records
            if isinstance(record, Mapping) and record.get("sample_id") == sample_point
        ]
        if len(matches) > 1:
            raise ValueError(
                f"timeline sample visual reference is duplicated: {timeline.get('timeline_id')}/{sample_point}"
            )
        if matches and isinstance(matches[0].get("comparison"), Mapping):
            contract.update(dict(matches[0]["comparison"]))
        if matches:
            for field in ("screenshot_mode", "screenshot_locator"):
                if isinstance(matches[0].get(field), str) and matches[0][field]:
                    contract[field] = matches[0][field]
    point_records = timeline.get("sample_point_records")
    if isinstance(point_records, list):
        matches = [
            record
            for record in point_records
            if isinstance(record, Mapping) and record.get("sample_id") == sample_point
        ]
        if len(matches) > 1:
            raise ValueError(
                f"timeline sample reference is duplicated: {timeline.get('timeline_id')}/{sample_point}"
            )
        if matches and isinstance(matches[0].get("comparison"), Mapping):
            contract.update(dict(matches[0]["comparison"]))
    return contract


def _timeline_sample_specs(timeline: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Expand named points and declared change points into stable samples."""

    duration = timeline.get("duration_ms") if isinstance(timeline.get("duration_ms"), int) else 0
    delay = timeline.get("delay_ms") if isinstance(timeline.get("delay_ms"), int) else 0
    named = timeline.get("sample_points") if isinstance(timeline.get("sample_points"), Mapping) else {}
    defaults = {
        "start": 0,
        "trigger": delay,
        "mid": duration // 2,
        "end": duration,
        "reduced_motion": duration,
    }
    sample_values = timeline.get("sample_points_ms") if isinstance(timeline.get("sample_points_ms"), list) else []
    for index, point in enumerate(("start", "trigger", "mid", "end", "reduced_motion")):
        if point not in named and index < len(sample_values) and isinstance(sample_values[index], int):
            defaults[point] = sample_values[index]
    specs: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(sample_id: str, at_ms: Any, kind: str, environment: str = "normal", **extra: Any) -> None:
        if not isinstance(sample_id, str) or not sample_id.strip() or sample_id in seen:
            return
        if not isinstance(at_ms, int) or isinstance(at_ms, bool) or at_ms < 0 or at_ms > duration:
            return
        seen.add(sample_id)
        specs.append({"sample_point": sample_id, "sample_id": sample_id, "at_ms": at_ms, "kind": kind, "environment": environment, **extra})

    for point in ("start", "trigger", "mid", "end"):
        add(point, named.get(point, defaults[point]), "named")
    reduced_at = named.get("reduced_motion", defaults["reduced_motion"])
    add("reduced_motion", reduced_at, "named", "reduced_motion")

    named_times = {
        value
        for value in named.values()
        if isinstance(value, int) and not isinstance(value, bool)
    }
    for index, at_ms in enumerate(sample_values):
        if at_ms not in named_times:
            add(f"sample:{index}:{at_ms}", at_ms, "custom")

    for record in timeline.get("sample_point_records", []) if isinstance(timeline.get("sample_point_records"), list) else []:
        if isinstance(record, Mapping):
            add(
                str(record.get("sample_id", "")),
                record.get("at_ms"),
                str(record.get("kind", "custom")),
                str(record.get("environment", "normal")),
                **({"reference_image_id": record["reference_image_id"]} if isinstance(record.get("reference_image_id"), str) else {}),
                **({"comparison": dict(record["comparison"])} if isinstance(record.get("comparison"), Mapping) else {}),
            )

    for track in timeline.get("tracks", []) if isinstance(timeline.get("tracks"), list) else []:
        if not isinstance(track, Mapping):
            continue
        track_id = str(track.get("track_id", "track"))
        for frame in track.get("keyframes", []) if isinstance(track.get("keyframes"), list) else []:
            if isinstance(frame, Mapping):
                at_ms = frame.get("at_ms")
                add(f"keyframe:{track_id}:{at_ms}", at_ms, "keyframe")

    if timeline.get("loop") is True:
        add("loop:start", 0, "loop_boundary")
        add("loop:end", duration, "loop_boundary")

    for event in timeline.get("events", []) if isinstance(timeline.get("events"), list) else []:
        if not isinstance(event, Mapping):
            continue
        event_id = event.get("event_id", event.get("type", "event"))
        if not isinstance(event_id, str) or not event_id.strip():
            continue
        kind = str(event.get("kind", "custom"))
        add(f"{kind}:{event_id}:before", event.get("before_at_ms", event.get("at_ms")), "discrete_before" if kind not in {"interrupt", "cancel"} else kind)
        if "after_at_ms" in event:
            add(f"{kind}:{event_id}:after", event.get("after_at_ms"), "discrete_after" if kind not in {"interrupt", "cancel"} else kind)
    return specs


def _page_scoped_digest(
    *,
    root: Path | None,
    pages: Mapping[str, Any],
    criteria: Mapping[str, Any],
    design: Mapping[str, Any] | None,
    assets: Mapping[str, Any] | None,
    records: Mapping[str, Any] | None,
    scene_payloads: Mapping[str, Any] | None,
    page_id: str,
) -> str:
    """Hash only the records and assets that can affect one page."""

    selected_pages = dict(pages)
    selected_pages["pages"] = [
        item for item in pages.get("pages", [])
        if isinstance(item, Mapping) and item.get("id") == page_id
    ]
    page_requirement_ids: set[str] = set()
    for page in selected_pages["pages"]:
        if not isinstance(page, Mapping):
            continue
        for record in (
            page,
            *(page.get("states", []) if isinstance(page.get("states"), list) else []),
            *(page.get("interactions", []) if isinstance(page.get("interactions"), list) else []),
            *(page.get("motion", []) if isinstance(page.get("motion"), list) else []),
        ):
            if isinstance(record, Mapping) and isinstance(record.get("requirement_id"), str):
                page_requirement_ids.add(record["requirement_id"])
    selected_criteria = dict(criteria)
    requirements = selected_criteria.get("requirements")
    if isinstance(requirements, list):
        selected_criteria["requirements"] = [
            item for item in requirements if isinstance(item, str) and item in page_requirement_ids
        ]
    for field in ("requirement_targets", "requirements_by_target"):
        matrix = selected_criteria.get(field)
        if isinstance(matrix, Mapping):
            selected_criteria[field] = {
                key: value
                for key, value in matrix.items()
                if isinstance(key, str) and key in page_requirement_ids
            }
    selected_records = dict(records) if isinstance(records, Mapping) else records
    if isinstance(selected_records, dict):
        for key in ("scene_specs", "entity_specs", "timelines", "measurements", "state_matrices"):
            values = selected_records.get(key)
            if isinstance(values, list):
                selected_records[key] = [
                    item for item in values
                    if isinstance(item, Mapping) and item.get("page_id") in {None, page_id}
                ]
    selected_design = dict(design) if isinstance(design, Mapping) else design
    if isinstance(selected_design, dict) and isinstance(selected_design.get("prototypes"), list):
        selected_design["prototypes"] = [
            item for item in selected_design["prototypes"]
            if not isinstance(item, Mapping) or item.get("page_id") in {None, page_id}
        ]
    selected_scene_payloads = None
    if isinstance(scene_payloads, Mapping):
        selected_scene_payloads = {page_id: scene_payloads[page_id]} if page_id in scene_payloads else {}
    return complex_input_sha256(
        root=root,
        pages=selected_pages,
        criteria=selected_criteria,
        design=selected_design,
        assets=assets,
        records=selected_records,
        scene_payloads=selected_scene_payloads,
    )


def _experience_cases(
    pages: Mapping[str, Any],
    criteria: Mapping[str, Any],
    records: Mapping[str, Any],
    *,
    design: Mapping[str, Any] | None,
    assets: Mapping[str, Any] | None,
    scene_payloads: Mapping[str, Any] | None,
    complex_input_sha256_value: str | Mapping[str, str],
    project_root: Path | None,
) -> list[dict[str, Any]]:
    """Generate checks for the structured scene graph, not only page requirements."""

    scenes = [item for item in records.get("scene_specs", []) if isinstance(item, Mapping)]
    entities = [item for item in records.get("entity_specs", []) if isinstance(item, Mapping)]
    timelines = [item for item in records.get("timelines", []) if isinstance(item, Mapping)]
    scenes_by_page = {
        str(scene.get("page_id")): scene
        for scene in scenes
        if isinstance(scene.get("page_id"), str)
    }
    entities_by_page: dict[str, list[Mapping[str, Any]]] = {}
    for entity in entities:
        page_id = entity.get("page_id")
        if isinstance(page_id, str):
            entities_by_page.setdefault(page_id, []).append(entity)
    timelines_by_page: dict[str, list[Mapping[str, Any]]] = {}
    for timeline in timelines:
        page_id = timeline.get("page_id")
        if isinstance(page_id, str):
            timelines_by_page.setdefault(page_id, []).append(timeline)
    record_sha256 = _experience_records_sha256(
        records,
        design,
        pages=pages,
        assets=assets,
        scene_payloads=scene_payloads,
        criteria=criteria,
        root=project_root,
    )
    result: list[dict[str, Any]] = []

    def page_for(page_id: str) -> Mapping[str, Any] | None:
        return next(
            (page for page in pages.get("pages", []) if isinstance(page, Mapping) and page.get("id") == page_id),
            None,
        )

    def add_case(page: Mapping[str, Any], fields: dict[str, Any]) -> None:
        page_id = str(page.get("id"))
        page_digest = (
            complex_input_sha256_value.get(page_id, "")
            if isinstance(complex_input_sha256_value, Mapping)
            else complex_input_sha256_value
        )
        browsers, viewports, fixtures = _targets(criteria, str(page.get("requirement_id", page_id)))
        if not browsers or not viewports or not fixtures:
            raise ValueError(f"criteria has no target environment for structured record page {page_id}")
        for browser_id in browsers:
            for viewport_id in viewports:
                for fixture_id in fixtures:
                    case_fields = dict(fields)
                    screenshot_template = case_fields.pop("_screenshot_path_template", None)
                    diff_template = case_fields.pop("_diff_path_template", None)
                    case_fields = {
                        "required": True,
                        "browser_id": browser_id,
                        "viewport_id": viewport_id,
                        "fixture_id": fixture_id,
                        "criteria_sha256": "sha256:" + hashlib.sha256(canonical_json(criteria)).hexdigest(),
                        "experience_records_sha256": record_sha256,
                        "complex_input_sha256": page_digest,
                        **case_fields,
                    }
                    detail = _target_detail(criteria, "browsers", browser_id)
                    if isinstance(detail, Mapping) and detail.get("version") is not None:
                        case_fields["browser_version"] = detail["version"]
                    viewport = _target_detail(criteria, "viewports", viewport_id)
                    if viewport is not None:
                        case_fields["viewport"] = viewport
                        if isinstance(viewport, Mapping) and viewport.get("dpr") is not None:
                            case_fields["dpr"] = viewport["dpr"]
                    fixture = _target_detail(criteria, "fixtures", fixture_id)
                    if fixture is not None:
                        case_fields["fixture"] = fixture
                    case_id = _case_id(case_fields)
                    if isinstance(screenshot_template, str):
                        case_fields["screenshot_path"] = screenshot_template.format(case_id=case_id)
                    if isinstance(diff_template, str):
                        case_fields["diff_path"] = diff_template.format(case_id=case_id)
                    result.append({"case_id": case_id, **case_fields})

    for page_id, scene in sorted(scenes_by_page.items()):
        page = page_for(page_id)
        if not isinstance(page, Mapping) or page.get("render_mode", "dom") not in {"canvas_2d", "webgl_3d", "mixed"}:
            continue
        route = str(page.get("route", "/"))
        scene_id = str(scene.get("scene_id"))
        scene_payload = scene_payloads.get(page_id) if isinstance(scene_payloads, Mapping) else None
        scene_binding: dict[str, Any] = {"scene_input_sha256": _scene_input_sha256(scene)}
        if isinstance(scene_payload, Mapping):
            for field in ("scene_payload_sha256", "renderer_payload_sha256"):
                if isinstance(scene_payload.get(field), str):
                    scene_binding[field] = scene_payload[field]
        scene_entities = entities_by_page.get(page_id, [])
        for entity in sorted(scene_entities, key=lambda item: str(item.get("entity_id", ""))):
            entity_id = str(entity.get("entity_id"))
            states = [state for state in entity.get("states", []) if isinstance(state, Mapping)]
            for state in sorted(states, key=lambda item: str(item.get("state_id", ""))):
                state_id = str(state.get("state_id"))
                requirement_id = f"entity-state:{entity_id}:{state_id}"
                transition_path = _state_transition_path(
                    states,
                    state_id,
                    str(entity.get("initial_state_id")) if isinstance(entity.get("initial_state_id"), str) else None,
                )
                visual_reference = _state_visual_reference(
                    design,
                    state,
                    page_id,
                    required=True,
                ) if isinstance(design, Mapping) else None
                steps: list[dict[str, Any]] = [{"action": "navigate", "url": route}]
                steps.extend(
                    {
                        "action": "scene_transition",
                        "scene_id": scene_id,
                        "entity_id": entity_id,
                        "event": event,
                    }
                    for event in transition_path
                )
                steps.append(
                    {
                        "action": "scene_assert_state",
                        "scene_id": scene_id,
                        "entity_id": entity_id,
                        "expected_state": state_id,
                    }
                )
                add_case(
                    page,
                    {
                        "requirement_id": requirement_id,
                        "requirement_type": "state",
                        "check_kind": "state",
                        "state_id": state_id,
                        "entity_id": entity_id,
                        "scene_id": scene_id,
                        "route": route,
                        "steps": steps,
                        "locator": entity_id,
                        "expected_visible": [],
                        "expected_focus": "main",
                        "expected_url": route,
                        "assertions": ["console", "scene_state"],
                        "design_reference": str(
                            visual_reference.get("id", visual_reference.get("path"))
                            if isinstance(visual_reference, Mapping)
                            else page.get("id", page_id)
                        ),
                        "requires_screenshot": True,
                        "_screenshot_path_template": f".pixsembly/verification/screenshots/entity-state-{entity_id}-{state_id}-{{case_id}}.png",
                        "_diff_path_template": f".pixsembly/verification/diffs/entity-state-{entity_id}-{state_id}-{{case_id}}.png",
                        "visual_compare": dict(criteria.get("visual_thresholds", {}))
                        if isinstance(criteria.get("visual_thresholds", {}), Mapping)
                        else {},
                        **(
                            {
                                "design_path": visual_reference.get("path"),
                                "design_sha256": visual_reference.get("sha256"),
                            }
                            if isinstance(visual_reference, Mapping)
                            else {}
                        ),
                        "entity_contract": {
                            "entity_id": entity_id,
                            "state_id": state_id,
                            "asset_key": state.get("asset_key"),
                            "transparent_background": state.get("transparent_background"),
                            "transition_path": transition_path,
                        },
                        **scene_binding,
                    },
                )

        for timeline in sorted(timelines_by_page.get(page_id, []), key=lambda item: str(item.get("timeline_id", ""))):
            timeline_id = str(timeline.get("timeline_id"))
            tracks = [track for track in timeline.get("tracks", []) if isinstance(track, Mapping)]
            target_id = str(tracks[0].get("target")) if tracks and tracks[0].get("target") else None
            target = (
                f'[data-entity-id="{target_id}"]'
                if target_id and target_id not in {"camera", "scene"}
                else f'[data-scene-id="{scene_id}"]'
            )
            duration_value = timeline.get("duration_ms", 0)
            duration_value = duration_value if isinstance(duration_value, int) and duration_value >= 0 else 0
            delay_value = timeline.get("delay_ms", 0) if isinstance(timeline.get("delay_ms", 0), int) else 0
            sample_specs = _timeline_sample_specs(timeline)

            def with_expected_values(sample: Mapping[str, Any]) -> dict[str, Any]:
                at_ms = sample.get("at_ms", 0)
                return {
                    **dict(sample),
                    "expected_values": [
                        {
                            "track_id": track.get("track_id"),
                            "target": track.get("target"),
                            "property": track.get("property"),
                            "value": _timeline_value(track, at_ms, delay_value),
                        }
                        for track in tracks
                        if isinstance(track.get("track_id"), str)
                    ],
                }

            timeline_samples = [
                with_expected_values(item)
                for item in sample_specs
                if item.get("environment") == "normal"
            ]
            reduced_motion_samples = [
                with_expected_values(
                    {
                        **dict(item),
                        "sample_point": f"reduced_motion:{item['sample_point']}",
                        "sample_id": f"reduced_motion:{item['sample_id']}",
                        "environment": "reduced_motion",
                    }
                )
                for item in timeline_samples
            ]
            reduced_motion_samples.extend(
                with_expected_values(item)
                for item in sample_specs
                if item.get("environment") == "reduced_motion"
            )
            if not reduced_motion_samples:
                reduced_motion_samples = [
                    with_expected_values(
                        {
                            "sample_point": "reduced_motion",
                            "sample_id": "reduced_motion",
                            "at_ms": duration_value,
                            "kind": "named",
                            "environment": "reduced_motion",
                        }
                    )
                ]
            timeline_contract = {
                "timeline_id": timeline_id,
                "trigger": timeline.get("trigger"),
                "delay_ms": timeline.get("delay_ms"),
                "duration_ms": timeline.get("duration_ms"),
                "keyframe_ids": [
                    f"{track.get('track_id')}:{frame.get('at_ms')}"
                    for track in tracks
                    for frame in track.get("keyframes", [])
                    if isinstance(frame, Mapping)
                ] or [timeline_id],
                "end_state": timeline.get("end_state"),
                "reduced_motion": timeline.get("reduced_motion"),
                "sample_points": [*timeline_samples, *reduced_motion_samples],
            }
            trigger_step = {
                "action": "scene_timeline_trigger",
                "scene_id": scene_id,
                "timeline_id": timeline_id,
                "event": str(timeline.get("trigger", "")),
            }
            sample_steps = [
                {
                    "action": "scene_seek",
                    "scene_id": scene_id,
                    "timeline_id": timeline_id,
                    "sample_point": item["sample_point"],
                    "at_ms": item["at_ms"],
                }
                for item in timeline_samples
            ]
            sample_assertions = [
                {
                    "action": "scene_assert_timeline",
                    "scene_id": scene_id,
                    "timeline_id": timeline_id,
                    "sample_point": item["sample_point"],
                    "at_ms": item["at_ms"],
                    "timeline_contract": timeline_contract,
                }
                for item in timeline_samples
            ]
            common = {
                "requirement_id": f"timeline:{timeline_id}",
                "requirement_type": "motion",
                "timeline_id": timeline_id,
                "scene_id": scene_id,
                "route": route,
                "steps": [
                    {"action": "navigate", "url": route},
                    trigger_step,
                    *sample_steps,
                    *sample_assertions,
                ],
                "locator": target,
                "expected_visible": [],
                "expected_focus": "main",
                "expected_url": route,
                "design_reference": str(page.get("id", page_id)),
                "target": target,
                "duration_ms": timeline.get("duration_ms", 0),
                "delay_ms": timeline.get("delay_ms", 0),
                "capture_points": [item["sample_point"] for item in timeline_samples],
                "capture_point_times": {
                    item["sample_point"]: item["at_ms"] for item in timeline_samples
                },
                "timeline_contract": timeline_contract,
                **scene_binding,
            }
            add_case(page, {**common, "check_kind": "motion", "assertions": ["console", "motion"]})
            reduced_common = {
                **common,
                "check_kind": "reduced_motion",
                "assertions": ["console", "reduced_motion"],
                "capture_points": [item["sample_point"] for item in reduced_motion_samples],
                "capture_point_times": {
                    item["sample_point"]: item["at_ms"] for item in reduced_motion_samples
                },
                "steps": [
                    {"action": "navigate", "url": route},
                    {"action": "scene_timeline_mode", "scene_id": scene_id, "timeline_id": timeline_id, "mode": "reduced_motion"},
                    *[
                        {
                            "action": action,
                            "scene_id": scene_id,
                            "timeline_id": timeline_id,
                            "sample_point": item["sample_point"],
                            "at_ms": item["at_ms"],
                            **({"timeline_contract": timeline_contract} if action == "scene_assert_timeline" else {}),
                        }
                        for item in reduced_motion_samples
                        for action in ("scene_seek", "scene_assert_timeline")
                    ],
                ],
            }
            add_case(page, reduced_common)

            # A timeline can optionally provide a checked-in reference image
            # for a named sample point.  Those points become independent
            # visual cases; the regular motion case remains the structural
            # check for every timeline.
            for sample in [*timeline_samples, *reduced_motion_samples]:
                sample_point = sample["sample_point"]
                visual_reference = _timeline_visual_reference(design, timeline, sample_point)
                if not isinstance(visual_reference, Mapping):
                    continue
                sample_visual_contract = _timeline_visual_contract(timeline, sample_point, sample)
                visual_steps: list[dict[str, Any]] = [{"action": "navigate", "url": route}]
                if sample.get("environment") == "reduced_motion":
                    visual_steps.append(
                        {
                            "action": "scene_timeline_mode",
                            "scene_id": scene_id,
                            "timeline_id": timeline_id,
                            "mode": "reduced_motion",
                        }
                    )
                else:
                    visual_steps.append(trigger_step)
                visual_steps.extend(
                    [
                        {
                            "action": "scene_seek",
                            "scene_id": scene_id,
                            "timeline_id": timeline_id,
                            "sample_point": sample_point,
                            "at_ms": sample["at_ms"],
                        },
                        {
                            "action": "scene_assert_timeline",
                            "scene_id": scene_id,
                            "timeline_id": timeline_id,
                            "sample_point": sample_point,
                            "at_ms": sample["at_ms"],
                            "timeline_contract": timeline_contract,
                        },
                    ]
                )
                add_case(
                    page,
                    {
                        **common,
                        "check_kind": "visual",
                        "assertions": ["console"],
                        "requirement_type": "motion",
                        "sample_point": sample_point,
                        "steps": visual_steps,
                        "design_reference": str(
                            visual_reference.get("id", visual_reference.get("path"))
                        ),
                        "design_path": visual_reference.get("path"),
                        "design_sha256": visual_reference.get("sha256"),
                        "visual_compare": {
                            **(
                                dict(criteria.get("visual_thresholds", {}))
                                if isinstance(criteria.get("visual_thresholds", {}), Mapping)
                                else {}
                            ),
                            **sample_visual_contract,
                        },
                        "visual_contract": sample_visual_contract,
                        **(
                            {
                                "screenshot_mode": sample_visual_contract["screenshot_mode"]
                            }
                            if "screenshot_mode" in sample_visual_contract
                            else {}
                        ),
                        **(
                            {
                                "screenshot_locator": sample_visual_contract["screenshot_locator"]
                            }
                            if "screenshot_locator" in sample_visual_contract
                            else {}
                        ),
                        "requires_screenshot": True,
                        "_screenshot_path_template": (
                            f".pixsembly/verification/screenshots/timeline-{timeline_id}-{sample_point}-{{case_id}}.png"
                        ),
                        "_diff_path_template": (
                            f".pixsembly/verification/diffs/timeline-{timeline_id}-{sample_point}-{{case_id}}.png"
                        ),
                    },
                )

        # Generate only failure paths that the scene actually declares and the
        # renderer can observe.  A canvas-only scene cannot execute a WebGL
        # context-loss check, and an opt-out lifecycle policy must not create a
        # case that expects the opposite behavior.
        render_mode = page.get("render_mode", scene.get("render_mode"))
        capability_requirements = scene.get("capability_requirements")
        webgl_required = (
            isinstance(capability_requirements, Mapping)
            and capability_requirements.get("webgl") != "not_required"
            and render_mode in {"webgl_3d", "mixed"}
        )
        fallback = scene.get("fallback")
        renderer = scene.get("renderer")
        resource_lifecycle = scene.get("resource_lifecycle")
        pause_when_hidden = any(
            isinstance(timeline, Mapping) and timeline.get("pause_when_hidden") is True
            for timeline in timelines_by_page.get(page_id, [])
        )
        failure_paths: dict[str, Any] = {}
        if isinstance(fallback, Mapping) and isinstance(fallback.get("trigger"), str) and fallback.get("trigger"):
            failure_paths["resource_failure"] = fallback["trigger"]
        if webgl_required:
            failure_paths["webgl_unavailable"] = capability_requirements.get("webgl")
            if isinstance(renderer, Mapping) and renderer.get("context_loss"):
                failure_paths["context_loss"] = renderer["context_loss"]
        if pause_when_hidden:
            failure_paths["page_hidden"] = True
        if isinstance(resource_lifecycle, Mapping):
            if resource_lifecycle.get("release_on_route_leave") is True:
                failure_paths["route_leave"] = True
            if resource_lifecycle.get("cache") in {"release_on_hidden", "release_on_route_leave"}:
                failure_paths["release"] = resource_lifecycle["cache"]
        for failure_kind, declared in failure_paths.items():
            injection = {
                "protocol_version": "1.0",
                "type": failure_kind,
                "parameters": {"scene_id": scene_id},
            }
            lifecycle_event = failure_kind if failure_kind in {"page_hidden", "route_leave", "release", "context_loss"} else None
            failure_steps: list[dict[str, Any]] = []
            if lifecycle_event is None:
                failure_steps.append(
                    {"action": "inject_failure", "failure_kind": failure_kind, "parameters": injection["parameters"]}
                )
            failure_steps.append({"action": "navigate", "url": route})
            if lifecycle_event is not None:
                failure_steps.append(
                    {"action": "scene_lifecycle", "scene_id": scene_id, "event": lifecycle_event}
                )
            failure_steps.append(
                {
                    "action": "scene_assert_failure",
                    "scene_id": scene_id,
                    "failure_kind": failure_kind,
                    "expected_state": (
                        "fallback"
                        if failure_kind in {"resource_failure", "webgl_unavailable", "context_loss"}
                        else "paused" if failure_kind == "page_hidden" else "released"
                    ),
                }
            )
            add_case(
                page,
                {
                    "requirement_id": f"scene-failure:{scene_id}:{failure_kind}",
                    "requirement_type": "state",
                    "check_kind": failure_kind,
                    "scene_id": scene_id,
                    "failure_path": failure_kind,
                    "failure_contract": {
                        "declared": declared,
                        "injection": injection,
                        "expected_state": (
                            "fallback"
                            if failure_kind in {"resource_failure", "webgl_unavailable", "context_loss"}
                            else "paused" if failure_kind == "page_hidden" else "released"
                        ),
                    },
                    **scene_binding,
                    "route": route,
                    "steps": failure_steps,
                    "locator": f"[data-scene-id=\"{scene_id}\"]",
                    "expected_visible": [],
                    "expected_focus": "main",
                    "expected_url": route,
                    "assertions": ["console"],
                    "design_reference": str(page.get("id", page_id)),
                },
            )
    return result


def _validate_state_matrix_acceptance_requirements(
    records: Mapping[str, Any],
    cases: list[Mapping[str, Any]],
) -> None:
    """Ensure state matrices point to stable requirements, not hashed run ids."""

    matrices = records.get("state_matrices", [])
    if not matrices:
        return
    generated_requirements = {
        str(case.get("requirement_id"))
        for case in cases
        if isinstance(case, Mapping) and isinstance(case.get("requirement_id"), str)
    }
    for matrix in matrices:
        if not isinstance(matrix, Mapping):
            raise ValueError("state matrix record is invalid")
        entries = matrix.get("entries", [])
        if not isinstance(entries, list):
            raise ValueError("state matrix entries are invalid")
        for index, entry in enumerate(entries):
            if not isinstance(entry, Mapping):
                raise ValueError(f"state matrix entries[{index}] is invalid")
            refs = entry.get("acceptance_requirement_ids")
            if refs is None:
                # Accept the pre-2.1 spelling while interpreting it as stable
                # requirement ids. It must never contain the generated hash id.
                refs = entry.get("acceptance_case_ids")
            if not isinstance(refs, list) or not refs:
                raise ValueError(f"state matrix entries[{index}] has no acceptance requirements")
            if any(not isinstance(ref, str) or not ref.strip() for ref in refs):
                raise ValueError(f"state matrix entries[{index}] has an invalid acceptance requirement")
            entity_id = entry.get("entity_id")
            state_id = entry.get("state_id")
            required = f"entity-state:{entity_id}:{state_id}"
            if required not in refs:
                raise ValueError(
                    f"state matrix entries[{index}] must reference generated requirement {required}"
                )
            unknown = sorted(set(refs) - generated_requirements)
            if unknown:
                raise ValueError(
                    f"state matrix entries[{index}] references unknown acceptance requirements: "
                    + ", ".join(unknown)
                )


def expand_cases(
    pages: Mapping[str, Any],
    criteria: Mapping[str, Any],
    *,
    acceptance_records: list[Mapping[str, Any]] | None = None,
    design: Mapping[str, Any] | None = None,
    experience_records: Mapping[str, Any] | None = None,
    project_root: Path | None = None,
    assets: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Generate one stable case for every requirement/check/environment tuple."""

    validate_pages(pages)
    if not isinstance(criteria, Mapping) or criteria.get("project_id") != pages.get("project_id"):
        raise ValueError("criteria.project_id does not match pages.project_id")
    required_ids = required_requirement_ids(pages)
    listed = criteria.get("requirements")
    if not isinstance(listed, list) or not required_ids.issubset(set(listed)):
        raise ValueError("criteria does not cover every required requirement_id")
    known = collect_requirements(pages)
    if acceptance_records is not None:
        from .verification import validate_acceptance_records

        validate_acceptance_records(acceptance_records, pages)
    if experience_records is None and project_root is not None and isinstance(design, Mapping):
        try:
            from .scene_renderer import load_scene_records

            experience_records = load_scene_records(Path(project_root), design)
        except Exception as exc:
            raise ValueError("structured scene records cannot be loaded") from exc
    if assets is None and project_root is not None:
        asset_path = Path(project_root) / ".pixsembly" / "assets" / "registry.json"
        if asset_path.is_file() and not asset_path.is_symlink():
            try:
                from .contracts import read_json

                loaded_assets = read_json(asset_path)
            except Exception as exc:
                raise ValueError("asset registry cannot be loaded for structured cases") from exc
            if isinstance(loaded_assets, Mapping):
                assets = loaded_assets
    scene_payloads: Mapping[str, Any] | None = None
    if project_root is not None and isinstance(design, Mapping) and isinstance(assets, Mapping):
        try:
            from .scene_renderer import build_scene_payload

            built_payload = build_scene_payload(Path(project_root), pages, design, assets)
            scene_payloads = {
                str(page_id): {
                    "scene_input_sha256": _scene_input_sha256(payload.get("scene", {})),
                    "scene_payload_sha256": payload.get("scene_payload_sha256"),
                    "renderer_payload_sha256": payload.get("renderer_payload_sha256"),
                    "asset_keys": sorted(payload.get("assets", {}).keys())
                    if isinstance(payload.get("assets"), Mapping)
                    else [],
                }
                for page_id, payload in built_payload.get("pages", {}).items()
                if isinstance(payload, Mapping)
            }
        except Exception:
            # A missing external renderer is a runtime boundary, not a reason
            # to pretend that a payload was built.
            scene_payloads = {"status": "runtime_unavailable"}
    complex_input_digest = complex_input_sha256(
        root=project_root,
        pages=pages,
        criteria=criteria,
        design=design,
        assets=assets,
        records=experience_records,
        scene_payloads=scene_payloads,
    )
    page_input_digests = {
        str(page.get("id")): _page_scoped_digest(
            root=project_root,
            pages=pages,
            criteria=criteria,
            design=design,
            assets=assets,
            records=experience_records,
            scene_payloads=scene_payloads,
            page_id=str(page.get("id")),
        )
        for page in pages.get("pages", [])
        if isinstance(page, Mapping) and isinstance(page.get("id"), str)
    }
    cases: list[dict[str, Any]] = []
    for requirement_id in sorted(required_ids):
        metadata = known[requirement_id]
        browsers, viewports, fixtures = _targets(criteria, requirement_id)
        if not browsers or not viewports or not fixtures:
            raise ValueError(f"criteria has no target environment for {requirement_id}")
        for check_kind in required_check_kinds(requirement_id, pages):
            for browser_id in browsers:
                for viewport_id in viewports:
                    for fixture_id in fixtures:
                        fields = {
                            "requirement_id": requirement_id,
                            "requirement_type": metadata["type"],
                            "required": True,
                            "check_kind": check_kind,
                            "browser_id": browser_id,
                            "viewport_id": viewport_id,
                            "fixture_id": fixture_id,
                            "complex_input_sha256": complex_input_digest,
                        }
                        acceptance = _acceptance_record(
                            acceptance_records,
                            requirement_id,
                            browser_id,
                            viewport_id,
                            fixture_id,
                        )
                        record = _record_by_requirement(pages, requirement_id)
                        page = next(
                            page for page in pages["pages"]
                            if page is record or any(item is record for item in page.get("states", []) + page.get("interactions", []) + page.get("motion", []))
                        )
                        fields["complex_input_sha256"] = page_input_digests.get(str(page.get("id")), complex_input_digest)
                        route = str(page.get("route", "/"))
                        if metadata["type"] == "page":
                            steps = [f"navigate {route}"]
                            locator = f'[data-requirement-id="{requirement_id}"]'
                            expected_visible = [str(page.get("name", page.get("id", "page")))]
                            expected_focus = "main"
                        elif metadata["type"] == "state":
                            steps = [f"navigate {route}"]
                            entry = record.get("entry", {}) if isinstance(record, Mapping) else {}
                            if isinstance(entry, Mapping) and entry.get("url"):
                                steps = [f"navigate {entry['url']}"]
                            locator = f'[data-requirement-id="{requirement_id}"]'
                            expected_visible = [str(item) for item in record.get("visible", []) if isinstance(item, (str, int, float))]
                            expected_focus = str(record.get("focus", "main"))
                        elif metadata["type"] in {"interaction", "keyboard"}:
                            steps = [str(item) for item in record.get("steps", [])] or [str(record.get("event", "interact"))]
                            locator = str(record.get("target", f'[data-requirement-id="{requirement_id}"]'))
                            expected_visible = [str(item) for item in record.get("changes", []) if isinstance(item, (str, int, float))]
                            expected_focus = str(record.get("result_focus", record.get("return_focus", "main")))
                        else:
                            steps = [f"navigate {route}", f"observe {record.get('target', 'motion')}" ]
                            locator = str(record.get("target", f'[data-requirement-id="{requirement_id}"]'))
                            expected_visible = [str(item) for item in record.get("intermediate", []) if isinstance(item, str)]
                            expected_focus = "main"
                        assertions = ["console"]
                        if check_kind == "route":
                            assertions.insert(0, "url")
                        elif check_kind in {"state", "responsive", "visual", "interaction"} and expected_visible:
                            assertions.insert(0, "visible")
                        elif check_kind == "accessibility":
                            assertions.insert(0, "accessibility")
                        elif check_kind == "motion":
                            assertions.insert(0, "motion")
                        elif check_kind == "reduced_motion":
                            assertions.insert(0, "reduced_motion")
                        elif check_kind == "keyboard_focus":
                            assertions.insert(0, "focus")
                        if acceptance is not None:
                            route = str(acceptance["route"])
                            steps = list(acceptance["steps"])
                            locator = str(acceptance["locator"])
                            expected_visible = [str(item) for item in acceptance.get("visible", [])]
                            expected_focus = str(acceptance["focus"])
                            expected_url = str(acceptance["url"])
                            design_reference = str(acceptance["design_reference"])
                            for contract_field in (
                                "visual_contract",
                                "layout_contract",
                                "typography",
                                "interaction_contract",
                                "timeline_contract",
                                "entity_contract",
                                "performance_budget",
                                "capture_points",
                                "scene_id",
                                "scene_input_sha256",
                                "scene_payload_sha256",
                                "renderer_payload_sha256",
                                "receipt_payload_sha256",
                            ):
                                if contract_field in acceptance:
                                    fields[contract_field] = acceptance[contract_field]
                            assertions = ["console"]
                            if check_kind == "route":
                                assertions.insert(0, "url")
                            elif check_kind in {"state", "responsive", "visual", "interaction"} and expected_visible:
                                assertions.insert(0, "visible")
                            elif check_kind == "accessibility":
                                assertions.insert(0, "accessibility")
                            elif check_kind == "motion":
                                assertions.insert(0, "motion")
                            elif check_kind == "reduced_motion":
                                assertions.insert(0, "reduced_motion")
                            elif check_kind == "keyboard_focus":
                                assertions.insert(0, "focus")
                            elif check_kind == "performance":
                                assertions.insert(0, "performance")
                        else:
                            if check_kind == "performance":
                                raise ValueError(
                                    f"complex page performance requires an independent acceptance record: {requirement_id}"
                                )
                            expected_url = route
                            design_reference = str(page.get("design_source", {}).get("path", page.get("id", "design"))) if isinstance(page.get("design_source", {}), Mapping) else str(page.get("id", "design"))
                        fields.update(
                            {
                                "route": route,
                                "steps": steps,
                                "locator": locator,
                                "expected_visible": expected_visible,
                                "expected_focus": expected_focus,
                                "expected_url": expected_url,
                                "assertions": assertions,
                                "design_reference": design_reference,
                                "criteria_sha256": "sha256:" + hashlib.sha256(canonical_json(criteria)).hexdigest(),
                            }
                        )
                        target = _target_detail(criteria, "browsers", browser_id)
                        if isinstance(target, Mapping) and target.get("version") is not None:
                            fields["browser_version"] = target["version"]
                        viewport = _target_detail(criteria, "viewports", viewport_id)
                        if viewport is not None:
                            fields["viewport"] = viewport
                            if isinstance(viewport, Mapping) and viewport.get("dpr") is not None:
                                fields["dpr"] = viewport["dpr"]
                        fixture = _target_detail(criteria, "fixtures", fixture_id)
                        if fixture is not None:
                            fields["fixture"] = fixture
                        for motion_field in (
                            "target",
                            "duration_ms",
                            "delay_ms",
                            "duration",
                            "delay",
                            "easing",
                            "keyframes",
                            "intermediate",
                            "reduced_motion",
                        ):
                            if motion_field in record:
                                fields[motion_field] = record[motion_field]
                        # `cases.json` owns the schema/project/revision
                        # envelope; each nested case contains only the fields
                        # defined by the case record.
                        case_id = _case_id(fields)
                        case = {"case_id": case_id, **fields}
                        if check_kind == "visual":
                            case["requires_screenshot"] = True
                            case["screenshot_path"] = f".pixsembly/verification/screenshots/{case_id}.png"
                            case["diff_path"] = f".pixsembly/verification/diffs/{case_id}.png"
                            raw_compare = criteria.get("visual_thresholds", {})
                            if isinstance(raw_compare, Mapping):
                                case["visual_compare"] = dict(raw_compare)
                            if isinstance(design, Mapping):
                                prototype = _design_reference_index(design).get(case.get("design_reference"))
                                if isinstance(prototype, Mapping):
                                    case["design_path"] = prototype.get("path")
                                    case["design_sha256"] = prototype.get("sha256")
                        cases.append(case)
    if isinstance(experience_records, Mapping):
        cases.extend(
            _experience_cases(
                pages,
                criteria,
                experience_records,
                design=design,
                assets=assets,
                scene_payloads=scene_payloads,
                complex_input_sha256_value=page_input_digests or complex_input_digest,
                project_root=project_root,
            )
        )
        _validate_state_matrix_acceptance_requirements(experience_records, cases)
    return cases


def validate_case_result(result: Mapping[str, Any], cases: list[Mapping[str, Any]]) -> None:
    if not isinstance(result, Mapping):
        raise ValueError("case result must be an object")
    case = next((item for item in cases if item.get("case_id") == result.get("case_id")), None)
    if case is None:
        raise ValueError("case result references an unknown case_id")
    if case.get("complex_input_sha256") is not None and result.get("complex_input_sha256") != case.get("complex_input_sha256"):
        raise ValueError("case result complex input checksum does not match the case")
    if case.get("experience_records_sha256") is not None and result.get("experience_records_sha256") != case.get("experience_records_sha256"):
        raise ValueError("case result experience records checksum does not match the case")
    status = result.get("status")
    if status not in {"passed", "failed", "waived", "not_applicable", "not_run"}:
        raise ValueError("case result has an unsupported status")
    if status == "not_run":
        if not isinstance(result.get("error"), str) or not result["error"].strip():
            raise ValueError("not_run results require an execution-unavailable reason")
        return
    if status == "not_applicable" and case["check_kind"] not in {"install", "build", "package_check", "static_replacement"}:
        raise ValueError("not_applicable is not allowed for required business checks")
    if status == "waived" and not isinstance(result.get("exception_id"), str):
        raise ValueError("waived results require exception_id")
    if case.get("check_kind") == "performance":
        observation = result.get("performance_observation")
        budget = case.get("performance_budget")
        if not isinstance(observation, Mapping) or not isinstance(budget, Mapping):
            raise ValueError("performance results require performance_observation and performance_budget")
        budget_keys = (
            "target_fps",
            "max_draw_calls",
            "max_texture_size",
            "max_frame_ms",
            "max_texture_memory_mb",
            "initial_ready_ms",
        )
        normalized_budget = {key: float(budget[key]) for key in budget_keys}
        if observation.get("budget") != normalized_budget:
            raise ValueError("performance observation budget does not match the case")
        if not isinstance(observation.get("actual"), Mapping) or not isinstance(observation.get("passed"), bool):
            raise ValueError("performance observation is incomplete")
        source = observation.get("measurement_source")
        if not isinstance(source, str) or not source:
            raise ValueError("performance observation has no measurement source")
        sampled_at_ms = observation.get("sampled_at_ms")
        if not isinstance(sampled_at_ms, (int, float)) or isinstance(sampled_at_ms, bool) or sampled_at_ms < 0:
            raise ValueError("performance observation has no sampling timestamp")
        if status == "passed" and observation.get("passed") is not True:
            raise ValueError("passed performance result has a failed observation")
        if status == "failed" and observation.get("passed") is True:
            raise ValueError("failed performance result has a passing observation")
        if isinstance(case.get("scene_id"), str):
            if result.get("scene_id") != case.get("scene_id"):
                raise ValueError("performance result scene_id does not match the case")
            if result.get("scene_input_sha256") != case.get("scene_input_sha256"):
                raise ValueError("performance result scene input checksum does not match the case")
            for field in ("scene_id", "scene_input_sha256"):
                if observation.get(field) != case.get(field):
                    raise ValueError(f"performance observation {field} does not match the case")
            for field in ("scene_payload_sha256", "renderer_payload_sha256", "receipt_payload_sha256"):
                if case.get(field) is not None:
                    if result.get(field) != case.get(field):
                        raise ValueError(f"performance result {field} does not match the case")
                    if observation.get(field) != case.get(field):
                        raise ValueError(f"performance observation {field} does not match the case")
            if not isinstance(observation.get("execution_id"), str) or not isinstance(observation.get("run_id"), str):
                raise ValueError("performance observation is missing execution binding")
            if result.get("execution_id") != observation.get("execution_id") or result.get("run_id") != observation.get("run_id"):
                raise ValueError("performance result execution binding does not match the observation")


build_cases = expand_cases
expand_verification_cases = expand_cases


__all__ = ["build_cases", "expand_cases", "expand_verification_cases", "required_check_kinds", "validate_case_result"]
