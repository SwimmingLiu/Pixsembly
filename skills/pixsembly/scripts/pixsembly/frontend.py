"""Capability probing and framework-neutral frontend generation entry points."""

from __future__ import annotations

import html
import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .contracts import ContractError, canonical_json, read_json, sha256_file, validate_document
from .design_records import validate_design_version, validate_reconciliation
from .requirements import validate_pages
from .assets import validate_registry
from .experience_records import ExperienceRecordError, validate_design_artifacts
from .scene_renderer import SceneRendererError, build_scene_payload
from .scope import load_authorization


class FrontendError(RuntimeError):
    """Raised when a target frontend is outside the supported combinations."""


def motion_timing(motion: Mapping[str, Any]) -> tuple[int, int, str, str]:
    """Read the small DOM animation contract shared by all adapters."""

    raw_duration = motion.get("duration_ms", motion.get("duration", 0))
    raw_delay = motion.get("delay_ms", motion.get("delay", 0))
    try:
        duration = int(raw_duration)
        delay = int(raw_delay)
    except (TypeError, ValueError) as exc:
        raise FrontendError("motion duration and delay must be integers") from exc
    if duration < 0 or delay < 0:
        raise FrontendError("motion duration and delay must be non-negative")
    easing = str(motion.get("easing", "ease"))
    # The value is emitted into generated CSS.  Keep the accepted grammar to
    # timing-function names and functions; page validation still owns the
    # semantic meaning of the motion record.
    if not re.fullmatch(r"[A-Za-z0-9_(),.%+\-\s]+", easing):
        raise FrontendError("motion easing contains unsafe CSS characters")
    reduced = motion.get("reduced_motion", {})
    reduced_mode = reduced.get("mode", "reduced") if isinstance(reduced, Mapping) else "reduced"
    if reduced_mode not in {"none", "alternative", "no_animation", "reduced"}:
        raise FrontendError("motion reduced_motion mode is unsupported")
    return duration, delay, easing, str(reduced_mode)


def _project_is_initialized(root: Path) -> bool:
    pixsembly = root / ".pixsembly"
    if pixsembly.is_symlink():
        raise FrontendError(".pixsembly must be a real directory")
    if pixsembly.exists() and not pixsembly.is_dir():
        raise FrontendError(".pixsembly must be a directory")
    return pixsembly.exists()


def _load_json_record(root: Path, relative: str, label: str) -> dict[str, Any]:
    path = root / relative
    if path.is_symlink() or not path.is_file():
        raise FrontendError(f"confirmed {label} record is missing")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FrontendError(f"confirmed {label} record is invalid") from exc
    if not isinstance(value, dict):
        raise FrontendError(f"confirmed {label} record must be an object")
    return value


