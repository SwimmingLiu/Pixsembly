"""Validate the page requirements that drive design and verification."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit


class RequirementError(ValueError):
    """Raised when a pages record is incomplete or internally inconsistent."""


_TOP_LEVEL_FIELDS = {
    "schema_version",
    "project_id",
    "revision",
    "target_viewports",
    "data_files",
    "data_access",
    "pages",
}
_PAGE_FIELDS = {
    "id",
    "requirement_id",
    "name",
    "route",
    "entry",
    "required",
    "preserve",
    "design_source",
    "render_mode",
    "viewports",
    "elements",
    "visible_elements",
    "states",
    "interactions",
    "motion",
}
_STATE_FIELDS = {
    "id",
    "requirement_id",
    "required",
    "kind",
    "entry",
    "visible",
    "focus",
    "data",
    "viewports",
    "url",
    "changes",
}
_INTERACTION_FIELDS = {
    "id",
    "requirement_id",
    "required",
    "type",
    "from_state",
    "event",
    "key",
    "target",
    "steps",
    "to_state",
    "changes",
    "start_focus",
    "result_focus",
    "return_focus",
}
_MOTION_FIELDS = {
    "id",
    "requirement_id",
    "required",
    "target",
    "from_state",
    "to_state",
    "duration_ms",
    "delay_ms",
    "duration",
    "delay",
    "easing",
    "keyframes",
    "intermediate",
    "reduced_motion",
}


def _error(message: str) -> RequirementError:
    return RequirementError(message)


def _object(value: Any, location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _error(f"{location} must be an object")
    return value


def _array(value: Any, location: str, *, allow_empty: bool = True) -> list[Any]:
    if not isinstance(value, list):
        raise _error(f"{location} must be an array")
    if not allow_empty and not value:
        raise _error(f"{location} must not be empty")
    return value


def _string(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _error(f"{location} must be a non-empty string")
    return value


def _boolean(value: Any, location: str) -> bool:
    if not isinstance(value, bool):
        raise _error(f"{location} must be a boolean")
    return value


def _integer(value: Any, location: str, *, minimum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise _error(f"{location} must be an integer")
    if minimum is not None and value < minimum:
        raise _error(f"{location} must be at least {minimum}")
    return value


def _known_fields(value: Mapping[str, Any], allowed: set[str], location: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise _error(f"{location} has unknown fields: {', '.join(unknown)}")


def _required_fields(value: Mapping[str, Any], fields: set[str], location: str) -> None:
    missing = sorted(fields - set(value))
    if missing:
        raise _error(f"{location} is missing {', '.join(missing)}")


def _strings(value: Any, location: str, *, allow_empty: bool = True) -> list[str]:
    values = _array(value, location, allow_empty=allow_empty)
    if any(not isinstance(item, str) or not item.strip() for item in values):
        raise _error(f"{location} must contain non-empty strings")
    if len(set(values)) != len(values):
        raise _error(f"{location} must not contain duplicates")
    return values


def _url_path(value: Any, location: str) -> str:
    """Return the path used to enter a page or state.

    Entry records may use a relative URL or an absolute URL for a local test
    server.  The path is the part that must agree with the page route; query
    parameters are allowed because they can select a fixed test fixture.
    """

    url = _string(value, location)
    if "\\" in url:
        raise _error(f"{location} must use URL separators")
    parsed = urlsplit(url)
    if parsed.fragment:
        raise _error(f"{location} must not contain a URL fragment")
    path = parsed.path or "/"
    if not path.startswith("/"):
        raise _error(f"{location} must contain an absolute path")
    return path


def _route(value: Any, location: str) -> str:
    route = _string(value, location)
    if "\\" in route or not route.startswith("/") or "?" in route or "#" in route:
        raise _error(f"{location} must be a path beginning with '/'")
    return route


def _record_identity(
    record: Mapping[str, Any], location: str, record_kind: str, seen: dict[str, dict[str, Any]]
) -> tuple[str, bool]:
    _required_fields(record, {"id", "requirement_id", "required"}, location)
    identifier = _string(record["id"], f"{location}.id")
    requirement_id = _string(record["requirement_id"], f"{location}.requirement_id")
    _boolean(record["required"], f"{location}.required")
    if identifier in seen:
        raise _error(f"id is duplicated: {identifier}")
    if any(item["requirement_id"] == requirement_id for item in seen.values()):
        raise _error(f"requirement_id is duplicated: {requirement_id}")
    seen[identifier] = {
        "id": identifier,
        "requirement_id": requirement_id,
        "type": record_kind,
        "required": record["required"],
        "location": location,
    }
    # A single stable id cannot be used for two different record kinds.  The
    # separate id map also catches ambiguous state references later.
    return identifier, bool(record["required"])


def _validate_state(
    state: Mapping[str, Any],
    location: str,
    seen: dict[str, dict[str, Any]],
    target_viewports: list[str],
    page_route: str,
) -> None:
    _known_fields(state, _STATE_FIELDS, location)
    _required_fields(
        state,
        {"id", "requirement_id", "required", "kind", "entry", "visible", "focus", "data", "viewports"},
        location,
    )
    _record_identity(state, location, "state", seen)
    _string(state["kind"], f"{location}.kind")
    entry = _object(state["entry"], f"{location}.entry")
    if "url" not in entry:
        raise _error(f"{location}.entry is missing url")
    entry_path = _url_path(entry["url"], f"{location}.entry.url")
    _array(state["visible"], f"{location}.visible")
    _string(state["focus"], f"{location}.focus")
    _object(state["data"], f"{location}.data")
    viewports = _strings(state["viewports"], f"{location}.viewports", allow_empty=False)
    if not set(viewports).issubset(target_viewports):
        raise _error(f"{location}.viewports contains an unsupported viewport")
    if "url" in state:
        state_path = _url_path(state["url"], f"{location}.url")
        if state_path != entry_path:
            raise _error(f"{location}.url does not match {location}.entry.url")
    elif entry_path != page_route:
        raise _error(f"{location}.entry.url does not match the page route")
    if "changes" in state:
        _array(state["changes"], f"{location}.changes")


def _validate_interaction(
    interaction: Mapping[str, Any],
    location: str,
    seen: dict[str, dict[str, Any]],
    state_ids: set[str],
    element_ids: set[str] | None = None,
) -> None:
    _known_fields(interaction, _INTERACTION_FIELDS, location)
    _required_fields(
        interaction,
        {
            "id",
            "requirement_id",
            "required",
            "from_state",
            "event",
            "target",
            "steps",
            "to_state",
            "changes",
        },
        location,
    )
    _record_identity(interaction, location, "keyboard" if interaction.get("type") == "keyboard" else "interaction", seen)
    if "type" in interaction:
        _string(interaction["type"], f"{location}.type")
    _string(interaction["from_state"], f"{location}.from_state")
    _string(interaction["to_state"], f"{location}.to_state")
    if interaction["from_state"] not in state_ids or interaction["to_state"] not in state_ids:
        raise _error(f"{location} references a state that does not exist")
    _string(interaction["event"], f"{location}.event")
    _string(interaction["target"], f"{location}.target")
    if element_ids is not None and interaction["target"] not in element_ids:
        raise _error(f"{location}.target references an element that does not exist")
    _array(interaction["steps"], f"{location}.steps", allow_empty=False)
    if any(not isinstance(step, str) or not step.strip() for step in interaction["steps"]):
        raise _error(f"{location}.steps must contain non-empty strings")
    _array(interaction["changes"], f"{location}.changes")
    is_keyboard = interaction.get("type") == "keyboard"
    if is_keyboard:
        _required_fields(
            interaction,
            {"key", "start_focus", "result_focus", "return_focus"},
            location,
        )
        _string(interaction["key"], f"{location}.key")
        _string(interaction["start_focus"], f"{location}.start_focus")
        _string(interaction["result_focus"], f"{location}.result_focus")
        _string(interaction["return_focus"], f"{location}.return_focus")


def _validate_motion(
    motion: Mapping[str, Any],
    location: str,
    seen: dict[str, dict[str, Any]],
    state_ids: set[str],
    element_ids: set[str] | None = None,
) -> None:
    _known_fields(motion, _MOTION_FIELDS, location)
    _required_fields(
        motion,
        {
            "id",
            "requirement_id",
            "required",
            "target",
            "from_state",
            "to_state",
            "easing",
            "keyframes",
            "intermediate",
            "reduced_motion",
        },
        location,
    )
    _record_identity(motion, location, "motion", seen)
    _string(motion["target"], f"{location}.target")
    if element_ids is not None and motion["target"] not in element_ids:
        raise _error(f"{location}.target references an element that does not exist")
    for field in ("from_state", "to_state"):
        _string(motion[field], f"{location}.{field}")
        if motion[field] not in state_ids:
            raise _error(f"{location}.{field} references a state that does not exist")
    duration_key = "duration_ms" if "duration_ms" in motion else "duration"
    delay_key = "delay_ms" if "delay_ms" in motion else "delay"
    _required_fields(motion, {duration_key, delay_key}, location)
    _integer(motion[duration_key], f"{location}.{duration_key}", minimum=0)
    _integer(motion[delay_key], f"{location}.{delay_key}", minimum=0)
    _string(motion["easing"], f"{location}.easing")
    keyframes = _array(motion["keyframes"], f"{location}.keyframes", allow_empty=False)
    if any(not isinstance(frame, Mapping) or not frame for frame in keyframes):
        raise _error(f"{location}.keyframes must contain non-empty objects")
    intermediate = _array(motion["intermediate"], f"{location}.intermediate")
    if any(
        (not isinstance(item, str) or not item.strip())
        and (not isinstance(item, Mapping) or not item)
        for item in intermediate
    ):
        raise _error(f"{location}.intermediate must contain non-empty descriptions")
    reduced_motion = _object(motion["reduced_motion"], f"{location}.reduced_motion")
    if "mode" not in reduced_motion:
        raise _error(f"{location}.reduced_motion is missing mode")
    mode = _string(reduced_motion["mode"], f"{location}.reduced_motion.mode")
    if mode not in {"none", "alternative", "no_animation", "reduced"}:
        raise _error(f"{location}.reduced_motion.mode is unsupported")


def validate_pages(pages: Mapping[str, Any]) -> None:
    """Validate a pages record before it is used by another module."""

    if not isinstance(pages, Mapping):
        raise _error("pages must be an object")
    _known_fields(pages, _TOP_LEVEL_FIELDS, "pages")
    _required_fields(pages, {"schema_version", "project_id", "revision", "target_viewports", "pages"}, "pages")
    if pages["schema_version"] != "2.0":
        raise _error("pages.schema_version must equal '2.0'")
    _string(pages["project_id"], "pages.project_id")
    _integer(pages["revision"], "pages.revision", minimum=0)
    target_viewports = _strings(pages["target_viewports"], "pages.target_viewports", allow_empty=False)
    _array(pages["pages"], "pages.pages", allow_empty=False)
    if "data_files" in pages:
        _strings(pages["data_files"], "pages.data_files")

    seen: dict[str, dict[str, Any]] = {}
    routes: set[str] = set()
    for index, raw_page in enumerate(pages["pages"]):
        location = f"pages.pages[{index}]"
        page = _object(raw_page, location)
        _known_fields(page, _PAGE_FIELDS, location)
        _required_fields(
            page,
            {"id", "requirement_id", "name", "route", "entry", "required", "states", "interactions", "motion"},
            location,
        )
        _record_identity(page, location, "page", seen)
        _string(page["name"], f"{location}.name")
        route = _route(page["route"], f"{location}.route")
        if route in routes:
            raise _error(f"page routes must be unique: {route}")
        routes.add(route)
        entry = _object(page["entry"], f"{location}.entry")
        if "url" not in entry:
            raise _error(f"{location}.entry is missing url")
        if _url_path(entry["url"], f"{location}.entry.url") != route:
            raise _error(f"{location}.entry.url does not match {location}.route")
        if "viewports" in page:
            viewports = _strings(page["viewports"], f"{location}.viewports", allow_empty=False)
            if not set(viewports).issubset(target_viewports):
                raise _error(f"{location}.viewports contains an unsupported viewport")
        elif page["required"]:
            raise _error(f"{location}.viewports is required for a required page")
        if "preserve" in page:
            _array(page["preserve"], f"{location}.preserve") if isinstance(page["preserve"], list) else _object(page["preserve"], f"{location}.preserve")
        if "design_source" in page:
            _object(page["design_source"], f"{location}.design_source")
        if "render_mode" in page:
            render_mode = _string(page["render_mode"], f"{location}.render_mode")
            if render_mode not in {"dom", "canvas_2d", "webgl_3d", "mixed"}:
                raise _error(f"{location}.render_mode is unsupported")

        element_source = page.get("elements", page.get("visible_elements"))
        element_ids: set[str] | None = None
        if element_source is not None:
            element_ids = set()
            for element_index, element in enumerate(_array(element_source, f"{location}.elements")):
                if isinstance(element, str):
                    element_id = element
                elif isinstance(element, Mapping):
                    element_id = element.get("id", element.get("element_id"))
                else:
                    element_id = None
                if not isinstance(element_id, str) or not element_id.strip() or element_id in element_ids:
                    raise _error(f"{location}.elements[{element_index}] has an invalid or duplicate id")
                element_ids.add(element_id)

        states = _array(page["states"], f"{location}.states")
        interactions = _array(page["interactions"], f"{location}.interactions")
        motions = _array(page["motion"], f"{location}.motion")
        state_ids: set[str] = set()
        for state_index, raw_state in enumerate(states):
            state_location = f"{location}.states[{state_index}]"
            state = _object(raw_state, state_location)
            _validate_state(state, state_location, seen, target_viewports, route)
            state_ids.add(state["id"])
        for interaction_index, raw_interaction in enumerate(interactions):
            interaction_location = f"{location}.interactions[{interaction_index}]"
            interaction = _object(raw_interaction, interaction_location)
            _validate_interaction(interaction, interaction_location, seen, state_ids, element_ids)
        for motion_index, raw_motion in enumerate(motions):
            motion_location = f"{location}.motion[{motion_index}]"
            motion = _object(raw_motion, motion_location)
            _validate_motion(motion, motion_location, seen, state_ids, element_ids)


def collect_requirements(pages: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Return all validated requirement records keyed by requirement_id."""

    validate_pages(pages)
    collected: dict[str, dict[str, Any]] = {}
    for page in pages["pages"]:
        page_id = page["id"]
        page_meta = {
            "id": page_id,
            "type": "page",
            "required": page["required"],
            "page_id": page_id,
        }
        collected[page["requirement_id"]] = page_meta
        for state in page["states"]:
            collected[state["requirement_id"]] = {
                "id": state["id"],
                "type": "state",
                "required": state["required"],
                "page_id": page_id,
            }
        for interaction in page["interactions"]:
            collected[interaction["requirement_id"]] = {
                "id": interaction["id"],
                "type": "keyboard" if interaction.get("type") == "keyboard" else "interaction",
                "required": interaction["required"],
                "page_id": page_id,
            }
        for motion in page["motion"]:
            collected[motion["requirement_id"]] = {
                "id": motion["id"],
                "type": "motion",
                "required": motion["required"],
                "page_id": page_id,
            }
    return collected


def required_requirement_ids(pages: Mapping[str, Any]) -> set[str]:
    """Return the IDs that must be covered by design and verification."""

    return {identifier for identifier, item in collect_requirements(pages).items() if item["required"]}


__all__ = [
    "RequirementError",
    "collect_requirements",
    "required_requirement_ids",
    "validate_pages",
]
