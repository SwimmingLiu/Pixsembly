"""Register image assets without losing their source or page coverage."""

from __future__ import annotations

import hashlib
import json
import re
import struct
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from PIL import Image

from .transparency import analyze_edge_residue


class AssetError(ValueError):
    """Raised when an asset record is incomplete or inconsistent."""


_DYNAMIC_IMPLEMENTATIONS = {"state_images", "sequence", "rive", "lottie", "model_3d", "procedural"}
_TWO_D_ASSETS = {"state_images", "sequence", "rive", "lottie"}
_MODEL_OPERATIONS = {"convert_model", "compress_texture", "bind_skeleton", "export_animation", "validate"}
_AXES = {"+X", "-X", "+Y", "-Y", "+Z", "-Z"}


def _strings(value: Iterable[str], location: str) -> list[str]:
    values = list(value)
    if any(not isinstance(item, str) or not item.strip() for item in values):
        raise AssetError(f"{location} must contain non-empty strings")
    if len(set(values)) != len(values):
        raise AssetError(f"{location} must not contain duplicates")
    return values


def _element_ids(value: Any, location: str) -> set[str]:
    """Accept a list of ids or records from a renderer/page specification."""

    if isinstance(value, Mapping):
        values: list[Any] = []
        for key in ("elements", "visible_elements", "assets", "images", "image_assets"):
            child = value.get(key)
            if isinstance(child, list):
                values.extend(child)
        value = values
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise AssetError(f"{location} must be an array")
    result: set[str] = set()
    for index, item in enumerate(value):
        if isinstance(item, str):
            identifier = item
        elif isinstance(item, Mapping):
            identifier = item.get("element_id", item.get("visible_element_id", item.get("asset_id", item.get("id"))))
        else:
            identifier = None
        if not isinstance(identifier, str) or not identifier.strip():
            raise AssetError(f"{location}[{index}] has no element id")
        if identifier in result:
            raise AssetError(f"{location} contains duplicate element id: {identifier}")
        result.add(identifier)
    return result


def _registry_ids(registry: Mapping[str, Any]) -> set[str]:
    entries = registry.get("assets", registry.get("elements"))
    if not isinstance(entries, list):
        raise AssetError("registry.assets must be an array")
    result: set[str] = set()
    for index, item in enumerate(entries):
        if not isinstance(item, Mapping):
            raise AssetError(f"registry.assets[{index}] must be an object")
        identifier = item.get("element_id", item.get("visible_element_id", item.get("asset_id", item.get("id"))))
        if not isinstance(identifier, str) or not identifier.strip():
            raise AssetError(f"registry.assets[{index}] has no element id")
        if identifier in result:
            raise AssetError(f"registry contains duplicate element id: {identifier}")
        result.add(identifier)
    return result


def validate_registry(
    registry: Mapping[str, Any],
    design_element_ids: Iterable[str] | Mapping[str, Any],
    page_element_ids: Iterable[str] | Mapping[str, Any],
    *,
    project_root: Path | None = None,
    require_public_path: bool = False,
) -> None:
    """Require design source, page specification and registry to cover one set."""

    if not isinstance(registry, Mapping):
        raise AssetError("registry must be an object")
    if registry.get("schema_version", "2.0") != "2.0":
        raise AssetError("registry.schema_version must equal '2.0'")
    design_ids = _element_ids(design_element_ids, "design elements")
    page_ids = _element_ids(page_element_ids, "page elements")
    registry_ids = _registry_ids(registry)
    if design_ids != page_ids or design_ids != registry_ids:
        missing_from_registry = sorted(design_ids - registry_ids)
        extra_in_registry = sorted(registry_ids - design_ids)
        missing_from_page = sorted(design_ids - page_ids)
        extra_in_page = sorted(page_ids - design_ids)
        details = []
        if missing_from_registry:
            details.append(f"missing from registry: {', '.join(missing_from_registry)}")
        if extra_in_registry:
            details.append(f"extra in registry: {', '.join(extra_in_registry)}")
        if missing_from_page:
            details.append(f"missing from page specification: {', '.join(missing_from_page)}")
        if extra_in_page:
            details.append(f"extra in page specification: {', '.join(extra_in_page)}")
        raise AssetError("visible element coverage does not match: " + "; ".join(details))
    for index, entry in enumerate(registry.get("assets", registry.get("elements", []))):
        if not isinstance(entry, Mapping):
            raise AssetError(f"registry.assets[{index}] must be an object")
        implementation = entry.get("implementation")
        if implementation not in {
            "html_css",
            "svg",
            "existing_image",
            "generated_opaque_image",
            "generated_transparent_image",
            *_DYNAMIC_IMPLEMENTATIONS,
        }:
            raise AssetError(f"registry.assets[{index}].implementation is unsupported")
        if registry.get("confirmed") is True and implementation in {
            "existing_image",
            "generated_opaque_image",
            "generated_transparent_image",
        }:
            _validate_confirmed_image(
                entry,
                f"registry.assets[{index}]",
                project_root=project_root,
                require_public_path=require_public_path,
            )
        if implementation in _DYNAMIC_IMPLEMENTATIONS:
            _validate_dynamic_asset(
                entry,
                f"registry.assets[{index}]",
                project_root=project_root,
                require_public_path=require_public_path,
            )


