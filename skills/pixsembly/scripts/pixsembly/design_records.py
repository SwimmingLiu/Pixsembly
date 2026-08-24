"""Validate design records and keep verification tied to its criteria."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .contracts import canonical_json
from .requirements import collect_requirements, required_requirement_ids, validate_pages


class DesignRecordError(ValueError):
    """Raised when a design or verification record cannot be trusted."""


def _object(value: Any, location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise DesignRecordError(f"{location} must be an object")
    return value


def _string(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DesignRecordError(f"{location} must be a non-empty string")
    return value


def _integer(value: Any, location: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise DesignRecordError(f"{location} must be a non-negative integer")
    return value


def _strings(value: Any, location: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or (not allow_empty and not value):
        raise DesignRecordError(f"{location} must be a non-empty array")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise DesignRecordError(f"{location} must contain non-empty strings")
    if len(set(value)) != len(value):
        raise DesignRecordError(f"{location} must not contain duplicates")
    return value


def _references(value: Any, location: str) -> list[dict[str, Any]]:
    """Require every design input to name a file and its exact bytes."""

    if not isinstance(value, list) or not value:
        raise DesignRecordError(f"{location} must be a non-empty array")
    identifiers: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise DesignRecordError(f"{location}[{index}] must contain id, path and sha256")
        identifier = item.get("id", item.get("page_id", item.get("prototype_id", item.get("path"))))
        path = item.get("path")
        checksum = item.get("sha256")
        if not isinstance(path, str) or not path.strip():
            raise DesignRecordError(f"{location}[{index}].path is required")
        if (
            not isinstance(checksum, str)
            or not checksum.startswith("sha256:")
            or len(checksum) != 71
            or any(char not in "0123456789abcdef" for char in checksum[7:])
        ):
            raise DesignRecordError(f"{location}[{index}].sha256 is invalid")
        if not isinstance(identifier, str) or not identifier.strip() or identifier in identifiers:
            raise DesignRecordError(f"{location}[{index}] has an invalid or duplicate reference")
        identifiers.add(identifier)
    return [dict(item) for item in value]


def _known_fields(value: Mapping[str, Any], allowed: set[str], location: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise DesignRecordError(f"{location} has unknown fields: {', '.join(unknown)}")


def _required_fields(value: Mapping[str, Any], required: set[str], location: str) -> None:
    missing = sorted(required - set(value))
    if missing:
        raise DesignRecordError(f"{location} is missing {', '.join(missing)}")


def validate_design_version(version: Mapping[str, Any], pages: Mapping[str, Any]) -> None:
    """Check that a design version covers every required page record."""

    version = _object(version, "design_version")
    _known_fields(
        version,
        {
            "schema_version",
            "project_id",
            "design_version",
            "page_specs",
            "prototypes",
            "design_document",
            "design_index",
            "scene_specs",
            "entity_specs",
            "measurements",
            "timelines",
            "state_matrices",
            "requirement_ids",
            "tokens",
            "reconciliation",
            "confirmed",
            "inputs",
            "outputs",
        },
        "design_version",
    )
    _required_fields(
        version,
        {"schema_version", "project_id", "design_version", "page_specs", "prototypes", "requirement_ids"},
        "design_version",
    )
    if version["schema_version"] != "2.0":
        raise DesignRecordError("design_version.schema_version must equal '2.0'")
    _string(version["project_id"], "design_version.project_id")
    _string(version["design_version"], "design_version.design_version")
    if version["project_id"] != pages.get("project_id"):
        raise DesignRecordError("design_version.project_id does not match pages.project_id")
    _references(version["page_specs"], "design_version.page_specs")
    _references(version["prototypes"], "design_version.prototypes")
    if "design_document" in version:
        _references([version["design_document"]], "design_version.design_document")
    if "design_index" in version:
        index = _object(version["design_index"], "design_version.design_index")
        _required_fields(
            index,
            {"page_ids", "reference_image_ids", "interaction_requirement_ids", "entity_ids", "state_ids", "timeline_ids", "measurement_ids"},
            "design_version.design_index",
        )
        for field in ("page_ids", "reference_image_ids", "interaction_requirement_ids", "entity_ids", "state_ids", "timeline_ids", "measurement_ids"):
            _strings(index[field], f"design_version.design_index.{field}", allow_empty=True)
    for field in ("scene_specs", "entity_specs", "measurements", "timelines", "state_matrices"):
        if field in version:
            _references(version[field], f"design_version.{field}")
    requirement_ids = _strings(version["requirement_ids"], "design_version.requirement_ids")
    pages_requirements = collect_requirements(pages)
    unknown = sorted(set(requirement_ids) - set(pages_requirements))
    if unknown:
        raise DesignRecordError(f"design_version contains unknown requirement_id: {', '.join(unknown)}")
    missing = sorted(required_requirement_ids(pages) - set(requirement_ids))
    if missing:
        raise DesignRecordError(f"design_version is missing requirement_id: {', '.join(missing)}")
    required_pages = [
        page for page in pages.get("pages", [])
        if isinstance(page, Mapping) and page.get("required") is True
    ]
    complex_pages = [
        page
        for page in required_pages
        if page.get("render_mode", "dom") in {"canvas_2d", "webgl_3d", "mixed"}
    ]
    if complex_pages:
        if "design_document" not in version:
            raise DesignRecordError("complex pages require design_version.design_document")
        for field in ("scene_specs", "entity_specs", "measurements", "timelines"):
            references = version.get(field)
            if not isinstance(references, list) or not references:
                raise DesignRecordError(f"complex pages require design_version.{field}")
            referenced_pages = {item.get("page_id") for item in references if isinstance(item, Mapping)}
            missing_pages = sorted(
                str(page.get("id"))
                for page in complex_pages
                if page.get("id") not in referenced_pages and page.get("requirement_id") not in referenced_pages
            )
            if missing_pages:
                raise DesignRecordError(f"design_version.{field} is missing complex pages: {', '.join(missing_pages)}")
    page_specs = _references(version["page_specs"], "design_version.page_specs")
    prototypes = _references(version["prototypes"], "design_version.prototypes")

    def references_for_page(references: list[dict[str, Any]], page: Mapping[str, Any]) -> list[dict[str, Any]]:
        page_id = str(page.get("id", ""))
        requirement_id = str(page.get("requirement_id", ""))
        matched: list[dict[str, Any]] = []
        for reference in references:
            reference_page = reference.get("page_id")
            if reference_page in {page_id, requirement_id}:
                matched.append(reference)
                continue
            # A single-page project may use the older reference format,
            # where the resource id does not also encode its page.
            if len(required_pages) == 1 and not reference_page:
                matched.append(reference)
        return matched

    # A single page may use a legacy reference without page_id.  Once the
    # scope contains multiple required pages, each reference must identify its
    # page so a later edit cannot silently change another page's design.
    if len(required_pages) > 1:
        for label, references in (("page_specs", page_specs), ("prototypes", prototypes)):
            if any(not reference.get("page_id") for reference in references):
                raise DesignRecordError(f"design_version.{label} references must identify a page")
    for page in required_pages:
        if not references_for_page(page_specs, page):
            raise DesignRecordError(
                f"design_version.page_specs is missing the required page: {page.get('id')}"
            )
        if not references_for_page(prototypes, page):
            raise DesignRecordError(
                f"design_version.prototypes is missing the required page: {page.get('id')}"
            )
    for label, references in (("page_specs", page_specs), ("prototypes", prototypes)):
        page_paths = [
            reference.get("path")
            for reference in references
            if reference.get("page_id") or reference.get("id")
        ]
        if len(page_paths) != len(set(page_paths)):
            raise DesignRecordError(f"design_version.{label} reuses one file for multiple page records")
    if "tokens" in version and not isinstance(version["tokens"], (str, Mapping)):
        raise DesignRecordError("design_version.tokens must be a path or reference object")
    if "reconciliation" in version:
        if isinstance(version["reconciliation"], Mapping) and "conflicts" in version["reconciliation"]:
            validate_reconciliation(version["reconciliation"])
        elif not isinstance(version["reconciliation"], (str, Mapping)):
            raise DesignRecordError("design_version.reconciliation must be a path or record")
    if "confirmed" in version and not isinstance(version["confirmed"], bool):
        raise DesignRecordError("design_version.confirmed must be a boolean")


def validate_reconciliation(reconciliation: Mapping[str, Any]) -> None:
    """Validate the conflict list and reject unresolved conflicts."""

    reconciliation = _object(reconciliation, "reconciliation")
    _known_fields(reconciliation, {"schema_version", "project_id", "revision", "conflicts"}, "reconciliation")
    _required_fields(reconciliation, {"schema_version", "project_id", "revision", "conflicts"}, "reconciliation")
    if reconciliation["schema_version"] != "2.0":
        raise DesignRecordError("reconciliation.schema_version must equal '2.0'")
    _string(reconciliation["project_id"], "reconciliation.project_id")
    _integer(reconciliation["revision"], "reconciliation.revision")
    conflicts = reconciliation["conflicts"]
    if not isinstance(conflicts, list):
        raise DesignRecordError("reconciliation.conflicts must be an array")
    identifiers: set[str] = set()
    for index, raw_conflict in enumerate(conflicts):
        location = f"reconciliation.conflicts[{index}]"
        conflict = _object(raw_conflict, location)
        _known_fields(
            conflict,
            {
                "conflict_id",
                "page_id",
                "state_id",
                "sources",
                "location",
                "suggested_resolution",
                "user_decision",
                "status",
                "input_sha256",
                "source_a",
                "source_b",
                "left",
                "right",
                "details",
                "decision",
                "resolution",
                "design_version",
                "pages_sha256",
                "prototype_sha256",
            },
            location,
        )
        _required_fields(conflict, {"conflict_id", "status"}, location)
        identifier = _string(conflict["conflict_id"], f"{location}.conflict_id")
        if identifier in identifiers:
            raise DesignRecordError(f"conflict_id is duplicated: {identifier}")
        identifiers.add(identifier)
        status = _string(conflict["status"], f"{location}.status")
        if status not in {"unresolved", "resolved", "accepted", "rejected"}:
            raise DesignRecordError(f"{location}.status is unsupported")
        if status == "unresolved":
            raise DesignRecordError("reconciliation contains unresolved conflict")


def criteria_covers_requirements(criteria: Mapping[str, Any], pages: Mapping[str, Any]) -> None:
    """Check that criteria names every required requirement exactly once."""

    criteria = _object(criteria, "criteria")
    _known_fields(
        criteria,
        {
            "schema_version",
            "project_id",
            "revision",
            "browsers",
            "viewports",
            "fixtures",
            "requirements",
            "dpr",
            "fonts",
            "themes",
            "language",
            "timezone",
            "ignore_regions",
            "visual_thresholds",
            "non_negotiable_failures",
            "waivable_case_ids",
            "exceptions",
            "stack_checks",
            "requirement_targets",
            "requirements_by_target",
            "install",
            "test",
            "build",
        },
        "criteria",
    )
    _required_fields(
        criteria,
        {"schema_version", "project_id", "revision", "browsers", "viewports", "fixtures", "requirements"},
        "criteria",
    )
    if criteria["schema_version"] != "2.0":
        raise DesignRecordError("criteria.schema_version must equal '2.0'")
    _string(criteria["project_id"], "criteria.project_id")
    _integer(criteria["revision"], "criteria.revision")
    if criteria["project_id"] != pages.get("project_id"):
        raise DesignRecordError("criteria.project_id does not match pages.project_id")
    _strings(criteria["browsers"], "criteria.browsers")
    _strings(criteria["viewports"], "criteria.viewports")
    _strings(criteria["fixtures"], "criteria.fixtures")
    requirement_ids = _strings(criteria["requirements"], "criteria.requirements")
    all_requirements = collect_requirements(pages)
    unknown = sorted(set(requirement_ids) - set(all_requirements))
    if unknown:
        raise DesignRecordError(f"criteria contains unknown requirement_id: {', '.join(unknown)}")
    missing = sorted(required_requirement_ids(pages) - set(requirement_ids))
    if missing:
        raise DesignRecordError(f"criteria is missing requirement_id: {', '.join(missing)}")
    for field in ("dpr", "fonts", "themes", "language", "timezone", "ignore_regions", "visual_thresholds", "non_negotiable_failures", "waivable_case_ids", "exceptions", "stack_checks", "requirement_targets", "requirements_by_target", "install", "test", "build"):
        if field in criteria and not isinstance(criteria[field], (str, int, float, bool, list, dict)):
            raise DesignRecordError(f"criteria.{field} is not valid JSON")


def criteria_sha256(criteria: Mapping[str, Any]) -> str:
    """Return the content hash used by verification results."""

    import hashlib

    return "sha256:" + hashlib.sha256(canonical_json(criteria)).hexdigest()


def is_verification_current(result: Mapping[str, Any], criteria: Mapping[str, Any]) -> bool:
    """Return whether a result is still bound to the exact criteria bytes."""

    if not isinstance(result, Mapping) or not isinstance(criteria, Mapping):
        return False
    bound_hash = result.get("criteria_sha256")
    if not isinstance(bound_hash, str):
        return False
    try:
        return bound_hash == criteria_sha256(criteria)
    except (TypeError, ValueError):
        return False


__all__ = [
    "DesignRecordError",
    "criteria_covers_requirements",
    "criteria_sha256",
    "is_verification_current",
    "validate_design_version",
    "validate_reconciliation",
]
