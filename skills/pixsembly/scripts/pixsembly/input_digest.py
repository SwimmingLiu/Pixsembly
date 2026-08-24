"""Build a digest for every input that can change a complex-page result."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import canonical_json, sha256_file


INPUT_DIGEST_VERSION = "1.0"

_FILE_REFERENCE_KEYS = {
    "path",
    "source_path",
    "entrypoint",
    "font_file",
    "runtime_file",
    "public_path",
}

# These fields are produced after the input has been consumed.  Keeping them
# out of the input projection prevents a run result from becoming the input to
# the next run.  Fields such as ``evidence`` are only runtime output when they
# occur inside a result record; the same word may be a valid design input.
_ALWAYS_RUNTIME_OUTPUT_KEYS = {
    "performance_observation",
    "runtime_receipt",
    "receipt",
    "signature",
    "key_id",
    "receipt_payload_sha256",
    "renderer_receipt_path",
    "renderer_receipt_sha256",
}

_RUNTIME_EVIDENCE_CONTEXT_KEYS = {
    "result",
    "results",
    "case_result",
    "case_results",
    "verification_result",
    "verification_results",
    "lifecycle_observation",
    "lifecycle_observations",
    "performance_observation",
    "runtime_receipt",
    "receipt",
    "evidence",
    "result",
    "results",
}


def _input_projection(value: Any, context: tuple[str, ...] = ()) -> Any:
    """Keep only declarative input fields from a structured record."""

    if isinstance(value, Mapping):
        return {
            str(key): _input_projection(item, (*context, str(key)))
            for key, item in value.items()
            if key not in _ALWAYS_RUNTIME_OUTPUT_KEYS
            and not (
                key in {"evidence", "evidence_path"}
                and any(parent in _RUNTIME_EVIDENCE_CONTEXT_KEYS for parent in context)
            )
            and not (
                key in {"observed", "observation"}
                and any(parent in _RUNTIME_EVIDENCE_CONTEXT_KEYS for parent in context)
            )
        }
    if isinstance(value, list):
        return [_input_projection(item, context) for item in value]
    if isinstance(value, tuple):
        return [_input_projection(item, context) for item in value]
    return value


def _scene_asset_keys(scene_payloads: Mapping[str, Any] | None) -> set[str]:
    """Return the asset keys actually present in executable scene inputs."""

    keys: set[str] = set()
    if not isinstance(scene_payloads, Mapping):
        return keys
    for payload in scene_payloads.values():
        if not isinstance(payload, Mapping):
            continue
        assets = payload.get("assets")
        if isinstance(assets, Mapping):
            keys.update(str(key) for key in assets if isinstance(key, str) and key)
        declared_keys = payload.get("asset_keys")
        if isinstance(declared_keys, list):
            keys.update(str(key) for key in declared_keys if isinstance(key, str) and key)
        # Case generation keeps only digest bindings.  Do not infer usage from
        # a page that did not produce a scene payload.
    return keys


def _assets_projection(assets: Mapping[str, Any] | None, scene_payloads: Mapping[str, Any] | None) -> Any:
    projected = _input_projection(assets)
    if not isinstance(projected, Mapping):
        return projected
    used_keys = _scene_asset_keys(scene_payloads)
    has_scene_asset_projection = False
    if isinstance(scene_payloads, Mapping):
        for payload in scene_payloads.values():
            if isinstance(payload, Mapping) and ("assets" in payload or "asset_keys" in payload):
                has_scene_asset_projection = True
                break
    entries = projected.get("assets")
    if has_scene_asset_projection and isinstance(entries, list):
        projected = dict(projected)
        projected["assets"] = [
            item
            for item in entries
            if isinstance(item, Mapping)
            and isinstance(item.get("asset_key"), str)
            and item.get("asset_key") in used_keys
        ]
    return projected


def _reference_files(root: Path | None, value: Any, found: set[str]) -> None:
    """Collect existing project files named by structured input records."""

    if root is None:
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in _FILE_REFERENCE_KEYS and isinstance(item, str):
                candidate = Path(item)
                if (
                    item
                    and not item.startswith(("http://", "https://", "/"))
                    and "\\" not in item
                    and "." not in candidate.parts
                    and ".." not in candidate.parts
                ):
                    path = root / candidate
                    if path.is_file() and not path.is_symlink():
                        found.add(candidate.as_posix())
            _reference_files(root, item, found)
    elif isinstance(value, list):
        for item in value:
            _reference_files(root, item, found)


def _file_bindings(root: Path | None, values: tuple[Any, ...]) -> list[dict[str, str]]:
    paths: set[str] = set()
    for value in values:
        _reference_files(root, value, paths)
    if root is None:
        return []
    return [
        {"path": relative, "sha256": sha256_file(root / relative)}
        for relative in sorted(paths)
    ]


def complex_input_sha256(
    *,
    root: Path | None,
    pages: Mapping[str, Any] | None,
    criteria: Mapping[str, Any] | None,
    design: Mapping[str, Any] | None,
    assets: Mapping[str, Any] | None,
    records: Mapping[str, Any] | None,
    scene_payloads: Mapping[str, Any] | None,
) -> str:
    """Hash structured inputs and the current bytes of referenced files.

    A record can contain a stale filename and checksum.  Including the bytes
    read from the project makes the digest change even before a later delivery
    check reports that the record itself is stale.
    """

    projected_pages = _input_projection(pages)
    projected_criteria = _input_projection(criteria)
    projected_design = _input_projection(design)
    projected_records = _input_projection(records)
    projected_scene_payloads = _input_projection(scene_payloads)
    projected_assets = _assets_projection(assets, scene_payloads)
    values = (projected_pages, projected_criteria, projected_design, projected_assets, projected_records, projected_scene_payloads)
    payload = {
        "digest_version": INPUT_DIGEST_VERSION,
        "pages": projected_pages,
        "criteria": projected_criteria,
        "design": projected_design,
        "assets": projected_assets,
        "records": projected_records,
        "scene_payloads": projected_scene_payloads,
        "files": _file_bindings(root, values),
    }
    return "sha256:" + hashlib.sha256(canonical_json(payload)).hexdigest()


__all__ = ["INPUT_DIGEST_VERSION", "complex_input_sha256"]
