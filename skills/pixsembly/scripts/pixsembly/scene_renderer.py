"""Contracts and the bounded reference renderer for complex visual pages.

The reference implementation intentionally supports only declarative 2D image
entities. WebGL, models, Rive and mixed scenes require a separately supplied
renderer that implements the same lifecycle and evidence contract.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from .contracts import canonical_json, read_json, sha256_file, validate_document


class SceneRendererError(ValueError):
    """Raised when a complex page has no executable renderer contract."""


LIFECYCLE = ("prepare", "load", "ready", "state", "seek", "capture", "teardown")
METRICS = (
    "fps",
    "frame_ms",
    "draw_calls",
    "max_texture_size",
    "texture_memory_mb",
    "initial_ready_ms",
)
REFERENCE_ASSET_TYPES = {"static_image", "state_images", "sequence"}
REFERENCE_IMPLEMENTATION = "reference_canvas_2d"
REFERENCE_RENDERER_VERSION = "1.0.0"
EXTERNAL_RENDER_PROTOCOL_VERSION = "1.0"


def _safe_path(root: Path, value: Any, label: str) -> Path:
    if not isinstance(value, str) or not value or "\\" in value:
        raise SceneRendererError(f"{label} path is invalid")
    relative = Path(value)
    if relative.is_absolute() or "." in relative.parts or ".." in relative.parts:
        raise SceneRendererError(f"{label} path is unsafe: {value}")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise SceneRendererError(f"{label} path contains a symbolic link: {value}")
    if not current.is_file():
        raise SceneRendererError(f"{label} file is missing: {value}")
    return current


def _read_reference(root: Path, reference: Mapping[str, Any], label: str) -> Mapping[str, Any]:
    path = _safe_path(root, reference.get("path"), label)
    expected = reference.get("sha256")
    if not isinstance(expected, str) or sha256_file(path) != expected:
        raise SceneRendererError(f"{label} checksum does not match")
    try:
        value = read_json(path)
    except Exception as exc:
        raise SceneRendererError(f"{label} is not valid JSON") from exc
    if not isinstance(value, Mapping):
        raise SceneRendererError(f"{label} must be an object")
    return value


def _index(records: list[Mapping[str, Any]], field: str, label: str) -> dict[str, Mapping[str, Any]]:
    indexed: dict[str, Mapping[str, Any]] = {}
    for record in records:
        identifier = record.get(field)
        if not isinstance(identifier, str) or not identifier:
            raise SceneRendererError(f"{label} has no {field}")
        if identifier in indexed:
            raise SceneRendererError(f"{label} contains duplicate {field}: {identifier}")
        indexed[identifier] = record
    return indexed


def load_scene_records(root: Path, design: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
    """Load the current scene records after validating each recorded digest."""

    result: dict[str, list[Mapping[str, Any]]] = {
        "scene_specs": [],
        "entity_specs": [],
        "measurements": [],
        "timelines": [],
        "state_matrices": [],
    }
    schemas = {
        "scene_specs": ("scene.schema.json", "scenes"),
        "entity_specs": ("entity.schema.json", "entities"),
        "measurements": ("measurement.schema.json", "measurements"),
        "timelines": ("timeline.schema.json", "timelines"),
        "state_matrices": ("state-matrix.schema.json", "matrices"),
    }
    for field, (schema, collection) in schemas.items():
        references = design.get(field, [])
        if not isinstance(references, list):
            raise SceneRendererError(f"design.{field} must be an array")
        for reference in references:
            if not isinstance(reference, Mapping):
                raise SceneRendererError(f"design.{field} contains an invalid reference")
            value = _read_reference(root, reference, f"design.{field}")
            try:
                validate_document(value, schema)
            except Exception as exc:
                raise SceneRendererError(f"design.{field} record is invalid") from exc
            result[field].extend(item for item in value.get(collection, []) if isinstance(item, Mapping))
    return result


def _validate_renderer_contract(
    scene: Mapping[str, Any], *, require_external_protocol: bool = False,
    require_registration: bool = False,
) -> Mapping[str, Any]:
    renderer = scene.get("renderer")
    scene_id = scene.get("scene_id")
    if not isinstance(renderer, Mapping):
        raise SceneRendererError(f"scene renderer contract is missing: {scene_id}")
    if renderer.get("contract_version") != "1.0":
        raise SceneRendererError(f"scene renderer contract_version must be 1.0: {scene_id}")
    if not isinstance(renderer.get("renderer_id"), str) or not renderer["renderer_id"].strip():
        raise SceneRendererError(f"scene renderer renderer_id is missing: {scene_id}")
    implementation = renderer.get("implementation")
    if implementation not in {REFERENCE_IMPLEMENTATION, "external"}:
        raise SceneRendererError(f"scene renderer implementation is missing: {scene_id}")
    lifecycle = renderer.get("lifecycle")
    if lifecycle != list(LIFECYCLE):
        raise SceneRendererError(f"scene renderer lifecycle is incomplete: {scene_id}")
    if renderer.get("type") != scene.get("render_mode"):
        raise SceneRendererError(f"scene renderer type does not match render_mode: {scene_id}")
    if not isinstance(renderer.get("version"), str) or not renderer["version"].strip():
        raise SceneRendererError(f"scene renderer version is missing: {scene_id}")
    capabilities = renderer.get("capabilities")
    metrics = renderer.get("metrics")
    if not isinstance(capabilities, Mapping) or not isinstance(metrics, list) or metrics != list(METRICS):
        raise SceneRendererError(f"scene renderer capabilities or metrics are incomplete: {scene_id}")
    try:
        validate_document({"schema_version": "2.0", **dict(renderer)}, "scene-renderer.schema.json")
    except Exception as exc:
        raise SceneRendererError(f"scene renderer contract shape is invalid: {scene_id}") from exc
    if implementation == REFERENCE_IMPLEMENTATION:
        if scene.get("render_mode") != "canvas_2d":
            raise SceneRendererError(
                f"reference canvas renderer cannot render {scene.get('render_mode')}: {scene_id}"
            )
        if renderer.get("version") != REFERENCE_RENDERER_VERSION:
            raise SceneRendererError(
                f"reference canvas renderer version is unsupported: {renderer.get('version')}"
            )
        if renderer.get("runtime_sha256") is not None:
            digest = renderer.get("runtime_sha256")
            if not isinstance(digest, str) or not digest.startswith("sha256:"):
                raise SceneRendererError(f"scene renderer runtime checksum is invalid: {scene_id}")
    else:
        service_instance_id = renderer.get("service_instance_id")
        if require_external_protocol and (
            not isinstance(service_instance_id, str) or not service_instance_id.strip()
        ):
            raise SceneRendererError(f"external scene renderer has no service instance: {scene_id}")
        if require_registration:
            registration_id = renderer.get("registration_id")
            registration_sha256 = renderer.get("registration_sha256")
            if not isinstance(registration_id, str) or not registration_id:
                raise SceneRendererError(f"external scene renderer registration_id is missing: {scene_id}")
            if not isinstance(registration_sha256, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", registration_sha256) is None:
                raise SceneRendererError(f"external scene renderer registration checksum is missing: {scene_id}")
        entrypoint = renderer.get("entrypoint")
        digest = renderer.get("runtime_sha256")
        if not isinstance(entrypoint, str) or not entrypoint:
            raise SceneRendererError(f"external scene renderer has no entrypoint: {scene_id}")
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            raise SceneRendererError(f"external scene renderer has no runtime checksum: {scene_id}")
        if require_external_protocol:
            for field, expected in (
                ("protocol_version", EXTERNAL_RENDER_PROTOCOL_VERSION),
                ("request_schema", "scene-render-request.schema.json"),
                ("response_schema", "scene-render-response.schema.json"),
            ):
                if renderer.get(field) != expected:
                    raise SceneRendererError(f"external scene renderer has no valid {field}: {scene_id}")
            if renderer.get("transport") not in {"stdio_jsonl", "unix_socket", "local_service"}:
                raise SceneRendererError(f"external scene renderer has no valid transport: {scene_id}")
            if renderer.get("isolation") not in {"isolated_executor", "browser_context", "external_service"}:
                raise SceneRendererError(f"external scene renderer has no valid isolation: {scene_id}")
            browser_entrypoint = renderer.get("browser_entrypoint")
            browser_runtime_sha256 = renderer.get("browser_runtime_sha256")
            if require_registration and (not isinstance(browser_entrypoint, str) or not browser_entrypoint):
                raise SceneRendererError(f"external scene renderer has no browser entrypoint: {scene_id}")
            if require_registration and isinstance(browser_entrypoint, str):
                browser_path = Path(browser_entrypoint)
                if browser_path.is_absolute() or ".." in browser_path.parts or "\\" in browser_entrypoint:
                    raise SceneRendererError(f"external scene renderer browser entrypoint is unsafe: {scene_id}")
            if require_registration and (not isinstance(browser_runtime_sha256, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", browser_runtime_sha256) is None):
                raise SceneRendererError(f"external scene renderer has no browser runtime checksum: {scene_id}")
            image_digest = renderer.get("image_digest")
            if require_registration and (not isinstance(image_digest, str) or re.fullmatch(r"[^@\s]+@sha256:[0-9a-f]{64}", image_digest) is None):
                raise SceneRendererError(f"external scene renderer has no fixed image digest: {scene_id}")
            if not isinstance(renderer.get("timeout_ms"), int) or isinstance(renderer.get("timeout_ms"), bool) or renderer["timeout_ms"] <= 0:
                raise SceneRendererError(f"external scene renderer has no valid timeout_ms: {scene_id}")
            if renderer.get("cancellation") not in {"signal", "close_transport", "request_cancel"}:
                raise SceneRendererError(f"external scene renderer has no valid cancellation: {scene_id}")
    return renderer


def validate_renderer_contract(scene: Mapping[str, Any]) -> Mapping[str, Any]:
    """Validate the renderer portion of one scene record."""

    return _validate_renderer_contract(scene)


def validate_lifecycle_observation(value: Mapping[str, Any]) -> Mapping[str, Any]:
    """Validate one lifecycle observation independently of a browser run."""

    if not isinstance(value, Mapping):
        raise SceneRendererError("lifecycle observation must be an object")
    try:
        validate_document(dict(value), "scene-lifecycle-observation.schema.json")
    except Exception as exc:
        raise SceneRendererError("lifecycle observation is invalid") from exc
    return value


def _public_url(asset: Mapping[str, Any], key: str) -> str:
    public_path = asset.get("public_path")
    if isinstance(public_path, str) and public_path:
        value = public_path.replace("\\", "/")
        if value.startswith("public/"):
            value = value[7:]
        return "/" + value.lstrip("/")
    return "/assets/" + quote(key, safe="")


def _reference_url(reference: Any, key: str, index: int) -> str:
    """Resolve a checked-in source file to the public asset URL used by the reference renderer."""

    if isinstance(reference, Mapping):
        path = reference.get("public_path", reference.get("path"))
    else:
        path = reference
    if isinstance(path, str) and path:
        normalized = path.replace("\\", "/")
        if normalized.startswith("public/"):
            normalized = normalized[7:]
        if normalized.startswith("/"):
            return normalized
        return "/" + normalized.lstrip("/")
    return "/assets/" + quote(f"{key}/{index}", safe="")


def _asset_frames(asset: Mapping[str, Any], key: str) -> list[str]:
    source_files = asset.get("source_files")
    if isinstance(source_files, list) and source_files:
        return [_reference_url(reference, key, index) for index, reference in enumerate(source_files)]
    if isinstance(asset.get("public_path"), str) and asset.get("public_path"):
        return [_public_url(asset, key)]
    source_path = asset.get("source_path")
    if isinstance(source_path, str) and source_path:
        return [_reference_url(source_path, key, 0)]
    return [_public_url(asset, key)]


def _asset_version_sha256(asset: Mapping[str, Any]) -> str:
    """Derive a stable cache version from the asset's recorded source checksums."""

    checksums: list[str] = []
    source_files = asset.get("source_files")
    if isinstance(source_files, list):
        for reference in source_files:
            if isinstance(reference, Mapping) and isinstance(reference.get("sha256"), str):
                checksums.append(reference["sha256"])
    for field in ("sha256", "source_sha256", "content_sha256"):
        value = asset.get(field)
        if isinstance(value, str):
            checksums.append(value)
    if not checksums:
        return "sha256:" + hashlib.sha256(
            json.dumps(
                {"asset_key": asset.get("asset_key", asset.get("element_id")), "public_path": asset.get("public_path")},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
    return "sha256:" + hashlib.sha256(
        json.dumps(sorted(set(checksums)), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _asset_key_closure(assets: Mapping[str, Any], seeds: set[str]) -> set[str]:
    """Return asset keys reachable from the scene's declared entry points."""

    entries = assets.get("assets", [])
    if not isinstance(entries, list):
        raise SceneRendererError("asset registry assets must be an array")
    by_key = {
        str(asset.get("asset_key")): asset
        for asset in entries
        if isinstance(asset, Mapping)
        and isinstance(asset.get("asset_key"), str)
        and asset.get("asset_key")
    }
    result: set[str] = set()
    pending = list(sorted(seeds))
    while pending:
        key = pending.pop()
        if key in result:
            continue
        asset = by_key.get(key)
        if asset is None:
            # Keep the key in the result so a missing reference remains
            # visible to the runtime and can produce the declared fallback.
            result.add(key)
            continue
        result.add(key)
        fallback = asset.get("fallback_asset_key")
        if isinstance(fallback, str) and fallback and fallback not in result:
            pending.append(fallback)
        states = asset.get("states", [])
        if isinstance(states, list):
            for state in states:
                if isinstance(state, Mapping):
                    state_key = state.get("asset_key")
                    if isinstance(state_key, str) and state_key and state_key not in result:
                        pending.append(state_key)
    return result


def _asset_payload(assets: Mapping[str, Any], allowed_keys: set[str] | None = None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    entries = assets.get("assets", [])
    if not isinstance(entries, list):
        raise SceneRendererError("asset registry assets must be an array")
    for asset in entries:
        if not isinstance(asset, Mapping):
            continue
        key = asset.get("asset_key", asset.get("element_id"))
        if not isinstance(key, str) or not key:
            continue
        if allowed_keys is not None and key not in allowed_keys:
            continue
        implementation = asset.get("implementation", asset.get("asset_type"))
        if implementation in {"existing_image", "generated_opaque_image", "generated_transparent_image", "svg"}:
            frames = _asset_frames(asset, key)
            result[key] = {
                "key": key,
                "version_sha256": _asset_version_sha256(asset),
                "url": frames[0],
                "frames": frames,
                "frame_rate": asset.get("frame_rate", 0),
                "loop": asset.get("loop", False),
                "width": asset.get("width", 0),
                "height": asset.get("height", 0),
                "has_alpha": asset.get("has_alpha", implementation != "generated_opaque_image"),
            }
        elif implementation in {"state_images", "sequence"}:
            # The state entry itself is the drawable image.  The parent entry
            # remains in the map so a missing state can use the fallback path.
            result[key] = {
                "key": key,
                "version_sha256": _asset_version_sha256(asset),
                "url": _public_url(asset, key),
                "frames": _asset_frames(asset, key),
                "frame_rate": asset.get("frame_rate", 0),
                "loop": asset.get("loop", False),
                "states": asset.get("states", []),
            }
            states = asset.get("states", [])
            if isinstance(states, list):
                for state in states:
                    if not isinstance(state, Mapping):
                        continue
                    state_key = state.get("asset_key")
                    if not isinstance(state_key, str) or not state_key:
                        continue
                    frames = _asset_frames(state, state_key)
                    result[state_key] = {
                        "key": state_key,
                        "version_sha256": _asset_version_sha256(state),
                        "url": frames[0],
                        "frames": frames,
                        "frame_rate": state.get("frame_rate", asset.get("frame_rate", 0)),
                        "loop": state.get("loop", asset.get("loop", False)),
                        "width": state.get("width", asset.get("width", 0)),
                        "height": state.get("height", asset.get("height", 0)),
                        "has_alpha": True,
                    }
    return result


def _entity_payload(entity: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "entity_id": entity.get("entity_id"),
        "asset_type": entity.get("asset_type"),
        "asset_key": entity.get("asset_key"),
        "anchor": entity.get("anchor", {}),
        "visual_bounds": entity.get("visual_bounds", {}),
        "z_index": entity.get("z_index", 0),
        "states": entity.get("states", []),
        "initial_state_id": entity.get("initial_state_id"),
        "timeline_id": entity.get("timeline_id"),
        "parent_id": entity.get("parent_id"),
        "local_transform": entity.get("local_transform", {}),
        "world_transform": entity.get("world_transform", {}),
        "transform_order": entity.get("transform_order", []),
        "interaction_orientation": entity.get("interaction_orientation", "none"),
        "hit_area": entity.get("hit_area", {}),
        "collision": entity.get("collision"),
        "runtime": entity.get("runtime", {}),
    }


_RUNTIME_ONLY_SCENE_FIELDS = {
    "performance_observation",
    "runtime_observation",
    "receipt",
    "signature",
    "evidence",
    "evidence_path",
}


def _scene_input_projection(value: Any) -> Any:
    """Remove runtime observations before hashing or sending scene input."""

    if isinstance(value, Mapping):
        return {
            str(key): _scene_input_projection(item)
            for key, item in value.items()
            if key not in _RUNTIME_ONLY_SCENE_FIELDS
        }
    if isinstance(value, list):
        return [_scene_input_projection(item) for item in value]
    return value


def _validate_reference_scene(scene: Mapping[str, Any], entities: Mapping[str, Mapping[str, Any]]) -> None:
    """Reject composition features the flat reference renderer cannot apply."""

    if scene.get("lighting") or scene.get("post_processing"):
        raise SceneRendererError(
            f"reference canvas renderer does not support lighting or post-processing: {scene.get('scene_id')}"
        )
    for layer in scene.get("layers", []):
        if not isinstance(layer, Mapping):
            continue
        if layer.get("blend_mode") != "normal" or layer.get("mask_id") is not None or layer.get("clip_id") is not None:
            raise SceneRendererError(
                f"reference canvas renderer does not support layer composition: {scene.get('scene_id')}"
            )
        if layer.get("depth_test") is True:
            raise SceneRendererError(
                f"reference canvas renderer does not support depth testing: {scene.get('scene_id')}"
            )
    for entity_id, entity in entities.items():
        if entity.get("parent_id") is not None:
            raise SceneRendererError(
                f"reference canvas renderer does not support parent transforms: {entity_id}"
            )
        local = entity.get("local_transform")
        world = entity.get("world_transform")
        if isinstance(local, Mapping) and isinstance(world, Mapping) and local != world:
            raise SceneRendererError(
                f"reference canvas renderer does not support composed world transforms: {entity_id}"
            )
        for transform_name, transform in (("local", local), ("world", world)):
            if not isinstance(transform, Mapping):
                continue
            rotation = transform.get("rotation")
            scale = transform.get("scale")
            if rotation not in (None, [0, 0, 0]) or scale not in (None, [1, 1, 1]):
                raise SceneRendererError(
                    f"reference canvas renderer does not support {transform_name} rotation or scale: {entity_id}"
                )
        runtime = entity.get("runtime")
        if isinstance(runtime, Mapping) and runtime.get("blend_mode") not in {None, "normal"}:
            raise SceneRendererError(
                f"reference canvas renderer does not support entity blend mode: {entity_id}"
            )
        hit_area = entity.get("hit_area")
        if isinstance(hit_area, Mapping) and hit_area.get("enabled") is True and hit_area.get("coordinate_space") not in {"screen", "canvas"}:
            raise SceneRendererError(
                f"reference canvas renderer does not support non-screen hit areas: {entity_id}"
            )


def build_scene_payload(
    root: Path,
    pages: Mapping[str, Any],
    design: Mapping[str, Any],
    assets: Mapping[str, Any],
) -> dict[str, Any]:
    """Return executable scene data or fail closed for unsupported renderers."""

    complex_pages = {
        str(page.get("id")): page
        for page in pages.get("pages", [])
        if isinstance(page, Mapping)
        and page.get("required") is True
        and page.get("render_mode", "dom") in {"canvas_2d", "webgl_3d", "mixed"}
    }
    if not complex_pages:
        return {}
    records = load_scene_records(root, design)
    scenes = _index(records["scene_specs"], "scene_id", "scene records")
    entities = _index(records["entity_specs"], "entity_id", "entity records")
    timelines = _index(records["timelines"], "timeline_id", "timeline records")
    result: dict[str, Any] = {"schema_version": "1.0", "pages": {}}
    for page_id, page in complex_pages.items():
        page_scenes = [scene for scene in scenes.values() if scene.get("page_id") == page_id]
        if not page_scenes:
            raise SceneRendererError(f"complex page has no scene record: {page_id}")
        if len(page_scenes) != 1:
            raise SceneRendererError(f"complex page must have one executable scene: {page_id}")
        scene = page_scenes[0]
        renderer = _validate_renderer_contract(
            scene,
            require_external_protocol=True,
            require_registration=(root / ".pixsembly/project.json").is_file(),
        )
        is_external = renderer.get("implementation") == "external"
        if is_external:
            runtime_path = _safe_path(root, renderer.get("entrypoint"), f"scene {scene.get('scene_id')} renderer")
            if sha256_file(runtime_path) != renderer.get("runtime_sha256"):
                raise SceneRendererError(f"external scene renderer checksum does not match: {page_id}")
            if (root / ".pixsembly/project.json").is_file():
                browser_path = _safe_path(root, renderer.get("browser_entrypoint"), f"scene {scene.get('scene_id')} browser renderer")
                if sha256_file(browser_path) != renderer.get("browser_runtime_sha256"):
                    raise SceneRendererError(f"external scene browser renderer checksum does not match: {page_id}")
        if not is_external and scene.get("coordinate_system") != "screen":
            raise SceneRendererError(
                f"reference canvas renderer requires screen coordinates: {page_id}"
            )
        entity_records = {
            entity_id: entities[entity_id]
            for entity_id in scene.get("entity_ids", [])
            if entity_id in entities
        }
        if not is_external:
            _validate_reference_scene(scene, entity_records)
        entity_values = []
        for entity_id in scene.get("entity_ids", []):
            entity = entities.get(entity_id)
            if entity is None:
                raise SceneRendererError(f"scene references missing entity: {entity_id}")
            if not is_external and entity.get("asset_type") not in REFERENCE_ASSET_TYPES:
                raise SceneRendererError(
                    f"reference canvas renderer does not support entity type {entity.get('asset_type')}: {entity_id}"
                )
            entity_values.append(_entity_payload(entity))
        requested_timeline_ids = scene.get("timeline_ids", [])
        if not isinstance(requested_timeline_ids, list):
            raise SceneRendererError(f"scene timeline_ids must be an array: {page_id}")
        missing_timeline_ids = [
            timeline_id
            for timeline_id in requested_timeline_ids
            if not isinstance(timeline_id, str) or timeline_id not in timelines
        ]
        if missing_timeline_ids:
            raise SceneRendererError(
                f"scene references missing timeline: {', '.join(str(item) for item in missing_timeline_ids)}"
            )
        timeline_values = [timelines[timeline_id] for timeline_id in requested_timeline_ids]
        asset_seeds: set[str] = set()
        for entity in entity_records.values():
            for field in ("asset_key", "fallback_asset_key"):
                value = entity.get(field)
                if isinstance(value, str) and value:
                    asset_seeds.add(value)
            contract = entity.get("asset_contract")
            if isinstance(contract, Mapping):
                value = contract.get("fallback_asset_key")
                if isinstance(value, str) and value:
                    asset_seeds.add(value)
            for state in entity.get("states", []):
                if isinstance(state, Mapping):
                    value = state.get("asset_key")
                    if isinstance(value, str) and value:
                        asset_seeds.add(value)
        fallback = scene.get("fallback")
        if isinstance(fallback, Mapping):
            value = fallback.get("asset_key")
            if isinstance(value, str) and value:
                asset_seeds.add(value)
        asset_keys = _asset_key_closure(assets, asset_seeds)
        registry = _asset_payload(assets, asset_keys)
        if is_external:
            entries = assets.get("assets", []) if isinstance(assets, Mapping) else []
            registry = {
                str(item.get("asset_key")): dict(item)
                for item in entries
                if isinstance(item, Mapping)
                and isinstance(item.get("asset_key"), str)
                and item.get("asset_key") in asset_keys
            }
        scene_input = _scene_input_projection(scene)
        payload = {
            "scene": scene_input,
            "entities": entity_values,
            "timelines": timeline_values,
            "assets": registry,
            "page_id": page_id,
        }
        payload["scene_input_sha256"] = "sha256:" + hashlib.sha256(
            json.dumps(scene_input, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        payload["scene_payload_sha256"] = "sha256:" + hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        payload["renderer_payload_sha256"] = "sha256:" + hashlib.sha256(
            json.dumps(
                {
                    "renderer": scene.get("renderer", {}),
                    "scene_input_sha256": payload["scene_input_sha256"],
                    "scene_payload_sha256": payload["scene_payload_sha256"],
                    "asset_keys": sorted(registry),
                    "timeline_ids": [item.get("timeline_id") for item in timeline_values],
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        if is_external:
            payload["renderer_protocol"] = {
                "protocol_version": EXTERNAL_RENDER_PROTOCOL_VERSION,
                "request_schema": renderer["request_schema"],
                "response_schema": renderer["response_schema"],
                "transport": renderer["transport"],
                "timeout_ms": renderer["timeout_ms"],
                "cancellation": renderer["cancellation"],
                "isolation": renderer["isolation"],
            }
        result["pages"][page_id] = payload
    return result


def _capture_output_path(case_id: str, scene_id: str, sample_point: str, sequence: int) -> str:
    """Return a deterministic, project-independent capture path."""

    digest = hashlib.sha256(
        canonical_json(
            {
                "case_id": case_id,
                "scene_id": scene_id,
                "sample_point": sample_point,
                "sequence": sequence,
            }
        )
    ).hexdigest()[:24]
    return f"captures/{digest}.png"


def _performance_request(performance: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Normalize the external renderer's fixed performance sampling contract."""

    if performance is None:
        return None
    if not isinstance(performance, Mapping) or performance.get("required") is not True:
        raise SceneRendererError("external renderer performance contract is invalid")
    normalized: dict[str, Any] = {"required": True}
    for field, minimum in (
        ("warmup_ms", 500),
        ("sample_window_ms", 1000),
        ("metric_sample_window_ms", 1000),
        ("min_sample_count", 30),
    ):
        value = performance.get(field)
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
            or value < minimum
        ):
            raise SceneRendererError(f"external renderer performance {field} is invalid")
        if field == "min_sample_count" and (not isinstance(value, int) or isinstance(value, bool)):
            raise SceneRendererError("external renderer performance min_sample_count must be an integer")
        normalized[field] = int(value) if field == "min_sample_count" else float(value)
    if performance.get("frame_statistic") != "p95":
        raise SceneRendererError("external renderer performance frame_statistic must be p95")
    normalized["frame_statistic"] = "p95"
    budget = performance.get("budget")
    if not isinstance(budget, Mapping) or any(
        field not in budget
        for field in (
            "target_fps",
            "max_draw_calls",
            "max_texture_size",
            "max_frame_ms",
            "max_texture_memory_mb",
            "initial_ready_ms",
        )
    ):
        raise SceneRendererError("external renderer performance budget is missing")
    normalized["budget"] = dict(budget)
    return normalized


def _validate_external_performance(
    performance: Any,
    request_performance: Mapping[str, Any],
    receipt: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Validate renderer-owned sampling evidence before it enters delivery."""

    if not isinstance(performance, Mapping):
        raise SceneRendererError("external renderer response has no performance sampling")
    for field in ("warmup_ms", "sample_window_ms", "metric_sample_window_ms"):
        value = performance.get(field)
        minimum = float(request_performance[field])
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
            or float(value) < minimum
        ):
            raise SceneRendererError(f"external renderer performance {field} is invalid")
    sample_count = performance.get("sample_count")
    minimum_count = int(request_performance["min_sample_count"])
    samples = performance.get("frame_samples_ms")
    if (
        not isinstance(sample_count, int)
        or isinstance(sample_count, bool)
        or sample_count < minimum_count
        or not isinstance(samples, list)
        or len(samples) != sample_count
        or any(
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
            or float(value) <= 0
            for value in samples
        )
    ):
        raise SceneRendererError("external renderer performance frame samples are invalid")
    if performance.get("frame_statistic") != "p95":
        raise SceneRendererError("external renderer performance frame_statistic is invalid")
    sampled_at_ms = performance.get("sampled_at_ms")
    if (
        not isinstance(sampled_at_ms, (int, float))
        or isinstance(sampled_at_ms, bool)
        or not math.isfinite(float(sampled_at_ms))
        or float(sampled_at_ms) < 0
    ):
        raise SceneRendererError("external renderer performance has no sampling timestamp")
    renderer_id = receipt.get("renderer_id")
    source = performance.get("measurement_source")
    if (
        receipt.get("contract_version") != "1.0"
        or not isinstance(receipt.get("renderer_version"), str)
        or not isinstance(renderer_id, str)
        or source != f"scene-renderer/{renderer_id}"
    ):
        raise SceneRendererError("external renderer performance measurement source is invalid")
    metrics = receipt.get("metrics")
    if not isinstance(metrics, Mapping):
        raise SceneRendererError("external renderer performance has no renderer metrics")
    ordered = sorted(float(value) for value in samples)
    p95_index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    if not math.isclose(float(metrics.get("frame_ms", -1)), ordered[p95_index], rel_tol=1e-6, abs_tol=1e-6):
        raise SceneRendererError("external renderer performance frame_ms is not the declared P95")
    return performance


def build_external_renderer_request(
    payload: Mapping[str, Any],
    *,
    project_id: str,
    revision: int,
    execution_id: str,
    run_id: str,
    case_id: str,
    timeout_ms: int | None = None,
    network_mode: str = "offline",
    network_instance_id: str | None = None,
    allowed_origins: list[str] | None = None,
    sample_points: list[Mapping[str, Any]] | None = None,
    scene_steps: list[Mapping[str, Any]] | None = None,
    failure: Mapping[str, Any] | None = None,
    performance: Mapping[str, Any] | None = None,
    input_binding: Mapping[str, Any] | None = None,
    attempt: int = 1,
    previous_run_id: str | None = None,
) -> dict[str, Any]:
    """Build the versioned request handed to a trusted external renderer."""

    scene = payload.get("scene") if isinstance(payload.get("scene"), Mapping) else {}
    renderer = scene.get("renderer") if isinstance(scene.get("renderer"), Mapping) else {}
    if renderer.get("implementation") != "external":
        raise SceneRendererError("external renderer request requires an external scene renderer")
    _validate_renderer_contract(
        scene,
        require_external_protocol=True,
        require_registration=(isinstance(input_binding, Mapping) and "renderer_registration_sha256" in input_binding),
    )
    if not all(isinstance(value, str) and value for value in (project_id, execution_id, run_id, case_id, scene.get("scene_id"))):
        raise SceneRendererError("external renderer request has incomplete binding")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise SceneRendererError("external renderer request revision is invalid")
    for field in ("scene_input_sha256", "scene_payload_sha256", "renderer_payload_sha256"):
        value = payload.get(field)
        if (
            not isinstance(value, str)
            or not value.startswith("sha256:")
            or len(value) != 71
            or any(char not in "0123456789abcdef" for char in value[7:])
        ):
            raise SceneRendererError(f"external renderer request {field} is missing or invalid")
    dependencies = [
        {
            "path": renderer.get("entrypoint"),
            "sha256": renderer.get("runtime_sha256"),
            "role": "entrypoint",
        },
        *[
            dict(item)
            for item in renderer.get("runtime_dependencies", [])
            if isinstance(item, Mapping)
        ],
    ]
    if isinstance(renderer.get("browser_entrypoint"), str) and isinstance(renderer.get("browser_runtime_sha256"), str):
        if not any(item.get("path") == renderer.get("browser_entrypoint") for item in dependencies):
            dependencies.append({
                "path": renderer.get("browser_entrypoint"),
                "sha256": renderer.get("browser_runtime_sha256"),
                "role": "module",
            })
    timeline_samples = sample_points or []
    normalized_scene_steps: list[dict[str, Any]] = []
    for step in scene_steps or []:
        if not isinstance(step, Mapping):
            raise SceneRendererError("external renderer scene step is invalid")
        action = step.get("action")
        if action not in {
            "scene_transition",
            "scene_assert_state",
            "scene_timeline_trigger",
            "scene_timeline_mode",
            "scene_assert_timeline",
            "scene_seek",
        }:
            continue
        normalized_scene_steps.append(dict(step))
    performance_input = _performance_request(performance)
    failure_input: dict[str, Any] | None = None
    failure_action: dict[str, Any] | None = None
    if failure is not None:
        if not isinstance(failure, Mapping):
            raise SceneRendererError("external renderer failure contract is invalid")
        failure_kind = failure.get("kind", failure.get("failure_path"))
        if not isinstance(failure_kind, str) or failure_kind not in {
            "resource_failure",
            "webgl_unavailable",
            "context_loss",
            "page_hidden",
            "route_leave",
            "release",
        }:
            raise SceneRendererError("external renderer failure kind is unsupported")
        parameters = failure.get("parameters", {})
        if not isinstance(parameters, Mapping):
            raise SceneRendererError("external renderer failure parameters are invalid")
        expected_state = failure.get("expected_state")
        if not isinstance(expected_state, str) or not expected_state:
            raise SceneRendererError("external renderer failure expected state is missing")
        failure_input = {
            "kind": failure_kind,
            "parameters": dict(parameters),
            "expected_state": expected_state,
        }
        if failure_kind in {"resource_failure", "webgl_unavailable"}:
            failure_action = {
                "action": "inject_failure",
                "parameters": {
                    "protocol_version": "1.0",
                    "type": failure_kind,
                    "parameters": dict(parameters),
                },
            }
        else:
            failure_action = {
                "action": "lifecycle",
                "parameters": {
                    "event": failure_kind,
                    "parameters": dict(parameters),
                },
            }
    actions: list[dict[str, Any]] = []
    allowed_files: list[dict[str, str]] = []
    seen_sample_points: set[str] = set()
    sequence = 0
    actions.append({"sequence": sequence, "action": "prepare"})
    sequence += 1
    if failure_action is not None and failure_action["action"] == "inject_failure":
        actions.append({"sequence": sequence, **failure_action})
        sequence += 1
    for action in ("load", "ready", "state"):
        actions.append({"sequence": sequence, "action": action})
        sequence += 1
    requested_samples = {
        str(sample.get("sample_point")): sample
        for sample in timeline_samples
        if isinstance(sample, Mapping) and isinstance(sample.get("sample_point"), str)
    }

    def append_scene_step(step: Mapping[str, Any]) -> None:
        nonlocal sequence
        source_action = step.get("action")
        if source_action == "scene_seek":
            sample_point = step.get("sample_point")
            if not isinstance(sample_point, str) or not sample_point.strip():
                raise SceneRendererError("external renderer sample point is invalid")
            if sample_point in seen_sample_points:
                raise SceneRendererError(f"external renderer sample point is duplicated: {sample_point}")
            seen_sample_points.add(sample_point)
            sample = requested_samples.get(sample_point, step)
            capture_path = _capture_output_path(case_id, scene["scene_id"], sample_point, sequence)
            allowed_files.append({
                "path": capture_path,
                "role": "capture",
                "sha256_mode": "generated",
            })
            parameters = {
                str(key): value for key, value in step.items() if key != "action"
            }
            actions.append({
                "sequence": sequence,
                "action": "seek",
                "at_ms": sample.get("at_ms", 0),
                "sample_point": sample_point,
                "parameters": parameters,
            })
            sequence += 1
            actions.append({
                "sequence": sequence,
                "action": "capture",
                "sample_point": sample_point,
                "parameters": {
                    "output_path": capture_path,
                    "source_action": "scene_seek",
                    **parameters,
                },
            })
            sequence += 1
            return
        action_map = {
            "scene_transition": "scene_transition",
            "scene_assert_state": "scene_assert_state",
            "scene_timeline_trigger": "scene_timeline_trigger",
            "scene_timeline_mode": "scene_timeline_mode",
            "scene_assert_timeline": "scene_assert_timeline",
        }
        mapped_action = action_map.get(str(source_action))
        if mapped_action is None:
            return
        parameters = {str(key): value for key, value in step.items() if key != "action"}
        actions.append({"sequence": sequence, "action": mapped_action, "parameters": parameters})
        sequence += 1

    if normalized_scene_steps:
        for step in normalized_scene_steps:
            append_scene_step(step)
    else:
        for sample in timeline_samples:
            if isinstance(sample, Mapping):
                append_scene_step({"action": "scene_seek", **dict(sample)})
    if failure_action is not None and failure_action["action"] == "lifecycle":
        actions.append({"sequence": sequence, **failure_action})
        sequence += 1
    actions.extend(
        {"sequence": sequence + index, "action": action}
        for index, action in enumerate(("teardown",))
    )
    target_summary_sha256 = target_action_summary_sha256(
        normalized_scene_steps,
        timeline_samples,
        failure_input,
    )
    if input_binding is not None and not isinstance(input_binding, Mapping):
        raise SceneRendererError("external renderer input binding is invalid")
    raw_binding_input = dict(input_binding) if isinstance(input_binding, Mapping) else {}
    binding_input = {
        field: raw_binding_input[field]
        for field in (
            "criteria_sha256",
            "complex_input_sha256",
            "scene_input_sha256",
            "scene_payload_sha256",
            "renderer_payload_sha256",
            "frontend_artifact_sha256",
            "frontend_artifact_manifest_sha256",
            "renderer_registration_sha256",
            "frontend_artifact",
            "frontend_artifact_manifest",
            "environment",
        )
        if field in raw_binding_input
    }
    if input_binding is not None:
        for field in (
            "criteria_sha256",
            "complex_input_sha256",
            "scene_input_sha256",
            "scene_payload_sha256",
            "renderer_payload_sha256",
            "frontend_artifact_sha256",
            "frontend_artifact_manifest_sha256",
            "renderer_registration_sha256",
            "frontend_artifact",
            "frontend_artifact_manifest",
            "environment",
        ):
            if field in binding_input:
                continue
            if field in {"scene_input_sha256", "scene_payload_sha256", "renderer_payload_sha256"}:
                binding_input[field] = payload.get(field)
        binding_input["run_input_binding_sha256"] = "sha256:" + hashlib.sha256(
            canonical_json(binding_input)
        ).hexdigest()
    request = {
        "schema_version": "1.0",
        "protocol_version": EXTERNAL_RENDER_PROTOCOL_VERSION,
        "request_id": "scene-request-" + hashlib.sha256(canonical_json({"scene": scene.get("scene_id"), "run": run_id, "case": case_id})).hexdigest()[:20],
        "project_id": project_id,
        "revision": revision,
        "execution_id": execution_id,
        "run_id": run_id,
        "attempt": attempt,
        "case_id": case_id,
        "scene_id": scene["scene_id"],
        "renderer": {
            "renderer_id": renderer.get("renderer_id"),
            "version": renderer.get("version"),
            "service_instance_id": renderer.get("service_instance_id"),
            **({"registration_id": renderer.get("registration_id")} if renderer.get("registration_id") else {}),
            **({"registration_sha256": renderer.get("registration_sha256")} if renderer.get("registration_sha256") else {}),
            "entrypoint": renderer.get("entrypoint"),
            "runtime_sha256": renderer.get("runtime_sha256"),
            **({"browser_entrypoint": renderer.get("browser_entrypoint")} if renderer.get("browser_entrypoint") else {}),
            **({"browser_runtime_sha256": renderer.get("browser_runtime_sha256")} if renderer.get("browser_runtime_sha256") else {}),
            **({"image_digest": renderer.get("image_digest")} if renderer.get("image_digest") else {}),
            "runtime_dependencies": dependencies,
        },
        "input": {
            "scene": scene,
            "entities": payload.get("entities", []),
            "timelines": payload.get("timelines", []),
            "assets": payload.get("assets", {}),
            "page_id": payload.get("page_id"),
            "scene_input_sha256": payload.get("scene_input_sha256"),
            "scene_payload_sha256": payload.get("scene_payload_sha256"),
            "renderer_payload_sha256": payload.get("renderer_payload_sha256"),
            "target_summary_sha256": target_summary_sha256,
            **binding_input,
            "scene_steps": normalized_scene_steps,
            **({"failure": failure_input} if failure_input is not None else {}),
            **({"performance": performance_input} if performance_input is not None else {}),
        },
        "actions": actions,
        "output_contract": {"allowed_files": allowed_files, "require_signature": True},
        "timeout_ms": timeout_ms if isinstance(timeout_ms, int) and timeout_ms > 0 else renderer.get("timeout_ms"),
        "cancellation": {"mode": renderer.get("cancellation"), "grace_ms": 1000},
        "network_policy": {
            "mode": network_mode,
            "policy_receipt_required": network_mode != "offline",
            **({"network_instance_id": network_instance_id} if network_instance_id else {}),
            **({"allowed_origins": _normalize_allowed_origins(allowed_origins)} if allowed_origins is not None else {}),
        },
    }
    if previous_run_id is not None:
        request["previous_run_id"] = previous_run_id
    try:
        validate_document(request, "scene-render-request.schema.json")
    except Exception as exc:
        raise SceneRendererError("external renderer request is invalid") from exc
    return request


_TARGET_ACTIONS = {
    "scene_transition",
    "scene_assert_state",
    "scene_timeline_trigger",
    "scene_timeline_mode",
    "scene_assert_timeline",
}


def _normalize_allowed_origins(values: list[str] | None) -> list[str]:
    """Normalize the trusted page origins recorded in a scene request."""

    if values is None:
        return []
    if not isinstance(values, list):
        raise SceneRendererError("external renderer allowed origins are invalid")
    result: set[str] = set()
    for value in values:
        if not isinstance(value, str) or not value:
            raise SceneRendererError("external renderer allowed origin is invalid")
        parsed = urlsplit(value)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise SceneRendererError("external renderer allowed origin is invalid")
        result.add(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
    return sorted(result)


def target_action_summary_sha256(
    scene_steps: list[Mapping[str, Any]] | None,
    sample_points: list[Mapping[str, Any]] | None,
    failure: Mapping[str, Any] | None = None,
) -> str:
    """Hash the target state, timeline and failure instructions for a case."""

    normalized_steps = [
        {
            str(key): value
            for key, value in dict(step).items()
            if key != "action"
        }
        | {"action": step.get("action")}
        for step in (scene_steps or [])
        if isinstance(step, Mapping)
    ]
    normalized_samples = [
        dict(sample)
        for sample in (sample_points or [])
        if isinstance(sample, Mapping)
    ]
    payload = {
        "scene_steps": normalized_steps,
        "sample_points": normalized_samples,
        "failure": dict(failure) if isinstance(failure, Mapping) else None,
    }
    return "sha256:" + hashlib.sha256(canonical_json(payload)).hexdigest()


def _validate_requested_action_order(actions: list[Mapping[str, Any]], *, strict: bool = False) -> None:
    """Check lifecycle meaning, not only contiguous sequence numbers."""

    names = [str(item.get("action")) for item in actions]
    if not names or names[0] != "prepare":
        raise SceneRendererError("external renderer lifecycle must start with prepare")
    if names[-1] != "teardown":
        raise SceneRendererError("external renderer lifecycle must end with teardown")
    positions = {name: index for index, name in enumerate(names) if name in {"prepare", "load", "ready", "state", "teardown"}}
    required_order = ("prepare", "load", "ready", "state", "teardown")
    previous = -1
    for name in required_order:
        if name in positions:
            if positions[name] <= previous:
                raise SceneRendererError(f"external renderer lifecycle order is invalid: {name}")
            previous = positions[name]
    seek_indexes: dict[str, int] = {}
    ready_index = positions.get("ready", -1)
    for index, item in enumerate(actions):
        if item.get("action") == "seek":
            sample = str(item.get("sample_point", ""))
            seek_indexes[sample] = index
            if strict and index <= ready_index:
                raise SceneRendererError("external renderer seek must occur after ready")
        if item.get("action") == "capture":
            parameters = item.get("parameters")
            if not isinstance(parameters, Mapping) or not isinstance(parameters.get("output_path"), str):
                raise SceneRendererError("external renderer capture has no output path")
            if strict:
                sample = str(item.get("sample_point", ""))
                if sample not in seek_indexes:
                    raise SceneRendererError("external renderer capture must follow its declared seek sample")


def _validate_action_observation(
    observation: Any, requested_action: Mapping[str, Any]
) -> Mapping[str, Any]:
    """Require a stable resource snapshot for every completed renderer action."""

    if not isinstance(observation, Mapping):
        raise SceneRendererError("external renderer response action observation is missing")
    try:
        validate_lifecycle_observation(observation)
    except SceneRendererError as exc:
        raise SceneRendererError("external renderer response lifecycle observation is invalid") from exc
    def complete_snapshot(snapshot: Any) -> bool:
        if not isinstance(snapshot, Mapping):
            return False
        count_values: list[Any] = []
        resource_counts = snapshot.get("resource_counts")
        if not isinstance(resource_counts, Mapping):
            return False
        count_values.extend(resource_counts.get(name) for name in ("images", "fonts", "buffers", "canvases"))
        count_values.extend([snapshot.get("listeners"), snapshot.get("timers")])
        textures = snapshot.get("textures")
        if not isinstance(textures, Mapping):
            return False
        count_values.extend([textures.get("count"), textures.get("memory_mb")])
        return all(isinstance(value, Mapping) and value.get("complete") is True for value in count_values)

    if any(not complete_snapshot(observation.get(field)) for field in ("before", "after", "stable")):
        raise SceneRendererError("external renderer lifecycle observation is incomplete")
    expected_events = {str(requested_action.get("action"))}
    parameters = requested_action.get("parameters")
    if isinstance(parameters, Mapping):
        for field in ("event", "type"):
            value = parameters.get(field)
            if isinstance(value, str) and value:
                expected_events.add(value)
    if observation.get("event") not in expected_events:
        raise SceneRendererError(
            f"external renderer response lifecycle event does not match: {requested_action.get('sequence')}"
        )
    if requested_action.get("action") in _TARGET_ACTIONS:
        details = observation.get("details")
        if not isinstance(parameters, Mapping) or not isinstance(details, Mapping):
            raise SceneRendererError(
                f"external renderer response target action has no structured details: {requested_action.get('sequence')}"
            )
        for field in (
            "scene_id",
            "entity_id",
            "timeline_id",
            "event",
            "expected_state",
            "mode",
            "sample_point",
            "at_ms",
        ):
            if field in parameters and details.get(field) != parameters.get(field):
                raise SceneRendererError(
                    f"external renderer response target detail does not match {field}: {requested_action.get('sequence')}"
                )
        expected_state = parameters.get("expected_state") if isinstance(parameters, Mapping) else None
        if isinstance(expected_state, str) and requested_action.get("action") in {"scene_assert_state", "scene_transition"}:
            observed_state = details.get("observed_state", details.get("state"))
            if observed_state != expected_state:
                raise SceneRendererError(
                    f"external renderer response did not observe target state: {requested_action.get('sequence')}"
                )
        expected_value = parameters.get("expected_value") if isinstance(parameters, Mapping) else None
        if expected_value is not None and requested_action.get("action") == "scene_assert_timeline":
            observed_timeline = details.get("observed_timeline", details.get("timeline"))
            observed_value = observed_timeline.get("value") if isinstance(observed_timeline, Mapping) else observed_timeline
            if observed_value != expected_value:
                raise SceneRendererError(
                    f"external renderer response did not observe target timeline value: {requested_action.get('sequence')}"
                )
    return observation


def validate_external_renderer_response(
    response: Mapping[str, Any], request: Mapping[str, Any], *, require_signed_receipt: bool = False,
    require_output_metadata: bool = False,
) -> Mapping[str, Any]:
    """Validate one external-renderer response and its request binding."""

    if not isinstance(request, Mapping) or not isinstance(response, Mapping):
        raise SceneRendererError("external renderer request or response is invalid")
    try:
        validate_document(dict(request), "scene-render-request.schema.json")
        validate_document(dict(response), "scene-render-response.schema.json")
    except Exception as exc:
        raise SceneRendererError("external renderer request or response is invalid") from exc
    if response.get("request_id") != request.get("request_id"):
        raise SceneRendererError("external renderer response is bound to another request")
    request_input = request.get("input") if isinstance(request.get("input"), Mapping) else {}
    declared_target_summary = request_input.get("target_summary_sha256") if isinstance(request_input, Mapping) else None
    if isinstance(declared_target_summary, str):
        scene_steps = request_input.get("scene_steps") if isinstance(request_input.get("scene_steps"), list) else []
        samples = [
            {"sample_point": item.get("sample_point"), "at_ms": item.get("at_ms", 0)}
            for item in request.get("actions", [])
            if isinstance(item, Mapping) and item.get("action") == "seek" and isinstance(item.get("sample_point"), str)
        ]
        expected_target_summary = target_action_summary_sha256(
            [item for item in scene_steps if isinstance(item, Mapping)],
            samples,
            request_input.get("failure") if isinstance(request_input.get("failure"), Mapping) else None,
        )
        if declared_target_summary != expected_target_summary:
            raise SceneRendererError("external renderer target action summary is invalid")
    actions = response.get("actions")
    if not isinstance(actions, list) or len({item.get("sequence") for item in actions if isinstance(item, Mapping)}) != len(actions):
        raise SceneRendererError("external renderer response has duplicate action observations")
    requested_by_sequence = {
        item.get("sequence"): item
        for item in request.get("actions", [])
        if isinstance(item, Mapping)
    }
    requested_actions = request.get("actions")
    if (
        not isinstance(requested_actions, list)
        or len(requested_by_sequence) != len(requested_actions)
        or sorted(requested_by_sequence) != list(range(len(requested_actions)))
    ):
        raise SceneRendererError("external renderer request actions are not a contiguous sequence")
    _validate_requested_action_order(
        [item for item in requested_actions if isinstance(item, Mapping)],
        strict=isinstance(request_input.get("target_summary_sha256"), str),
    )
    observed_by_sequence = {
        item.get("sequence"): item
        for item in actions
        if isinstance(item, Mapping)
    }
    observed = set(observed_by_sequence)
    if [item.get("sequence") for item in actions if isinstance(item, Mapping)] != sorted(observed):
        raise SceneRendererError("external renderer response actions are not ordered")
    requested = set(requested_by_sequence)
    if any(
        sequence not in requested_by_sequence
        or observed_by_sequence[sequence].get("action") != requested_by_sequence[sequence].get("action")
        for sequence in observed
    ):
        raise SceneRendererError("external renderer response action does not match the request")
    for sequence in observed:
        requested_action = requested_by_sequence[sequence]
        observed_action = observed_by_sequence[sequence]
        for field in ("sample_point",):
            requested_value = requested_action.get(field)
            if requested_value is not None and observed_action.get(field) != requested_value:
                raise SceneRendererError(
                    f"external renderer response action does not match {field}: {sequence}"
                )
        requested_at_ms = requested_action.get("at_ms")
        if requested_at_ms is not None and observed_action.get("requested_at_ms") != requested_at_ms:
            raise SceneRendererError(
                f"external renderer response action does not match requested time: {sequence}"
            )
        requested_parameters = requested_action.get("parameters")
        if (
            require_signed_receipt
            and requested_parameters is not None
            and observed_action.get("parameters") != requested_parameters
        ):
            raise SceneRendererError(
                f"external renderer response action parameters do not match: {sequence}"
            )
        if requested_action.get("action") == "capture":
            parameters = requested_action.get("parameters")
            expected_output = parameters.get("output_path") if isinstance(parameters, Mapping) else None
            if not isinstance(expected_output, str) or observed_action.get("output_path") != expected_output:
                raise SceneRendererError(
                    f"external renderer response capture is not bound to its output: {sequence}"
                )
        if requested_action.get("action") in {"lifecycle", "inject_failure"}:
            expected_parameters = requested_action.get("parameters")
            observation = observed_action.get("observation")
            if not isinstance(expected_parameters, Mapping) or not isinstance(observation, Mapping):
                raise SceneRendererError(
                    f"external renderer response failure action has no structured observation: {sequence}"
                )
            if requested_action.get("action") == "lifecycle":
                expected_event = expected_parameters.get("event")
                if observation.get("event") not in {expected_event, None}:
                    raise SceneRendererError(
                        f"external renderer response lifecycle event does not match: {sequence}"
                    )
            else:
                if observation.get("type") not in {expected_parameters.get("type"), None}:
                    raise SceneRendererError(
                        f"external renderer response failure type does not match: {sequence}"
                    )
    if response.get("status") == "passed" and observed != requested:
        raise SceneRendererError("external renderer response is missing action observations")
    if response.get("status") == "passed" and any(
        item.get("status") != "passed" for item in observed_by_sequence.values()
    ):
        raise SceneRendererError("external renderer response contains a failed action")
    if require_signed_receipt:
        if not observed_by_sequence:
            raise SceneRendererError("external renderer response has no lifecycle observations")
        observed_sequences = sorted(observed_by_sequence)
        if observed_sequences != list(range(observed_sequences[-1] + 1)):
            raise SceneRendererError("external renderer response lifecycle observations have a gap")
        statuses = [observed_by_sequence[sequence].get("status") for sequence in observed_sequences]
        if response.get("status") == "passed":
            for sequence, item in observed_by_sequence.items():
                _validate_action_observation(item.get("observation"), requested_by_sequence[sequence])
                if item.get("observation", {}).get("observed") is not True:
                    raise SceneRendererError(f"passed external renderer action was not observed: {sequence}")
        else:
            terminal = [
                sequence
                for sequence, item in observed_by_sequence.items()
                if item.get("status") in {"failed", "not_run"}
            ]
            if not terminal or terminal[-1] != observed_sequences[-1]:
                raise SceneRendererError("external renderer failure has no terminal lifecycle action")
            if response.get("status") == "failed" and not any(status == "failed" for status in statuses):
                raise SceneRendererError("failed external renderer response has no failed action")
            for sequence, item in observed_by_sequence.items():
                status = item.get("status")
                if status == "passed":
                    _validate_action_observation(item.get("observation"), requested_by_sequence[sequence])
                elif status == "failed":
                    error = item.get("error")
                    if not isinstance(error, Mapping) or not all(
                        isinstance(error.get(field), str) and error[field]
                        for field in ("code", "message")
                    ):
                        raise SceneRendererError(
                            f"external renderer failed action has no structured error: {sequence}"
                        )
                    _validate_action_observation(item.get("observation"), requested_by_sequence[sequence])
                    if item.get("observation", {}).get("observed") is not True:
                        raise SceneRendererError(f"failed external renderer action was not observed: {sequence}")
                elif status == "not_run":
                    error = item.get("error")
                    if not isinstance(error, Mapping) or not all(
                        isinstance(error.get(field), str) and error[field]
                        for field in ("code", "message")
                    ):
                        raise SceneRendererError(
                            f"external renderer not-run action has no structured error: {sequence}"
                        )
                    _validate_action_observation(item.get("observation"), requested_by_sequence[sequence])
    requested_failure = request.get("input", {}).get("failure") if isinstance(request.get("input"), Mapping) else None
    if response.get("status") == "passed" and isinstance(requested_failure, Mapping):
        observed_failure = response.get("failure")
        if not isinstance(observed_failure, Mapping) or observed_failure.get("observed") is not True:
            raise SceneRendererError("external renderer response has no observed failure result")
        if observed_failure.get("kind") != requested_failure.get("kind"):
            raise SceneRendererError("external renderer response failure kind does not match the request")
        expected_state = requested_failure.get("expected_state")
        if isinstance(expected_state, str) and observed_failure.get("state") != expected_state:
            raise SceneRendererError("external renderer response failure state does not match the request")
        if requested_failure.get("kind") == "context_loss" and observed_failure.get("restore_observed") is not True:
            raise SceneRendererError("external renderer response context restore was not observed")
    requested_performance = request.get("input", {}).get("performance") if isinstance(request.get("input"), Mapping) else None
    if response.get("status") == "failed" and not any(
        item.get("status") == "failed" for item in observed_by_sequence.values()
    ):
        raise SceneRendererError("failed external renderer response has no failed action")
    allowed = {
        item.get("path"): item
        for item in request.get("output_contract", {}).get("allowed_files", [])
        if isinstance(item, Mapping) and isinstance(item.get("path"), str)
    }
    capture_paths = {
        item.get("parameters", {}).get("output_path")
        for item in request.get("actions", [])
        if isinstance(item, Mapping)
        and item.get("action") == "capture"
        and isinstance(item.get("parameters"), Mapping)
        and isinstance(item.get("parameters", {}).get("output_path"), str)
    }
    capture_sequences = {
        item.get("parameters", {}).get("output_path"): item.get("sequence")
        for item in request.get("actions", [])
        if isinstance(item, Mapping)
        and item.get("action") == "capture"
        and isinstance(item.get("parameters"), Mapping)
        and isinstance(item.get("parameters", {}).get("output_path"), str)
    }
    for output in response.get("outputs", []):
        if not isinstance(output, Mapping) or output.get("path") not in allowed:
            raise SceneRendererError("external renderer response contains an unauthorized output")
        if require_output_metadata:
            if not isinstance(output.get("kind"), str) or not output.get("kind"):
                raise SceneRendererError("external renderer response output kind is missing")
            if not isinstance(output.get("size"), int) or isinstance(output.get("size"), bool) or output["size"] < 0:
                raise SceneRendererError("external renderer response output size is missing")
            if output.get("source_action_sequence") is None:
                raise SceneRendererError("external renderer response output source action is missing")
        contract = allowed[output.get("path")]
        if contract.get("sha256_mode") not in {"declared", "generated"}:
            raise SceneRendererError("external renderer request output checksum mode is invalid")
        if contract.get("sha256_mode") == "generated" and (
            contract.get("role") != "capture" or output.get("path") not in capture_paths
        ):
            raise SceneRendererError("generated renderer output is not bound to a capture action")
        if output.get("source_action_sequence") is not None and output.get("source_action_sequence") != capture_sequences.get(output.get("path")):
            raise SceneRendererError("external renderer output source action does not match")
    status = response.get("status")
    if status == "passed":
        receipt = response.get("receipt")
        if not isinstance(receipt, Mapping):
            raise SceneRendererError("external renderer response has no signed receipt")
        for field, expected in (
            ("project_id", request.get("project_id")),
            ("revision", request.get("revision")),
            ("execution_id", request.get("execution_id")),
            ("run_id", request.get("run_id")),
            ("case_id", request.get("case_id")),
            ("scene_id", request.get("scene_id")),
        ):
            if receipt.get(field) != expected:
                raise SceneRendererError(f"external renderer receipt does not match {field}")
        request_input = request.get("input")
        if isinstance(request_input, Mapping) and any(
            field in request_input
            for field in ("criteria_sha256", "complex_input_sha256", "frontend_artifact_sha256")
        ):
            for field in (
                "criteria_sha256",
                "complex_input_sha256",
                "scene_input_sha256",
                "scene_payload_sha256",
                "renderer_payload_sha256",
                "frontend_artifact_sha256",
            ):
                if receipt.get(field) != request_input.get(field):
                    raise SceneRendererError(f"external renderer receipt does not match input {field}")
        if require_signed_receipt:
            try:
                from .receipt_crypto import scene_renderer_response_binding, verify_scene_renderer_receipt

                if receipt.get("receipt_payload_version") != "1.0":
                    raise SceneRendererError("external renderer receipt uses a legacy payload")

                for field, expected_value in scene_renderer_response_binding(response).items():
                    if receipt.get(field) != expected_value:
                        raise SceneRendererError(
                            f"external renderer receipt does not bind response {field}"
                        )

                verify_scene_renderer_receipt(
                    receipt,
                    expected={
                        "project_id": request.get("project_id"),
                        "revision": request.get("revision"),
                        "execution_id": request.get("execution_id"),
                        "run_id": request.get("run_id"),
                        "case_id": request.get("case_id"),
                        "scene_id": request.get("scene_id"),
                        "renderer_id": request.get("renderer", {}).get("renderer_id"),
                        "renderer_version": request.get("renderer", {}).get("version"),
                        "service_instance_id": request.get("renderer", {}).get("service_instance_id"),
                        "scene_input_sha256": request.get("input", {}).get("scene_input_sha256"),
                        "scene_payload_sha256": request.get("input", {}).get("scene_payload_sha256"),
                        "renderer_payload_sha256": request.get("input", {}).get("renderer_payload_sha256"),
                    },
                    response=response,
                )
            except Exception as exc:
                raise SceneRendererError("external renderer receipt is not trusted or bound") from exc
        if isinstance(requested_performance, Mapping) and requested_performance.get("required") is True:
            _validate_external_performance(receipt.get("performance"), requested_performance, receipt)
    elif status in {"failed", "not_run", "runtime_unavailable"}:
        error = response.get("error")
        if not isinstance(error, Mapping) or not all(isinstance(error.get(field), str) and error[field] for field in ("stage", "code", "message")):
            raise SceneRendererError("external renderer response has no structured error")
    return response


def scene_page_markup(payload: Mapping[str, Any], page_id: str, framework: str) -> str:
    scene = payload.get("scene", {})
    renderer = scene.get("renderer", {}) if isinstance(scene, Mapping) else {}
    scene_id = str(scene.get("scene_id", page_id))
    canvas_id = str(renderer.get("canvas_id", f"pixsembly-scene-{scene_id}"))
    label = str(scene.get("accessibility", {}).get("label", scene_id))
    implementation = str(renderer.get("implementation", REFERENCE_IMPLEMENTATION))
    if framework == "react":
        return (
            f'<div className="pixsembly-scene" data-scene-id={json.dumps(scene_id)} data-page-id={json.dumps(page_id)} data-scene-implementation={json.dumps(implementation)}>'
            f'<canvas id={json.dumps(canvas_id)} className="pixsembly-scene-canvas" tabIndex={{0}} aria-label={json.dumps(label)}></canvas>'
            f'<div className="pixsembly-scene-mirror" data-scene-mirror="{html.escape(scene_id, quote=True)}" role="group" aria-label={json.dumps(label)}></div>'
            '<div className="pixsembly-scene-status" data-scene-status="loading" role="status"></div></div>'
        )
    class_name = "pixsembly-scene"
    return (
        f'<div class="{class_name}" data-scene-id="{html.escape(scene_id, quote=True)}" data-page-id="{html.escape(page_id, quote=True)}" data-scene-implementation="{html.escape(implementation, quote=True)}">'
        f'<canvas id="{html.escape(canvas_id, quote=True)}" class="pixsembly-scene-canvas" tabindex="0" aria-label="{html.escape(label, quote=True)}"></canvas>'
        f'<div class="pixsembly-scene-mirror" data-scene-mirror="{html.escape(scene_id, quote=True)}" role="group" aria-label="{html.escape(label, quote=True)}"></div>'
        '<div class="pixsembly-scene-status" data-scene-status="loading" role="status"></div></div>'
    )


def scene_css() -> str:
    return (
        ".pixsembly-scene { position: relative; width: 100%; min-height: 240px; overflow: hidden; }\n"
        ".pixsembly-scene-canvas { display: block; width: 100%; height: 100%; min-height: 240px; background: transparent; }\n"
        ".pixsembly-scene-mirror { position: absolute; inset: 0; pointer-events: none; }\n"
        ".pixsembly-scene-mirror button { margin: 0; padding: 0; border: 0; background: transparent; pointer-events: auto; }\n"
        ".pixsembly-scene-status { position: absolute; inset-inline-start: 0.5rem; inset-block-end: 0.5rem; }\n"
        ".pixsembly-scene[data-scene-state=\"fallback\"] .pixsembly-scene-canvas { opacity: 0.85; }\n"
    )


def scene_runtime_source(scene_data: Mapping[str, Any]) -> str:
    """Generate the browser-side reference renderer and its lifecycle contract."""

    serialized = json.dumps(scene_data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f'''const PIXSEMBLY_SCENE_DATA = {serialized};
const PIXSEMBLY_SCENE_LIFECYCLE = {json.dumps(list(LIFECYCLE))};
const PIXSEMBLY_SCENE_METRICS = {json.dumps(list(METRICS))};

function pixsemblyNumber(value, fallback = 0) {{
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}}

function pixsemblyAsset(payload, entity, stateId) {{
  const state = (entity.states || []).find((item) => item && item.state_id === stateId);
  const key = state?.asset_key || entity.asset_key;
  return payload.assets?.[key] || payload.assets?.[entity.asset_key] || null;
}}

function pixsemblyFrame(asset, elapsed) {{
  if (!asset) return null;
  const frames = Array.isArray(asset.frames) && asset.frames.length ? asset.frames : [asset.url];
  const version = asset.version_sha256 || asset.sha256 || "unversioned";
  if (frames.length <= 1) return {{ ...asset, url: frames[0], cache_key: `${{asset.key}}:${{version}}:0` }};
  const frameRate = pixsemblyNumber(asset.frame_rate, 0);
  const frameIndex = frameRate > 0 ? Math.floor(Math.max(0, elapsed) / 1000 * frameRate) : 0;
  const index = asset.loop ? frameIndex % frames.length : Math.min(frames.length - 1, frameIndex);
  return {{ ...asset, url: frames[index], cache_key: `${{asset.key}}:${{version}}:${{index}}` }};
}}

function pixsemblyTrackValue(payload, entityId, property, elapsed) {{
  for (const timeline of payload.timelines || []) {{
    for (const track of timeline.tracks || []) {{
      if (track.target !== entityId || track.property !== property) continue;
      const frames = Array.isArray(track.keyframes) ? track.keyframes : [];
      if (!frames.length) continue;
      const localElapsed = Math.max(0, elapsed - pixsemblyNumber(timeline.delay_ms, 0));
      if (localElapsed <= frames[0].at_ms) return frames[0].value;
      for (let index = 1; index < frames.length; index += 1) {{
        const previous = frames[index - 1];
        const current = frames[index];
        if (localElapsed <= current.at_ms) {{
          const span = Math.max(1, current.at_ms - previous.at_ms);
          const ratio = Math.max(0, Math.min(1, (localElapsed - previous.at_ms) / span));
          return pixsemblyInterpolate(previous.value, current.value, pixsemblyEasing(ratio, track.easing));
        }}
      }}
      return frames[frames.length - 1].value;
    }}
  }}
  return undefined;
}}

function pixsemblyEasing(ratio, easing) {{
  const value = String(easing || "linear").toLowerCase();
  if (value === "ease-in") return ratio * ratio;
  if (value === "ease-out") return 1 - ((1 - ratio) * (1 - ratio));
  if (value === "ease-in-out") return ratio < 0.5 ? 2 * ratio * ratio : 1 - Math.pow(-2 * ratio + 2, 2) / 2;
  const match = value.match(/^cubic-bezier\\(([^)]+)\\)$/);
  if (match) {{
    const points = match[1].split(",").map(Number);
    if (points.length === 4 && points.every(Number.isFinite)) {{
      const [, y1, , y2] = points;
      const t = ratio;
      return 3 * (1 - t) * (1 - t) * t * y1 + 3 * (1 - t) * t * t * y2 + t * t * t;
    }}
  }}
  return ratio;
}}

function pixsemblyInterpolate(previous, current, ratio) {{
  if (typeof previous === "number" && typeof current === "number") return previous + (current - previous) * ratio;
  if (Array.isArray(previous) && Array.isArray(current) && previous.length === current.length && previous.every((item) => typeof item === "number") && current.every((item) => typeof item === "number")) {{
    return previous.map((item, index) => item + (current[index] - item) * ratio);
  }}
  return ratio < 1 ? previous : current;
}}

function pixsemblyTimelineValues(payload, timelineId, elapsed) {{
  const timeline = (payload.timelines || []).find((item) => item && item.timeline_id === timelineId);
  if (!timeline) return [];
  return (timeline.tracks || []).map((track) => ({{
    track_id: track.track_id || null,
    target: track.target || null,
    property: track.property || null,
    value: pixsemblyTrackValue(payload, track.target, track.property, elapsed),
  }}));
}}

function pixsemblyViewportTransform(scene, canvas) {{
  const reference = scene.reference_canvas || {{ width: 1, height: 1, dpr: 1, scale_mode: "stretch" }};
  const dpr = Math.max(1, pixsemblyNumber(reference.dpr, 1));
  const cssWidth = Math.max(1, canvas.clientWidth || canvas.width / dpr);
  const cssHeight = Math.max(1, canvas.clientHeight || canvas.height / dpr);
  const referenceWidth = Math.max(1, pixsemblyNumber(reference.width, 1));
  const referenceHeight = Math.max(1, pixsemblyNumber(reference.height, 1));
  const mode = reference.scale_mode || "stretch";
  let scaleX = cssWidth / referenceWidth;
  let scaleY = cssHeight / referenceHeight;
  if (mode === "contain" || mode === "cover") {{
    const scale = mode === "contain"
      ? Math.min(cssWidth / referenceWidth, cssHeight / referenceHeight)
      : Math.max(cssWidth / referenceWidth, cssHeight / referenceHeight);
    scaleX = scale;
    scaleY = scale;
  }} else if (mode === "fixed") {{
    scaleX = 1;
    scaleY = 1;
  }}
  const offsetX = (cssWidth - referenceWidth * scaleX) / 2;
  const offsetY = (cssHeight - referenceHeight * scaleY) / 2;
  return {{
    dpr,
    x: (value) => (value * scaleX + offsetX) * dpr,
    y: (value) => (value * scaleY + offsetY) * dpr,
    width: (value) => value * scaleX * dpr,
    height: (value) => value * scaleY * dpr,
  }};
}}

function pixsemblyExternalRenderer(host, payload) {{
  const scene = payload.scene || {{}};
  const renderer = scene.renderer || {{}};
  const lifecycleEvents = [];
  const snapshot = () => ({{
    state: host.dataset.sceneState || "runtime_unavailable",
    resource_counts: {{
      images: {{ value: 0, unit: "items", scope: "scene", source: "external_service", complete: true }},
      fonts: {{ value: 0, unit: "items", scope: "scene", source: "external_service", complete: true }},
      buffers: {{ value: 0, unit: "items", scope: "scene", source: "external_service", complete: true }},
      canvases: {{ value: 0, unit: "items", scope: "scene", source: "external_service", complete: true }},
    }},
    listeners: {{ value: 0, unit: "listeners", scope: "page", source: "external_service", complete: true }},
    timers: {{ value: 0, unit: "active_handles", scope: "page", source: "external_service", complete: true }},
    textures: {{
      count: {{ value: 0, unit: "items", scope: "scene", source: "external_service", complete: true }},
      memory_mb: {{ value: 0, unit: "MiB", scope: "scene", source: "external_service", complete: true }},
    }},
  }});
  const observe = (event, details = {{}}) => {{
    const before = snapshot();
    const after = snapshot();
    const now = typeof performance !== "undefined" ? performance.now() : 0;
    const observation = {{
      schema_version: "1.0",
      event,
      observed: false,
      source: "external_service",
      state: "runtime_unavailable",
      before,
      after,
      stable: after,
      details,
      timestamps: {{ started_at_ms: now, ended_at_ms: now, stable_at_ms: now }},
    }};
    lifecycleEvents.push(observation);
    return observation;
  }};
  let delegate = null;
  let loading = null;
  const unavailable = (event, details = {{}}) => {{
    host.dataset.sceneState = "runtime_unavailable";
    host.dataset.sceneRuntime = "external";
    if (host.querySelector("[data-scene-status]")) host.querySelector("[data-scene-status]").textContent = "runtime_unavailable";
    return observe(event, details);
  }};
  const loadDelegate = async () => {{
    if (delegate) return delegate;
    if (loading) return loading;
    const entrypoint = renderer.browser_entrypoint;
    if (typeof entrypoint !== "string" || !entrypoint) return null;
    loading = import(new URL(entrypoint, document.baseURI).href)
      .then(async (module) => {{
        const factory = module.createPixsemblySceneRenderer || module.default;
        if (typeof factory !== "function") throw new Error("browser scene entrypoint has no renderer factory");
        const value = await factory({{ host, payload, scene, renderer }});
        if (!value || typeof value.prepare !== "function" || typeof value.load !== "function" || typeof value.ready !== "function") throw new Error("browser scene renderer factory returned an incomplete API");
        delegate = value;
        host.dataset.sceneRuntime = "external";
        return delegate;
      }})
      .catch((error) => {{
        host.dataset.sceneRuntimeError = error instanceof Error ? error.message : String(error);
        return null;
      }});
    return loading;
  }};
  const call = async (method, ...args) => {{
    const value = await loadDelegate();
    if (!value || typeof value[method] !== "function") return unavailable(method, {{ args }});
    return value[method](...args);
  }};
  return {{
    isAvailable: () => Boolean(delegate),
    prepare: () => call("prepare"),
    load: () => call("load"),
    ready: () => call("ready"),
    state: (value = {{}}) => call("state", value),
    transition: (entityId, event) => call("transition", entityId, event),
    trigger: (timelineId, event) => call("trigger", timelineId, event),
    setMotionMode: (timelineId, mode) => call("setMotionMode", timelineId, mode),
    seek: (atMs) => call("seek", atMs),
    timelineValues: (...args) => delegate?.timelineValues?.(...args) || [],
    capture: (...args) => delegate?.capture?.(...args) || null,
    teardown: () => call("teardown"),
    lifecycle: (event) => call("lifecycle", event),
    stabilizeLifecycle: () => delegate?.stabilizeLifecycle?.() || lifecycleEvents[lifecycleEvents.length - 1] || null,
    getMetrics: () => delegate?.getMetrics?.() || ({{ fps: 0, frame_ms: 0, draw_calls: 0, max_texture_size: 0, texture_memory_mb: 0, initial_ready_ms: 0 }}),
    resetMetrics: () => delegate?.resetMetrics?.(),
    getReceipt: () => ({{
      contract_version: "1.0",
      renderer_id: renderer.renderer_id || "external-scene",
      renderer_version: renderer.version || "unknown",
      scene_id: scene.scene_id,
      status: delegate ? "ready" : "runtime_unavailable",
      lifecycle: PIXSEMBLY_SCENE_LIFECYCLE,
      lifecycle_observations: delegate?.lifecycleEvents?.() || lifecycleEvents.slice(),
      metrics: delegate?.getMetrics?.() || {{ fps: 0, frame_ms: 0, draw_calls: 0, max_texture_size: 0, texture_memory_mb: 0, initial_ready_ms: 0 }},
    }}),
    lifecycleEvents: () => lifecycleEvents.slice(),
  }};
}}

function pixsemblyRenderer(host, payload) {{
  const scene = payload.scene || {{}};
  const renderer = scene.renderer || {{}};
  if (renderer.implementation === "external") return pixsemblyExternalRenderer(host, payload);
  const canvas = host.querySelector("canvas");
  const status = host.querySelector("[data-scene-status]");
  const mirror = host.querySelector("[data-scene-mirror]");
  const context = canvas?.getContext("2d", {{ alpha: renderer.alpha !== false }});
  const stateByEntity = new Map((payload.entities || []).map((entity) => [entity.entity_id, entity.initial_state_id || entity.states?.[0]?.state_id || ""]));
  const frameTimes = [];
  const frameIntervals = [];
  const images = new Map();
  let animationFrame = 0;
  let running = false;
  let preparedAt = performance.now();
  let readyAt = 0;
  let initialReadyMs = 0;
  let elapsed = 0;
  let drawCalls = 0;
  let maxTextureSize = 0;
  let textureMemory = 0;
  let failure = "";
  let fallbackAsset = null;
  let lifecycleListenersAttached = false;
  const lifecycleEvents = [];
  const onResize = () => {{ resize(); positionMirrorButtons(); }};
  const onVisibilityChange = () => {{
    if (document.visibilityState === "hidden") lifecycle("page_hidden", "visibilitychange");
  }};
  const onPageHide = () => {{ lifecycle("route_leave", "pagehide"); }};

  function count(value, unit, scope, source = "scene-renderer") {{
    return {{ value: Math.max(0, Number(value) || 0), unit, scope, source, complete: true }};
  }}

  function lifecycleSnapshot() {{
    const instrumentation = globalThis.__PIXSEMBLY_INSTRUMENTATION__?.snapshot?.() || null;
    const listenerSource = instrumentation?.source || "renderer";
    const timerSource = instrumentation?.source || "renderer";
    return {{
      state: host.dataset.sceneState || null,
      resource_counts: {{
        images: count(images.size, "items", "scene", "scene-renderer"),
        fonts: count(0, "items", "scene", "scene-renderer"),
        buffers: count(0, "items", "scene", "scene-renderer"),
        canvases: count(canvas ? 1 : 0, "items", "scene", "scene-renderer"),
      }},
      listeners: count(
        instrumentation ? instrumentation.listeners : (lifecycleListenersAttached ? 3 : 0),
        "listeners",
        "page",
        listenerSource,
      ),
      timers: count(
        instrumentation ? instrumentation.timers : (running ? 1 : 0),
        "active_handles",
        "page",
        timerSource,
      ),
      textures: {{
        count: count(images.size, "items", "scene", "scene-renderer"),
        memory_mb: count(textureMemory, "MiB", "scene", "scene-renderer"),
      }},
    }};
  }}

  function recordLifecycle(event, source, state, observed = true, before = null) {{
    const startedAt = performance.now();
    const after = lifecycleSnapshot();
    const observationSource = ["visibilitychange", "pagehide"].includes(source)
      ? "browser_instrumentation"
      : source === "external_service" ? "external_service" : "renderer";
    const entry = {{
      schema_version: "1.0",
      event,
      source: observationSource,
      state: state || null,
      observed,
      before: before || after,
      after,
      stable: after,
      timestamps: {{ started_at_ms: startedAt, ended_at_ms: performance.now(), stable_at_ms: performance.now() }},
      at_ms: performance.now(),
    }};
    lifecycleEvents.push(entry);
    host.dataset.sceneLifecycle = event;
    host.dataset.sceneLifecycleObserved = observed ? "true" : "false";
    return entry;
  }}

  // The first observation is captured at the event boundary.  The browser
  // driver calls this after its idle window so the stable snapshot reflects
  // listener, timer and animation-frame cleanup rather than a page self-report.
  function stabilizeLifecycle() {{
    const entry = lifecycleEvents[lifecycleEvents.length - 1];
    if (!entry) return null;
    entry.stable = lifecycleSnapshot();
    entry.timestamps.stable_at_ms = performance.now();
    return entry;
  }}

  function setStatus(value) {{
    host.dataset.sceneState = value;
    if (status) status.textContent = value === "ready" ? "" : value;
  }}

  function resize() {{
    if (!canvas) return;
    const reference = scene.reference_canvas || {{ width: 1, height: 1, dpr: 1 }};
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.max(1, pixsemblyNumber(reference.dpr, 1));
    canvas.width = Math.max(1, Math.round((rect.width || reference.width) * dpr));
    canvas.height = Math.max(1, Math.round((rect.height || reference.height) * dpr));
  }}

  function positionMirrorButtons() {{
    if (!mirror || !canvas) return;
    const transform = pixsemblyViewportTransform(scene, canvas);
    for (const button of mirror.querySelectorAll("button[data-entity-id]")) {{
      const entity = (payload.entities || []).find((item) => item?.entity_id === button.dataset.entityId);
      const hit = entity?.hit_area;
      const bounds = hit?.bounds || entity?.visual_bounds;
      if (!entity || hit?.enabled !== true || !bounds) continue;
      button.style.left = `${{transform.x(pixsemblyNumber(bounds.x))}}px`;
      button.style.top = `${{transform.y(pixsemblyNumber(bounds.y))}}px`;
      button.style.width = `${{Math.max(1, transform.width(pixsemblyNumber(bounds.width, 1)))}}px`;
      button.style.height = `${{Math.max(1, transform.height(pixsemblyNumber(bounds.height, 1)))}}px`;
    }}
  }}

  function mirrorEntities() {{
    if (!mirror) return;
    mirror.replaceChildren();
    for (const entity of payload.entities || []) {{
      if (entity.interaction_orientation === "none") continue;
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.entityId = entity.entity_id;
      button.dataset.focusId = entity.entity_id;
      button.setAttribute("aria-label", entity.entity_id);
      button.style.position = "absolute";
      button.style.pointerEvents = "auto";
      button.style.opacity = "0";
      button.addEventListener("click", () => {{
        const current = entity.states?.find((item) => item && item.state_id === stateByEntity.get(entity.entity_id));
        const transitions = Array.isArray(current?.transitions) ? current.transitions : [current?.transition];
        const transition = transitions.find((item) => item && item.event);
        if (transition?.event) api.transition(entity.entity_id, transition.event);
        host.dispatchEvent(new CustomEvent("pixsembly:scene-entity", {{ bubbles: true, detail: {{ entity_id: entity.entity_id, event: transition?.event || null }} }}));
      }});
      mirror.append(button);
    }}
    positionMirrorButtons();
  }}

  async function loadImage(key, asset) {{
    if (!asset?.url || images.has(key)) return images.get(key);
    const image = new Image();
    const promise = new Promise((resolve, reject) => {{ image.onload = () => resolve(image); image.onerror = () => reject(new Error(`asset failed: ${{key}}`)); }});
    image.src = asset.url;
    images.set(key, promise);
    const loaded = await promise;
    images.set(key, loaded);
    return loaded;
  }}

  async function prepare() {{
    const before = lifecycleSnapshot();
    preparedAt = performance.now();
    resize();
    window.addEventListener("resize", onResize, {{ passive: true }});
    if (!lifecycleListenersAttached) {{
      if (typeof document !== "undefined" && typeof document.addEventListener === "function") {{
        document.addEventListener("visibilitychange", onVisibilityChange);
      }}
      if (typeof window !== "undefined" && typeof window.addEventListener === "function") {{
        window.addEventListener("pagehide", onPageHide);
      }}
      lifecycleListenersAttached = true;
    }}
    mirrorEntities();
    setStatus("loading");
    recordLifecycle("prepare", "api", "loading", true, before);
    return api;
  }}

  async function load() {{
    const before = lifecycleSnapshot();
    try {{
      const injection = globalThis.__PIXSEMBLY_FAILURE_INJECTION__;
      if (injection && ["resource_failure", "webgl_unavailable", "context_loss"].includes(injection.type)) {{
        throw new Error(`controlled failure: ${{injection.type}}`);
      }}
      for (const [key, asset] of Object.entries(payload.assets || {{}})) {{
        const frames = Array.isArray(asset?.frames) && asset.frames.length ? asset.frames : [asset?.url];
        for (let index = 0; index < frames.length; index += 1) {{
          if (!frames[index]) continue;
          const version = asset?.version_sha256 || asset?.sha256 || "unversioned";
          const image = await loadImage(`${{key}}:${{version}}:${{index}}`, {{ ...asset, url: frames[index] }});
          const width = image?.naturalWidth || image?.width || 0;
          const height = image?.naturalHeight || image?.height || 0;
          maxTextureSize = Math.max(maxTextureSize, width, height);
          textureMemory += (width * height * 4) / (1024 * 1024);
        }}
      }}
      readyAt = performance.now();
      recordLifecycle("load", "api", "loaded", true, before);
      return api;
    }} catch (error) {{
      failure = error instanceof Error ? error.message : String(error);
      const fallbackKey = scene.fallback?.asset_key;
      fallbackAsset = fallbackKey ? payload.assets?.[fallbackKey] || null : null;
      if (fallbackAsset?.url) {{
        try {{
          const fallbackFrames = Array.isArray(fallbackAsset.frames) && fallbackAsset.frames.length
            ? fallbackAsset.frames
            : [fallbackAsset.url];
          for (let index = 0; index < fallbackFrames.length; index += 1) {{
            const version = fallbackAsset?.version_sha256 || fallbackAsset?.sha256 || "unversioned";
            await loadImage(`${{fallbackKey}}:${{version}}:${{index}}`, {{ ...fallbackAsset, url: fallbackFrames[index] }});
          }}
      }} catch (_fallbackError) {{ fallbackAsset = null; }}
      }}
      setStatus("fallback");
      recordLifecycle("load", "api", "fallback", true, before);
      return api;
    }}
  }}

  function ready() {{
    const before = lifecycleSnapshot();
    if (!context || failure) {{
      setStatus("fallback");
      draw(0);
      recordLifecycle("ready", "api", "fallback", true, before);
      return api;
    }}
    setStatus("ready");
    initialReadyMs = Math.max(0, readyAt - preparedAt);
    preparedAt = performance.now();
    const timeline = (payload.timelines || [])[0];
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {{
      elapsed = Math.max(0, pixsemblyNumber(timeline?.duration_ms, 0));
      draw(elapsed);
      recordLifecycle("ready", "api", "ready", true, before);
      return api;
    }}
    running = true;
    animationFrame = requestAnimationFrame(frame);
    recordLifecycle("ready", "api", "ready", true, before);
    return api;
  }}

  function state(next = {{}}) {{
    const before = lifecycleSnapshot();
    if (next && typeof next === "object") {{
      for (const [key, value] of Object.entries(next)) {{
        const entity = (payload.entities || []).find((item) => item && item.entity_id === key);
        if (!entity || !(entity.states || []).some((item) => item && item.state_id === String(value))) continue;
        stateByEntity.set(key, String(value));
      }}
    }}
    draw(elapsed);
    recordLifecycle("state", "api", "state", true, before);
    return Object.fromEntries(stateByEntity.entries());
  }}

  function transition(entityId, event) {{
    const before = lifecycleSnapshot();
    const entity = (payload.entities || []).find((item) => item && item.entity_id === entityId);
    const current = stateByEntity.get(entityId);
    const state = entity?.states?.find((item) => item && item.state_id === current);
    const transitions = Array.isArray(state?.transitions) ? state.transitions : [state?.transition];
    const candidate = transitions.find((item) => item && item.event === event);
    if (!candidate || !candidate.to_state) return false;
    if (!(entity.states || []).some((item) => item && item.state_id === candidate.to_state)) return false;
    stateByEntity.set(entityId, candidate.to_state);
    draw(elapsed);
    recordLifecycle("state", "api", "state", true, before);
    return true;
  }}

  function trigger(timelineId, event) {{
    const timeline = (payload.timelines || []).find((item) => item && item.timeline_id === timelineId);
    if (!timeline || (timeline.trigger && timeline.trigger !== event)) return false;
    const before = lifecycleSnapshot();
    elapsed = 0;
    running = true;
    draw(elapsed);
    recordLifecycle("state", "api", "triggered", true, before);
    return true;
  }}

  function setMotionMode(timelineId, mode) {{
    const timeline = (payload.timelines || []).find((item) => item && item.timeline_id === timelineId);
    if (!timeline || !mode) return false;
    const before = lifecycleSnapshot();
    if (mode === "reduced_motion") {{
      running = false;
      elapsed = Math.max(0, pixsemblyNumber(timeline.sample_points?.reduced_motion, timeline.duration_ms || 0));
      draw(elapsed);
    }}
    recordLifecycle("state", "api", mode, true, before);
    return true;
  }}

  function draw(time) {{
    if (!context || !canvas) return;
    const transform = pixsemblyViewportTransform(scene, canvas);
    context.clearRect(0, 0, canvas.width, canvas.height);
    drawCalls = 0;
    const layerZ = new Map();
    for (const layer of scene.layers || []) {{
      for (const entityId of layer.entity_ids || []) layerZ.set(entityId, pixsemblyNumber(layer.z_index));
    }}
    const entities = [...(payload.entities || [])].sort((left, right) =>
      (layerZ.get(left.entity_id) || 0) - (layerZ.get(right.entity_id) || 0)
      || pixsemblyNumber(left.z_index) - pixsemblyNumber(right.z_index)
    );
    for (const entity of entities) {{
      const runtime = entity.runtime || {{}};
      if (runtime.visible === false) continue;
      const bounds = entity.visual_bounds || {{}};
      const anchor = entity.anchor || {{}};
      const position = pixsemblyTrackValue(payload, entity.entity_id, "position", time);
      const xOffset = pixsemblyNumber(pixsemblyTrackValue(payload, entity.entity_id, "x", time), 0) + (Array.isArray(position) ? pixsemblyNumber(position[0], 0) : 0);
      const yOffset = pixsemblyNumber(pixsemblyTrackValue(payload, entity.entity_id, "y", time), 0) + (Array.isArray(position) ? pixsemblyNumber(position[1], 0) : 0);
      const scaleValue = pixsemblyTrackValue(payload, entity.entity_id, "scale", time);
      const scaleXValue = Array.isArray(scaleValue) ? pixsemblyNumber(scaleValue[0], 1) : pixsemblyNumber(scaleValue, 1);
      const scaleYValue = Array.isArray(scaleValue) ? pixsemblyNumber(scaleValue[1], 1) : pixsemblyNumber(scaleValue, 1);
      const rotationValue = pixsemblyNumber(pixsemblyTrackValue(payload, entity.entity_id, "rotation", time), 0);
      const x = transform.x(pixsemblyNumber(anchor.x) + pixsemblyNumber(bounds.x) + xOffset);
      const y = transform.y(pixsemblyNumber(anchor.y) + pixsemblyNumber(bounds.y) + yOffset);
      const width = Math.max(1, transform.width(pixsemblyNumber(bounds.width, 1)) * scaleXValue);
      const height = Math.max(1, transform.height(pixsemblyNumber(bounds.height, 1)) * scaleYValue);
      const opacity = pixsemblyNumber(pixsemblyTrackValue(payload, entity.entity_id, "opacity", time), 1);
      const asset = pixsemblyFrame(
        failure ? fallbackAsset : pixsemblyAsset(payload, entity, stateByEntity.get(entity.entity_id)),
        Math.max(0, time - pixsemblyNumber(((payload.timelines || []).find((item) => item?.timeline_id === entity.timeline_id) || {{}}).delay_ms, 0)),
      );
      context.save();
      const baseOpacity = pixsemblyNumber(runtime.opacity, 1);
      context.globalAlpha = Math.max(0, Math.min(1, baseOpacity * opacity));
      context.translate(x, y);
      context.rotate(rotationValue * Math.PI / 180);
      const image = asset ? images.get(asset.cache_key || asset.key) : null;
      if (image && image instanceof Promise) {{
        image.then((loaded) => {{ if (loaded) draw(time); }}).catch(() => {{}});
      }} else if (asset?.url) {{
        drawImage(image || asset, 0, 0, width, height);
      }} else {{
        context.fillStyle = "rgba(120, 130, 145, 0.35)";
        context.fillRect(0, 0, width, height);
      }}
      context.restore();
      drawCalls += 1;
    }}
    function drawImage(image, x, y, width, height) {{
      if (image instanceof HTMLImageElement && image.complete) context.drawImage(image, x, y, width, height);
      else if (image && image.width) context.drawImage(image, x, y, width, height);
    }}
  }}

  function frame(timestamp) {{
    if (!running) return;
    elapsed = timestamp - (preparedAt || timestamp);
    const duration = Math.max(1, pixsemblyNumber((payload.timelines || [])[0]?.duration_ms, 1));
    if ((payload.timelines || [])[0]?.loop) elapsed %= duration;
    draw(elapsed);
    if (frameTimes.length) frameIntervals.push(Math.max(0, timestamp - frameTimes[frameTimes.length - 1]));
    frameTimes.push(timestamp);
    while (frameTimes.length && timestamp - frameTimes[0] > 1000) frameTimes.shift();
    while (frameIntervals.length > 120) frameIntervals.shift();
    animationFrame = requestAnimationFrame(frame);
  }}

  function seek(time) {{
    const before = lifecycleSnapshot();
    elapsed = Math.max(0, pixsemblyNumber(time));
    draw(elapsed);
    recordLifecycle("seek", "api", "seeking", true, before);
    return elapsed;
  }}
  function timelineValues(timelineId) {{ return pixsemblyTimelineValues(payload, timelineId, elapsed); }}
  function capture() {{
    const before = lifecycleSnapshot();
    const output = canvas?.toDataURL("image/png") || "";
    recordLifecycle("capture", "api", "captured", true, before);
    return output;
  }}
  function getMetrics() {{
    const fps = frameTimes.length;
    const sortedIntervals = [...frameIntervals].sort((left, right) => left - right);
    const frameMs = sortedIntervals.length
      ? sortedIntervals[Math.min(sortedIntervals.length - 1, Math.floor((sortedIntervals.length - 1) * 0.95))]
      : 0;
    return {{ fps, frame_ms: frameMs, draw_calls: drawCalls, max_texture_size: maxTextureSize, texture_memory_mb: textureMemory, initial_ready_ms: initialReadyMs }};
  }}
  function resetMetrics() {{
    frameTimes.length = 0;
    frameIntervals.length = 0;
    drawCalls = 0;
  }}
  function getReceipt() {{
    return {{ source: "reference_canvas_2d", test_only: true, contract_version: "1.0", renderer_id: renderer.renderer_id || "pixsembly-reference-canvas-2d", renderer_version: renderer.version || "unknown", scene_id: scene.scene_id, scene_input_sha256: payload.scene_input_sha256 || null, scene_payload_sha256: payload.scene_payload_sha256 || payload.payload_sha256, renderer_payload_sha256: payload.renderer_payload_sha256 || payload.scene_payload_sha256 || payload.payload_sha256, lifecycle: PIXSEMBLY_SCENE_LIFECYCLE, lifecycle_observations: lifecycleEvents.slice(), metrics: getMetrics(), failure }};
  }}
  function teardown() {{
    const before = lifecycleSnapshot();
    running = false;
    cancelAnimationFrame(animationFrame);
    window.removeEventListener("resize", onResize);
    if (lifecycleListenersAttached) {{
      if (typeof document !== "undefined" && typeof document.removeEventListener === "function") {{
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }}
      if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {{
        window.removeEventListener("pagehide", onPageHide);
      }}
      lifecycleListenersAttached = false;
    }}
    images.clear();
    textureMemory = 0;
    maxTextureSize = 0;
    mirror?.replaceChildren();
    if (host.__PIXSEMBLY_SCENE_OBSERVER__) {{
      host.__PIXSEMBLY_SCENE_OBSERVER__.disconnect();
      host.__PIXSEMBLY_SCENE_OBSERVER__ = null;
    }}
    host.dataset.sceneResources = "released";
    recordLifecycle("teardown", "api", "released", true, before);
    return getReceipt();
  }}
  function lifecycle(event) {{
    const source = arguments.length > 1 ? arguments[1] : "api";
    if (!["page_hidden", "route_leave", "release", "context_loss"].includes(event)) {{
      return {{ event, supported: false, observed: false, lifecycle_events: lifecycleEvents.slice() }};
    }}
    if (event === "context_loss") {{
      return {{ event, supported: false, observed: false, state: host.dataset.sceneState || null, lifecycle_events: lifecycleEvents.slice() }};
    }}
    if (event === "page_hidden") {{
      const before = lifecycleSnapshot();
      running = false;
      cancelAnimationFrame(animationFrame);
      const observation = recordLifecycle(event, source, "paused", true, before);
      return {{ event, supported: true, observed: true, state: "paused", observation, lifecycle_events: lifecycleEvents.slice() }};
    }}
    const before = lifecycleSnapshot();
    teardown();
    host.dataset.sceneResources = "released";
    const observation = recordLifecycle(event, source, "released", true, before);
    return {{ event, supported: true, observed: true, state: "released", observation, lifecycle_events: lifecycleEvents.slice() }};
  }}
  const api = {{ prepare, load, ready, state, transition, trigger, setMotionMode, seek, timelineValues, capture, teardown, lifecycle, stabilizeLifecycle, getMetrics, resetMetrics, getReceipt, lifecycleEvents: () => lifecycleEvents.slice() }};
  return api;
}}

async function pixsemblyInitScenes() {{
  for (const host of document.querySelectorAll("[data-scene-id]")) {{
    if (host.dataset.sceneInitialized === "true") continue;
    const page = PIXSEMBLY_SCENE_DATA.pages?.[host.dataset.pageId];
    if (!page) continue;
    host.dataset.sceneInitialized = "true";
    const renderer = pixsemblyRenderer(host, page);
    host.__PIXSEMBLY_SCENE_RENDERER__ = renderer;
    globalThis.__PIXSEMBLY_SCENES__ = globalThis.__PIXSEMBLY_SCENES__ || {{}};
    globalThis.__PIXSEMBLY_SCENES__[page.scene?.scene_id || host.dataset.sceneId || host.dataset.pageId] = renderer;
    if (!globalThis.__SCENE__) globalThis.__SCENE__ = renderer;
    try {{
      await renderer.prepare();
      await renderer.load();
      await renderer.ready();
      if (renderer.isAvailable && renderer.isAvailable() === false) {{
        host.dataset.sceneState = "runtime_unavailable";
        host.dataset.sceneRuntime = "external";
        continue;
      }}
      globalThis.__SCENE_READY__ = true;
      host.dispatchEvent(new CustomEvent("pixsembly:scene-ready", {{ bubbles: true, detail: renderer.getReceipt() }}));
    }}
    catch (error) {{ host.dataset.sceneState = "fallback"; host.querySelector("[data-scene-status]")?.replaceChildren(document.createTextNode(error instanceof Error ? error.message : String(error))); }}
  }}
}}

function pixsemblyScheduleScenes() {{ requestAnimationFrame(() => void pixsemblyInitScenes()); }}
if (typeof document !== "undefined") {{
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", pixsemblyScheduleScenes, {{ once: true }});
  else pixsemblyScheduleScenes();
  if (typeof MutationObserver !== "undefined") {{
    const observer = new MutationObserver(pixsemblyScheduleScenes);
    observer.observe(document.documentElement, {{ childList: true, subtree: true }});
    for (const host of document.querySelectorAll("[data-scene-id]")) host.__PIXSEMBLY_SCENE_OBSERVER__ = observer;
  }}
}}

export {{
  pixsemblyInitScenes,
  pixsemblyExternalRenderer,
  pixsemblyRenderer,
  pixsemblyTrackValue,
  pixsemblyTimelineValues,
  pixsemblyViewportTransform,
}};
'''


__all__ = [
    "LIFECYCLE",
    "METRICS",
    "REFERENCE_ASSET_TYPES",
    "REFERENCE_IMPLEMENTATION",
    "REFERENCE_RENDERER_VERSION",
    "EXTERNAL_RENDER_PROTOCOL_VERSION",
    "SceneRendererError",
    "build_external_renderer_request",
    "target_action_summary_sha256",
    "validate_external_renderer_response",
    "validate_lifecycle_observation",
    "build_scene_payload",
    "load_scene_records",
    "scene_css",
    "scene_page_markup",
    "scene_runtime_source",
    "validate_renderer_contract",
]