def _check_project_file(root: Path, relative: str, label: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or "." in path.parts or "\\" in relative:
        raise FrontendError(f"{label} path is unsafe: {relative}")
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise FrontendError(f"{label} path contains a symbolic link: {relative}")
    return root / path


def _load_authoritative_pages(root: Path, supplied: Mapping[str, Any] | None = None) -> tuple[dict[str, Any], str]:
    """Read the current page list from the project, never from a caller copy."""

    relative = ".pixsembly/scope/pages.json"
    stored = _load_json_record(root, relative, "pages")
    try:
        validate_document(stored, "pages.schema.json")
        validate_pages(stored)
    except Exception as exc:
        raise FrontendError("confirmed pages record is invalid") from exc
    if supplied is not None and (not isinstance(supplied, Mapping) or dict(supplied) != stored):
        raise FrontendError("pages must match the confirmed pages record")
    return stored, sha256_file(root / relative)


def _has_confirmation(root: Path, confirmation_type: str, files: Mapping[str, str]) -> bool:
    directory = root / ".pixsembly" / "confirmations"
    if directory.is_symlink() or not directory.is_dir():
        return False
    for path in directory.glob("*.confirmation.json"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            value = read_json(path)
            validate_document(value, "confirmation-record.schema.json")
        except Exception:
            continue
        if value.get("status") != "confirmed" or value.get("confirmation_type") != confirmation_type:
            continue
        bound = value.get("files")
        if isinstance(bound, Mapping) and all(bound.get(name) == checksum for name, checksum in files.items()):
            return True
    return False


def _load_authoritative_design_and_assets(
    root: Path, pages: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], str, str, dict[str, Any]]:
    design_relative = ".pixsembly/design/version.json"
    assets_relative = ".pixsembly/assets/registry.json"
    design = _load_json_record(root, design_relative, "design")
    assets = _load_json_record(root, assets_relative, "asset")
    try:
        validate_document(design, "design.schema.json")
        validate_document(assets, "asset.schema.json")
        validate_design_version(design, pages)
    except Exception as exc:
        raise FrontendError("confirmed design or asset record is invalid") from exc
    if design.get("project_id") != pages.get("project_id") or assets.get("project_id") != pages.get("project_id"):
        raise FrontendError("design and asset project_id do not match pages")
    complex_pages = [
        page
        for page in pages.get("pages", [])
        if isinstance(page, Mapping)
        and page.get("required") is True
        and page.get("render_mode", "dom") in {"canvas_2d", "webgl_3d", "mixed"}
    ]
    if complex_pages:
        try:
            validate_design_artifacts(root, design, pages, assets=assets)
        except ExperienceRecordError as exc:
            raise FrontendError(f"complex visual records are invalid: {exc}") from exc
        try:
            scene_data = build_scene_payload(root, pages, design, assets)
        except SceneRendererError as exc:
            raise FrontendError(f"complex visual pages require an executable scene renderer: {exc}") from exc
        # An external scene can generate a candidate bridge entrypoint so the
        # page structure remains inspectable.  Its browser runtime must report
        # ``runtime_unavailable`` until the protected renderer supplies a
        # matching response and signed evidence; generation is not delivery.
    else:
        scene_data = {}
    page_elements: list[Any] = []
    for page in pages.get("pages", []):
        if isinstance(page, Mapping):
            page_elements.extend(page.get("elements", page.get("visible_elements", [])) or [])
    # Page specifications are the authoritative design-side list of visible
    # elements.  Keeping only the page-list elements here lets a design file
    # silently introduce an image that the asset registry never covers.
    specification_elements: set[str] = set()
    for reference in design.get("page_specs", []):
        if not isinstance(reference, Mapping):
            continue
        value, _ = _read_reference(root, reference, "design.page_specs")
        specification_elements.update(visible_element_ids(value))
    page_element_ids = set(element_ids(page_elements))
    if page_element_ids and specification_elements and page_element_ids != specification_elements:
        raise FrontendError("page specifications and pages list different visible elements")
    covered_elements = sorted(specification_elements or page_element_ids)
    try:
        validate_registry(
            assets,
            covered_elements,
            covered_elements,
            project_root=root,
            require_public_path=True,
        )
    except Exception as exc:
        raise FrontendError("asset registry does not cover page elements") from exc
    for field in ("page_specs", "prototypes"):
        references = design.get(field)
        if not isinstance(references, list) or not references:
            raise FrontendError(f"design.{field} is empty")
        for reference in references:
            if not isinstance(reference, Mapping) or not isinstance(reference.get("path"), str):
                raise FrontendError(f"design.{field} must contain file references")
            path = _check_project_file(root, reference["path"], f"design.{field}")
            if path.is_symlink() or not path.is_file() or sha256_file(path) != reference.get("sha256"):
                raise FrontendError(f"design.{field} file changed: {reference['path']}")
    for field in ("tokens", "reconciliation"):
        value = design.get(field)
        if value is None:
            continue
        if isinstance(value, str):
            raise FrontendError(f"design.{field} must include a file path and sha256")
        if isinstance(value, Mapping) and "conflicts" in value:
            if field == "reconciliation":
                try:
                    validate_reconciliation(value)
                except Exception as exc:
                    raise FrontendError("design reconciliation contains unresolved differences") from exc
            continue
        if not isinstance(value, Mapping) or not isinstance(value.get("path"), str) or not isinstance(value.get("sha256"), str):
            raise FrontendError(f"design.{field} must include a file path and sha256")
        path = _check_project_file(root, value["path"], f"design.{field}")
        if path.is_symlink() or not path.is_file() or sha256_file(path) != value["sha256"]:
            raise FrontendError(f"design.{field} file changed: {value['path']}")
        if field == "reconciliation":
            try:
                reconciliation = read_json(path)
                validate_reconciliation(reconciliation)
            except Exception as exc:
                raise FrontendError("design reconciliation is invalid") from exc
    if design.get("confirmed") is not True or assets.get("confirmed") is not True:
        raise FrontendError("design and assets must be confirmed before frontend generation")
    for asset in assets.get("assets", []):
        if not isinstance(asset, Mapping):
            continue
        implementation = asset.get("implementation")
        if implementation not in {"existing_image", "generated_opaque_image", "generated_transparent_image"}:
            continue
        public_path = asset.get("public_path")
        if not isinstance(public_path, str) or not public_path:
            raise FrontendError("confirmed image is missing public_path")
        public_file = _safe_project_relative_file(root, public_path, "asset public_path")
        if not public_file.is_file() or sha256_file(public_file) != asset.get("sha256"):
            raise FrontendError(f"asset public file is missing or changed: {public_path}")
    design_sha = sha256_file(root / design_relative)
    assets_sha = sha256_file(root / assets_relative)
    page_sha = sha256_file(root / ".pixsembly/scope/pages.json")
    if not _has_confirmation(
        root,
        "design",
        {
            design_relative: design_sha,
            ".pixsembly/scope/pages.json": page_sha,
        },
    ):
        raise FrontendError("current design confirmation is missing or stale")
    if assets.get("assets") and not _has_confirmation(
        root,
        "assets",
        {
            assets_relative: assets_sha,
            design_relative: design_sha,
            ".pixsembly/scope/pages.json": page_sha,
        },
    ):
        raise FrontendError("current asset confirmation is missing or stale")
    return design, assets, design_sha, assets_sha, scene_data


def _read_reference(root: Path, reference: Mapping[str, Any], label: str) -> tuple[Any, str]:
    """Read one design reference after checking its path and content hash."""

    path_value = reference.get("path")
    expected = reference.get("sha256")
    if not isinstance(path_value, str) or not isinstance(expected, str):
        raise FrontendError(f"{label} reference must include path and sha256")
    path = _check_project_file(root, path_value, label)
    if path.is_symlink() or not path.is_file() or sha256_file(path) != expected:
        raise FrontendError(f"{label} file changed: {path_value}")
    if path.suffix.lower() == ".json":
        try:
            value = read_json(path)
        except Exception as exc:
            raise FrontendError(f"{label} JSON is invalid: {path_value}") from exc
    else:
        value = path.read_bytes()
    return value, expected


def _safe_project_relative_file(root: Path, relative: str, label: str) -> Path:
    """Resolve a project file while refusing absolute paths and links."""

    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise FrontendError(f"{label} path is unsafe: {relative}")
    path = Path(relative)
    if path.is_absolute() or "." in path.parts or ".." in path.parts:
        raise FrontendError(f"{label} path is unsafe: {relative}")
    return _check_project_file(root, relative, label)


def element_ids(value: Any) -> list[str]:
    """Return visible element identifiers from pages or a page specification."""

    if isinstance(value, Mapping):
        candidates: list[Any] = []
        for key in ("elements", "visible_elements", "assets", "images", "image_assets"):
            raw = value.get(key)
            if isinstance(raw, list):
                candidates.extend(raw)
        value = candidates
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        if isinstance(item, str):
            identifier = item
        elif isinstance(item, Mapping):
            identifier = item.get("element_id", item.get("visible_element_id", item.get("asset_id", item.get("id"))))
        else:
            identifier = None
        if isinstance(identifier, str) and identifier and identifier not in result:
            result.append(identifier)
    return result


def visible_element_ids(value: Any) -> list[str]:
    """Read visible elements from nested page-spec sections."""

    found: list[str] = []

    def visit(node: Any, *, collect: bool = False) -> None:
        if isinstance(node, Mapping):
            for key, child in node.items():
                should_collect = key in {"elements", "visible_elements", "assets", "images", "image_assets"}
                if should_collect:
                    for identifier in element_ids(child):
                        if identifier not in found:
                            found.append(identifier)
                visit(child, collect=should_collect or collect)
        elif isinstance(node, list):
            for child in node:
                if collect and isinstance(child, Mapping):
                    identifier = child.get("element_id", child.get("visible_element_id", child.get("asset_id")))
                    if isinstance(identifier, str) and identifier and identifier not in found:
                        found.append(identifier)
                visit(child, collect=collect)

    visit(value)
    return found


def page_spec_for_page(design: Mapping[str, Any], page: Mapping[str, Any]) -> dict[str, Any]:
    """Select one already-read page specification without inventing a fallback."""

    records = design.get("page_specs_data", {})
    if not isinstance(records, Mapping):
        return {}
    for identifier in (page.get("id"), page.get("requirement_id")):
        if isinstance(identifier, str) and isinstance(records.get(identifier), Mapping):
            value = records[identifier]
            return dict(value.get("page", value)) if isinstance(value.get("page", value), Mapping) else {}
    return {}


def page_spec_nodes(spec: Mapping[str, Any], *, framework: str = "html") -> str:
    """Render the small, structured component list used by a page specification."""

    raw = spec.get("components", spec.get("regions", spec.get("layout", {})))
    if isinstance(raw, Mapping):
        raw = raw.get("components", raw.get("regions", []))
    if not isinstance(raw, list):
        return ""
    class_attribute = "className" if framework == "react" else "class"
    allowed_tags = {"article", "aside", "button", "div", "footer", "header", "h2", "h3", "li", "main", "nav", "p", "section", "span", "ul"}

    def render(items: Any) -> str:
        if not isinstance(items, list):
            return ""
        output: list[str] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            identifier = item.get("id", item.get("element_id", item.get("component_id", "component")))
            kind = str(item.get("type", item.get("kind", "div"))).lower()
            tag = kind if kind in allowed_tags else "div"
            attrs = f' data-component-id="{html.escape(str(identifier), quote=True)}" data-component-type="{html.escape(kind, quote=True)}"'
            classes = item.get("class", item.get("class_name"))
            if isinstance(classes, str) and classes:
                attrs += f' {class_attribute}="{html.escape(classes, quote=True)}"'
            text = item.get("text", item.get("label", item.get("title", item.get("content", ""))))
            if isinstance(text, (dict, list)):
                text = json_literal(text)
            body = visible_text(text) if text not in (None, "") else ""
            body += render(item.get("children", item.get("components", [])))
            output.append(f"<{tag}{attrs}>{body}</{tag}>")
        return "".join(output)

    return render(raw)


def page_spec_responsive(spec: Mapping[str, Any]) -> Mapping[str, Any]:
    value = spec.get("responsive", spec.get("responsive_rules", {}))
    if isinstance(value, Mapping):
        return value
    layout = spec.get("layout")
    if isinstance(layout, Mapping) and isinstance(layout.get("responsive"), Mapping):
        return layout["responsive"]
    return {}


def page_spec_responsive_css(spec: Mapping[str, Any], selector: str) -> str:
    """Translate the documented responsive fields into a small CSS subset."""

    rules = page_spec_responsive(spec)
    if not rules:
        return ""
    output: list[str] = []
    property_names = {
        "display": "display",
        "gap": "gap",
        "padding": "padding",
        "margin": "margin",
        "grid_template_columns": "grid-template-columns",
        "flex_direction": "flex-direction",
        "align_items": "align-items",
        "justify_content": "justify-content",
        "visibility": "visibility",
    }
    for breakpoint, raw in rules.items():
        if not isinstance(raw, Mapping):
            continue
        width = raw.get("max_width", raw.get("max-width"))
        if width is None and isinstance(breakpoint, str):
            match = re.search(r"(\d+)px", breakpoint)
            width = f"{match.group(1)}px" if match else None
        if width is None:
            continue
        declarations: list[str] = []
        values = raw.get("css", raw)
        if isinstance(values, Mapping):
            for key, value in values.items():
                css_key = property_names.get(key) if isinstance(property_names, Mapping) else None
                if css_key is None and key in property_names:
                    css_key = key
                if css_key is None and key == "layout" and value == "stack":
                    css_key, value = "flex-direction", "column"
                if css_key is None or not isinstance(value, (str, int, float)):
                    continue
                declarations.append(f"{css_key}: {html.escape(str(value), quote=True)};")
        if declarations:
            output.append(f"@media (max-width: {html.escape(str(width), quote=True)}) {{ {selector} {{ {' '.join(declarations)} }} }}")
    return "\n".join(output) + ("\n" if output else "")


def load_authoritative_inputs(project_root: Path) -> dict[str, Any]:
    """Load the current confirmed inputs used by all frontend adapters.

    Every call reads the project files again.  A caller can inspect the
    returned values, but cannot replace the records used for generation.
    """

    root = Path(project_root)
    if not _project_is_initialized(root):
        raise FrontendError("project must be initialized before loading authoritative inputs")
    try:
        load_authorization(root)
    except Exception as exc:
        raise FrontendError("current scope authorization is missing or stale") from exc
    pages, pages_sha = _load_authoritative_pages(root)
    design, assets, design_sha, assets_sha, scene_data = _load_authoritative_design_and_assets(root, pages)
    page_specs: dict[str, Any] = {}
    for reference in design.get("page_specs", []):
        if isinstance(reference, Mapping):
            value, _ = _read_reference(root, reference, "design.page_specs")
            identifier = str(reference.get("page_id") or reference.get("id"))
            page_specs[identifier] = value
    font_faces: list[dict[str, Any]] = []
    for reference in design.get("measurements", []):
        if not isinstance(reference, Mapping):
            continue
        value, _ = _read_reference(root, reference, "design.measurements")
        measurements = value.get("measurements", []) if isinstance(value, Mapping) else value
        if not isinstance(measurements, list):
            continue
        for measurement in measurements:
            if not isinstance(measurement, Mapping):
                continue
            typography = measurement.get("typography")
            if isinstance(typography, Mapping):
                font_faces.append(dict(typography))
    tokens: Any = None
    token_reference = design.get("tokens")
    if isinstance(token_reference, Mapping):
        tokens, _ = _read_reference(root, token_reference, "design.tokens")
    elif isinstance(token_reference, str):
        token_path = _check_project_file(root, token_reference, "design.tokens")
        if token_path.is_symlink() or not token_path.is_file():
            raise FrontendError("design.tokens file is missing")
        try:
            tokens = read_json(token_path)
        except Exception as exc:
            raise FrontendError("design.tokens JSON is invalid") from exc
    reconciliation: Any = design.get("reconciliation")
    if isinstance(reconciliation, Mapping) and "path" in reconciliation:
        reconciliation, _ = _read_reference(root, reconciliation, "design.reconciliation")
    elif isinstance(reconciliation, str):
        reconciliation_path = _check_project_file(root, reconciliation, "design.reconciliation")
        if reconciliation_path.is_symlink() or not reconciliation_path.is_file():
            raise FrontendError("design.reconciliation file is missing")
        try:
            reconciliation = read_json(reconciliation_path)
        except Exception as exc:
            raise FrontendError("design.reconciliation JSON is invalid") from exc
    if "data_access" not in pages and "data_files" not in pages:
        raise FrontendError("confirmed pages record must declare data_access, including mode none")
    return {
        "pages": pages,
        "design": design,
        "assets": assets,
        "data_access": normalize_data_access(pages.get("data_access") if "data_access" in pages else pages.get("data_files")),
        "page_specs": page_specs,
        "font_faces": font_faces,
        "tokens": tokens if isinstance(tokens, Mapping) else {},
        "reconciliation": reconciliation,
        "scene_data": scene_data,
        "hashes": {"pages": pages_sha, "design": design_sha, "assets": assets_sha},
    }


def _load_confirmed_record(
    root: Path,
    relative: str,
    label: str,
    supplied: dict[str, Any] | Path | None,
) -> dict[str, Any]:
    """Read the authoritative project record and reject substitutions."""

    expected = root / relative
    stored = _load_json_record(root, relative, label)
    if supplied is None:
        return stored
    if isinstance(supplied, Path):
        supplied_path = supplied if supplied.is_absolute() else root / supplied
        if supplied_path != expected:
            raise FrontendError(f"{label} must come from {relative}")
        return stored
    if isinstance(supplied, Mapping):
        if dict(supplied) != stored:
            raise FrontendError(f"supplied {label} record does not match the confirmed file")
        return stored
    raise FrontendError(f"{label} must be a record or path")


def _candidate_root(root: Path) -> Path:
    """Create a private candidate directory; never return the project root."""

    frontend = root / ".pixsembly" / "frontend"
    if frontend.is_symlink() or (frontend.exists() and not frontend.is_dir()):
        raise FrontendError(".pixsembly/frontend must be a real directory")
    frontend.mkdir(parents=True, exist_ok=True)
    candidates = frontend / "candidates"
    if candidates.is_symlink() or (candidates.exists() and not candidates.is_dir()):
        raise FrontendError("frontend candidate directory must be a real directory")
    candidates.mkdir(exist_ok=True)
    candidate = candidates / ("candidate-" + uuid.uuid4().hex)
    candidate.mkdir()
    return candidate


def _write_candidate_files(root: Path, target: Path, files: dict[Path, str], *, initialized: bool) -> list[Path]:
    if initialized:
        candidate_root = _candidate_root(root)
    else:
        candidate_root = target
        candidate_root.mkdir(parents=True, exist_ok=True)
    output: list[Path] = []
    for relative, content in files.items():
        if relative.is_absolute() or ".." in relative.parts or "." in relative.parts:
            raise FrontendError(f"generated file path is unsafe: {relative}")
        destination = candidate_root / relative
        current = candidate_root
        for part in relative.parts[:-1]:
            current = current / part
            if current.is_symlink() or (current.exists() and not current.is_dir()):
                raise FrontendError(f"generated parent is not a real directory: {relative}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink() or (destination.exists() and not destination.is_file()):
            raise FrontendError(f"generated target is not a regular file: {relative}")
        if destination.exists() and initialized:
            raise FrontendError(f"candidate target already exists: {relative}")
        destination.write_text(content, encoding="utf-8")
        output.append(destination)
    return output


def prepare_generation_inputs(
    project_root: Path,
    pages: dict[str, Any],
    *,
    design: dict[str, Any] | Path | None,
    assets: dict[str, Any] | Path | None,
    data_access: Any,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], bool, Any, dict[str, Any]]:
    """Load the confirmed records used by an adapter.

    A temporary, uninitialised directory is still supported for local adapter
    smoke tests.  Once ``.pixsembly/`` exists, all three records are required
    and the adapter must produce candidates instead of modifying user files.
    """

    root = Path(project_root)
    initialized = _project_is_initialized(root)
    if not isinstance(pages, dict):
        raise FrontendError("pages must be an object")
    if initialized:
        if root / ".pixsembly" in {root, Path("/")}:
            raise FrontendError("invalid project root")
        # Scope, pages, design, assets and all referenced files are loaded from
        # disk together.  This keeps every adapter on the same input snapshot.
        authoritative = load_authoritative_inputs(root)
        pages = authoritative["pages"]
        design_value = dict(authoritative["design"])
        design_value["tokens_data"] = authoritative.get("tokens", {})
        design_value["page_specs_data"] = authoritative.get("page_specs", {})
        design_value["font_faces_data"] = authoritative.get("font_faces", [])
        design_value["scene_data"] = authoritative.get("scene_data", {})
        assets_value = authoritative["assets"]
        if design is not None and isinstance(design, Path):
            _load_confirmed_record(root, ".pixsembly/design/version.json", "design", design)
        elif design is not None and isinstance(design, Mapping) and dict(design) != authoritative["design"]:
            raise FrontendError("supplied design record does not match the confirmed file")
        if assets is not None and isinstance(assets, Path):
            _load_confirmed_record(root, ".pixsembly/assets/registry.json", "asset", assets)
        elif assets is not None and isinstance(assets, Mapping) and dict(assets) != assets_value:
            raise FrontendError("supplied asset record does not match the confirmed file")
        required_ids = {
            str(page.get("requirement_id"))
            for page in pages.get("pages", [])
            if isinstance(page, dict) and page.get("required") is True and page.get("requirement_id")
        }
        declared_design_ids = design_value.get("requirement_ids", [])
        if required_ids and (not isinstance(declared_design_ids, list) or not required_ids.issubset(set(declared_design_ids))):
            raise FrontendError("confirmed design does not cover every required page")
        stored_data_access = normalize_data_access(authoritative.get("data_access") or {"mode": "none"})
        if data_access is not None and data_access != stored_data_access:
            raise FrontendError("data access must match the confirmed project record")
        data_access = stored_data_access
        scene_data = authoritative.get("scene_data", {})
    else:
        design_value = dict(design) if isinstance(design, dict) else {"design_version": "unbound", "confirmed": False}
        assets_value = dict(assets) if isinstance(assets, dict) else {"assets": [], "confirmed": False}
        if data_access is None:
            data_access = normalize_data_access(pages.get("data_access") or pages.get("data_files") or {"mode": "none"})
        else:
            data_access = normalize_data_access(data_access)
        scene_data = {}
    return pages, design_value, assets_value, initialized, data_access, scene_data


def asset_ids(assets: dict[str, Any]) -> list[str]:
    values = assets.get("assets", assets.get("elements", []))
    if not isinstance(values, list):
        raise FrontendError("assets.assets must be an array")
    result: list[str] = []
    for index, item in enumerate(values):
        if not isinstance(item, dict):
            raise FrontendError(f"assets.assets[{index}] must be an object")
        identifier = item.get("element_id", item.get("asset_id", item.get("id")))
        if not isinstance(identifier, str) or not identifier:
            raise FrontendError(f"assets.assets[{index}] has no element id")
        if identifier in result:
            raise FrontendError(f"asset id is duplicated: {identifier}")
        result.append(identifier)
    return result


def generation_metadata(design: dict[str, Any], assets: dict[str, Any], data_access: Any) -> dict[str, Any]:
    return {
        "design_version": str(design.get("design_version", "")),
        "asset_ids": asset_ids(assets),
        "image_assets": image_assets(assets),
        "data_access": normalize_data_access(data_access),
        "tokens": design.get("tokens_data", {}) if isinstance(design.get("tokens_data"), Mapping) else {},
        "page_specs": design.get("page_specs_data", {}) if isinstance(design.get("page_specs_data"), Mapping) else {},
        "font_faces": font_faces(design.get("font_faces_data", design.get("fonts", []))),
    }


def font_faces(value: Any) -> list[dict[str, Any]]:
    """Normalize measured font files into safe public URLs for generated CSS."""

    if isinstance(value, Mapping):
        value = value.get("fonts", value.get("font_faces", []))
    if not isinstance(value, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int, str]] = set()
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise FrontendError(f"font_faces[{index}] must be an object")
        path_value = item.get("public_path", item.get("font_file", item.get("path")))
        if not isinstance(path_value, str) or not path_value.strip():
            raise FrontendError(f"font_faces[{index}] is missing font_file")
        normalized = path_value.replace("\\", "/")
        path = Path(normalized)
        # A POSIX Path does not treat a Windows drive or URI scheme as
        # absolute. Reject both explicitly before emitting a browser URL.
        if (
            re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", normalized)
            or "://" in normalized
            or path.is_absolute()
            or "." in path.parts
            or ".." in path.parts
        ):
            raise FrontendError(f"font_faces[{index}] path is unsafe")
        if normalized.startswith("public/"):
            normalized = normalized[7:]
        family = str(item.get("font_family", item.get("family", path.stem))).strip()
        if not family:
            raise FrontendError(f"font_faces[{index}] family is empty")
        try:
            weight = int(item.get("weight", 400))
        except (TypeError, ValueError) as exc:
            raise FrontendError(f"font_faces[{index}] weight is invalid") from exc
        if weight < 1 or weight > 1000:
            raise FrontendError(f"font_faces[{index}] weight is invalid")
        style = str(item.get("style", "normal"))
        if style not in {"normal", "italic", "oblique"}:
            raise FrontendError(f"font_faces[{index}] style is invalid")
        url = "/" + normalized.lstrip("/")
        key = (family, url, weight, style)
        if key in seen:
            continue
        seen.add(key)
        result.append(
            {
                "family": family,
                "url": url,
                "font_file": normalized,
                "weight": weight,
                "style": style,
                "sha256": item.get("font_sha256", item.get("sha256")),
            }
        )
    return result