def _validate_file_reference(
    value: Any,
    location: str,
    *,
    project_root: Path | None,
) -> None:
    if not isinstance(value, Mapping):
        raise AssetError(f"{location} must be an object")
    path_value = value.get("path")
    checksum = value.get("sha256")
    if not isinstance(path_value, str) or not path_value.strip() or "\\" in path_value:
        raise AssetError(f"{location}.path is unsafe")
    path = Path(path_value)
    if path.is_absolute() or "." in path.parts or ".." in path.parts:
        raise AssetError(f"{location}.path is unsafe")
    if not isinstance(checksum, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", checksum) is None:
        raise AssetError(f"{location}.sha256 is invalid")
    if project_root is None:
        return
    root = Path(project_root).resolve()
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise AssetError(f"{location}.path contains a symbolic link")
    if not current.is_file() or _sha256(current) != checksum:
        raise AssetError(f"{location}.path is missing or changed")


def _checked_edge_residue(
    image: Image.Image,
    declared: Any,
    location: str,
) -> None:
    """Recompute the edge check instead of trusting a recorded boolean."""

    if not isinstance(declared, Mapping):
        raise AssetError(f"{location}.checks.edge_residue must contain measured values")
    actual = analyze_edge_residue(image)
    expected_evidence = "sha256:" + hashlib.sha256(
        json.dumps(actual, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if declared.get("evidence_sha256") != expected_evidence:
        raise AssetError(f"{location}.checks.edge_residue evidence checksum does not match")
    for field, value in actual.items():
        if declared.get(field) != value:
            raise AssetError(f"{location}.checks.edge_residue {field} does not match the image")
    if actual["passed"] is not True:
        raise AssetError(f"{location}.checks.edge_residue found visible background residue")


def validate_model_3d_spec(
    entry: Mapping[str, Any],
    location: str = "model_3d",
    *,
    project_root: Path | None = None,
) -> str:
    """Validate the reproducible inputs behind a model asset.

    The file extension and a few booleans cannot tell a renderer how to place a
    mesh, shade it, map its textures, or select an animation.  Keep those
    decisions in one checked record and verify every referenced output file.
    """

    spec = entry.get("model_spec")
    if not isinstance(spec, Mapping):
        raise AssetError(f"{location}.model_spec is required")

    runtime = entry.get("runtime")
    source_files = entry.get("source_files")
    if not isinstance(runtime, Mapping) or runtime.get("format") not in {"glb", "gltf"}:
        raise AssetError(f"{location}.runtime format is not a supported model format")
    if runtime.get("external_references") is not False:
        raise AssetError(f"{location}.runtime.external_references must be false")
    source_paths = {
        reference.get("path")
        for reference in source_files or []
        if isinstance(reference, Mapping) and isinstance(reference.get("path"), str)
    }
    if not isinstance(runtime.get("entrypoint"), str) or not runtime["entrypoint"].strip():
        raise AssetError(f"{location}.runtime.entrypoint is missing")
    if runtime["entrypoint"] not in source_paths:
        raise AssetError(f"{location}.runtime.entrypoint is not bound to the model asset")
    content_status = "registered_only"
    if project_root is not None:
        content_status = "validated" if _validate_model_runtime_file(entry, location, project_root) else "registered_only"

    coordinate = spec.get("coordinate_system")
    if not isinstance(coordinate, Mapping):
        raise AssetError(f"{location}.model_spec.coordinate_system is required")
    if coordinate.get("handedness") not in {"left", "right"}:
        raise AssetError(f"{location}.model_spec.coordinate_system.handedness is invalid")
    if coordinate.get("unit") not in {"m", "cm", "mm", "unitless"}:
        raise AssetError(f"{location}.model_spec.coordinate_system.unit is invalid")
    up_axis = coordinate.get("up_axis")
    forward_axis = coordinate.get("forward_axis")
    if up_axis not in _AXES or forward_axis not in _AXES:
        raise AssetError(f"{location}.model_spec.coordinate_system axes are invalid")
    if up_axis[-1] == forward_axis[-1]:
        raise AssetError(f"{location}.model_spec.coordinate_system up and forward axes are parallel")
    origin_reference = coordinate.get("origin_reference")
    if origin_reference not in {"center", "base", "custom"}:
        raise AssetError(f"{location}.model_spec.coordinate_system.origin_reference is invalid")
    origin = coordinate.get("origin")
    scale = coordinate.get("scale")
    if not _number3(origin) or not _positive_number3(scale):
        raise AssetError(f"{location}.model_spec.coordinate_system origin or scale is invalid")

    reference_context = spec.get("reference_context")
    if not isinstance(reference_context, Mapping):
        raise AssetError(f"{location}.model_spec.reference_context is required")
    canvas_size = reference_context.get("canvas_size")
    if (
        not isinstance(canvas_size, Mapping)
        or not isinstance(canvas_size.get("width"), int)
        or isinstance(canvas_size.get("width"), bool)
        or canvas_size["width"] < 1
        or not isinstance(canvas_size.get("height"), int)
        or isinstance(canvas_size.get("height"), bool)
        or canvas_size["height"] < 1
    ):
        raise AssetError(f"{location}.model_spec.reference_context.canvas_size is invalid")
    if reference_context.get("projection") not in {"orthographic", "perspective"}:
        raise AssetError(f"{location}.model_spec.reference_context.projection is invalid")
    if (
        not isinstance(reference_context.get("scale"), (int, float))
        or isinstance(reference_context.get("scale"), bool)
        or reference_context["scale"] <= 0
    ):
        raise AssetError(f"{location}.model_spec.reference_context.scale is invalid")
    anchor = reference_context.get("anchor")
    if not isinstance(anchor, list) or len(anchor) != 2 or any(
        not isinstance(value, (int, float)) or isinstance(value, bool) for value in anchor
    ):
        raise AssetError(f"{location}.model_spec.reference_context.anchor is invalid")
    if not isinstance(reference_context.get("pose_id"), str) or not reference_context["pose_id"].strip():
        raise AssetError(f"{location}.model_spec.reference_context.pose_id is missing")
    if reference_context.get("background") not in {None, "transparent", "opaque"}:
        raise AssetError(f"{location}.model_spec.reference_context.background is invalid")

    views = entry.get("views")
    if not isinstance(views, list):
        raise AssetError(f"{location}.views is required")
    view_ids: set[str] = set()
    for index, view in enumerate(views):
        view_location = f"{location}.views[{index}]"
        if not isinstance(view, Mapping):
            raise AssetError(f"{view_location} is invalid")
        view_id = view.get("view")
        if not isinstance(view_id, str) or not view_id.strip() or view_id in view_ids:
            raise AssetError(f"{view_location}.view is invalid or duplicated")
        view_ids.add(view_id)
        _validate_file_reference(view.get("source_file"), f"{view_location}.source_file", project_root=project_root)
        view_context = view.get("reference_context")
        if not isinstance(view_context, Mapping) or dict(view_context) != dict(reference_context):
            raise AssetError(f"{view_location}.reference_context does not match model_spec.reference_context")

    geometry = spec.get("geometry")
    if not isinstance(geometry, Mapping):
        raise AssetError(f"{location}.model_spec.geometry is required")
    bounds = geometry.get("bounds")
    if not isinstance(bounds, Mapping) or not _number3(bounds.get("min")) or not _number3(bounds.get("max")):
        raise AssetError(f"{location}.model_spec.geometry.bounds is invalid")
    if any(float(low) >= float(high) for low, high in zip(bounds["min"], bounds["max"], strict=True)):
        raise AssetError(f"{location}.model_spec.geometry.bounds must have min below max")
    if geometry.get("normals") not in {"present", "generated"}:
        raise AssetError(f"{location}.model_spec.geometry.normals are missing")
    if geometry.get("uv") not in {"present", "generated", "absent"}:
        raise AssetError(f"{location}.model_spec.geometry.uv is invalid")
    for field in ("vertex_count", "triangle_count"):
        value = geometry.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise AssetError(f"{location}.model_spec.geometry.{field} is invalid")
    skinning = geometry.get("skinning")
    if not isinstance(skinning, Mapping):
        raise AssetError(f"{location}.model_spec.geometry.skinning is required")
    skinning_mode = skinning.get("mode")
    bind_pose = skinning.get("bind_pose")
    bone_count = skinning.get("bone_count")
    weights = skinning.get("weights")
    if skinning_mode not in {"none", "rigged"} or bind_pose not in {"none", "a_pose", "t_pose", "rest", "custom"}:
        raise AssetError(f"{location}.model_spec.geometry.skinning is invalid")
    if not isinstance(bone_count, int) or isinstance(bone_count, bool) or bone_count < 0:
        raise AssetError(f"{location}.model_spec.geometry.skinning.bone_count is invalid")
    if weights not in {"none", "normalized"}:
        raise AssetError(f"{location}.model_spec.geometry.skinning.weights is invalid")
    if skinning_mode == "none" and (bind_pose != "none" or bone_count != 0 or weights != "none"):
        raise AssetError(f"{location}.model_spec.geometry.skinning none mode is inconsistent")
    if skinning_mode == "rigged" and (bind_pose == "none" or bone_count < 1 or weights != "normalized"):
        raise AssetError(f"{location}.model_spec.geometry.skinning rigged mode is incomplete")

    materials = spec.get("materials")
    if not isinstance(materials, Mapping):
        raise AssetError(f"{location}.model_spec.materials is required")
    if materials.get("color_space") not in {"srgb", "display_p3"}:
        raise AssetError(f"{location}.model_spec.materials.color_space is invalid")
    if materials.get("alpha_mode") not in {"opaque", "mask", "blend"}:
        raise AssetError(f"{location}.model_spec.materials.alpha_mode is invalid")
    max_texture_size = materials.get("max_texture_size")
    if not isinstance(max_texture_size, int) or isinstance(max_texture_size, bool) or max_texture_size < 1:
        raise AssetError(f"{location}.model_spec.materials.max_texture_size is invalid")
    if materials.get("mipmap") not in {"required", "optional", "disabled"}:
        raise AssetError(f"{location}.model_spec.materials.mipmap is invalid")
    textures = materials.get("textures")
    if not isinstance(textures, list):
        raise AssetError(f"{location}.model_spec.materials.textures is invalid")
    texture_ids: set[str] = set()
    for index, texture in enumerate(textures):
        texture_location = f"{location}.model_spec.materials.textures[{index}]"
        if not isinstance(texture, Mapping):
            raise AssetError(f"{texture_location} is invalid")
        texture_id = texture.get("texture_id")
        if not isinstance(texture_id, str) or not texture_id.strip() or texture_id in texture_ids:
            raise AssetError(f"{texture_location}.texture_id is invalid or duplicated")
        texture_ids.add(texture_id)
        if texture.get("color_space") not in {"srgb", "display_p3", "linear"}:
            raise AssetError(f"{texture_location}.color_space is invalid")
        if texture.get("compression") not in {"none", "basisu", "ktx2", "png", "webp", "jpeg"}:
            raise AssetError(f"{texture_location}.compression is invalid")
        texture_size = texture.get("max_size")
        if not isinstance(texture_size, int) or isinstance(texture_size, bool) or texture_size < 1 or texture_size > max_texture_size:
            raise AssetError(f"{texture_location}.max_size exceeds the material budget")
        if not isinstance(texture.get("mipmap"), bool):
            raise AssetError(f"{texture_location}.mipmap is invalid")
        _validate_file_reference(texture.get("file"), f"{texture_location}.file", project_root=project_root)

    animations = spec.get("animations")
    if not isinstance(animations, Mapping) or not isinstance(animations.get("clips"), list):
        raise AssetError(f"{location}.model_spec.animations is required")
    clips = animations["clips"]
    clip_ids: set[str] = set()
    for index, clip in enumerate(clips):
        clip_location = f"{location}.model_spec.animations.clips[{index}]"
        if not isinstance(clip, Mapping):
            raise AssetError(f"{clip_location} is invalid")
        clip_id = clip.get("clip_id")
        if not isinstance(clip_id, str) or not clip_id.strip() or clip_id in clip_ids:
            raise AssetError(f"{clip_location}.clip_id is invalid or duplicated")
        clip_ids.add(clip_id)
        if not isinstance(clip.get("duration_ms"), (int, float)) or isinstance(clip.get("duration_ms"), bool) or clip["duration_ms"] <= 0:
            raise AssetError(f"{clip_location}.duration_ms is invalid")
        if not isinstance(clip.get("frame_rate"), (int, float)) or isinstance(clip.get("frame_rate"), bool) or clip["frame_rate"] <= 0:
            raise AssetError(f"{clip_location}.frame_rate is invalid")
        if not isinstance(clip.get("loop"), bool) or not isinstance(clip.get("end_frame"), str) or not clip["end_frame"].strip():
            raise AssetError(f"{clip_location} loop or end_frame is invalid")
        if clip.get("root_motion") not in {"none", "in_place", "allowed"} or clip.get("source") not in {"embedded", "external"}:
            raise AssetError(f"{clip_location} root_motion or source is invalid")
        source_files = clip.get("source_files", [])
        if not isinstance(source_files, list) or (clip.get("source") == "external" and not source_files):
            raise AssetError(f"{clip_location}.source_files is incomplete")
        for file_index, reference in enumerate(source_files):
            _validate_file_reference(reference, f"{clip_location}.source_files[{file_index}]", project_root=project_root)

    for state_index, state in enumerate(entry.get("states", [])):
        state_location = f"{location}.states[{state_index}]"
        if not isinstance(state, Mapping):
            raise AssetError(f"{state_location} is invalid")
        state_clips = state.get("animation_clip_ids")
        if not isinstance(state_clips, list) or any(not isinstance(clip_id, str) or clip_id not in clip_ids for clip_id in state_clips):
            raise AssetError(f"{state_location}.animation_clip_ids references an unknown clip")

    processing = spec.get("processing")
    if not isinstance(processing, Mapping) or not isinstance(processing.get("steps"), list) or not processing["steps"]:
        raise AssetError(f"{location}.model_spec.processing.steps is required")
    operations: set[str] = set()
    step_ids: set[str] = set()
    processing_output_paths: set[str] = set()
    validation_output_paths: set[str] = set()
    available_paths: set[str] = set()

    def add_reference_path(reference: Any, reference_location: str) -> None:
        if isinstance(reference, Mapping) and isinstance(reference.get("path"), str):
            available_paths.add(reference["path"])
        else:
            raise AssetError(f"{reference_location} is invalid")

    for reference in source_files or []:
        add_reference_path(reference, f"{location}.source_files")
    for state in entry.get("states", []):
        if isinstance(state, Mapping):
            for reference in state.get("source_files", []):
                add_reference_path(reference, f"{location}.states.source_files")
    for view in entry.get("views", []):
        if isinstance(view, Mapping):
            add_reference_path(view.get("source_file"), f"{location}.views.source_file")
    for texture in textures:
        add_reference_path(texture.get("file"), f"{location}.model_spec.materials.texture.file")
    for clip in clips:
        for reference in clip.get("source_files", []):
            add_reference_path(reference, f"{location}.model_spec.animations.source_files")

    for index, step in enumerate(processing["steps"]):
        step_location = f"{location}.model_spec.processing.steps[{index}]"
        if not isinstance(step, Mapping):
            raise AssetError(f"{step_location} is invalid")
        step_id = step.get("step_id")
        operation = step.get("operation")
        if not isinstance(step_id, str) or not step_id.strip() or step_id in step_ids:
            raise AssetError(f"{step_location}.step_id is invalid or duplicated")
        if operation not in _MODEL_OPERATIONS:
            raise AssetError(f"{step_location}.operation is invalid")
        if not isinstance(step.get("tool"), str) or not step["tool"].strip() or not isinstance(step.get("tool_version"), str) or not step["tool_version"].strip():
            raise AssetError(f"{step_location}.tool or tool_version is missing")
        if (
            "parameters" not in step
            or not isinstance(step.get("inputs"), list)
            or not step["inputs"]
            or not isinstance(step.get("outputs"), list)
            or not step["outputs"]
        ):
            raise AssetError(f"{step_location}.parameters, inputs or outputs is missing")
        step_ids.add(step_id)
        operations.add(operation)
        for input_index, reference in enumerate(step["inputs"]):
            input_location = f"{step_location}.inputs[{input_index}]"
            _validate_file_reference(reference, input_location, project_root=project_root)
            input_path = reference.get("path") if isinstance(reference, Mapping) else None
            if input_path not in available_paths:
                raise AssetError(f"{input_location} is not a declared source or previous output")
        for output_index, reference in enumerate(step["outputs"]):
            _validate_file_reference(reference, f"{step_location}.outputs[{output_index}]", project_root=project_root)
            if isinstance(reference, Mapping) and isinstance(reference.get("path"), str):
                processing_output_paths.add(reference["path"])
                available_paths.add(reference["path"])
                if operation == "validate":
                    validation_output_paths.add(reference["path"])
    required_operations = {"convert_model", "validate"}
    if textures:
        required_operations.add("compress_texture")
    if skinning_mode == "rigged":
        required_operations.add("bind_skeleton")
    if clips:
        required_operations.add("export_animation")
    if not required_operations.issubset(operations):
        missing = ", ".join(sorted(required_operations - operations))
        raise AssetError(f"{location}.model_spec.processing is missing operations: {missing}")
    if runtime["entrypoint"] not in processing_output_paths or runtime["entrypoint"] not in validation_output_paths:
        raise AssetError(f"{location}.model_spec.processing outputs do not contain the runtime entrypoint")

    checks = spec.get("checks")
    if not isinstance(checks, Mapping) or any(checks.get(field) is not True for field in ("geometry", "materials", "textures", "animations", "processing", "fallback")):
        raise AssetError(f"{location}.model_spec.checks are incomplete")
    return content_status


def _number3(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 3 and all(
        isinstance(item, (int, float)) and not isinstance(item, bool) for item in value
    )


def _positive_number3(value: Any) -> bool:
    return _number3(value) and all(float(item) > 0 for item in value)


def _validate_model_runtime_file(entry: Mapping[str, Any], location: str, project_root: Path) -> bool:
    """Perform the format checks that are possible without a WebGL loader."""

    runtime = entry.get("runtime", {})
    source_files = entry.get("source_files", [])
    model_reference = None
    if isinstance(source_files, list):
        model_reference = next(
            (reference for reference in source_files if isinstance(reference, Mapping) and reference.get("path") == runtime.get("entrypoint")),
            source_files[0] if source_files else None,
        )
    if not isinstance(model_reference, Mapping):
        raise AssetError(f"{location}.source_files has no model file")
    for index, reference in enumerate(source_files if isinstance(source_files, list) else []):
        _validate_file_reference(reference, f"{location}.source_files[{index}]", project_root=project_root)
    source_file_values = source_files if isinstance(source_files, list) else []
    declared_model_paths = {
        reference.get("path")
        for reference in source_file_values
        if isinstance(reference, Mapping) and isinstance(reference.get("path"), str)
    }
    model_path = Path(project_root) / model_reference["path"]
    try:
        payload = model_path.read_bytes()
    except OSError as exc:
        raise AssetError(f"{location}.model file cannot be read") from exc
    if runtime.get("format") == "glb":
        if len(payload) < 12 or payload[:4] != b"glTF" or int.from_bytes(payload[4:8], "little") != 2:
            raise AssetError(f"{location}.model file is not a GLB 2 file")
        declared_length = int.from_bytes(payload[8:12], "little")
        if declared_length != len(payload):
            raise AssetError(f"{location}.model GLB length does not match the file")
        if len(payload) == 12:
            # A valid header without JSON or binary chunks is only a registered
            # file. It cannot prove that a renderer can read a model.
            return False
        document, binary_chunks = _read_glb_chunks(payload, location)
        if document is None:
            # A header-only GLB is a registered file, not proof that a model
            # can be inspected or loaded by a renderer.
            return False
    else:
        binary_chunks = []
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AssetError(f"{location}.model file is not valid glTF JSON") from exc
        if not isinstance(document, Mapping) or not isinstance(document.get("asset"), Mapping) or not document["asset"].get("version"):
            raise AssetError(f"{location}.model glTF document has no asset version")

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            uri = value.get("uri")
            if isinstance(uri, str) and uri:
                if uri.startswith(("http://", "https://", "data:")) or uri.startswith("/"):
                    raise AssetError(f"{location}.model glTF contains an external URI")
                if "\\" in uri or "." in Path(uri).parts or ".." in Path(uri).parts:
                    raise AssetError(f"{location}.model glTF URI is outside the project")
                uri_path = _local_model_uri(uri, model_path.parent, project_root, location)
                relative_uri = uri_path.relative_to(Path(project_root)).as_posix()
                if relative_uri not in declared_model_paths:
                    raise AssetError(f"{location}.model URI is not registered in source_files")
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(document)
    buffers = _load_model_buffers(
        document,
        binary_chunks,
        model_path.parent,
        project_root,
        location,
    )
    _validate_model_document_content(entry, document, location)
    _validate_model_buffers(document, buffers, location)
    return True


def _read_glb_json(payload: bytes, location: str) -> Mapping[str, Any] | None:
    """Read the JSON chunk from a GLB without depending on a 3D runtime."""

    if len(payload) == 12:
        return None
    document, _ = _read_glb_chunks(payload, location)
    return document


def _read_glb_chunks(payload: bytes, location: str) -> tuple[Mapping[str, Any] | None, list[bytes]]:
    """Read JSON and binary chunks while preserving the bytes used by accessors."""

    offset = 12
    document: Mapping[str, Any] | None = None
    binary_chunks: list[bytes] = []
    while offset < len(payload):
        if offset + 8 > len(payload):
            raise AssetError(f"{location}.model GLB chunk header is truncated")
        chunk_length, chunk_type = struct.unpack_from("<I4s", payload, offset)
        offset += 8
        end = offset + chunk_length
        if end > len(payload):
            raise AssetError(f"{location}.model GLB chunk exceeds the file")
        chunk = payload[offset:end]
        offset = end
        if chunk_type == b"JSON":
            try:
                value = json.loads(chunk.decode("utf-8").rstrip(" \t\r\n\x00"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise AssetError(f"{location}.model GLB JSON chunk is invalid") from exc
            if not isinstance(value, Mapping):
                raise AssetError(f"{location}.model GLB JSON chunk is not an object")
            document = value
        elif chunk_type == b"BIN\x00":
            binary_chunks.append(chunk)
    if document is None:
        raise AssetError(f"{location}.model GLB has no JSON chunk")
    if not isinstance(document.get("asset"), Mapping) or not document["asset"].get("version"):
        raise AssetError(f"{location}.model glTF document has no asset version")
    return document, binary_chunks


_COMPONENT_SIZES = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
_TYPE_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}


def _local_model_uri(uri: Any, model_dir: Path, root: Path, location: str) -> Path:
    if not isinstance(uri, str) or not uri or "\\" in uri:
        raise AssetError(f"{location}.model URI is invalid")
    relative = Path(uri)
    if relative.is_absolute() or "." in relative.parts or ".." in relative.parts:
        raise AssetError(f"{location}.model URI is outside the project")
    path = model_dir / relative
    try:
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise AssetError(f"{location}.model URI is outside the project") from exc
    if not path.is_file() or path.is_symlink():
        raise AssetError(f"{location}.model URI file is missing")
    return path


def _load_model_buffers(
    document: Mapping[str, Any],
    binary_chunks: list[bytes],
    model_dir: Path,
    root: Path,
    location: str,
) -> list[bytes]:
    raw_buffers = document.get("buffers", [])
    if not isinstance(raw_buffers, list):
        raise AssetError(f"{location}.model buffers are invalid")
    buffers: list[bytes] = []
    for index, buffer in enumerate(raw_buffers):
        if not isinstance(buffer, Mapping) or not isinstance(buffer.get("byteLength"), int) or buffer["byteLength"] < 0:
            raise AssetError(f"{location}.model buffers[{index}] is invalid")
        uri = buffer.get("uri")
        if uri is None:
            if len(binary_chunks) != 1:
                raise AssetError(f"{location}.model buffers[{index}] has no unique GLB binary chunk")
            data = binary_chunks[0]
        else:
            data = _local_model_uri(uri, model_dir, root, f"{location}.model buffers[{index}]").read_bytes()
        if len(data) < buffer["byteLength"]:
            raise AssetError(f"{location}.model buffers[{index}] are shorter than byteLength")
        buffers.append(data)
    if binary_chunks and not raw_buffers:
        raise AssetError(f"{location}.model has a binary chunk but no buffer declaration")
    return buffers


def _validate_model_buffers(document: Mapping[str, Any], buffers: list[bytes], location: str) -> None:
    """Check that declared geometry and animation accessors fit real bytes."""

    views = document.get("bufferViews", [])
    accessors = document.get("accessors", [])
    if not isinstance(views, list) or not isinstance(accessors, list):
        raise AssetError(f"{location}.model buffers or accessors are invalid")
    for index, view in enumerate(views):
        if not isinstance(view, Mapping):
            raise AssetError(f"{location}.model bufferViews[{index}] is invalid")
        buffer_index = view.get("buffer")
        offset = view.get("byteOffset", 0)
        length = view.get("byteLength")
        stride = view.get("byteStride")
        if (
            not isinstance(buffer_index, int)
            or buffer_index < 0
            or buffer_index >= len(buffers)
            or not isinstance(offset, int)
            or offset < 0
            or not isinstance(length, int)
            or length < 0
            or (stride is not None and (not isinstance(stride, int) or stride < 4 or stride > 252))
            or offset + length > len(buffers[buffer_index])
        ):
            raise AssetError(f"{location}.model bufferViews[{index}] exceeds the binary data")
    for index, accessor in enumerate(accessors):
        if not isinstance(accessor, Mapping):
            raise AssetError(f"{location}.model accessors[{index}] is invalid")
        view_index = accessor.get("bufferView")
        count = accessor.get("count")
        component_size = _COMPONENT_SIZES.get(accessor.get("componentType"))
        component_count = _TYPE_COMPONENTS.get(accessor.get("type"))
        accessor_offset = accessor.get("byteOffset", 0)
        if (
            not isinstance(view_index, int)
            or view_index < 0
            or view_index >= len(views)
            or not isinstance(count, int)
            or count < 1
            or component_size is None
            or component_count is None
            or not isinstance(accessor_offset, int)
            or accessor_offset < 0
        ):
            raise AssetError(f"{location}.model accessors[{index}] is incomplete")
        view = views[view_index]
        element_size = component_size * component_count
        stride = view.get("byteStride", element_size)
        required = accessor_offset + (count - 1) * stride + element_size
        if stride < element_size or required > view["byteLength"]:
            raise AssetError(f"{location}.model accessors[{index}] exceed their bufferView")


def inspect_model_content(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return a deterministic summary of the parts a renderer consumes."""

    accessors = document.get("accessors", [])
    meshes = document.get("meshes", [])
    vertex_count = 0
    triangle_count = 0
    bounds_min: list[float] | None = None
    bounds_max: list[float] | None = None
    for mesh in meshes if isinstance(meshes, list) else []:
        if not isinstance(mesh, Mapping):
            continue
        for primitive in mesh.get("primitives", []) if isinstance(mesh.get("primitives"), list) else []:
            if not isinstance(primitive, Mapping):
                continue
            attributes = primitive.get("attributes", {})
            position_index = attributes.get("POSITION") if isinstance(attributes, Mapping) else None
            accessor = accessors[position_index] if isinstance(position_index, int) and isinstance(accessors, list) and position_index < len(accessors) else None
            count = int(accessor.get("count", 0)) if isinstance(accessor, Mapping) and isinstance(accessor.get("count"), int) else 0
            vertex_count += count
            if isinstance(accessor, Mapping) and isinstance(accessor.get("min"), list) and isinstance(accessor.get("max"), list):
                minimum = [float(value) for value in accessor["min"][:3]]
                maximum = [float(value) for value in accessor["max"][:3]]
                if len(minimum) == 3 and len(maximum) == 3:
                    bounds_min = minimum if bounds_min is None else [min(left, right) for left, right in zip(bounds_min, minimum)]
                    bounds_max = maximum if bounds_max is None else [max(left, right) for left, right in zip(bounds_max, maximum)]
            mode = primitive.get("mode", 4)
            indices_index = primitive.get("indices")
            index_accessor = accessors[indices_index] if isinstance(indices_index, int) and isinstance(accessors, list) and indices_index < len(accessors) else None
            index_count = int(index_accessor.get("count", count)) if isinstance(index_accessor, Mapping) else count
            if mode == 4:
                triangle_count += index_count // 3
            elif mode in {5, 6}:
                triangle_count += max(0, index_count - 2)
    skins = document.get("skins", [])
    bone_count = max(
        [len(item.get("joints", [])) for item in skins if isinstance(item, Mapping) and isinstance(item.get("joints"), list)]
        or [0]
    )
    animations = document.get("animations", [])
    animation_durations: list[float] = []
    for animation in animations if isinstance(animations, list) else []:
        maximum = 0.0
        if isinstance(animation, Mapping):
            for sampler in animation.get("samplers", []) if isinstance(animation.get("samplers"), list) else []:
                if not isinstance(sampler, Mapping):
                    continue
                input_index = sampler.get("input")
                accessor = accessors[input_index] if isinstance(input_index, int) and isinstance(accessors, list) and input_index < len(accessors) else None
                if isinstance(accessor, Mapping) and isinstance(accessor.get("max"), list) and accessor["max"]:
                    maximum = max(maximum, float(accessor["max"][0]) * 1000)
        animation_durations.append(maximum)
    summary: dict[str, Any] = {
        "inspector": "gltf-content-inspector",
        "inspector_version": "1",
        "vertex_count": vertex_count,
        "triangle_count": triangle_count,
        "material_count": len(document.get("materials", [])) if isinstance(document.get("materials"), list) else 0,
        "texture_count": len(document.get("textures", [])) if isinstance(document.get("textures"), list) else 0,
        "bone_count": bone_count,
        "animation_count": len(animations) if isinstance(animations, list) else 0,
        "animation_durations_ms": animation_durations,
    }
    if bounds_min is not None and bounds_max is not None:
        summary["bounds"] = {"min": bounds_min, "max": bounds_max}
    summary["summary_sha256"] = "sha256:" + hashlib.sha256(
        json.dumps({key: value for key, value in summary.items() if key != "summary_sha256"}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return summary


def _validate_model_document_content(entry: Mapping[str, Any], document: Mapping[str, Any], location: str) -> None:
    summary = inspect_model_content(document)
    geometry = entry.get("model_spec", {}).get("geometry", {})
    if isinstance(geometry, Mapping):
        for field in ("vertex_count", "triangle_count"):
            declared = geometry.get(field)
            if isinstance(declared, int) and summary[field] != declared:
                raise AssetError(f"{location}.model content {field} does not match model_spec")
        bounds = geometry.get("bounds")
        if isinstance(bounds, Mapping) and "bounds" in summary:
            for side in ("min", "max"):
                declared = bounds.get(side)
                actual = summary["bounds"].get(side)
                if isinstance(declared, list) and isinstance(actual, list) and any(abs(float(left) - float(right)) > 1e-6 for left, right in zip(declared, actual)):
                    raise AssetError(f"{location}.model content bounds do not match model_spec")
        skinning = geometry.get("skinning")
        if isinstance(skinning, Mapping) and isinstance(skinning.get("bone_count"), int) and skinning["bone_count"] != summary["bone_count"]:
            raise AssetError(f"{location}.model content bone_count does not match model_spec")
    materials = entry.get("model_spec", {}).get("materials", {})
    if isinstance(materials, Mapping) and isinstance(materials.get("textures"), list) and len(materials["textures"]) != summary["texture_count"]:
        raise AssetError(f"{location}.model content texture_count does not match model_spec")
    animations = entry.get("model_spec", {}).get("animations", {})
    if isinstance(animations, Mapping) and isinstance(animations.get("clips"), list):
        clips = animations["clips"]
        if len(clips) != summary["animation_count"]:
            raise AssetError(f"{location}.model content animation_count does not match model_spec")
        for clip, actual_duration in zip(clips, summary["animation_durations_ms"], strict=True):
            if isinstance(clip, Mapping) and actual_duration > 0 and abs(float(clip.get("duration_ms", 0)) - actual_duration) > 1e-3:
                raise AssetError(f"{location}.model content animation duration does not match model_spec")
    declared_summary = entry.get("model_spec", {}).get("content_summary")
    if isinstance(declared_summary, Mapping):
        for field, value in declared_summary.items():
            if field in summary and summary[field] != value:
                raise AssetError(f"{location}.model content summary {field} does not match model")


def _validate_dynamic_asset(
    entry: Mapping[str, Any],
    location: str,
    *,
    project_root: Path | None,
    require_public_path: bool,
) -> None:
    """Check that a dynamic asset has executable states and no hidden inputs."""

    implementation = entry.get("implementation")
    required = {"asset_key", "asset_type", "source_files", "runtime", "states", "fallback_asset_key"}
    missing = sorted(required - set(entry))
    if missing:
        raise AssetError(f"{location} is missing dynamic asset fields: {', '.join(missing)}")
    if entry.get("asset_type") != implementation:
        raise AssetError(f"{location}.asset_type does not match implementation")
    if not isinstance(entry.get("fallback_asset_key"), str) or not entry["fallback_asset_key"].strip():
        raise AssetError(f"{location}.fallback_asset_key is required")

    source_files = entry.get("source_files")
    if not isinstance(source_files, list) or not source_files:
        raise AssetError(f"{location}.source_files must be a non-empty array")
    for index, reference in enumerate(source_files):
        _validate_file_reference(reference, f"{location}.source_files[{index}]", project_root=project_root)

    runtime = entry.get("runtime")
    if not isinstance(runtime, Mapping):
        raise AssetError(f"{location}.runtime must be an object")
    for field in ("format", "version", "entrypoint"):
        if not isinstance(runtime.get(field), str) or not runtime[field].strip():
            raise AssetError(f"{location}.runtime.{field} must be a non-empty string")
    if runtime.get("external_references") is not False:
        raise AssetError(f"{location}.runtime.external_references must be false")
    allowed_formats = {
        "state_images": {"png", "webp"},
        "sequence": {"png", "webp"},
        "rive": {"rive"},
        "lottie": {"lottie"},
        "model_3d": {"glb", "gltf"},
        "procedural": {"procedural"},
    }
    if runtime.get("format") not in allowed_formats[implementation]:
        raise AssetError(f"{location}.runtime.format does not match implementation")

    states = entry.get("states")
    if not isinstance(states, list) or not states:
        raise AssetError(f"{location}.states must be a non-empty array")
    state_ids: set[str] = set()
    for index, state in enumerate(states):
        state_location = f"{location}.states[{index}]"
        if not isinstance(state, Mapping):
            raise AssetError(f"{state_location} must be an object")
        state_id = state.get("state_id")
        if not isinstance(state_id, str) or not state_id.strip() or state_id in state_ids:
            raise AssetError(f"{state_location}.state_id is invalid or duplicated")
        state_ids.add(state_id)
        state_files = state.get("source_files")
        if not isinstance(state_files, list) or not state_files:
            raise AssetError(f"{state_location}.source_files must be a non-empty array")
        for file_index, reference in enumerate(state_files):
            _validate_file_reference(reference, f"{state_location}.source_files[{file_index}]", project_root=project_root)
        if implementation in _TWO_D_ASSETS and state.get("transparent_background") is not True:
            raise AssetError(f"{state_location}.transparent_background must be true")
        checks = state.get("checks")
        if not isinstance(checks, Mapping):
            raise AssetError(f"{state_location}.checks must be an object")
        for check in ("dimensions", "alpha", "anchors"):
            if implementation in _TWO_D_ASSETS and checks.get(check) is not True:
                raise AssetError(f"{state_location}.checks.{check} must be true")
        if implementation in _TWO_D_ASSETS and project_root is None and checks.get("edge_residue") not in (True, None):
            if not isinstance(checks.get("edge_residue"), Mapping):
                raise AssetError(f"{state_location}.checks.edge_residue is invalid")
        if implementation in {"state_images", "sequence"}:
            if not isinstance(state.get("frame_count"), int) or state["frame_count"] < 1:
                raise AssetError(f"{state_location}.frame_count must be positive")
            if state["frame_count"] != len(state_files):
                raise AssetError(f"{state_location}.frame_count does not match source_files")
            if not isinstance(state.get("frame_rate"), (int, float)) or state["frame_rate"] <= 0:
                raise AssetError(f"{state_location}.frame_rate must be positive")
            if not isinstance(state.get("loop"), bool):
                raise AssetError(f"{state_location}.loop must be boolean")
            frame_size = state.get("frame_size")
            if (
                not isinstance(frame_size, Mapping)
                or not isinstance(frame_size.get("width"), int)
                or isinstance(frame_size.get("width"), bool)
                or frame_size["width"] <= 0
                or not isinstance(frame_size.get("height"), int)
                or isinstance(frame_size.get("height"), bool)
                or frame_size["height"] <= 0
            ):
                raise AssetError(f"{state_location}.frame_size must contain positive width and height")
            anchor = state.get("anchor")
            if (
                not isinstance(anchor, list)
                or len(anchor) != 2
                or any(not isinstance(value, (int, float)) or isinstance(value, bool) for value in anchor)
            ):
                raise AssetError(f"{state_location}.anchor must contain two numbers")
            if project_root is not None:
                expected_size = (frame_size["width"], frame_size["height"])
                edge_residue = state.get("checks", {}).get("edge_residue") if isinstance(state.get("checks"), Mapping) else None
                edge_frames = edge_residue.get("frames") if isinstance(edge_residue, Mapping) else None
                if not isinstance(edge_frames, list) or len(edge_frames) != len(state_files):
                    raise AssetError(f"{state_location}.checks.edge_residue must cover every frame")
                for file_index, reference in enumerate(state_files):
                    image_path = Path(project_root) / reference["path"]
                    try:
                        with Image.open(image_path) as image:
                            actual_size = image.size
                            has_alpha = "A" in image.getbands() or (
                                image.mode == "P" and "transparency" in image.info
                            )
                            image.verify()
                    except Exception as exc:
                        raise AssetError(
                            f"{state_location}.source_files[{file_index}] cannot be decoded"
                        ) from exc
                    if actual_size != expected_size:
                        raise AssetError(
                            f"{state_location}.source_files[{file_index}] dimensions do not match frame_size"
                        )
                    if not has_alpha:
                        raise AssetError(
                            f"{state_location}.source_files[{file_index}] has no transparent channel"
                        )
                    with Image.open(image_path) as image:
                        _checked_edge_residue(image, edge_frames[file_index], f"{state_location}.source_files[{file_index}]")

        if implementation in _TWO_D_ASSETS:
            signatures = {
                (
                    state.get("frame_size", {}).get("width") if isinstance(state.get("frame_size"), Mapping) else None,
                    state.get("frame_size", {}).get("height") if isinstance(state.get("frame_size"), Mapping) else None,
                    tuple(state.get("anchor", [])) if isinstance(state.get("anchor"), list) else None,
                )
                for state in states
                if isinstance(state, Mapping)
            }
            if len(signatures) > 1:
                raise AssetError(f"{location}.states must use one frame size and anchor")

    if implementation == "model_3d":
        views = entry.get("views")
        view_ids = {item.get("view") for item in views if isinstance(item, Mapping)} if isinstance(views, list) else set()
        if (
            not isinstance(views, list)
            or len(view_ids) < 3
            or not {"front", "back"}.issubset(view_ids)
            or not ({"left", "right"} & view_ids)
        ):
            raise AssetError(f"{location}.views needs front, side and back reference views")
        for index, view in enumerate(views):
            if not isinstance(view, Mapping):
                raise AssetError(f"{location}.views[{index}] must be an object")
            _validate_file_reference(view.get("source_file"), f"{location}.views[{index}].source_file", project_root=project_root)
        checks = entry.get("checks")
        if not isinstance(checks, Mapping):
            raise AssetError(f"{location}.checks must be an object")
        for check in ("geometry", "materials", "textures", "fallback"):
            if checks.get(check) is not True:
                raise AssetError(f"{location}.checks.{check} must be true")
        validate_model_3d_spec(entry, location, project_root=project_root)

    if require_public_path and implementation != "procedural":
        public_path = entry.get("public_path")
        if not isinstance(public_path, str) or not public_path:
            raise AssetError(f"{location}.public_path is required")
        public = Path(public_path)
        if public.is_absolute() or "." in public.parts or ".." in public.parts or "\\" in public_path:
            raise AssetError(f"{location}.public_path is unsafe")


def _validate_confirmed_image(
    entry: Mapping[str, Any],
    location: str,
    *,
    project_root: Path | None,
    require_public_path: bool = False,
) -> None:
    """Require a confirmed image to be a real, content-bound file.

    A draft registry may describe a proposed image before the file exists.  A
    confirmed registry is different: the frontend and completion checks must
    be able to open the exact file whose dimensions and checksum were recorded.
    """

    required = {"source_kind", "source_path", "sha256", "width", "height", "mode", "has_alpha", "used_in", "requirement_ids", "checks"}
    missing = sorted(required - set(entry))
    if missing:
        raise AssetError(f"{location} is missing confirmed image fields: {', '.join(missing)}")
    implementation = entry.get("implementation")
    if entry.get("source_kind") != implementation:
        raise AssetError(f"{location}.source_kind does not match implementation")
    source_path = entry.get("source_path")
    if not isinstance(source_path, str) or not source_path.strip() or "\\" in source_path:
        raise AssetError(f"{location}.source_path is unsafe")
    public_path = entry.get("public_path")
    if require_public_path and (not isinstance(public_path, str) or not public_path):
        raise AssetError(f"{location}.public_path is required for a published image")
    if public_path is not None:
        if not isinstance(public_path, str):
            raise AssetError(f"{location}.public_path is unsafe")
        public = Path(public_path)
        if public.is_absolute() or ".." in public.parts or "." in public.parts or "\\" in public_path:
            raise AssetError(f"{location}.public_path is unsafe")
    if not isinstance(entry.get("sha256"), str) or re.fullmatch(r"sha256:[0-9a-f]{64}", entry["sha256"]) is None:
        raise AssetError(f"{location}.sha256 is invalid")
    for field in ("width", "height"):
        value = entry.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise AssetError(f"{location}.{field} must be a positive integer")
    if not isinstance(entry.get("mode"), str) or not entry["mode"].strip():
        raise AssetError(f"{location}.mode must be a non-empty string")
    if not isinstance(entry.get("has_alpha"), bool):
        raise AssetError(f"{location}.has_alpha must be a boolean")
    for field in ("used_in", "requirement_ids"):
        value = entry.get(field)
        if not isinstance(value, list) or not value:
            raise AssetError(f"{location}.{field} must be a non-empty array")
        _strings(value, f"{location}.{field}")
    checks = entry.get("checks")
    if not isinstance(checks, Mapping):
        raise AssetError(f"{location}.checks must be an object")
    for field in ("decoded", "dimensions", "path"):
        if checks.get(field) is not True:
            raise AssetError(f"{location}.checks.{field} must be true")
    if checks.get("source_changed") is not False:
        raise AssetError(f"{location}.checks.source_changed must be false")
    if implementation == "generated_transparent_image":
        if entry.get("has_alpha") is not True or checks.get("alpha") is not True:
            raise AssetError(f"{location} must record a transparent image check")

    if project_root is None:
        return
    root = Path(project_root).resolve()
    raw = Path(source_path)
    if raw.is_absolute():
        path = raw
    else:
        if "." in raw.parts or ".." in raw.parts:
            raise AssetError(f"{location}.source_path is unsafe")
        path = root / raw
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise AssetError(f"{location}.source_path must stay inside the project") from exc
    current = root
    relative = resolved.relative_to(root)
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise AssetError(f"{location}.source_path contains a symbolic link")
    if path.is_symlink() or not resolved.is_file():
        raise AssetError(f"{location}.source_path is not a regular file")
    path = resolved
    if _sha256(path) != entry["sha256"]:
        raise AssetError(f"{location}.source_path checksum does not match")
    try:
        with Image.open(path) as image:
            actual_size = image.size
            actual_mode = image.mode
            actual_alpha = "A" in image.getbands() or (actual_mode == "P" and "transparency" in image.info)
            image.verify()
    except Exception as exc:
        raise AssetError(f"{location}.source_path cannot be decoded") from exc
    if actual_size != (entry["width"], entry["height"]) or actual_mode != entry["mode"] or bool(actual_alpha) != entry["has_alpha"]:
        raise AssetError(f"{location} metadata does not match the source file")


def build_registry(
    *,
    project_id: str,
    design_element_ids: Iterable[str] | Mapping[str, Any],
    page_element_ids: Iterable[str] | Mapping[str, Any],
    assets: Sequence[Mapping[str, Any]],
    revision: int = 1,
) -> dict[str, Any]:
    """Create a registry and validate its visible-element coverage."""

    if not isinstance(project_id, str) or not project_id.strip():
        raise AssetError("project_id must be a non-empty string")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise AssetError("revision must be a non-negative integer")
    if not isinstance(assets, Sequence) or isinstance(assets, (str, bytes)):
        raise AssetError("assets must be an array")
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(assets):
        if not isinstance(raw, Mapping):
            raise AssetError(f"assets[{index}] must be an object")
        entry = dict(raw)
        identifier = entry.get("element_id", entry.get("visible_element_id", entry.get("asset_id", entry.get("id"))))
        if not isinstance(identifier, str) or not identifier.strip():
            raise AssetError(f"assets[{index}] has no element id")
        entry["element_id"] = identifier
        normalized.append(entry)
    registry = {
        "schema_version": "2.0",
        "project_id": project_id,
        "revision": revision,
        "assets": normalized,
    }
    validate_registry(registry, design_element_ids, page_element_ids)
    return registry


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def import_image(
    path: Path,
    *,
    asset_id: str,
    used_in: Iterable[str] = (),
    requirement_ids: Iterable[str] = (),
    source_kind: str = "existing_image",
    permission: str | None = None,
) -> dict[str, Any]:
    """Read an image once and return a content-bound source record."""

    source = Path(path)
    if not isinstance(asset_id, str) or not asset_id.strip():
        raise AssetError("asset_id must be a non-empty string")
    if source.is_symlink() or not source.is_file():
        raise AssetError("image source must be a regular file")
    try:
        with Image.open(source) as image:
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > 100_000_000:
                raise AssetError("image dimensions are outside the supported range")
            mode = image.mode
            has_alpha = "A" in image.getbands() or (mode == "P" and "transparency" in image.info)
            image.verify()
    except Exception as exc:
        raise AssetError(f"image cannot be decoded: {source}") from exc
    if source_kind not in {
        "existing_image",
        "generated_opaque_image",
        "generated_transparent_image",
    }:
        raise AssetError("source_kind is unsupported")
    used = _strings(used_in, "used_in")
    requirements = _strings(requirement_ids, "requirement_ids")
    return {
        "schema_version": "2.0",
        "asset_id": asset_id,
        "source_kind": source_kind,
        "source_path": str(source),
        "sha256": _sha256(source),
        "width": width,
        "height": height,
        "mode": mode,
        "has_alpha": bool(has_alpha),
        "used_in": used,
        "requirement_ids": requirements,
        "permission": permission,
        "checks": {
            "decoded": True,
            "source_changed": False,
            "dimensions": True,
            "path": True,
            "alpha": bool(has_alpha),
        },
    }


__all__ = [
    "AssetError",
    "build_registry",
    "import_image",
    "inspect_model_content",
    "register_image",
    "validate_model_3d_spec",
    "validate_asset_registry",
    "validate_registry",
]

validate_asset_registry = validate_registry
register_image = import_image
