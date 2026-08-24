"""Validate repeatable entry instructions for every required requirement."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from .requirements import collect_requirements, required_requirement_ids, validate_pages


class EntrypointError(ValueError):
    """Raised when a requirement has no repeatable browser entry."""


def _path(value: str, location: str) -> str:
    if "\\" in value:
        raise EntrypointError(f"{location} must use URL separators")
    parsed = urlsplit(value)
    if parsed.fragment:
        raise EntrypointError(f"{location} must not contain a URL fragment")
    path = parsed.path or "/"
    if not path.startswith("/"):
        raise EntrypointError(f"{location} must contain an absolute path")
    return path


def _requirement_entry(pages: Mapping[str, Any], requirement_id: str) -> tuple[str, str, str]:
    """Return (type, route, entry URL) for one page-list record."""

    for page in pages.get("pages", []):
        if not isinstance(page, Mapping):
            continue
        page_route = str(page.get("route", ""))
        page_entry = page.get("entry", {})
        page_url = page_entry.get("url") if isinstance(page_entry, Mapping) else None
        if page.get("requirement_id") == requirement_id:
            return "page", page_route, str(page_url)
        for field, kind in (("states", "state"), ("interactions", "interaction"), ("motion", "motion")):
            values = page.get(field, [])
            if not isinstance(values, list):
                continue
            for record in values:
                if not isinstance(record, Mapping) or record.get("requirement_id") != requirement_id:
                    continue
                if kind == "state":
                    entry = record.get("entry", {})
                    url = entry.get("url") if isinstance(entry, Mapping) else None
                    return kind, page_route, str(url or page_url)
                return ("keyboard" if record.get("type") == "keyboard" else kind), page_route, str(page_url)
    raise EntrypointError(f"entrypoints references unknown requirement_id: {requirement_id}")


def _validate_step(step: Any, location: str) -> None:
    if isinstance(step, str):
        if not step.strip():
            raise EntrypointError(f"{location} must not be empty")
        return
    if not isinstance(step, Mapping):
        raise EntrypointError(f"{location} must be a string or object")
    action = step.get("action", step.get("type"))
    if not isinstance(action, str) or not action.strip():
        raise EntrypointError(f"{location} is missing action")


def validate_entrypoints(entrypoints: Mapping[str, Any], pages: Mapping[str, Any]) -> None:
    if not isinstance(entrypoints, Mapping):
        raise EntrypointError("entrypoints must be an object")
    if entrypoints.get("schema_version") != "2.0":
        raise EntrypointError("entrypoints.schema_version must equal '2.0'")
    if entrypoints.get("project_id") != pages.get("project_id"):
        raise EntrypointError("entrypoints.project_id does not match pages.project_id")
    if not isinstance(entrypoints.get("revision"), int) or isinstance(entrypoints.get("revision"), bool):
        raise EntrypointError("entrypoints.revision must be an integer")
    if entrypoints["revision"] != pages.get("revision", 0):
        raise EntrypointError("entrypoints.revision does not match pages.revision")
    entries = entrypoints.get("entries")
    if not isinstance(entries, list):
        raise EntrypointError("entrypoints.entries must be an array")
    validate_pages(pages)
    required_ids = required_requirement_ids(pages)
    requirements = collect_requirements(pages)
    seen: set[str] = set()
    for index, raw in enumerate(entries):
        if not isinstance(raw, Mapping):
            raise EntrypointError(f"entrypoints.entries[{index}] must be an object")
        requirement_id = raw.get("requirement_id")
        if not isinstance(requirement_id, str) or not requirement_id:
            raise EntrypointError(f"entrypoints.entries[{index}] is missing requirement_id")
        if requirement_id in seen:
            raise EntrypointError(f"entrypoints contains duplicate requirement_id: {requirement_id}")
        seen.add(requirement_id)
        if not isinstance(raw.get("url"), str) or not raw["url"]:
            raise EntrypointError(f"entrypoints.entries[{index}] is missing url")
        if not isinstance(raw.get("fixture_id"), str) or not raw["fixture_id"]:
            raise EntrypointError(f"entrypoints.entries[{index}] is missing fixture_id")
        if not isinstance(raw.get("steps"), list) or not raw["steps"]:
            raise EntrypointError(f"entrypoints.entries[{index}] is missing steps")
        for step_index, step in enumerate(raw["steps"]):
            _validate_step(step, f"entrypoints.entries[{index}].steps[{step_index}]")
        if not isinstance(raw.get("locator"), str) or not raw["locator"]:
            raise EntrypointError(f"entrypoints.entries[{index}] is missing locator")
        if requirement_id not in required_ids:
            if requirement_id not in requirements:
                raise EntrypointError(f"entrypoints references unknown requirement_id: {requirement_id}")
        kind, route, expected_url = _requirement_entry(pages, requirement_id)
        if _path(raw["url"], f"entrypoints.entries[{index}].url") != _path(expected_url, f"pages entry for {requirement_id}"):
            raise EntrypointError(f"entrypoints.entries[{index}].url does not match the page or state entry")
        if "route" in raw and (
            not isinstance(raw["route"], str)
            or _path(raw["route"], f"entrypoints.entries[{index}].route") != route
        ):
            raise EntrypointError(f"entrypoints.entries[{index}].route does not match the page route")
        if "requirement_type" in raw and raw["requirement_type"] != kind:
            raise EntrypointError(f"entrypoints.entries[{index}].requirement_type does not match requirement")
        if "sha256" in raw and (
            not isinstance(raw["sha256"], str) or re.fullmatch(r"sha256:[0-9a-f]{64}", raw["sha256"]) is None
        ):
            raise EntrypointError(f"entrypoints.entries[{index}].sha256 is invalid")
    missing = sorted(required_ids - seen)
    if missing:
        raise EntrypointError(f"entrypoints is missing requirement_id: {', '.join(missing)}")


def validate_case_entrypoint_bindings(cases: Mapping[str, Any], entrypoints: Mapping[str, Any], pages: Mapping[str, Any]) -> None:
    """Require every generated case to use the same entry instructions."""

    validate_entrypoints(entrypoints, pages)
    entries = entrypoints.get("entries", [])
    by_requirement = {str(item.get("requirement_id")): item for item in entries if isinstance(item, Mapping)}
    raw_cases = cases.get("cases") if isinstance(cases, Mapping) else None
    if not isinstance(raw_cases, list):
        raise EntrypointError("cases.cases must be an array")
    for index, case in enumerate(raw_cases):
        if not isinstance(case, Mapping):
            raise EntrypointError(f"cases.cases[{index}] must be an object")
        requirement_id = case.get("requirement_id")
        entry = by_requirement.get(str(requirement_id))
        if entry is None:
            if isinstance(requirement_id, str) and requirement_id.startswith(
                ("entity-state:", "timeline:", "scene-failure:")
            ):
                _validate_structured_case_binding(case, pages, index)
                continue
            raise EntrypointError(f"case has no entrypoint: {requirement_id}")
        if case.get("fixture_id") != entry.get("fixture_id"):
            raise EntrypointError(f"case fixture does not match entrypoint: {requirement_id}")
        if case.get("locator") != entry.get("locator"):
            raise EntrypointError(f"case locator does not match entrypoint: {requirement_id}")
        if case.get("steps") != entry.get("steps"):
            raise EntrypointError(f"case steps do not match entrypoint: {requirement_id}")
        if "route" in entry and case.get("route") != _path(str(entry["route"]), f"entrypoint for {requirement_id}"):
            raise EntrypointError(f"case route does not match entrypoint: {requirement_id}")


def _validate_structured_case_binding(
    case: Mapping[str, Any], pages: Mapping[str, Any], index: int
) -> None:
    """Validate scene cases through their own route and structured steps."""

    location = f"cases.cases[{index}]"
    requirement_id = case.get("requirement_id")
    if not isinstance(case.get("route"), str) or not case["route"].startswith("/"):
        raise EntrypointError(f"{location} structured case has no absolute route")
    page_id = None
    for page in pages.get("pages", []):
        if not isinstance(page, Mapping):
            continue
        if page.get("route") == case.get("route"):
            page_id = page.get("id")
            break
    if page_id is None:
        raise EntrypointError(f"{location} structured case route is not a declared page: {requirement_id}")
    if not isinstance(case.get("steps"), list) or not case["steps"]:
        raise EntrypointError(f"{location} structured case has no steps: {requirement_id}")
    for step_index, step in enumerate(case["steps"]):
        _validate_step(step, f"{location}.steps[{step_index}]")
    if not isinstance(case.get("locator"), str) or not case["locator"].strip():
        raise EntrypointError(f"{location} structured case has no locator: {requirement_id}")
    for field in ("browser_id", "viewport_id", "fixture_id"):
        if not isinstance(case.get(field), str) or not case[field].strip():
            raise EntrypointError(f"{location} structured case has no {field}: {requirement_id}")
    for field in ("experience_records_sha256", "complex_input_sha256"):
        if not isinstance(case.get(field), str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", case[field]):
            raise EntrypointError(f"{location} structured case has no current {field}: {requirement_id}")
    if requirement_id.startswith("entity-state:"):
        if not all(isinstance(case.get(field), str) and case[field] for field in ("scene_id", "entity_id", "state_id")):
            raise EntrypointError(f"{location} entity state binding is incomplete: {requirement_id}")
    elif requirement_id.startswith("timeline:"):
        if not all(isinstance(case.get(field), str) and case[field] for field in ("scene_id", "timeline_id")):
            raise EntrypointError(f"{location} timeline binding is incomplete: {requirement_id}")
    else:
        if not isinstance(case.get("scene_id"), str) or not case["scene_id"]:
            raise EntrypointError(f"{location} failure binding has no scene: {requirement_id}")
        if case.get("failure_path") != requirement_id.rsplit(":", 1)[-1]:
            raise EntrypointError(f"{location} failure binding does not match its requirement: {requirement_id}")


__all__ = ["EntrypointError", "validate_case_entrypoint_bindings", "validate_entrypoint_records", "validate_entrypoints"]

validate_entrypoint_records = validate_entrypoints