def font_face_css(value: Any) -> str:
    """Emit constrained @font-face rules and a matching font stack."""

    if isinstance(value, list) and all(
        isinstance(item, Mapping) and isinstance(item.get("url"), str) and isinstance(item.get("family"), str)
        for item in value
    ):
        faces = [dict(item) for item in value]
    else:
        faces = font_faces(value)
    if not faces:
        return ""
    lines: list[str] = []
    for face in faces:
        family = str(face["family"]).replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ")
        url = html.escape(str(face["url"]), quote=True)
        suffix = Path(str(face["url"])).suffix.lower()
        format_name = {".woff2": "woff2", ".woff": "woff", ".ttf": "truetype", ".otf": "opentype"}.get(suffix)
        format_clause = f" format('{format_name}')" if format_name else ""
        lines.append(
            f"@font-face {{ font-family: '{family}'; src: url('{url}'){format_clause}; font-style: {face['style']}; font-weight: {face['weight']}; font-display: block; }}\n"
        )
    stack = ", ".join("'" + str(face["family"]).replace("\\", "\\\\").replace("'", "\\'") + "'" for face in faces)
    return "".join(lines) + f":root {{ font-family: {stack}, system-ui, sans-serif; }}\n"


def scene_data_sha256(scene_data: Any) -> str | None:
    """Hash the executable scene snapshot embedded in generated frontend code."""

    if not isinstance(scene_data, Mapping) or not scene_data:
        return None
    return "sha256:" + hashlib.sha256(canonical_json(scene_data)).hexdigest()


