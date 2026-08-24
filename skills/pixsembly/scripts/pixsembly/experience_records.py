"""Validate the structured records required by complex visual pages."""

from __future__ import annotations

import re
import hashlib
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import canonical_json, read_json, sha256_file, validate_document
from .assets import AssetError, validate_model_3d_spec
from .requirements import collect_requirements
from .receipt_crypto import ReceiptError, verify_measurement_service_receipt, verify_scene_renderer_receipt
from .scene_renderer import LIFECYCLE, METRICS, validate_renderer_contract
from .transparency import analyze_edge_residue


class ExperienceRecordError(ValueError):
    """Raised when a scene, entity, measurement or timeline record is incomplete."""


_ARTIFACTS = {
    "scene_specs": ("scene.schema.json", "scenes"),
    "entity_specs": ("entity.schema.json", "entities"),
    "measurements": ("measurement.schema.json", "measurements"),
    "timelines": ("timeline.schema.json", "timelines"),
}
_COMPLEX_MODES = {"canvas_2d", "webgl_3d", "mixed"}
_DYNAMIC_ASSET_TYPES = {"state_images", "sequence", "rive", "lottie", "model_3d", "procedural"}
_STATIC_ASSET_IMPLEMENTATIONS = {
    "existing_image",
    "generated_opaque_image",
    "generated_transparent_image",
    "svg",
}
_PERFORMANCE_FIELDS = (
    "target_fps",
    "max_draw_calls",
    "max_texture_size",
    "max_frame_ms",
    "max_texture_memory_mb",
    "initial_ready_ms",
)
_PERFORMANCE_MEASUREMENT_SOURCE = re.compile(
    r"(?:browser-driver-frame-sampling|scene-renderer/[A-Za-z0-9._-]+)$"
)
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}$")
_TRANSFORM_TOLERANCE = 1e-6