def frontend_artifact_binding(
    project_root: Path,
    manifest: Mapping[str, Any],
    *,
    page_id: str | None = None,
    requirement_ids: tuple[str, ...] = (),
    revision: int | None = None,
) -> dict[str, Any]:
    """Return the immutable frontend file closure used by one page run.

    The frontend manifest is a source-of-truth file list, not a permission to
    hash the whole project.  A page binding selects files associated with its
    requirement IDs and entrypoint mapping, then verifies every selected file
    again before calculating the digest.  Verification records, caches and
    unrelated pages are never included.
    """

    root = Path(project_root)
    if not isinstance(manifest, Mapping):
        raise FrontendError("frontend manifest must be an object")
    try:
        validate_document(dict(manifest), "frontend.schema.json")
    except Exception as exc:
        raise FrontendError("frontend manifest is invalid") from exc
    if manifest.get("status") != "passed":
        raise FrontendError("frontend manifest is not passed")
    raw_files = manifest.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise FrontendError("frontend manifest has no files")
    required = {value for value in requirement_ids if isinstance(value, str) and value}
    selected: dict[str, dict[str, Any]] = {}
    entrypoint_paths: set[str] = set()
    closure_paths: set[str] | None = None
    artifact_closures = manifest.get("artifact_closures")
    if page_id is not None and isinstance(artifact_closures, Mapping) and page_id in artifact_closures:
        raw_closure = artifact_closures.get(page_id)
        if not isinstance(raw_closure, list) or any(not isinstance(item, str) or not item for item in raw_closure):
            raise FrontendError(f"frontend artifact closure is invalid: {page_id}")
        closure_paths = set(raw_closure)
    entrypoint_map = manifest.get("entrypoint_map")
    if isinstance(entrypoint_map, Mapping):
        keys = set(required)
        if isinstance(page_id, str) and page_id:
            keys.add(page_id)
        for key, value in entrypoint_map.items():
            if key not in keys or not isinstance(value, str) or not value:
                continue
            if value.startswith("route:"):
                continue
            entrypoint_paths.add(value.replace("\\", "/"))
    for raw in raw_files:
        if not isinstance(raw, Mapping):
            raise FrontendError("frontend manifest file entry is invalid")
        relative = raw.get("path")
        expected = raw.get("sha256")
        if not isinstance(relative, str) or not relative or not isinstance(expected, str):
            raise FrontendError("frontend manifest file entry is incomplete")
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts or "." in path.parts or "\\" in relative:
            raise FrontendError(f"frontend manifest file path is unsafe: {relative}")
        file_path = root / path
        if file_path.is_symlink() or not file_path.is_file() or sha256_file(file_path) != expected:
            raise FrontendError(f"frontend artifact file is missing or changed: {relative}")
        file_requirements = {
            value for value in raw.get("requirement_ids", [])
            if isinstance(value, str) and value
        }
        include = (
            page_id is None
            or (closure_paths is not None and relative in closure_paths)
            or (closure_paths is None and (bool(file_requirements & required) or relative in entrypoint_paths))
        )
        if not include:
            continue
        selected[relative] = {
            "path": relative,
            "role": "entrypoint" if relative in entrypoint_paths else "source",
            "size": file_path.stat().st_size,
            "sha256": expected,
        }
    if closure_paths is not None and not closure_paths.issubset(set(selected)):
        raise FrontendError(f"frontend artifact closure references unknown files: {page_id}")
    if page_id is not None and not selected:
        raise FrontendError(f"frontend manifest has no files for page: {page_id}")
    selected_entrypoints = sorted(path for path in entrypoint_paths if path in selected)
    body = {
        "artifact_version": "1.0",
        "project_id": manifest.get("project_id"),
        "revision": revision,
        "page_id": page_id,
        "requirement_ids": sorted(required),
        "entrypoints": selected_entrypoints,
        "files": [selected[key] for key in sorted(selected)],
    }
    return {
        "sha256": "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest(),
        "files": body["files"],
        "entrypoints": selected_entrypoints,
        "body": body,
    }


def scene_runtime_status(scene_data: Any) -> str | None:
    """Describe whether generated scene code has an executable renderer."""

    if not isinstance(scene_data, Mapping) or not scene_data:
        return None
    for payload in scene_data.get("pages", {}).values() if isinstance(scene_data.get("pages"), Mapping) else []:
        if not isinstance(payload, Mapping):
            continue
        scene = payload.get("scene")
        renderer = scene.get("renderer") if isinstance(scene, Mapping) else None
        if isinstance(renderer, Mapping) and renderer.get("implementation") == "external":
            return "runtime_unavailable"
    return "available"


def normalize_data_access(value: Any) -> dict[str, Any]:
    """Normalize the confirmed data boundary used by every adapter."""

    if not isinstance(value, Mapping):
        if value is None:
            return {"mode": "none"}
        return {"mode": "fixture", "data": value}
    raw_mode = value.get("mode", "none")
    aliases = {"mock": "fixture", "static": "local"}
    mode = aliases.get(raw_mode, raw_mode)
    if mode not in {"api", "fixture", "local", "none"}:
        raise FrontendError("data_access.mode must be api, fixture, local, or none")
    normalized: dict[str, Any] = {"mode": mode}
    if "data" in value:
        normalized["data"] = value["data"]
    elif "mock" in value:
        normalized["data"] = value["mock"]
    if mode == "none" and "data" in normalized:
        raise FrontendError("none data_access cannot contain data")
    if mode == "api":
        endpoint = value.get("endpoint", value.get("url", value.get("read")))
        if isinstance(endpoint, Mapping):
            endpoint = endpoint.get("url")
        if not isinstance(endpoint, str) or not endpoint:
            raise FrontendError("api data_access requires an endpoint")
        normalized["endpoint"] = endpoint
        normalized["method"] = str(value.get("method", "GET")).upper()
        if normalized["method"] not in {"GET", "POST", "PUT", "PATCH"}:
            raise FrontendError("api data_access method is not supported")
        write = value.get("write", value.get("submit"))
        if isinstance(write, Mapping):
            write = write.get("url")
        if write is not None:
            if not isinstance(write, str) or not write:
                raise FrontendError("api data_access write endpoint is invalid")
            normalized["write_endpoint"] = write
    elif mode == "fixture":
        if "data" not in normalized and not isinstance(value.get("fixture_id"), str):
            raise FrontendError("fixture data_access requires data or fixture_id")
    elif mode == "local":
        source = value.get("source_path", value.get("path"))
        if source is not None:
            if not isinstance(source, str) or not source or Path(source).is_absolute() or ".." in Path(source).parts:
                raise FrontendError("local data_access source_path is invalid")
            normalized["source_path"] = Path(source).as_posix()
        elif "data" not in normalized:
            raise FrontendError("local data_access requires source_path or data")
    for field in ("fixture_id", "error", "loading_label", "success_label"):
        if field in value:
            normalized[field] = value[field]
    return normalized