def _number3(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 3 and all(
        isinstance(item, (int, float)) and not isinstance(item, bool) for item in value
    )


def _positive_number3(value: Any) -> bool:
    return _number3(value) and all(float(item) > 0 for item in value)


def _has_non_uniform_scale(value: Any) -> bool:
    return _number3(value) and not (
        math.isclose(float(value[0]), float(value[1]), abs_tol=_TRANSFORM_TOLERANCE)
        and math.isclose(float(value[1]), float(value[2]), abs_tol=_TRANSFORM_TOLERANCE)
    )


def _has_rotation(value: Any) -> bool:
    return _number3(value) and any(
        not math.isclose(float(item), 0.0, abs_tol=_TRANSFORM_TOLERANCE)
        for item in value
    )


def _validate_three_view_set(view_ids: list[Any], location: str) -> None:
    """Require front, back and one side view for a model reference set."""

    values = {value for value in view_ids if isinstance(value, str) and value}
    if (
        len(values) < 3
        or not {"front", "back"}.issubset(values)
        or not ({"left", "right"} & values)
    ):
        raise ExperienceRecordError(f"{location} needs front, side and back reference views")


def _complex_pages(pages: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        str(page.get("id")): page
        for page in pages.get("pages", [])
        if isinstance(page, Mapping)
        and page.get("required") is True
        and page.get("render_mode", "dom") in _COMPLEX_MODES
        and isinstance(page.get("id"), str)
    }


def _safe_path(root: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ExperienceRecordError("experience record path is invalid")
    relative = Path(value)
    if relative.is_absolute() or "." in relative.parts or ".." in relative.parts:
        raise ExperienceRecordError(f"experience record path is unsafe: {value}")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ExperienceRecordError(f"experience record path contains a symbolic link: {value}")
    if not current.is_file():
        raise ExperienceRecordError(f"experience record file is missing: {value}")
    return current


def _edge_residue_check(root: Path, state: Mapping[str, Any], location: str) -> None:
    source_files = state.get("source_files")
    checks = state.get("checks")
    edge_residue = checks.get("edge_residue") if isinstance(checks, Mapping) else None
    frames = edge_residue.get("frames") if isinstance(edge_residue, Mapping) else None
    if not isinstance(source_files, list) or not isinstance(frames, list) or len(frames) != len(source_files):
        raise ExperienceRecordError(f"{location} edge residue check does not cover every frame")
    for index, reference in enumerate(source_files):
        if not isinstance(reference, Mapping):
            raise ExperienceRecordError(f"{location} frame reference is invalid")
        path = _safe_path(root, reference.get("path"))
        try:
            from PIL import Image

            with Image.open(path) as image:
                actual = analyze_edge_residue(image)
        except Exception as exc:
            raise ExperienceRecordError(f"{location} frame cannot be analyzed") from exc
        declared = frames[index]
        expected_evidence = "sha256:" + hashlib.sha256(canonical_json(actual)).hexdigest()
        if not isinstance(declared, Mapping) or declared.get("evidence_sha256") != expected_evidence:
            raise ExperienceRecordError(f"{location} edge residue evidence checksum does not match")
        if any(declared.get(field) != value for field, value in actual.items()):
            raise ExperienceRecordError(f"{location} edge residue result does not match the frame")
        if actual.get("passed") is not True:
            raise ExperienceRecordError(f"{location} frame contains visible background residue")


def _read_artifact(root: Path, reference: Mapping[str, Any], schema: str) -> Mapping[str, Any]:
    path = _safe_path(root, reference.get("path"))
    expected = reference.get("sha256")
    if not isinstance(expected, str) or sha256_file(path) != expected:
        raise ExperienceRecordError(f"experience record checksum does not match: {reference.get('path')}")
    try:
        value = read_json(path)
        validate_document(value, schema)
    except Exception as exc:
        raise ExperienceRecordError(f"experience record is invalid: {reference.get('path')}") from exc
    if not isinstance(value, Mapping):
        raise ExperienceRecordError(f"experience record must be an object: {reference.get('path')}")
    return value


def _page_ids(value: Mapping[str, Any], collection: str) -> set[str]:
    result: set[str] = set()
    for item in value.get(collection, []):
        if isinstance(item, Mapping) and isinstance(item.get("page_id"), str):
            result.add(item["page_id"])
    return result


def _page_element_ids(pages: Mapping[str, Any]) -> dict[str, set[str]]:
    """Return the element ids declared by each page.

    A complex scene may contain an entity that is not listed in the ordinary
    page element list, so entity ids are added by the caller when validating
    measurements.
    """

    result: dict[str, set[str]] = {}
    for page in pages.get("pages", []):
        if not isinstance(page, Mapping) or not isinstance(page.get("id"), str):
            continue
        raw = page.get("elements", page.get("visible_elements", []))
        if not isinstance(raw, list):
            continue
        ids: set[str] = set()
        for item in raw:
            if isinstance(item, str) and item:
                ids.add(item)
            elif isinstance(item, Mapping):
                identifier = item.get(
                    "element_id",
                    item.get("visible_element_id", item.get("asset_id", item.get("id"))),
                )
                if isinstance(identifier, str) and identifier:
                    ids.add(identifier)
        result[page["id"]] = ids
    return result


def _asset_keys(assets: Mapping[str, Any]) -> set[str]:
    keys: set[str] = set()
    for asset in assets.get("assets", []):
        if not isinstance(asset, Mapping):
            continue
        for field in ("asset_key", "asset_id", "element_id", "visible_element_id"):
            value = asset.get(field)
            if isinstance(value, str) and value:
                keys.add(value)
    return keys


def _registry_indexes(
    assets: Mapping[str, Any],
) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    """Index registry aliases and explicit asset keys without hiding collisions."""

    entries = assets.get("assets")
    if not isinstance(entries, list):
        raise ExperienceRecordError("asset registry assets must be an array")
    aliases: dict[str, Mapping[str, Any]] = {}
    canonical: dict[str, Mapping[str, Any]] = {}
    for index, asset in enumerate(entries):
        if not isinstance(asset, Mapping):
            raise ExperienceRecordError(f"asset registry entry is invalid: {index}")
        asset_key = asset.get("asset_key")
        if _is_dynamic_asset(asset) and (not isinstance(asset_key, str) or not asset_key):
            raise ExperienceRecordError(f"dynamic asset registry entry has no asset_key: {index}")
        if isinstance(asset_key, str) and asset_key:
            previous = canonical.get(asset_key)
            if previous is not None and previous is not asset:
                raise ExperienceRecordError(f"asset registry contains duplicate asset_key: {asset_key}")
            canonical[asset_key] = asset
        for field in ("asset_key", "asset_id", "element_id", "visible_element_id"):
            value = asset.get(field)
            if not isinstance(value, str) or not value:
                continue
            previous = aliases.get(value)
            if previous is not None and previous is not asset:
                raise ExperienceRecordError(f"asset registry contains duplicate asset key: {value}")
            aliases[value] = asset
    return aliases, canonical


def _check_file_reference(root: Path, reference: Any, location: str) -> Path:
    """Resolve a project-relative file reference and verify its recorded digest."""

    if not isinstance(reference, Mapping):
        raise ExperienceRecordError(f"{location} is invalid")
    expected = reference.get("sha256")
    if not isinstance(expected, str) or _SHA256.fullmatch(expected) is None:
        raise ExperienceRecordError(f"{location} has an invalid SHA-256")
    path = _safe_path(root, reference.get("path"))
    try:
        actual = sha256_file(path)
    except Exception as exc:
        raise ExperienceRecordError(f"{location} cannot be read: {reference.get('path')}") from exc
    if actual != expected:
        raise ExperienceRecordError(f"{location} checksum does not match: {reference.get('path')}")
    return path


def _matrix_multiply(left: list[list[float]], right: list[list[float]]) -> list[list[float]]:
    return [
        [sum(left[row][index] * right[index][column] for index in range(4)) for column in range(4)]
        for row in range(4)
    ]


def _transform_matrix(transform: Mapping[str, Any], order: list[str], location: str) -> list[list[float]]:
    """Build a column-vector matrix using degrees and the declared operation order."""

    explicit = transform.get("matrix")
    if isinstance(explicit, list):
        if len(explicit) != 4 or any(
            not isinstance(row, list)
            or len(row) != 4
            or any(not isinstance(item, (int, float)) or isinstance(item, bool) for item in row)
            for row in explicit
        ):
            raise ExperienceRecordError(f"{location} matrix is invalid")
        return [[float(item) for item in row] for row in explicit]
    position = transform.get("position")
    rotation = transform.get("rotation")
    scale = transform.get("scale")
    if not _number3(position) or not _number3(rotation) or not _positive_number3(scale):
        raise ExperienceRecordError(f"{location} transform is invalid")
    rx, ry, rz = (math.radians(float(value)) for value in rotation)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    rotation_matrix = [
        [cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx, 0.0],
        [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx, 0.0],
        [-sy, cy * sx, cy * cx, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]
    operations = {
        "translate": [
            [1.0, 0.0, 0.0, float(position[0])],
            [0.0, 1.0, 0.0, float(position[1])],
            [0.0, 0.0, 1.0, float(position[2])],
            [0.0, 0.0, 0.0, 1.0],
        ],
        "rotate": rotation_matrix,
        "scale": [
            [float(scale[0]), 0.0, 0.0, 0.0],
            [0.0, float(scale[1]), 0.0, 0.0],
            [0.0, 0.0, float(scale[2]), 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
    }
    matrix = [[1.0 if row == column else 0.0 for column in range(4)] for row in range(4)]
    for operation in order:
        matrix = _matrix_multiply(operations[operation], matrix)
    return matrix


def _matrices_close(left: list[list[float]], right: list[list[float]]) -> bool:
    return all(
        abs(left[row][column] - right[row][column]) <= _TRANSFORM_TOLERANCE
        for row in range(4)
        for column in range(4)
    )


def _scene_asset_dependencies(
    scene: Mapping[str, Any],
    assets: Mapping[str, Any],
    *,
    entity_records: Mapping[str, Mapping[str, Any]] | None,
    timeline_records: Mapping[str, Mapping[str, Any]] | None,
) -> list[dict[str, str]]:
    """Return the checked file closure actually reachable from one scene."""

    entries = [item for item in assets.get("assets", []) if isinstance(item, Mapping)]
    by_key = {
        str(item.get("asset_key")): item
        for item in entries
        if isinstance(item.get("asset_key"), str) and item.get("asset_key")
    }
    dependencies: dict[tuple[str, str, str], dict[str, str]] = {}
    visited: set[str] = set()

    def add_reference(asset_key: str, source: str, reference: Any) -> None:
        if not isinstance(reference, Mapping):
            return
        path = reference.get("path")
        sha256 = reference.get("sha256")
        if isinstance(path, str) and path and isinstance(sha256, str) and _SHA256.fullmatch(sha256):
            dependencies[(asset_key, source, path)] = {
                "asset_key": asset_key,
                "source": source,
                "path": path,
                "sha256": sha256,
            }

    def add_asset(asset_key: Any, source: str) -> None:
        if not isinstance(asset_key, str) or not asset_key or asset_key in visited:
            return
        asset = by_key.get(asset_key)
        if asset is None:
            return
        visited.add(asset_key)
        source_path = asset.get("source_path")
        source_sha256 = asset.get("sha256")
        if isinstance(source_path, str) and isinstance(source_sha256, str) and _SHA256.fullmatch(source_sha256):
            dependencies[(asset_key, f"{source}.source", source_path)] = {
                "asset_key": asset_key,
                "source": f"{source}.source",
                "path": source_path,
                "sha256": source_sha256,
            }
        for index, reference in enumerate(asset.get("source_files", [])):
            add_reference(asset_key, f"{source}.source_files[{index}]", reference)
        for index, state in enumerate(asset.get("states", [])):
            if not isinstance(state, Mapping):
                continue
            for frame_index, reference in enumerate(state.get("source_files", [])):
                add_reference(asset_key, f"{source}.states[{index}].source_files[{frame_index}]", reference)
        for index, view in enumerate(asset.get("views", [])):
            if isinstance(view, Mapping):
                add_reference(asset_key, f"{source}.views[{index}]", view.get("source_file"))
        model_spec = asset.get("model_spec")
        if isinstance(model_spec, Mapping):
            materials = model_spec.get("materials")
            if isinstance(materials, Mapping):
                for index, texture in enumerate(materials.get("textures", [])):
                    if isinstance(texture, Mapping):
                        add_reference(asset_key, f"{source}.materials.textures[{index}]", texture.get("file"))
            animations = model_spec.get("animations")
            if isinstance(animations, Mapping):
                for clip_index, clip in enumerate(animations.get("clips", [])):
                    if isinstance(clip, Mapping):
                        for file_index, reference in enumerate(clip.get("source_files", [])):
                            add_reference(
                                asset_key,
                                f"{source}.animations.clips[{clip_index}].source_files[{file_index}]",
                                reference,
                            )
            processing = model_spec.get("processing")
            if isinstance(processing, Mapping):
                for step_index, step in enumerate(processing.get("steps", [])):
                    if not isinstance(step, Mapping):
                        continue
                    for field in ("inputs", "outputs"):
                        for file_index, reference in enumerate(step.get(field, [])):
                            add_reference(asset_key, f"{source}.processing.steps[{step_index}].{field}[{file_index}]", reference)
        fallback = asset.get("fallback_asset_key")
        if fallback:
            add_asset(fallback, f"{source}.fallback")

    scene_entity_ids = scene.get("entity_ids", [])
    if isinstance(entity_records, Mapping):
        for entity_id in scene_entity_ids:
            entity = entity_records.get(entity_id)
            if not isinstance(entity, Mapping):
                continue
            add_asset(entity.get("asset_key"), f"entity:{entity_id}")
            for state_index, state in enumerate(entity.get("states", [])):
                if isinstance(state, Mapping):
                    add_asset(state.get("asset_key"), f"entity:{entity_id}.state[{state_index}]")
            contract = entity.get("asset_contract")
            if isinstance(contract, Mapping):
                add_asset(contract.get("fallback_asset_key"), f"entity:{entity_id}.contract_fallback")
    else:
        # Keep legacy callers deterministic until they provide structured
        # entity records needed for a narrower closure.
        for asset in entries:
            add_asset(asset.get("asset_key"), "registry")
    if isinstance(timeline_records, Mapping):
        for timeline_id in scene.get("timeline_ids", []):
            timeline = timeline_records.get(timeline_id)
            if not isinstance(timeline, Mapping):
                continue
            for track in timeline.get("tracks", []):
                if isinstance(track, Mapping):
                    target = track.get("target")
                    entity = entity_records.get(target) if isinstance(entity_records, Mapping) else None
                    if isinstance(entity, Mapping):
                        add_asset(entity.get("asset_key"), f"timeline:{timeline_id}.target:{target}")
    fallback = scene.get("fallback")
    if isinstance(fallback, Mapping):
        add_asset(fallback.get("asset_key"), f"scene:{scene.get('scene_id')}.fallback")
    return [dependencies[key] for key in sorted(dependencies)]


def _asset_implementation(asset: Mapping[str, Any]) -> str | None:
    implementation = asset.get("implementation")
    if isinstance(implementation, str) and implementation:
        return implementation
    asset_type = asset.get("asset_type")
    return asset_type if isinstance(asset_type, str) and asset_type else None


def _is_dynamic_asset(asset: Mapping[str, Any]) -> bool:
    implementation = _asset_implementation(asset)
    return implementation in _DYNAMIC_ASSET_TYPES


def _require_canonical_asset(
    value: Any,
    location: str,
    canonical_assets: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any]:
    if not isinstance(value, str) or not value:
        raise ExperienceRecordError(f"{location} references a missing asset key: {value}")
    asset = canonical_assets.get(value)
    if asset is None:
        raise ExperienceRecordError(f"{location} references a missing asset key: {value}")
    return asset


def _validate_static_fallback(
    root: Path,
    fallback_key: Any,
    location: str,
    canonical_assets: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any]:
    fallback = _require_canonical_asset(fallback_key, location, canonical_assets)
    implementation = _asset_implementation(fallback)
    if implementation not in _STATIC_ASSET_IMPLEMENTATIONS:
        raise ExperienceRecordError(f"{location} must resolve to a static image asset")
    _validate_static_asset_files(root, fallback, location)
    return fallback


def _validate_static_asset_files(root: Path, asset: Mapping[str, Any], location: str) -> None:
    """Check the on-disk bytes for a statically rendered asset."""

    source_path = asset.get("source_path")
    if isinstance(source_path, str) and source_path:
        reference = {"path": source_path, "sha256": asset.get("sha256")}
        _check_file_reference(root, reference, f"{location} source file")
    else:
        source_files = asset.get("source_files")
        if not isinstance(source_files, list) or not source_files:
            raise ExperienceRecordError(f"{location} has no source file")
        for index, reference in enumerate(source_files):
            _check_file_reference(root, reference, f"{location} source_files[{index}]")


def _validate_entity_details(value: Mapping[str, Any]) -> None:
    entities_by_id: dict[str, Mapping[str, Any]] = {}
    for entity in value.get("entities", []):
        if not isinstance(entity, Mapping):
            continue
        entity_id = entity.get("entity_id")
        if not isinstance(entity_id, str) or not entity_id.strip() or entity_id in entities_by_id:
            raise ExperienceRecordError(f"entity id is invalid or duplicated: {entity_id}")
        entities_by_id[entity_id] = entity
        parent_id = entity.get("parent_id")
        if parent_id is not None and (not isinstance(parent_id, str) or not parent_id.strip() or parent_id == entity_id):
            raise ExperienceRecordError(f"entity parent_id is invalid: {entity_id}")
        local_transform = entity.get("local_transform")
        world_transform = entity.get("world_transform")
        transform_order = entity.get("transform_order")
        if not isinstance(local_transform, Mapping) or not isinstance(world_transform, Mapping):
            raise ExperienceRecordError(f"entity transforms are missing: {entity_id}")
        if not isinstance(transform_order, list) or len(transform_order) != 3 or set(transform_order) != {"translate", "rotate", "scale"}:
            raise ExperienceRecordError(f"entity transform order is invalid: {entity_id}")
        for transform_name, transform in (("local", local_transform), ("world", world_transform)):
            position = transform.get("position")
            rotation = transform.get("rotation")
            scale = transform.get("scale")
            explicit_matrix = transform.get("matrix")
            if explicit_matrix is not None and (
                not isinstance(explicit_matrix, list)
                or len(explicit_matrix) != 4
                or any(
                    not isinstance(row, list)
                    or len(row) != 4
                    or any(not isinstance(item, (int, float)) or isinstance(item, bool) for item in row)
                    for row in explicit_matrix
                )
            ):
                raise ExperienceRecordError(f"entity {transform_name} matrix is invalid: {entity_id}")
            if not _number3(position) or not _number3(rotation) or not _positive_number3(scale):
                raise ExperienceRecordError(f"entity {transform_name} transform is invalid: {entity_id}")
        anchor = entity.get("anchor")
        if isinstance(anchor, Mapping) and anchor.get("x") is not None:
            if list(local_transform["position"]) != [anchor.get("x"), anchor.get("y"), anchor.get("z")]:
                raise ExperienceRecordError(f"entity anchor does not match local transform: {entity_id}")
        local_matrix = _transform_matrix(local_transform, transform_order, f"entity {entity_id} local")
        world_matrix = _transform_matrix(world_transform, transform_order, f"entity {entity_id} world")
        if parent_id is None:
            if not _matrices_close(local_matrix, world_matrix):
                raise ExperienceRecordError(f"root entity local and world transforms differ: {entity_id}")
        asset_type = entity.get("asset_type")
        states = entity.get("states", [])
        asset_contract = entity.get("asset_contract")
        if not isinstance(asset_contract, Mapping):
            raise ExperienceRecordError(f"entity is missing asset_contract: {entity.get('entity_id')}")
        if asset_contract.get("asset_key") != entity.get("asset_key"):
            raise ExperienceRecordError(f"entity asset_contract does not match asset_key: {entity.get('entity_id')}")
        state_ids = [state.get("state_id") for state in states if isinstance(state, Mapping)]
        declared_state_ids = asset_contract.get("state_ids")
        if (
            not isinstance(declared_state_ids, list)
            or len(declared_state_ids) != len(set(declared_state_ids))
            or len(state_ids) != len(set(state_ids))
            or set(declared_state_ids) != set(state_ids)
        ):
            raise ExperienceRecordError(f"entity asset_contract state_ids do not match states: {entity.get('entity_id')}")
        bounds = entity.get("visual_bounds")
        anchor = entity.get("anchor")
        if not isinstance(bounds, Mapping) or not isinstance(anchor, Mapping) or bounds.get("unit") != anchor.get("unit"):
            raise ExperienceRecordError(f"entity visual_bounds and anchor units do not match: {entity.get('entity_id')}")
        hit_area = entity.get("hit_area")
        if not isinstance(hit_area, Mapping):
            raise ExperienceRecordError(f"entity is missing hit_area: {entity.get('entity_id')}")
        hit_space = hit_area.get("coordinate_space")
        hit_bounds = hit_area.get("bounds")
        if not isinstance(hit_space, str) or not isinstance(hit_bounds, Mapping):
            raise ExperienceRecordError(f"entity hit area coordinates are incomplete: {entity.get('entity_id')}")
        hit_unit = hit_bounds.get("unit")
        expected_hit_units = {
            "screen": {"px", "viewport"},
            "canvas": {"px"},
            "world": {"world"},
        }.get(hit_space)
        if expected_hit_units is None or hit_unit not in expected_hit_units:
            raise ExperienceRecordError(f"entity hit area coordinate space does not match bounds: {entity.get('entity_id')}")
        if entity.get("interaction_orientation") == "none" and hit_area.get("enabled") is True:
            raise ExperienceRecordError(f"non-interactive entity has an enabled hit area: {entity.get('entity_id')}")
        if entity.get("interaction_orientation") != "none" and hit_area.get("enabled") is not True:
            raise ExperienceRecordError(f"interactive entity has no enabled hit area: {entity.get('entity_id')}")
        collision = entity.get("collision")
        if collision is not None:
            if not isinstance(collision, Mapping):
                raise ExperienceRecordError(f"entity collision is invalid: {entity.get('entity_id')}")
            if collision.get("enabled") is True:
                shape = collision.get("shape")
                collision_space = collision.get("coordinate_space")
                collision_bounds = collision.get("bounds")
                if collision_bounds is not None:
                    expected_collision_units = {
                        "screen": {"px", "viewport"},
                        "canvas": {"px"},
                        "world": {"world"},
                    }.get(collision_space)
                    if expected_collision_units is None or not isinstance(collision_bounds, Mapping) or collision_bounds.get("unit") not in expected_collision_units:
                        raise ExperienceRecordError(f"entity collision coordinate space does not match bounds: {entity.get('entity_id')}")
                if shape in {"rect", "circle", "mesh"} and not isinstance(collision.get("bounds"), Mapping):
                    raise ExperienceRecordError(f"enabled collision has no bounds: {entity.get('entity_id')}")
                points = collision.get("points")
                if shape == "polygon" and (not isinstance(points, list) or len(points) < 3):
                    raise ExperienceRecordError(f"polygon collision has too few points: {entity.get('entity_id')}")
        if asset_type in {"state_images", "sequence", "rive", "lottie", "model_3d", "procedural"}:
            declared_state_ids = {state.get("state_id") for state in states if isinstance(state, Mapping)}
            initial_state_id = entity.get("initial_state_id")
            if not isinstance(initial_state_id, str) or initial_state_id not in declared_state_ids:
                raise ExperienceRecordError(
                    f"dynamic entity has no valid initial_state_id: {entity.get('entity_id')}"
                )
            for state in states:
                if not isinstance(state, Mapping):
                    continue
                for field in ("enter_when", "exit_when", "return_state"):
                    if not isinstance(state.get(field), str) or not state[field].strip():
                        raise ExperienceRecordError(
                            f"dynamic entity state is missing {field}: {entity.get('entity_id')}"
                        )
                if state.get("return_state") not in declared_state_ids:
                    raise ExperienceRecordError(
                        f"dynamic entity state returns to an unknown state: {entity.get('entity_id')}"
                    )
                transitions = state.get("transitions")
                if transitions is None:
                    transitions = [state.get("transition")]
                if not isinstance(transitions, list) or not transitions:
                    raise ExperienceRecordError(
                        f"dynamic entity state has no executable transition: {entity.get('entity_id')}"
                    )
                events: set[str] = set()
                for transition in transitions:
                    if (
                        not isinstance(transition, Mapping)
                        or not isinstance(transition.get("event"), str)
                        or not transition["event"].strip()
                        or transition["event"] in events
                        or transition.get("from_state") != state.get("state_id")
                        or transition.get("to_state") not in declared_state_ids
                        or not isinstance(transition.get("interruptible"), bool)
                    ):
                        raise ExperienceRecordError(
                            f"dynamic entity state transition is invalid: {entity.get('entity_id')}"
                        )
                    events.add(transition["event"])
                interruptions = state.get("interruptions")
                if not isinstance(interruptions, list) or any(
                    not isinstance(item, str) or not item.strip() for item in interruptions
                ):
                    raise ExperienceRecordError(
                        f"dynamic entity state interruptions are invalid: {entity.get('entity_id')}"
                    )
            if asset_type in {"state_images", "sequence", "rive", "lottie"} and any(
                state.get("transparent_background") is not True
                for state in states
                if isinstance(state, Mapping)
            ):
                raise ExperienceRecordError(
                    f"dynamic 2D entity is missing transparent states: {entity.get('entity_id')}"
                )
            for state in states:
                if not isinstance(state, Mapping):
                    continue
                if asset_type in {"state_images", "sequence", "rive", "lottie"} and (
                    not isinstance(state.get("source_files"), list) or not state["source_files"]
                ):
                    raise ExperienceRecordError(f"dynamic entity state has no source files: {entity.get('entity_id')}")
                if asset_type in {"state_images", "sequence"} and (
                    not isinstance(state.get("frame_count"), int)
                    or state["frame_count"] < 1
                    or not isinstance(state.get("frame_rate"), (int, float))
                    or state["frame_rate"] <= 0
                    or not isinstance(state.get("loop"), bool)
                ):
                    raise ExperienceRecordError(f"sequence state has incomplete frame data: {entity.get('entity_id')}")
                if asset_type in {"state_images", "sequence"} and state.get("frame_count") != len(state.get("source_files", [])):
                    raise ExperienceRecordError(
                        f"dynamic state frame count does not match source files: {entity.get('entity_id')}"
                    )
                if asset_type in {"state_images", "sequence"}:
                    frame_size = state.get("frame_size")
                    if (
                        not isinstance(frame_size, Mapping)
                        or not isinstance(frame_size.get("width"), int)
                        or isinstance(frame_size.get("width"), bool)
                        or frame_size["width"] < 1
                        or not isinstance(frame_size.get("height"), int)
                        or isinstance(frame_size.get("height"), bool)
                        or frame_size["height"] < 1
                    ):
                        raise ExperienceRecordError(f"dynamic state has no frame size: {entity.get('entity_id')}")
                    anchor_value = state.get("anchor")
                    if (
                        not isinstance(anchor_value, list)
                        or len(anchor_value) != 2
                        or any(not isinstance(item, (int, float)) or isinstance(item, bool) for item in anchor_value)
                    ):
                        raise ExperienceRecordError(f"dynamic state has no anchor: {entity.get('entity_id')}")
            if asset_type in {"state_images", "sequence"}:
                layout_signatures = {
                    (
                        state.get("frame_size", {}).get("width") if isinstance(state.get("frame_size"), Mapping) else None,
                        state.get("frame_size", {}).get("height") if isinstance(state.get("frame_size"), Mapping) else None,
                        tuple(state.get("anchor", [])) if isinstance(state.get("anchor"), list) else None,
                    )
                    for state in states
                    if isinstance(state, Mapping)
                }
                if len(layout_signatures) > 1:
                    raise ExperienceRecordError(
                        f"dynamic entity states do not share frame size and anchor: {entity.get('entity_id')}"
                    )
            initial_state = initial_state_id
            reachable: set[str] = set()
            pending = [initial_state] if initial_state is not None else []
            while pending:
                current_state = pending.pop()
                if current_state in reachable:
                    continue
                reachable.add(current_state)
                current = next(
                    (
                        item
                        for item in states
                        if isinstance(item, Mapping) and item.get("state_id") == current_state
                    ),
                    None,
                )
                if not isinstance(current, Mapping):
                    continue
                transitions = current.get("transitions")
                if transitions is None:
                    transitions = [current.get("transition")]
                if isinstance(transitions, list):
                    pending.extend(
                        transition.get("to_state")
                        for transition in transitions
                        if isinstance(transition, Mapping)
                        and isinstance(transition.get("to_state"), str)
                    )
            if reachable != declared_state_ids:
                missing = sorted(declared_state_ids - reachable)
                raise ExperienceRecordError(
                    f"dynamic entity states are unreachable from the initial state: {entity.get('entity_id')} ({', '.join(missing)})"
                )
        if asset_type == "model_3d":
            views = entity.get("view_references", [])
            if not isinstance(views, list):
                raise ExperienceRecordError(f"3D entity reference views are invalid: {entity.get('entity_id')}")
            _validate_three_view_set(views, f"3D entity {entity.get('entity_id')}")
            if asset_contract.get("fallback_asset_key") in {None, ""}:
                raise ExperienceRecordError(f"3D entity has no fallback asset: {entity.get('entity_id')}")
            for state in states:
                if not isinstance(state, Mapping) or not isinstance(state.get("animation_clip_ids"), list):
                    raise ExperienceRecordError(f"3D entity state has no animation_clip_ids: {entity.get('entity_id')}")

    # Recompute every non-root world transform from the parent matrix.  The
    # record stores world coordinates for inspection, but never as an
    # unchecked independent fact.
    for entity_id, entity in entities_by_id.items():
        parent_id = entity.get("parent_id")
        if not isinstance(parent_id, str):
            continue
        parent = entities_by_id.get(parent_id)
        if parent is None:
            continue
        parent_scale = parent.get("world_transform", {}).get("scale") if isinstance(parent.get("world_transform"), Mapping) else None
        child_transform = entity.get("local_transform") if isinstance(entity.get("local_transform"), Mapping) else {}
        child_rotation = child_transform.get("rotation")
        if _has_non_uniform_scale(parent_scale) and _has_rotation(child_rotation) and not isinstance(child_transform.get("matrix"), list):
            raise ExperienceRecordError(
                f"entity {entity_id} uses child rotation under a non-uniformly scaled parent; record an explicit matrix"
            )
    visiting: set[str] = set()
    visited: set[str] = set()

    def check_world(entity_id: str) -> list[list[float]]:
        if entity_id in visited:
            entity = entities_by_id[entity_id]
            return _transform_matrix(entity["world_transform"], entity["transform_order"], f"entity {entity_id} world")
        if entity_id in visiting:
            raise ExperienceRecordError(f"entity parent graph contains a cycle: {entity_id}")
        visiting.add(entity_id)
        entity = entities_by_id[entity_id]
        local_matrix = _transform_matrix(entity["local_transform"], entity["transform_order"], f"entity {entity_id} local")
        parent_id = entity.get("parent_id")
        expected = local_matrix
        if isinstance(parent_id, str):
            if parent_id not in entities_by_id:
                raise ExperienceRecordError(f"entity parent is missing: {entity_id}")
            expected = _matrix_multiply(check_world(parent_id), local_matrix)
        actual = _transform_matrix(entity["world_transform"], entity["transform_order"], f"entity {entity_id} world")
        if not _matrices_close(expected, actual):
            raise ExperienceRecordError(f"entity world transform does not match parent composition: {entity_id}")
        visiting.remove(entity_id)
        visited.add(entity_id)
        return actual

    for entity_id in entities_by_id:
        check_world(entity_id)


def _validate_performance_observation(
    scene: Mapping[str, Any],
    performance: Mapping[str, Any],
    *,
    required: bool,
    root: Path,
    project_id: str | None = None,
    revision: int | None = None,
    assets: Mapping[str, Any] | None = None,
    entity_records: Mapping[str, Mapping[str, Any]] | None = None,
    timeline_records: Mapping[str, Mapping[str, Any]] | None = None,
) -> bool:
    observation = scene.get("performance_observation")
    scene_id = scene.get("scene_id")
    if observation is None:
        if required:
            raise ExperienceRecordError(f"scene performance has no runtime observation: {scene_id}")
        return False
    if not isinstance(observation, Mapping):
        raise ExperienceRecordError(f"scene performance observation is invalid: {scene_id}")
    actual = observation.get("actual")
    budget = observation.get("budget")
    if not isinstance(actual, Mapping) or not isinstance(budget, Mapping):
        raise ExperienceRecordError(f"scene performance observation is incomplete: {scene_id}")
    for field in _PERFORMANCE_FIELDS:
        expected = performance.get(field)
        observed_budget = budget.get(field)
        if (
            not isinstance(expected, (int, float))
            or isinstance(expected, bool)
            or not isinstance(observed_budget, (int, float))
            or isinstance(observed_budget, bool)
            or float(expected) != float(observed_budget)
        ):
            raise ExperienceRecordError(f"scene performance budget does not match observation: {scene_id}")
        actual_field = {
            "target_fps": "fps",
            "max_draw_calls": "draw_calls",
            "max_texture_size": "max_texture_size",
            "max_frame_ms": "frame_ms",
            "max_texture_memory_mb": "texture_memory_mb",
            "initial_ready_ms": "initial_ready_ms",
        }[field]
        value = actual.get(actual_field)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            raise ExperienceRecordError(f"scene performance observation is missing {field}: {scene_id}")
        if field in {"target_fps", "max_frame_ms"} and value <= 0:
            raise ExperienceRecordError(f"scene performance observation has invalid {field}: {scene_id}")
    source = observation.get("measurement_source")
    if not isinstance(source, str) or _PERFORMANCE_MEASUREMENT_SOURCE.fullmatch(source) is None:
        raise ExperienceRecordError(f"scene performance observation has no trusted source: {scene_id}")
    sampled_at_ms = observation.get("sampled_at_ms")
    if not isinstance(sampled_at_ms, (int, float)) or isinstance(sampled_at_ms, bool) or sampled_at_ms < 0:
        raise ExperienceRecordError(f"scene performance observation has no sampling timestamp: {scene_id}")
    execution_id = observation.get("execution_id")
    if not isinstance(execution_id, str) or not execution_id.strip():
        raise ExperienceRecordError(f"scene performance observation has no execution id: {scene_id}")
    scene_input_sha256 = observation.get("scene_input_sha256")
    if not isinstance(scene_input_sha256, str) or _SHA256.fullmatch(scene_input_sha256) is None:
        raise ExperienceRecordError(f"scene performance observation has no scene input checksum: {scene_id}")
    if project_id is not None and observation.get("project_id") != project_id:
        raise ExperienceRecordError(f"scene performance observation project does not match: {scene_id}")
    if revision is not None and observation.get("revision") != revision:
        raise ExperienceRecordError(f"scene performance observation revision does not match: {scene_id}")
    receipt_path = observation.get("renderer_receipt_path")
    receipt_sha256 = observation.get("renderer_receipt_sha256")
    if not isinstance(receipt_path, str) or not receipt_path.strip() or not isinstance(receipt_sha256, str):
        raise ExperienceRecordError(f"scene performance observation has no renderer receipt: {scene_id}")
    _check_file_reference(
        root,
        {"path": receipt_path, "sha256": receipt_sha256},
        f"scene {scene_id} renderer receipt",
    )
    try:
        receipt = read_json(root / receipt_path)
    except Exception as exc:
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt is invalid") from exc
    if not isinstance(receipt, Mapping):
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt is invalid")
    source_renderer_id = source.split("/", 1)[1] if source.startswith("scene-renderer/") else None
    if receipt.get("scene_id") != scene_id or receipt.get("execution_id") != execution_id:
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt is not bound to the observation")
    if source_renderer_id is not None and receipt.get("renderer_id") != source_renderer_id:
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt has a different renderer")
    if receipt.get("scene_input_sha256") != scene_input_sha256:
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt has a different scene input")
    scene_without_observation = dict(scene)
    scene_without_observation.pop("performance_observation", None)
    expected_scene_input = "sha256:" + hashlib.sha256(canonical_json(scene_without_observation)).hexdigest()
    if scene_input_sha256 != expected_scene_input:
        raise ExperienceRecordError(f"scene {scene_id} scene input checksum is not current")
    expected_binding = {
        "project_id": project_id,
        "revision": revision,
        "execution_id": execution_id,
        "scene_id": scene_id,
        "scene_input_sha256": expected_scene_input,
    }
    renderer = scene.get("renderer")
    if isinstance(renderer, Mapping) and isinstance(renderer.get("service_instance_id"), str):
        expected_binding["service_instance_id"] = renderer["service_instance_id"]
    receipt_source = receipt.get("source")
    if receipt_source == "pixsembly-scene-renderer":
        try:
            verify_scene_renderer_receipt(receipt, expected=expected_binding)
        except ReceiptError as exc:
            raise ExperienceRecordError(f"scene {scene_id} renderer receipt signature is invalid") from exc
    elif not (receipt_source == "injected-scene-renderer" and receipt.get("test_only") is True):
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt is not from a trusted renderer")
    if receipt.get("project_id") != project_id or receipt.get("revision") != revision:
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt project binding is invalid")
    if isinstance(renderer, Mapping) and isinstance(renderer.get("runtime_sha256"), str):
        if receipt.get("runtime_sha256") != renderer.get("runtime_sha256"):
            raise ExperienceRecordError(f"scene {scene_id} renderer runtime checksum does not match")
    if assets is not None:
        dependencies = _scene_asset_dependencies(
            scene,
            assets,
            entity_records=entity_records,
            timeline_records=timeline_records,
        )
        expected_asset_hashes = {str(item["sha256"]) for item in dependencies}
        if sorted(receipt.get("asset_sha256s", [])) != sorted(expected_asset_hashes):
            raise ExperienceRecordError(f"scene {scene_id} renderer asset binding does not match")
        declared_dependencies = receipt.get("asset_dependencies")
        if receipt_source == "pixsembly-scene-renderer" and not isinstance(declared_dependencies, list):
            raise ExperienceRecordError(f"scene {scene_id} renderer receipt has no asset dependency list")
        if isinstance(declared_dependencies, list):
            normalized_declared = []
            for dependency in declared_dependencies:
                if not isinstance(dependency, Mapping) or not all(
                    isinstance(dependency.get(field), str) and dependency[field]
                    for field in ("asset_key", "source", "path", "sha256")
                ):
                    raise ExperienceRecordError(f"scene {scene_id} renderer asset dependency is invalid")
                normalized_declared.append({field: dependency[field] for field in ("asset_key", "source", "path", "sha256")})
            expected_dependencies = [
                {field: item[field] for field in ("asset_key", "source", "path", "sha256")}
                for item in dependencies
            ]
            if sorted(normalized_declared, key=canonical_json) != sorted(expected_dependencies, key=canonical_json):
                raise ExperienceRecordError(f"scene {scene_id} renderer asset dependency closure does not match")
    fonts = scene.get("capability_requirements", {}).get("fonts", []) if isinstance(scene.get("capability_requirements"), Mapping) else []
    expected_font_hashes: set[str] = set()
    if isinstance(fonts, list):
        for font in fonts:
            if isinstance(font, str):
                font_path = _safe_path(root, font)
                expected_font_hashes.add("sha256:" + hashlib.sha256(font_path.read_bytes()).hexdigest())
    if sorted(receipt.get("font_sha256s", [])) != sorted(expected_font_hashes):
        raise ExperienceRecordError(f"scene {scene_id} renderer font binding does not match")
    receipt_metrics = receipt.get("metrics")
    if not isinstance(receipt_metrics, Mapping):
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt has no metrics")
    expected_metric_names = {"fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"}
    if set(receipt_metrics) != expected_metric_names or any(
        not isinstance(receipt_metrics[name], (int, float)) or isinstance(receipt_metrics[name], bool)
        for name in expected_metric_names
    ):
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt metrics are incomplete")
    if any(float(receipt_metrics[name]) != float(actual[name]) for name in expected_metric_names):
        raise ExperienceRecordError(f"scene {scene_id} renderer receipt metrics do not match observation")
    passed = observation.get("passed")
    if not isinstance(passed, bool):
        raise ExperienceRecordError(f"scene performance observation has no result: {scene_id}")
    expected_passed = all(
        (
            float(actual["fps"]) >= float(performance["target_fps"]),
            float(actual["draw_calls"]) <= float(performance["max_draw_calls"]),
            float(actual["max_texture_size"]) <= float(performance["max_texture_size"]),
            float(actual["frame_ms"]) <= float(performance["max_frame_ms"]),
            float(actual["texture_memory_mb"]) <= float(performance["max_texture_memory_mb"]),
            float(actual["initial_ready_ms"]) <= float(performance["initial_ready_ms"]),
        )
    )
    if passed != expected_passed:
        raise ExperienceRecordError(f"scene performance observation result does not match metrics: {scene_id}")
    return True


def _validate_renderer_dependencies(
    root: Path,
    renderer: Mapping[str, Any],
    location: str,
    *,
    require: bool = False,
) -> None:
    dependencies = renderer.get("runtime_dependencies")
    if dependencies is None:
        if require and renderer.get("implementation") == "external":
            raise ExperienceRecordError(f"{location} external renderer has no runtime_dependencies")
        return
    if not isinstance(dependencies, list):
        raise ExperienceRecordError(f"{location}.runtime_dependencies is invalid")
    seen: set[str] = set()
    for index, dependency in enumerate(dependencies):
        if not isinstance(dependency, Mapping):
            raise ExperienceRecordError(f"{location}.runtime_dependencies[{index}] is invalid")
        path = dependency.get("path")
        if not isinstance(path, str) or path in seen:
            raise ExperienceRecordError(f"{location}.runtime_dependencies contains a duplicate path")
        seen.add(path)
        if dependency.get("role") not in {"shader", "environment", "lut", "module", "texture", "other"}:
            raise ExperienceRecordError(f"{location}.runtime_dependencies[{index}].role is invalid")
        _check_file_reference(
            root,
            {"path": path, "sha256": dependency.get("sha256")},
            f"{location}.runtime_dependencies[{index}]",
        )


def _validate_scene_details(
    value: Mapping[str, Any],
    *,
    require_performance_observation: bool = False,
    root: Path,
    project_id: str | None = None,
    revision: int | None = None,
    assets: Mapping[str, Any] | None = None,
    entity_records: list[Mapping[str, Any]] | None = None,
    timeline_records: list[Mapping[str, Any]] | None = None,
    require_renderer_dependencies: bool = False,
) -> bool:
    performance_verified = True
    entity_index = {
        str(item.get("entity_id")): item
        for item in (entity_records or [])
        if isinstance(item, Mapping) and isinstance(item.get("entity_id"), str)
    }
    timeline_index = {
        str(item.get("timeline_id")): item
        for item in (timeline_records or [])
        if isinstance(item, Mapping) and isinstance(item.get("timeline_id"), str)
    }
    for scene in value.get("scenes", []):
        if not isinstance(scene, Mapping):
            continue
        renderer = scene.get("renderer")
        if not isinstance(renderer, Mapping) or renderer.get("type") != scene.get("render_mode"):
            raise ExperienceRecordError(f"scene renderer does not match render_mode: {scene.get('scene_id')}")
        try:
            validate_renderer_contract(scene)
        except Exception as exc:
            raise ExperienceRecordError(f"scene renderer contract is invalid: {scene.get('scene_id')}") from exc
        _validate_renderer_dependencies(
            root,
            renderer,
            f"scene {scene.get('scene_id')} renderer",
            require=require_renderer_dependencies,
        )
        transform = scene.get("coordinate_transform")
        if not isinstance(transform, Mapping) or not all(
            isinstance(transform.get(field), str) and transform[field].strip()
            for field in ("screen_to_canvas", "canvas_to_world")
        ):
            raise ExperienceRecordError(f"scene coordinate transform is incomplete: {scene.get('scene_id')}")
        loading = scene.get("loading")
        if not isinstance(loading, Mapping) or loading.get("ready_barrier") not in {
            "all_required_assets", "first_frame", "dom_only"
        }:
            raise ExperienceRecordError(f"scene loading barrier is missing: {scene.get('scene_id')}")
        accessibility = scene.get("accessibility")
        if not isinstance(accessibility, Mapping) or not isinstance(accessibility.get("label"), str) or not accessibility["label"].strip():
            raise ExperienceRecordError(f"scene accessibility label is missing: {scene.get('scene_id')}")
        capabilities = scene.get("capability_requirements")
        if not isinstance(capabilities, Mapping):
            raise ExperienceRecordError(f"scene capability requirements are missing: {scene.get('scene_id')}")
        if capabilities.get("webgl") not in {"not_required", "webgl1", "webgl2"}:
            raise ExperienceRecordError(f"scene webgl capability is invalid: {scene.get('scene_id')}")
        dpr = capabilities.get("dpr")
        if (
            not isinstance(dpr, Mapping)
            or not isinstance(dpr.get("min"), (int, float))
            or isinstance(dpr.get("min"), bool)
            or not isinstance(dpr.get("max"), (int, float))
            or isinstance(dpr.get("max"), bool)
            or dpr.get("min") <= 0
            or dpr.get("max") < dpr.get("min")
        ):
            raise ExperienceRecordError(f"scene DPR capability is invalid: {scene.get('scene_id')}")
        lifecycle = scene.get("resource_lifecycle")
        if not isinstance(lifecycle, Mapping):
            raise ExperienceRecordError(f"scene resource lifecycle is missing: {scene.get('scene_id')}")
        for field, allowed in {
            "preload": {"eager", "first_frame", "on_demand"},
            "decode": {"before_ready", "on_demand"},
            "cache": {"retain", "release_on_hidden", "release_on_route_leave"},
            "release_on_context_loss": {"reload", "release", "retain"},
            "failure_mode": {"fallback", "partial_scene", "fail"},
        }.items():
            if lifecycle.get(field) not in allowed:
                raise ExperienceRecordError(f"scene resource lifecycle {field} is invalid: {scene.get('scene_id')}")
        if not isinstance(lifecycle.get("release_on_route_leave"), bool):
            raise ExperienceRecordError(f"scene route resource release policy is invalid: {scene.get('scene_id')}")
        performance = scene.get("performance")
        if not isinstance(performance, Mapping):
            raise ExperienceRecordError(f"scene performance budget is missing: {scene.get('scene_id')}")
        performance_verified = _validate_performance_observation(
            scene,
            performance,
            required=require_performance_observation,
            root=root,
            project_id=project_id,
            revision=revision,
            assets=assets,
            entity_records=entity_index,
            timeline_records=timeline_index,
        ) and performance_verified
    return performance_verified


def _validate_timeline_details(value: Mapping[str, Any]) -> None:
    for timeline in value.get("timelines", []):
        if not isinstance(timeline, Mapping):
            continue
        duration = timeline.get("duration_ms")
        if timeline.get("clock") not in {"monotonic", "fixed", "manual"}:
            raise ExperienceRecordError(f"timeline clock is missing: {timeline.get('timeline_id')}")
        if not isinstance(timeline.get("start_condition"), str) or not timeline["start_condition"].strip():
            raise ExperienceRecordError(f"timeline start condition is missing: {timeline.get('timeline_id')}")
        if not isinstance(timeline.get("pause_when_hidden"), bool):
            raise ExperienceRecordError(f"timeline pause policy is missing: {timeline.get('timeline_id')}")
        motion_policy = timeline.get("motion_policy")
        if not isinstance(motion_policy, Mapping):
            raise ExperienceRecordError(f"timeline motion policy is missing: {timeline.get('timeline_id')}")
        if not isinstance(motion_policy.get("max_concurrent"), int) or motion_policy["max_concurrent"] < 1:
            raise ExperienceRecordError(f"timeline motion concurrency limit is invalid: {timeline.get('timeline_id')}")
        if not isinstance(motion_policy.get("loop_condition"), str) or not motion_policy["loop_condition"].strip():
            raise ExperienceRecordError(f"timeline loop condition is missing: {timeline.get('timeline_id')}")
        if not isinstance(motion_policy.get("interruptible"), bool):
            raise ExperienceRecordError(f"timeline interruption policy is missing: {timeline.get('timeline_id')}")
        if not isinstance(motion_policy.get("interruptions"), list) or any(
            not isinstance(item, str) or not item.strip() for item in motion_policy["interruptions"]
        ):
            raise ExperienceRecordError(f"timeline interruptions are invalid: {timeline.get('timeline_id')}")
        if not isinstance(motion_policy.get("blocks_primary_interaction"), bool):
            raise ExperienceRecordError(f"timeline interaction blocking policy is missing: {timeline.get('timeline_id')}")
        sample_points = timeline.get("sample_points_ms")
        if not isinstance(sample_points, list) or not sample_points or any(
            not isinstance(item, int) or isinstance(item, bool) or item < 0 for item in sample_points
        ):
            raise ExperienceRecordError(f"timeline sample points are invalid: {timeline.get('timeline_id')}")
        if isinstance(duration, int) and any(item > duration for item in sample_points):
            raise ExperienceRecordError(f"timeline sample point exceeds duration: {timeline.get('timeline_id')}")
        named_points = timeline.get("sample_points")
        required_point_names = ("start", "trigger", "mid", "end", "reduced_motion")
        if not isinstance(named_points, Mapping) or any(
            name not in named_points
            or not isinstance(named_points[name], int)
            or isinstance(named_points[name], bool)
            or named_points[name] < 0
            for name in required_point_names
        ):
            raise ExperienceRecordError(f"timeline named sample points are incomplete: {timeline.get('timeline_id')}")
        ordered_points = [named_points[name] for name in ("start", "trigger", "mid", "end")]
        if ordered_points != sorted(ordered_points) or len(set(ordered_points)) != len(ordered_points):
            raise ExperienceRecordError(f"timeline named sample points are not ordered: {timeline.get('timeline_id')}")
        reduced_motion_point = named_points["reduced_motion"]
        if isinstance(duration, int) and any(item > duration for item in [*ordered_points, reduced_motion_point]):
            raise ExperienceRecordError(f"timeline named sample point exceeds duration: {timeline.get('timeline_id')}")
        if any(item not in sample_points for item in [*ordered_points, reduced_motion_point]):
            raise ExperienceRecordError(f"timeline sample points omit a named point: {timeline.get('timeline_id')}")
        sample_visuals = timeline.get("sample_visuals")
        if sample_visuals is not None:
            if not isinstance(sample_visuals, Mapping) or any(
                key not in required_point_names
                or not isinstance(reference_id, str)
                or not reference_id.strip()
                for key, reference_id in sample_visuals.items()
            ):
                raise ExperienceRecordError(
                    f"timeline sample visual references are invalid: {timeline.get('timeline_id')}"
                )
        sample_point_records = timeline.get("sample_point_records")
        sample_record_ids: set[str] = set()
        if sample_point_records is not None:
            if not isinstance(sample_point_records, list):
                raise ExperienceRecordError(f"timeline sample point records are invalid: {timeline.get('timeline_id')}")
            for record in sample_point_records:
                if not isinstance(record, Mapping):
                    raise ExperienceRecordError(f"timeline sample point record is invalid: {timeline.get('timeline_id')}")
                sample_id = record.get("sample_id")
                at_ms = record.get("at_ms")
                if not isinstance(sample_id, str) or not sample_id.strip() or sample_id in sample_record_ids:
                    raise ExperienceRecordError(f"timeline sample point id is invalid: {timeline.get('timeline_id')}")
                if not isinstance(at_ms, int) or isinstance(at_ms, bool) or at_ms < 0:
                    raise ExperienceRecordError(f"timeline sample point time is invalid: {timeline.get('timeline_id')}")
                if isinstance(duration, int) and at_ms > duration:
                    raise ExperienceRecordError(f"timeline sample point exceeds duration: {timeline.get('timeline_id')}")
                if at_ms not in sample_points:
                    raise ExperienceRecordError(f"timeline sample point is missing from sample_points_ms: {timeline.get('timeline_id')}")
                if record.get("environment") not in {"normal", "reduced_motion"}:
                    raise ExperienceRecordError(f"timeline sample point environment is invalid: {timeline.get('timeline_id')}")
                sample_record_ids.add(sample_id)
        sample_visual_records = timeline.get("sample_visual_records")
        if sample_visual_records is not None:
            if not isinstance(sample_visual_records, list):
                raise ExperienceRecordError(f"timeline sample visual records are invalid: {timeline.get('timeline_id')}")
            visual_ids: set[str] = set()
            for record in sample_visual_records:
                if not isinstance(record, Mapping):
                    raise ExperienceRecordError(f"timeline sample visual record is invalid: {timeline.get('timeline_id')}")
                sample_id = record.get("sample_id")
                reference_id = record.get("reference_image_id")
                if not isinstance(sample_id, str) or not sample_id.strip() or sample_id in visual_ids:
                    raise ExperienceRecordError(f"timeline sample visual id is invalid: {timeline.get('timeline_id')}")
                if not isinstance(reference_id, str) or not reference_id.strip():
                    raise ExperienceRecordError(f"timeline sample visual reference is invalid: {timeline.get('timeline_id')}")
                if sample_record_ids and sample_id not in sample_record_ids:
                    raise ExperienceRecordError(f"timeline sample visual references unknown point: {timeline.get('timeline_id')}/{sample_id}")
                visual_ids.add(sample_id)
        for track in timeline.get("tracks", []):
            if not isinstance(track, Mapping):
                continue
            keyframes = track.get("keyframes", [])
            times = [frame.get("at_ms") for frame in keyframes if isinstance(frame, Mapping)]
            if times != sorted(times) or any(not isinstance(item, int) for item in times):
                raise ExperienceRecordError(f"timeline keyframes are not ordered: {track.get('track_id')}")
            if len(times) != len(set(times)):
                raise ExperienceRecordError(f"timeline keyframes contain duplicate times: {track.get('track_id')}")
            if isinstance(duration, int) and times and times[-1] > duration:
                raise ExperienceRecordError(f"timeline keyframe exceeds duration: {track.get('track_id')}")


_MEASUREMENT_VALUE_FIELDS = (
    "raw_value",
    "sampling_region",
    "sampling_scale",
    "color_sampling",
    "unit_conversion",
    "bounds",
    "z_index",
    "corner_radius_px",
    "blur_px",
    "gradients",
    "shadows",
    "typography",
    "uncertainty_px",
    "tolerance",
)


def _measurement_value_payload(measurement: Mapping[str, Any]) -> dict[str, Any]:
    return {
        field: measurement[field]
        for field in _MEASUREMENT_VALUE_FIELDS
        if field in measurement
    }


def _measurement_value_sha256(measurement: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(_measurement_value_payload(measurement))).hexdigest()


def _validate_measurement_details(
    value: Mapping[str, Any],
    pages: Mapping[str, Any],
    entities: list[Mapping[str, Any]],
    root: Path,
    *,
    require_production_proof: bool = False,
) -> None:
    page_map = {
        page.get("id"): page
        for page in pages.get("pages", [])
        if isinstance(page, Mapping) and isinstance(page.get("id"), str)
    }
    element_map = _page_element_ids(pages)
    for entity in entities:
        page_id = entity.get("page_id")
        entity_id = entity.get("entity_id")
        if isinstance(page_id, str) and isinstance(entity_id, str):
            element_map.setdefault(page_id, set()).add(entity_id)
    for measurement in value.get("measurements", []):
        if not isinstance(measurement, Mapping):
            continue
        measurement_id = measurement.get("measurement_id")
        for field in ("tool", "tool_version", "input_path", "evidence_path"):
            if not isinstance(measurement.get(field), str) or not measurement[field].strip():
                raise ExperienceRecordError(f"measurement {field} is missing: {measurement_id}")
        input_checksum = measurement.get("input_sha256")
        if not isinstance(input_checksum, str) or _SHA256.fullmatch(input_checksum) is None:
            raise ExperienceRecordError(f"measurement input checksum is invalid: {measurement_id}")
        evidence_checksum = measurement.get("evidence_sha256")
        if not isinstance(evidence_checksum, str) or _SHA256.fullmatch(evidence_checksum) is None:
            raise ExperienceRecordError(f"measurement evidence checksum is invalid: {measurement_id}")
        _check_file_reference(
            root,
            {"path": measurement["input_path"], "sha256": input_checksum},
            f"measurement {measurement_id} input",
        )
        _check_file_reference(
            root,
            {"path": measurement["evidence_path"], "sha256": evidence_checksum},
            f"measurement {measurement_id} evidence",
        )
        try:
            evidence = read_json(root / measurement["evidence_path"])
        except Exception as exc:
            raise ExperienceRecordError(f"measurement evidence is not readable JSON: {measurement_id}") from exc
        if not isinstance(evidence, Mapping):
            raise ExperienceRecordError(f"measurement evidence is not an object: {measurement_id}")
        proof = measurement.get("measurement_proof")
        if not isinstance(proof, Mapping) or proof.get("mode") not in {"fixed_tool", "signed_service", "reference_only"}:
            raise ExperienceRecordError(f"measurement proof is missing or invalid: {measurement_id}")
        if require_production_proof and proof.get("mode") in {"reference_only", "fixed_tool"}:
            raise ExperienceRecordError(
                f"measurement {proof.get('mode')} evidence cannot pass delivery without an independent signed receipt: {measurement_id}"
            )
        expected_value_sha256 = _measurement_value_sha256(measurement)
        if proof.get("value_sha256") != expected_value_sha256:
            raise ExperienceRecordError(f"measurement proof value checksum does not match: {measurement_id}")
        if proof.get("mode") == "fixed_tool":
            tool_path = proof.get("tool_path")
            tool_sha256 = proof.get("tool_sha256")
            if not isinstance(tool_path, str) or not isinstance(tool_sha256, str):
                raise ExperienceRecordError(f"measurement fixed tool proof is incomplete: {measurement_id}")
            _check_file_reference(root, {"path": tool_path, "sha256": tool_sha256}, f"measurement {measurement_id} tool")
        elif proof.get("mode") == "signed_service":
            receipt_path = proof.get("receipt_path")
            receipt_sha256 = proof.get("receipt_sha256")
            if not isinstance(receipt_path, str) or not isinstance(receipt_sha256, str):
                raise ExperienceRecordError(f"measurement service proof is incomplete: {measurement_id}")
            receipt_file = _check_file_reference(
                root,
                {"path": receipt_path, "sha256": receipt_sha256},
                f"measurement {measurement_id} service receipt",
            )
            try:
                receipt = read_json(receipt_file)
            except Exception as exc:
                raise ExperienceRecordError(f"measurement service receipt is invalid: {measurement_id}") from exc
            if not isinstance(receipt, Mapping):
                raise ExperienceRecordError(f"measurement service receipt does not match: {measurement_id}")
            try:
                validate_document(receipt, "measurement-service-receipt.schema.json")
            except Exception as exc:
                raise ExperienceRecordError(f"measurement service receipt is invalid: {measurement_id}") from exc
            try:
                verify_measurement_service_receipt(receipt)
            except ReceiptError as exc:
                raise ExperienceRecordError(f"measurement service receipt signature is invalid: {measurement_id}") from exc
            if (
                receipt.get("measurement_id") != measurement_id
                or receipt.get("input_sha256") != input_checksum
                or receipt.get("value_sha256") != expected_value_sha256
                or proof.get("key_id") != receipt.get("key_id")
                or proof.get("signature") != receipt.get("signature")
            ):
                raise ExperienceRecordError(f"measurement service receipt does not match: {measurement_id}")
        evidence_value_payload = {
            field: evidence[field]
            for field in _MEASUREMENT_VALUE_FIELDS
            if field in evidence
        }
        evidence_allowed = {
            "measurement_id",
            "input_sha256",
            "source",
            "method",
            "tool",
            "tool_version",
            "color_space",
            "confidence",
            "review_status",
            "measurement_proof",
            "value_sha256",
            *_MEASUREMENT_VALUE_FIELDS,
        }
        if set(evidence) - evidence_allowed:
            raise ExperienceRecordError(f"measurement evidence contains unknown fields: {measurement_id}")
        metadata_fields = ("source", "method", "tool", "tool_version", "color_space", "confidence", "review_status", "tolerance")
        if (
            evidence.get("measurement_id") != measurement_id
            or evidence.get("input_sha256") != input_checksum
            or any(canonical_json(evidence.get(field)) != canonical_json(measurement.get(field)) for field in metadata_fields)
            or evidence.get("measurement_proof") != dict(proof)
            or evidence.get("value_sha256") != expected_value_sha256
            or canonical_json(evidence_value_payload) != canonical_json(_measurement_value_payload(measurement))
        ):
            raise ExperienceRecordError(f"measurement evidence is bound to a different measurement: {measurement_id}")
        if measurement.get("review_status") not in {"unreviewed", "reviewed", "accepted"}:
            raise ExperienceRecordError(f"measurement review status is invalid: {measurement_id}")
        typography = measurement.get("typography")
        if isinstance(typography, Mapping):
            if not isinstance(typography.get("font_file"), str) or not typography["font_file"].strip():
                raise ExperienceRecordError(f"measurement typography has no resolved font: {measurement_id}")
            font_checksum = typography.get("font_sha256")
            if not isinstance(font_checksum, str) or _SHA256.fullmatch(font_checksum) is None:
                raise ExperienceRecordError(f"measurement typography font checksum is invalid: {measurement_id}")
            _check_file_reference(
                root,
                {"path": typography["font_file"], "sha256": font_checksum},
                f"measurement {measurement_id} font",
            )
            confidence = typography.get("match_confidence")
            if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
                raise ExperienceRecordError(f"measurement typography confidence is invalid: {measurement_id}")
        page_id = measurement.get("page_id")
        element_id = measurement.get("element_id")
        viewport_id = measurement.get("viewport_id")
        page = page_map.get(page_id)
        if page is None:
            raise ExperienceRecordError(f"measurement references a missing page: {measurement_id}")
        if element_id not in element_map.get(page_id, set()):
            raise ExperienceRecordError(f"measurement references a missing element: {element_id}")
        viewports = page.get("viewports", [])
        if not isinstance(viewports, list) or viewport_id not in viewports:
            raise ExperienceRecordError(f"measurement references a missing viewport: {viewport_id}")


def _validate_asset_bindings(
    root: Path,
    loaded: Mapping[str, list[Mapping[str, Any]]],
    assets: Mapping[str, Any],
    *,
    require_runtime_models: bool = False,
) -> None:
    aliases, canonical_assets = _registry_indexes(assets)
    if not aliases:
        raise ExperienceRecordError("complex pages require asset keys in the asset registry")

    def require_key(value: Any, location: str) -> Mapping[str, Any]:
        return _require_canonical_asset(value, location, canonical_assets)

    # The Schema validates the shape, but it cannot open files or resolve a
    # fallback across registry entries.  Do both checks here so a record cannot
    # pass merely because it contains plausible-looking paths and keys.
    for asset_key, asset in canonical_assets.items():
        if _asset_implementation(asset) in _STATIC_ASSET_IMPLEMENTATIONS:
            _validate_static_asset_files(root, asset, f"asset {asset_key}")
            continue
        if not _is_dynamic_asset(asset):
            continue
        implementation = _asset_implementation(asset)
        if asset.get("asset_type") != implementation:
            raise ExperienceRecordError(f"asset {asset_key} asset_type does not match implementation")
        source_files = asset.get("source_files")
        if not isinstance(source_files, list) or not source_files:
            raise ExperienceRecordError(f"asset {asset_key} has no source files")
        for index, reference in enumerate(source_files):
            _check_file_reference(root, reference, f"asset {asset_key} source_files[{index}]")

        states = asset.get("states")
        if not isinstance(states, list) or not states:
            raise ExperienceRecordError(f"asset {asset_key} has no states")
        state_ids: list[str] = []
        for index, state in enumerate(states):
            location = f"asset {asset_key} states[{index}]"
            if not isinstance(state, Mapping):
                raise ExperienceRecordError(f"{location} is invalid")
            state_id = state.get("state_id")
            if not isinstance(state_id, str) or not state_id or state_id in state_ids:
                raise ExperienceRecordError(f"{location} has an invalid or duplicate state_id")
            state_ids.append(state_id)
            state_asset_key = state.get("asset_key")
            state_asset = require_key(state_asset_key, f"{location} asset_key")
            if state_asset is asset:
                raise ExperienceRecordError(f"{location} asset_key must identify a state asset")
            state_files = state.get("source_files")
            if not isinstance(state_files, list) or not state_files:
                raise ExperienceRecordError(f"{location} has no source files")
            if implementation in {"state_images", "sequence"} and (
                not isinstance(state.get("frame_count"), int)
                or state.get("frame_count") != len(state_files)
            ):
                raise ExperienceRecordError(f"{location} frame count does not match source files")
            for file_index, reference in enumerate(state_files):
                _check_file_reference(root, reference, f"{location} source_files[{file_index}]")
            if implementation in {"state_images", "sequence"}:
                frame_size = state.get("frame_size")
                anchor = state.get("anchor")
                if not isinstance(frame_size, Mapping) or not isinstance(anchor, list):
                    raise ExperienceRecordError(f"{location} has no frame size or anchor")
                checks = state.get("checks")
                if not isinstance(checks, Mapping) or any(
                    checks.get(name) is not True
                    for name in ("dimensions", "alpha", "anchors")
                ):
                    raise ExperienceRecordError(f"{location} has incomplete transparency checks")
                _edge_residue_check(root, state, location)
            if implementation in {"state_images", "sequence", "rive", "lottie"} and state.get("transparent_background") is not True:
                raise ExperienceRecordError(f"{location} is not marked transparent")
        if implementation in {"state_images", "sequence"}:
            layouts = {
                (
                    state.get("frame_size", {}).get("width") if isinstance(state.get("frame_size"), Mapping) else None,
                    state.get("frame_size", {}).get("height") if isinstance(state.get("frame_size"), Mapping) else None,
                    tuple(state.get("anchor", [])) if isinstance(state.get("anchor"), list) else None,
                )
                for state in states
                if isinstance(state, Mapping)
            }
            if len(layouts) > 1:
                raise ExperienceRecordError(f"asset {asset_key} states do not share frame size and anchor")

        if implementation == "model_3d":
            views = asset.get("views")
            view_ids = [item.get("view") for item in views if isinstance(item, Mapping)] if isinstance(views, list) else []
            if (
                not isinstance(views, list)
                or any(not isinstance(view_id, str) or not view_id for view_id in view_ids)
                or len(view_ids) != len(set(view_ids))
            ):
                raise ExperienceRecordError(f"asset {asset_key} has invalid reference views")
            _validate_three_view_set(view_ids, f"asset {asset_key}")
            for index, view in enumerate(views):
                if not isinstance(view, Mapping):
                    raise ExperienceRecordError(f"asset {asset_key} views[{index}] is invalid")
                _check_file_reference(root, view.get("source_file"), f"asset {asset_key} views[{index}]")
            try:
                model_status = validate_model_3d_spec(asset, f"asset {asset_key}", project_root=root)
            except AssetError as exc:
                raise ExperienceRecordError(str(exc)) from exc
            declared_status = asset.get("content_status")
            if declared_status is not None and declared_status != model_status:
                raise ExperienceRecordError(
                    f"asset {asset_key} content_status does not match the checked model: {model_status}"
                )
            if require_runtime_models and model_status != "validated":
                raise ExperienceRecordError(
                    f"asset {asset_key} has only registered model data; delivery requires validated runtime model bytes"
                )

        fallback_key = asset.get("fallback_asset_key")
        fallback = _validate_static_fallback(
            root,
            fallback_key,
            f"asset {asset_key} fallback",
            canonical_assets,
        )
        if fallback is asset:
            raise ExperienceRecordError(f"asset {asset_key} fallback points to itself")

    for scene in loaded["scene_specs"]:
        fallback = scene.get("fallback")
        if isinstance(fallback, Mapping):
            if fallback.get("mode") == "static_image" or fallback.get("asset_key") is not None:
                _validate_static_fallback(
                    root,
                    fallback.get("asset_key"),
                    f"scene {scene.get('scene_id')} fallback",
                    canonical_assets,
                )
    for entity in loaded["entity_specs"]:
        entity_id = entity.get("entity_id")
        entity_asset = require_key(entity.get("asset_key"), f"entity {entity_id}")
        entity_implementation = _asset_implementation(entity_asset)
        entity_type = entity.get("asset_type")
        type_matches = entity_implementation == entity_type or (
            entity_type == "static_image" and entity_implementation in _STATIC_ASSET_IMPLEMENTATIONS
        )
        if not type_matches:
            raise ExperienceRecordError(f"entity {entity_id} asset_type does not match registry")
        contract = entity.get("asset_contract")
        if isinstance(contract, Mapping):
            contract_asset = require_key(contract.get("asset_key"), f"entity {entity_id} asset contract")
            if contract_asset is not entity_asset:
                raise ExperienceRecordError(f"entity {entity_id} asset contract does not resolve to entity asset")
            _validate_static_fallback(
                root,
                contract.get("fallback_asset_key"),
                f"entity {entity_id} asset contract fallback",
                canonical_assets,
            )
        fallback = entity.get("fallback_asset_key")
        if fallback is not None:
            _validate_static_fallback(root, fallback, f"entity {entity_id} fallback", canonical_assets)
        asset_contract = entity.get("asset_contract")
        if isinstance(asset_contract, Mapping):
            state_ids = asset_contract.get("state_ids", [])
            declared_states = {state.get("state_id") for state in entity.get("states", []) if isinstance(state, Mapping)}
            registry_states = {
                state.get("state_id")
                for state in entity_asset.get("states", [])
                if isinstance(state, Mapping)
            }
            if not isinstance(state_ids, list) or set(state_ids) != declared_states:
                raise ExperienceRecordError(f"entity {entity_id} asset contract states do not match entity states")
            if _is_dynamic_asset(entity_asset) and set(state_ids) != registry_states:
                raise ExperienceRecordError(f"entity {entity_id} asset contract state_ids do not match registry states")
        for state in entity.get("states", []):
            if isinstance(state, Mapping):
                state_asset = require_key(
                    state.get("asset_key"),
                    f"entity {entity_id} state {state.get('state_id')}",
                )
                registry_state = next(
                    (
                        item
                        for item in entity_asset.get("states", [])
                        if isinstance(item, Mapping) and item.get("state_id") == state.get("state_id")
                    ),
                    None,
                )
                if isinstance(registry_state, Mapping) and registry_state.get("asset_key") not in {None, state.get("asset_key")}:
                    raise ExperienceRecordError(
                        f"entity {entity_id} state {state.get('state_id')} does not match registry asset key"
                    )
                if state_asset is entity_asset and _is_dynamic_asset(entity_asset):
                    raise ExperienceRecordError(f"entity {entity_id} state must use a state asset key")
                if not _is_dynamic_asset(state_asset):
                    _validate_static_fallback(
                        root,
                        state.get("asset_key"),
                        f"entity {entity_id} state {state.get('state_id')}",
                        canonical_assets,
                    )
                source_references = state.get("source_references", [])
                if source_references:
                    if not isinstance(source_references, list):
                        raise ExperienceRecordError(f"entity {entity_id} state source references are invalid")
                    for index, reference in enumerate(source_references):
                        _check_file_reference(
                            root,
                            reference,
                            f"entity {entity_id} state source_references[{index}]",
                        )
                source_files = state.get("source_files", [])
                if not isinstance(source_files, list):
                    raise ExperienceRecordError(f"entity {entity_id} state source files are invalid")
                if source_files and not source_references:
                    raise ExperienceRecordError(
                        f"entity {entity_id} state source files have no SHA-256 references"
                    )
                if source_files and source_references:
                    source_paths = {
                        item.get("path")
                        for item in source_references
                        if isinstance(item, Mapping)
                    }
                    declared_paths = {
                        item.get("path") if isinstance(item, Mapping) else item
                        for item in source_files
                    }
                    if source_paths != declared_paths:
                        raise ExperienceRecordError(
                            f"entity {entity_id} state source files do not match SHA-256 references"
                        )
                for index, source_file in enumerate(source_files):
                    if isinstance(source_file, Mapping):
                        _check_file_reference(root, source_file, f"entity {entity_id} state source_files[{index}]")
                    else:
                        _safe_path(root, source_file)


def _index_records(records: list[Mapping[str, Any]], field: str, label: str) -> dict[str, Mapping[str, Any]]:
    indexed: dict[str, Mapping[str, Any]] = {}
    for record in records:
        identifier = record.get(field)
        if not isinstance(identifier, str) or not identifier:
            raise ExperienceRecordError(f"{label} has no {field}")
        if identifier in indexed:
            raise ExperienceRecordError(f"{label} contains duplicate {field}: {identifier}")
        indexed[identifier] = record
    return indexed


def _validate_relationships(
    loaded: Mapping[str, list[Mapping[str, Any]]],
    complex_pages: Mapping[str, Mapping[str, Any]],
) -> None:
    """Ensure the four records describe one connected scene graph."""

    scenes = loaded["scene_specs"]
    entities = loaded["entity_specs"]
    timelines = loaded["timelines"]
    scenes_by_id = _index_records(scenes, "scene_id", "scene records")
    entities_by_id = _index_records(entities, "entity_id", "entity records")
    timelines_by_id = _index_records(timelines, "timeline_id", "timeline records")
    scene_entity_refs: dict[str, set[str]] = {}
    scene_timeline_refs: dict[str, set[str]] = {}

    for scene in scenes:
        page_id = scene.get("page_id")
        page = complex_pages.get(page_id)
        if page is None:
            raise ExperienceRecordError(f"scene references a non-complex page: {page_id}")
        if scene.get("render_mode") != page.get("render_mode"):
            raise ExperienceRecordError(f"scene render_mode does not match page: {page_id}")
        scene_entity_ids = set(scene.get("entity_ids", []))
        scene_entity_refs.setdefault(page_id, set()).update(scene_entity_ids)
        scene_timeline_refs.setdefault(page_id, set()).update(scene.get("timeline_ids", []))
        for entity_id in scene_entity_ids:
            entity = entities_by_id.get(entity_id)
            if entity is None:
                raise ExperienceRecordError(f"scene references a missing entity: {entity_id}")
            if entity.get("page_id") != page_id:
                raise ExperienceRecordError(f"entity belongs to another page: {entity_id}")
        layer_membership: dict[str, str] = {}
        layer_z_values: set[float] = set()
        for layer in scene.get("layers", []):
            layer_id = layer.get("layer_id")
            layer_z = layer.get("z_index")
            if not isinstance(layer_id, str) or not layer_id.strip() or not isinstance(layer_z, (int, float)) or isinstance(layer_z, bool):
                raise ExperienceRecordError(f"scene layer metadata is invalid: {page_id}")
            if float(layer_z) in layer_z_values:
                raise ExperienceRecordError(f"scene layers contain duplicate z_index: {page_id}")
            layer_z_values.add(float(layer_z))
            layer_entities = set(layer.get("entity_ids", []))
            if not layer_entities.issubset(scene_entity_ids):
                missing = sorted(layer_entities - scene_entity_ids)
                raise ExperienceRecordError(f"scene layer references undeclared entities: {', '.join(missing)}")
            for entity_id in layer_entities:
                if entity_id in layer_membership:
                    raise ExperienceRecordError(f"scene entity belongs to multiple layers: {entity_id}")
                layer_membership[entity_id] = layer_id
        missing_layer_entities = sorted(scene_entity_ids - set(layer_membership))
        if missing_layer_entities:
            raise ExperienceRecordError(f"scene entities are missing from layers: {', '.join(missing_layer_entities)}")
        camera = scene.get("camera")
        if isinstance(camera, Mapping):
            position = camera.get("position")
            target = camera.get("target")
            near = camera.get("near")
            far = camera.get("far")
            if position == target:
                raise ExperienceRecordError(f"scene camera position equals target: {page_id}")
            if not isinstance(near, (int, float)) or isinstance(near, bool) or not isinstance(far, (int, float)) or isinstance(far, bool) or near >= far:
                raise ExperienceRecordError(f"scene camera clipping range is invalid: {page_id}")
            if scene.get("camera", {}).get("projection") == "perspective":
                fov = camera.get("fov_degrees")
                if not isinstance(fov, (int, float)) or isinstance(fov, bool) or fov <= 0 or fov >= 180:
                    raise ExperienceRecordError(f"scene perspective camera fov is invalid: {page_id}")
        for timeline_id in scene.get("timeline_ids", []):
            timeline = timelines_by_id.get(timeline_id)
            if timeline is None:
                raise ExperienceRecordError(f"scene references a missing timeline: {timeline_id}")
            if timeline.get("page_id") != page_id:
                raise ExperienceRecordError(f"timeline belongs to another page: {timeline_id}")

    for entity in entities:
        page_id = entity.get("page_id")
        if page_id not in complex_pages:
            raise ExperienceRecordError(f"entity references a non-complex page: {page_id}")
        parent_id = entity.get("parent_id")
        if parent_id is not None:
            parent = entities_by_id.get(parent_id)
            if parent is None:
                raise ExperienceRecordError(f"entity references a missing parent: {entity.get('entity_id')}")
            if parent.get("page_id") != page_id:
                raise ExperienceRecordError(f"entity parent belongs to another page: {entity.get('entity_id')}")
            if parent_id not in scene_entity_refs.get(page_id, set()):
                raise ExperienceRecordError(f"entity parent is not attached to the scene: {entity.get('entity_id')}")
        timeline_id = entity.get("timeline_id")
        if isinstance(timeline_id, str):
            timeline = timelines_by_id.get(timeline_id)
            if timeline is None:
                raise ExperienceRecordError(f"entity references a missing timeline: {entity.get('entity_id')}")
            if timeline.get("page_id") != page_id:
                raise ExperienceRecordError(f"entity timeline belongs to another page: {entity.get('entity_id')}")
        if entity.get("entity_id") not in scene_entity_refs.get(page_id, set()):
            raise ExperienceRecordError(f"entity is not attached to a scene: {entity.get('entity_id')}")
        scene = next(
            (candidate for candidate in scenes if candidate.get("page_id") == page_id),
            None,
        )
        if isinstance(scene, Mapping):
            coordinate_system = scene.get("coordinate_system")
            unit = entity.get("anchor", {}).get("unit") if isinstance(entity.get("anchor"), Mapping) else None
            allowed_units = {
                "screen": {"px", "viewport"},
                "world": {"world"},
                "mixed": {"px", "viewport", "world"},
            }.get(coordinate_system, set())
            if unit not in allowed_units:
                raise ExperienceRecordError(f"entity coordinate unit does not match scene: {entity.get('entity_id')}")
            hit_area = entity.get("hit_area")
            if isinstance(hit_area, Mapping) and hit_area.get("coordinate_space") == "world" and unit != "world" and coordinate_system != "mixed":
                raise ExperienceRecordError(f"entity world hit area is incompatible with scene: {entity.get('entity_id')}")

    visit_state: dict[str, int] = {}

    def visit(entity_id: str) -> None:
        state = visit_state.get(entity_id, 0)
        if state == 1:
            raise ExperienceRecordError(f"entity parent graph contains a cycle: {entity_id}")
        if state == 2:
            return
        visit_state[entity_id] = 1
        parent_id = entities_by_id[entity_id].get("parent_id")
        if isinstance(parent_id, str):
            visit(parent_id)
        visit_state[entity_id] = 2

    for entity_id in entities_by_id:
        visit(entity_id)

    for timeline in timelines:
        page_id = timeline.get("page_id")
        if page_id not in complex_pages:
            raise ExperienceRecordError(f"timeline references a non-complex page: {page_id}")
        scene_ids = {
            scene_id
            for scene_id, scene in scenes_by_id.items()
            if scene.get("page_id") == page_id
        }
        if not scene_ids:
            raise ExperienceRecordError(f"timeline has no scene: {timeline.get('timeline_id')}")
        if timeline.get("timeline_id") not in scene_timeline_refs.get(page_id, set()):
            raise ExperienceRecordError(f"timeline is not attached to a scene: {timeline.get('timeline_id')}")
        entity_ids = {
            entity_id
            for entity_id, entity in entities_by_id.items()
            if entity.get("page_id") == page_id
        }
        for track in timeline.get("tracks", []):
            target = track.get("target")
            if target not in entity_ids and target not in {"camera", "scene"}:
                raise ExperienceRecordError(f"timeline targets a missing entity: {target}")


def _validate_state_matrices(
    root: Path,
    design: Mapping[str, Any],
    pages: Mapping[str, Any],
    entities: list[Mapping[str, Any]],
    timelines: list[Mapping[str, Any]],
    complex_pages: Mapping[str, Mapping[str, Any]],
    *,
    require: bool = False,
) -> int:
    """Check that every dynamic entity state has an observable acceptance row."""

    references = design.get("state_matrices", [])
    if references is None:
        references = []
    if not isinstance(references, list):
        raise ExperienceRecordError("design version state_matrices must be an array")
    if complex_pages and require and not references:
        raise ExperienceRecordError("complex pages require a state matrix")
    if not references:
        return 0

    records: list[Mapping[str, Any]] = []
    for reference in references:
        if not isinstance(reference, Mapping):
            raise ExperienceRecordError("state matrix reference is invalid")
        value = _read_artifact(root, reference, "state-matrix.schema.json")
        if value.get("project_id") != pages.get("project_id") or value.get("revision") != pages.get("revision"):
            raise ExperienceRecordError("state matrix is not bound to the current project")
        records.extend(item for item in value.get("matrices", []) if isinstance(item, Mapping))

    entity_index = {
        str(entity.get("entity_id")): entity
        for entity in entities
        if isinstance(entity, Mapping) and isinstance(entity.get("entity_id"), str)
    }
    timeline_index = {
        str(timeline.get("timeline_id")): timeline
        for timeline in timelines
        if isinstance(timeline, Mapping) and isinstance(timeline.get("timeline_id"), str)
    }
    matrix_pages: set[str] = set()
    seen_matrix_ids: set[str] = set()
    covered: set[tuple[str, str]] = set()
    for matrix in records:
        matrix_id = matrix.get("matrix_id")
        page_id = matrix.get("page_id")
        if not isinstance(matrix_id, str) or not matrix_id or matrix_id in seen_matrix_ids:
            raise ExperienceRecordError("state matrix has an invalid or duplicate matrix_id")
        seen_matrix_ids.add(matrix_id)
        if page_id not in complex_pages:
            raise ExperienceRecordError(f"state matrix references a non-complex page: {page_id}")
        matrix_pages.add(str(page_id))
        entries = matrix.get("entries")
        if not isinstance(entries, list) or not entries:
            raise ExperienceRecordError(f"state matrix has no entries: {matrix_id}")
        for index, entry in enumerate(entries):
            location = f"state matrix {matrix_id} entries[{index}]"
            if not isinstance(entry, Mapping):
                raise ExperienceRecordError(f"{location} is invalid")
            entity_id = entry.get("entity_id")
            state_id = entry.get("state_id")
            entity = entity_index.get(entity_id)
            if entity is None or entity.get("page_id") != page_id:
                raise ExperienceRecordError(f"{location} references an unknown entity")
            states = [state for state in entity.get("states", []) if isinstance(state, Mapping)]
            state = next((item for item in states if item.get("state_id") == state_id), None)
            if state is None or entity.get("asset_type") not in _DYNAMIC_ASSET_TYPES:
                raise ExperienceRecordError(f"{location} references an unknown dynamic state")
            key = (str(entity_id), str(state_id))
            if key in covered:
                raise ExperienceRecordError(f"state matrix contains a duplicate entity state: {entity_id}/{state_id}")
            covered.add(key)
            for field in ("enter_when", "exit_when"):
                value = entry.get(field)
                if not isinstance(value, str) or not value.strip():
                    raise ExperienceRecordError(f"{location}.{field} is incomplete")
            observable = entry.get("observable")
            if not isinstance(observable, list) or not observable or any(
                not isinstance(item, str) or not item.strip() for item in observable
            ):
                raise ExperienceRecordError(f"{location}.observable is incomplete")
            acceptance_requirement_ids = entry.get("acceptance_requirement_ids")
            legacy_acceptance_ids = entry.get("acceptance_case_ids")
            if acceptance_requirement_ids is not None and legacy_acceptance_ids is not None:
                raise ExperienceRecordError(f"{location} must use one acceptance id field")
            acceptance_ids = (
                acceptance_requirement_ids
                if acceptance_requirement_ids is not None
                else legacy_acceptance_ids
            )
            if not isinstance(acceptance_ids, list) or not acceptance_ids or any(
                not isinstance(item, str) or not item.strip() for item in acceptance_ids
            ):
                raise ExperienceRecordError(f"{location}.acceptance_requirement_ids is incomplete")
            stable_requirement = f"entity-state:{entity_id}:{state_id}"
            if stable_requirement not in acceptance_ids:
                raise ExperienceRecordError(
                    f"{location}.acceptance_requirement_ids must include {stable_requirement}"
                )
            if entry.get("enter_when") != state.get("enter_when") or entry.get("exit_when") != state.get("exit_when"):
                raise ExperienceRecordError(f"{location} conditions do not match the entity state")
            timeline_ids = entry.get("timeline_ids", [])
            if not isinstance(timeline_ids, list) or any(
                timeline_id not in timeline_index or timeline_index[timeline_id].get("page_id") != page_id
                for timeline_id in timeline_ids
            ):
                raise ExperienceRecordError(f"{location}.timeline_ids are invalid")

    expected: set[tuple[str, str]] = {
        (str(entity.get("entity_id")), str(state.get("state_id")))
        for entity in entities
        if isinstance(entity, Mapping)
        and entity.get("page_id") in complex_pages
        and entity.get("asset_type") in _DYNAMIC_ASSET_TYPES
        for state in entity.get("states", [])
        if isinstance(state, Mapping)
    }
    if require:
        missing = sorted(expected - covered)
        extra = sorted(covered - expected)
        if missing or extra:
            details: list[str] = []
            if missing:
                details.append("missing " + ", ".join(f"{entity}/{state}" for entity, state in missing))
            if extra:
                details.append("extra " + ", ".join(f"{entity}/{state}" for entity, state in extra))
            raise ExperienceRecordError("state matrix coverage is incomplete: " + "; ".join(details))
        missing_pages = sorted(set(complex_pages) - matrix_pages)
        if missing_pages:
            raise ExperienceRecordError("state matrix is missing pages: " + ", ".join(missing_pages))
    return len(records)


def _validate_design_index(
    design: Mapping[str, Any],
    pages: Mapping[str, Any],
    entities: list[Mapping[str, Any]],
    timelines: list[Mapping[str, Any]],
    measurements: list[Mapping[str, Any]],
    *,
    require: bool = False,
) -> None:
    index = design.get("design_index")
    if index is None:
        if require and _complex_pages(pages):
            raise ExperienceRecordError("complex pages require design_index coverage")
        return
    if not isinstance(index, Mapping):
        raise ExperienceRecordError("design_index is invalid")
    required_fields = (
        "page_ids",
        "reference_image_ids",
        "interaction_requirement_ids",
        "entity_ids",
        "state_ids",
        "timeline_ids",
        "measurement_ids",
    )
    for field in required_fields:
        if not isinstance(index.get(field), list) or any(not isinstance(item, str) or not item.strip() for item in index[field]):
            raise ExperienceRecordError(f"design_index.{field} is invalid")
    expected_pages = {
        str(page.get("id"))
        for page in pages.get("pages", [])
        if isinstance(page, Mapping) and page.get("required") is True
    }
    requirements = collect_requirements(pages)
    expected_interactions = {
        str(requirement_id)
        for requirement_id, metadata in requirements.items()
        if isinstance(metadata, Mapping) and metadata.get("type") in {"interaction", "keyboard"}
    }
    expected_entities = {str(item.get("entity_id")) for item in entities if isinstance(item, Mapping)}
    expected_states = {
        f"{entity.get('entity_id')}/{state.get('state_id')}"
        for entity in entities
        if isinstance(entity, Mapping)
        for state in entity.get("states", [])
        if isinstance(state, Mapping)
    }
    expected_timelines = {str(item.get("timeline_id")) for item in timelines if isinstance(item, Mapping)}
    expected_measurements = {str(item.get("measurement_id")) for item in measurements if isinstance(item, Mapping)}
    expected_reference_images = {
        str(reference.get("id"))
        for reference in design.get("prototypes", [])
        if isinstance(reference, Mapping) and isinstance(reference.get("id"), str)
    }
    expected = {
        "page_ids": expected_pages,
        "reference_image_ids": expected_reference_images,
        "interaction_requirement_ids": expected_interactions,
        "entity_ids": expected_entities,
        "state_ids": expected_states,
        "timeline_ids": expected_timelines,
        "measurement_ids": expected_measurements,
    }
    for field, values in expected.items():
        actual = set(index[field])
        if actual != values:
            missing = sorted(values - actual)
            extra = sorted(actual - values)
            details: list[str] = []
            if missing:
                details.append("missing " + ", ".join(missing))
            if extra:
                details.append("extra " + ", ".join(extra))
            raise ExperienceRecordError(f"design_index.{field} does not cover current records: " + "; ".join(details))


def validate_design_artifacts(
    root: Path,
    design: Mapping[str, Any],
    pages: Mapping[str, Any],
    *,
    assets: Mapping[str, Any] | None = None,
    require_production_measurements: bool = False,
    require_runtime_models: bool = False,
    require_state_matrix: bool = False,
    require_renderer_dependencies: bool = False,
) -> dict[str, Any]:
    """Validate structured design records and require them for complex pages."""

    complex_pages = _complex_pages(pages)
    loaded: dict[str, list[Mapping[str, Any]]] = {}
    for field, (schema, collection) in _ARTIFACTS.items():
        references = design.get(field, [])
        if references is None:
            references = []
        if not isinstance(references, list):
            raise ExperienceRecordError(f"design version {field} must be an array")
        if complex_pages and not references:
            raise ExperienceRecordError(f"complex pages require design version {field}")
        records: list[Mapping[str, Any]] = []
        for reference in references:
            if not isinstance(reference, Mapping):
                raise ExperienceRecordError(f"design version {field} contains an invalid reference")
            value = _read_artifact(root, reference, schema)
            if value.get("project_id") != pages.get("project_id") or value.get("revision") != pages.get("revision"):
                raise ExperienceRecordError(f"design version {field} is not bound to the current project")
            records.extend(item for item in value.get(collection, []) if isinstance(item, Mapping))
        loaded[field] = records
        if complex_pages:
            covered = _page_ids({collection: records}, collection)
            missing = sorted(page_id for page_id in complex_pages if page_id not in covered)
            if missing:
                raise ExperienceRecordError(f"design version {field} is missing pages: {', '.join(missing)}")

    if complex_pages:
        document = design.get("design_document")
        if not isinstance(document, Mapping):
            raise ExperienceRecordError("complex pages require design version design_document")
        document_path = _safe_path(root, document.get("path"))
        if sha256_file(document_path) != document.get("sha256"):
            raise ExperienceRecordError("design document checksum does not match")

    _validate_entity_details({"entities": loaded["entity_specs"]})
    scene_container = {"scenes": loaded["scene_specs"]}
    _validate_scene_details(
        scene_container,
        root=root,
        project_id=pages.get("project_id") if isinstance(pages.get("project_id"), str) else None,
        revision=pages.get("revision") if isinstance(pages.get("revision"), int) else None,
        assets=assets,
        entity_records=loaded["entity_specs"],
        timeline_records=loaded["timelines"],
        require_renderer_dependencies=require_renderer_dependencies,
    )
    _validate_timeline_details({"timelines": loaded["timelines"]})
    _validate_measurement_details(
        {"measurements": loaded["measurements"]},
        pages,
        loaded["entity_specs"],
        root,
        require_production_proof=require_production_measurements,
    )
    _validate_relationships(loaded, complex_pages)
    state_matrix_count = _validate_state_matrices(
        root,
        design,
        pages,
        loaded["entity_specs"],
        loaded["timelines"],
        complex_pages,
        require=require_state_matrix,
    )
    _validate_design_index(
        design,
        pages,
        loaded["entity_specs"],
        loaded["timelines"],
        loaded["measurements"],
        require=require_state_matrix or require_renderer_dependencies,
    )
    if complex_pages and assets is not None:
        _validate_asset_bindings(
            root,
            loaded,
            assets,
            require_runtime_models=require_runtime_models,
        )
        if any(
            isinstance(asset, Mapping) and _is_dynamic_asset(asset)
            for asset in assets.get("assets", [])
        ):
            _validate_scene_details(
                scene_container,
                require_performance_observation=True,
                root=root,
                project_id=pages.get("project_id") if isinstance(pages.get("project_id"), str) else None,
                revision=pages.get("revision") if isinstance(pages.get("revision"), int) else None,
                assets=assets,
                entity_records=loaded["entity_specs"],
                timeline_records=loaded["timelines"],
                require_renderer_dependencies=require_renderer_dependencies,
            )
    return {**{field: len(records) for field, records in loaded.items()}, "state_matrices": state_matrix_count}


__all__ = ["ExperienceRecordError", "validate_design_artifacts"]