def image_assets(assets: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return image assets as public URLs, never as host filesystem paths.

    The registry keeps the source path for provenance.  Generated frontend
    code must only refer to a URL that the target project can serve, so an
    asset id becomes the stable public path ``/assets/<id>``.  Copying or
    publishing the source file is a separate, authorized write operation.
    """

    values = assets.get("assets", assets.get("elements", []))
    if not isinstance(values, list):
        raise FrontendError("assets.assets must be an array")
    result: list[dict[str, str]] = []
    image_implementations = {
        "existing_image",
        "generated_opaque_image",
        "generated_transparent_image",
    }
    for index, item in enumerate(values):
        if not isinstance(item, Mapping):
            raise FrontendError(f"assets.assets[{index}] must be an object")
        identifier = item.get("element_id", item.get("asset_id", item.get("id")))
        implementation = item.get("implementation")
        if implementation not in image_implementations:
            continue
        if not isinstance(identifier, str) or not identifier:
            raise FrontendError(f"assets.assets[{index}] has no element id")
        result.append(
            {
                "id": identifier,
                "src": public_asset_url(item.get("public_path"), identifier, require_published=assets.get("confirmed") is True),
                "requirement_ids": item.get("requirement_ids", item.get("used_in", [])),
                "used_in": item.get("used_in", []),
            }
        )
    return result


def public_asset_url(public_path: Any, identifier: str, *, require_published: bool = False) -> str:
    """Convert the recorded project path into the URL the frontend serves."""

    if not isinstance(public_path, str) or not public_path:
        if require_published:
            raise FrontendError(f"asset {identifier} is missing public_path")
        return "/assets/" + quote(identifier, safe="")
    path = public_path.replace("\\", "/")
    if path.startswith("public/"):
        path = path[7:]
    return "/" + path.lstrip("/")


def requirement_records(pages: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten pages and their states, interactions and animations.

    Adapters use this list to keep every required record visible in the
    candidate source.  The page list remains the source of truth; this helper
    does not invent additional requirements.
    """

    if not isinstance(pages, Mapping) or not isinstance(pages.get("pages"), list):
        raise FrontendError("pages.pages must be an array")
    records: list[dict[str, Any]] = []
    for page in pages["pages"]:
        if not isinstance(page, Mapping):
            raise FrontendError("page record must be an object")
        records.append({"kind": "page", "page": page, **dict(page)})
        for field, kind in (("states", "state"), ("interactions", "interaction"), ("motion", "motion")):
            values = page.get(field, [])
            if not isinstance(values, list):
                raise FrontendError(f"page.{field} must be an array")
            for item in values:
                if not isinstance(item, Mapping):
                    raise FrontendError(f"page.{field} item must be an object")
                records.append({"kind": kind, "page": page, **dict(item)})
    return records


def page_image_assets(metadata: Mapping[str, Any], page: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Select only image files declared for a page or its requirement."""

    page_id = str(page.get("id", ""))
    requirement_id = str(page.get("requirement_id", ""))
    selected: list[dict[str, Any]] = []
    for asset in metadata.get("image_assets", []):
        if not isinstance(asset, Mapping):
            continue
        declared = list(asset.get("requirement_ids", []) or []) + list(asset.get("used_in", []) or [])
        if not declared or page_id in declared or requirement_id in declared or any(
            str(value).startswith(page_id + ".") for value in declared
        ):
            selected.append(dict(asset))
    return selected


def json_literal(value: Any) -> str:
    """Serialize data embedded in generated source without executable code."""

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def visible_text(value: Any) -> str:
    """Render one state description as safe source text."""

    if isinstance(value, str):
        return html.escape(value)
    return html.escape(json_literal(value))


def interaction_navigation_route(interaction: Mapping[str, Any], pages: list[Mapping[str, Any]]) -> str:
    """Resolve an explicitly described page change for generated navigation."""

    for key in ("route", "url", "to_route", "navigate_to"):
        value = interaction.get(key)
        if isinstance(value, str) and value.startswith("/"):
            return value
    changes = interaction.get("changes", [])
    values = changes if isinstance(changes, list) else [changes]
    for value in values:
        if isinstance(value, str):
            match = re.search(r"URL\s+changes\s+to\s+([^\s,.;]+)", value, flags=re.IGNORECASE)
            if match and match.group(1).startswith("/"):
                return match.group(1)
    target = interaction.get("target")
    if isinstance(target, str):
        page_id = target.removesuffix("-link")
        for page in pages:
            if str(page.get("id", "")) == page_id and isinstance(page.get("route"), str):
                return str(page["route"])
    return ""


def css_from_tokens(tokens: Mapping[str, Any] | None) -> str:
    """Turn the small, structured token record into CSS custom properties."""

    if not isinstance(tokens, Mapping):
        return ""
    values: dict[str, Any] = {}
    groups = {
        "colors": "color",
        "spacing": "space",
        "radii": "radius",
        "shadows": "shadow",
        "typography": "type",
    }
    for group, prefix in groups.items():
        raw = tokens.get(group)
        if not isinstance(raw, Mapping):
            continue
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, (str, int, float)):
                safe_key = re.sub(r"[^a-zA-Z0-9_-]", "-", key).strip("-")
                if safe_key:
                    values[f"--pixsembly-{prefix}-{safe_key}"] = value
    if not values:
        return ""
    return ":root { " + " ".join(f"{key}: {value};" for key, value in sorted(values.items())) + " }\n"


def _version_major(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    match = re.search(r"(?<!\d)(\d+)(?:\.\d+)?(?:\.\d+)?", value)
    return int(match.group(1)) if match else None


def _read_package(root: Path) -> dict[str, Any] | None:
    package_path = root / "package.json"
    if package_path.is_symlink():
        raise FrontendError("package.json must not be a symbolic link")
    if not package_path.is_file():
        return None
    try:
        value = json.loads(package_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FrontendError("package.json is invalid") from exc
    if not isinstance(value, dict):
        raise FrontendError("package.json must be an object")
    return value


def _dependencies(package: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for field in ("dependencies", "devDependencies", "peerDependencies"):
        values = package.get(field, {})
        if values is not None and not isinstance(values, dict):
            raise FrontendError(f"package.json.{field} must be an object")
        result.update(values or {})
    return result


def probe_capabilities(project_root: Path) -> dict[str, Any]:
    """Inspect a target without running its scripts or package manager."""

    root = Path(project_root)
    if root.is_symlink() or not root.is_dir():
        return {"supported": False, "stack": None, "reasons": ["project root is not a directory"]}
    package = _read_package(root)
    if package is None:
        html_files = [path for path in root.iterdir() if path.is_file() and path.suffix.lower() in {".html", ".css", ".js", ".mjs"}]
        return {
            "supported": True,
            "stack": "static-html",
            "reasons": [],
            "package_manager": None,
            "empty_target": not html_files,
        }

    reasons: list[str] = []
    package_manager = package.get("packageManager")
    if not isinstance(package_manager, str) or not package_manager.startswith("npm@11"):
        reasons.append("npm 11 and packageManager are required")
    if not (root / "package-lock.json").is_file() or (root / "package-lock.json").is_symlink():
        reasons.append("package-lock.json is required")
    if (root / "pnpm-lock.yaml").exists() or (root / "yarn.lock").exists() or (root / "bun.lockb").exists():
        reasons.append("only npm is supported")
    engines = package.get("engines", {})
    if not isinstance(engines, dict) or _version_major(engines.get("node")) != 24:
        reasons.append("Node.js 24 is required")
    if package.get("workspaces") is not None:
        reasons.append("monorepo workspaces are not supported")
    nested_packages = [
        path
        for path in root.glob("*/package.json")
        if path.is_file() and not path.is_symlink()
    ]
    if nested_packages:
        reasons.append("multiple frontend application roots are not supported")
    dependencies = _dependencies(package)
    if any(name in dependencies for name in ("next", "nuxt", "@nuxt/kit")):
        reasons.append("SSR frameworks are not supported")
    if not (root / "tsconfig.json").is_file() or (root / "tsconfig.json").is_symlink():
        reasons.append("TypeScript configuration is required")

    has_react = _version_major(dependencies.get("react")) == 19
    has_vue = _version_major(dependencies.get("vue")) == 3 and bool(
        re.search(r"(?:^|[~^>= ])3\.5(?:\.|$)", str(dependencies.get("vue", "")))
    )
    # A bare 3.5.0 is accepted by the expression above; ranges that only say
    # ^3 are not specific enough for this support matrix.
    vite_major = _version_major(dependencies.get("vite"))
    if has_react and not has_vue:
        stack = "react"
        if _version_major(dependencies.get("react-router-dom")) != 7:
            reasons.append("React Router 7 is required")
    elif has_vue and not has_react:
        stack = "vue"
        if _version_major(dependencies.get("vue-router")) != 4:
            reasons.append("Vue Router 4 is required")
    elif has_react and has_vue:
        stack = None
        reasons.append("React and Vue cannot be mixed in one target")
    else:
        stack = None
        reasons.append("supported React or Vue dependencies were not found")
    if vite_major != 7:
        reasons.append("Vite 7 is required")
    supported = stack is not None and not reasons
    return {
        "supported": supported,
        "stack": stack if supported else None,
        "reasons": reasons,
        "package_manager": "npm" if package_manager else None,
        "node_major": _version_major(engines.get("node")) if isinstance(engines, dict) else None,
        "vite_major": vite_major,
    }


def detect_stack(project_root: Path) -> str | None:
    """Return a supported stack or ``None`` when probing is inconclusive."""

    result = probe_capabilities(Path(project_root))
    return result["stack"] if result["supported"] else None


def select_adapter(project_root: Path, explicit: str | None = None) -> str:
    """Select one internal adapter, failing closed for unsupported targets."""

    if explicit is not None:
        normalized = {"static": "static-html", "html": "static-html", "static_html": "static-html"}.get(explicit, explicit)
        if normalized not in {"react", "vue", "static-html"}:
            raise FrontendError(f"unsupported frontend adapter: {explicit}")
        if normalized == "static-html":
            package = _read_package(Path(project_root))
            if package is not None:
                raise FrontendError("static HTML cannot replace an existing package project")
            return normalized
        detected = detect_stack(Path(project_root))
        if detected != normalized:
            raise FrontendError(f"target does not satisfy {normalized} capability probe")
        return normalized
    detected = detect_stack(Path(project_root))
    if detected is None:
        capabilities = probe_capabilities(Path(project_root))
        raise FrontendError("frontend capability probe failed: " + "; ".join(capabilities["reasons"]))
    return detected


def generate(
    ir: dict[str, Any],
    target: Path,
    adapter: str | None = None,
    corrections: dict[str, Any] | None = None,
) -> list[Path]:
    """Compatibility entry point for the three production adapters."""

    from .react_adapter import ReactAdapter
    from .static_html_adapter import StaticHtmlAdapter
    from .vue_adapter import VueAdapter

    selected = select_adapter(Path(target), adapter)
    implementation = {
        "react": ReactAdapter,
        "vue": VueAdapter,
        "static-html": StaticHtmlAdapter,
    }[selected]()
    result = implementation.generate(Path(target), pages=ir, corrections=corrections)
    return list(result["files"])


__all__ = [
    "FrontendError",
    "asset_ids",
    "detect_stack",
    "font_face_css",
    "font_faces",
    "generate",
    "generation_metadata",
    "interaction_navigation_route",
    "normalize_data_access",
    "element_ids",
    "load_authoritative_inputs",
    "css_from_tokens",
    "frontend_artifact_binding",
    "json_literal",
    "page_image_assets",
    "page_spec_for_page",
    "page_spec_nodes",
    "page_spec_responsive",
    "page_spec_responsive_css",
    "public_asset_url",
    "prepare_generation_inputs",
    "probe_capabilities",
    "requirement_records",
    "select_adapter",
    "scene_data_sha256",
    "scene_runtime_status",
    "visible_text",
    "visible_element_ids",
]
