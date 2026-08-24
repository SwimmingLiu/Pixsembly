"""Build and verify the immutable files served to one page route.

The frontend manifest is a project record.  This module turns its selected
files into a versioned served-file record so browser URLs can be compared to
the bytes that were actually published.  It does not infer a bundler graph;
when a route has no explicit closure, every published file remains part of the
declared upper bound and an unexpected browser resource still fails closed.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import canonical_json, read_json, sha256_file, validate_document
from .resource_manifest import ResourceManifestError, compare_resource_manifests


class BuildArtifactError(RuntimeError):
    """Raised when the published build-file record cannot be trusted."""


def _reject_symlink_components(value: Path) -> None:
    absolute = Path(os.path.abspath(value))
    if absolute.is_symlink():
        raise BuildArtifactError("build artifact root contains a symbolic component")


def _safe_relative(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise BuildArtifactError("build artifact path is invalid")
    path = Path(value)
    if path.is_absolute() or "." in path.parts or ".." in path.parts:
        raise BuildArtifactError("build artifact path is unsafe")
    return path.as_posix()


def _role(value: Any, path: str) -> str:
    raw = str(value or "").lower()
    if raw in {"script", "module", "entrypoint", "source"}:
        return "script" if raw in {"module", "entrypoint", "source"} else raw
    suffix = Path(path).suffix.lower()
    return {
        ".html": "document",
        ".css": "stylesheet",
        ".js": "script",
        ".mjs": "script",
        ".ts": "script",
        ".tsx": "script",
        ".jsx": "script",
        ".wasm": "wasm",
        ".woff": "font",
        ".woff2": "font",
        ".ttf": "font",
        ".otf": "font",
    }.get(suffix, "asset")


def _served_url(raw: Mapping[str, Any], path: str) -> str:
    value = raw.get("url", raw.get("served_url", raw.get("public_path")))
    if isinstance(value, str) and value:
        if value.startswith("route:"):
            raise BuildArtifactError(f"build artifact URL is a route marker: {path}")
        if value.startswith("/"):
            return value
        if "://" in value:
            return value
        return "/" + value.lstrip("/")
    return "/" + path.lstrip("/")


def _safe_file(root: Path, relative: str) -> Path:
    current = Path(root)
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise BuildArtifactError(f"build artifact path contains a symbolic component: {relative}")
    return current


def _page_paths(frontend: Mapping[str, Any], page_id: str | None) -> set[str]:
    files = frontend.get("files")
    if not isinstance(files, list) or not files:
        raise BuildArtifactError("frontend manifest has no files")
    if page_id is None:
        return {_safe_relative(item.get("path")) for item in files if isinstance(item, Mapping)}
    closures = frontend.get("artifact_closures")
    if isinstance(closures, Mapping) and page_id in closures:
        value = closures.get(page_id)
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise BuildArtifactError(f"frontend artifact closure is invalid: {page_id}")
        return {_safe_relative(item) for item in value}
    return {_safe_relative(item.get("path")) for item in files if isinstance(item, Mapping)}


def build_artifact_manifest(
    root: Path,
    frontend: Mapping[str, Any],
    *,
    page_id: str | None = None,
    revision: int | None = None,
) -> dict[str, Any]:
    """Create a served-file manifest from the current published frontend."""

    root = Path(root)
    _reject_symlink_components(root)
    if not isinstance(frontend, Mapping):
        raise BuildArtifactError("frontend manifest must be an object")
    try:
        validate_document(dict(frontend), "frontend.schema.json")
    except Exception as exc:
        raise BuildArtifactError("frontend manifest is invalid") from exc
    selected_paths = _page_paths(frontend, page_id)
    declared_paths = {
        _safe_relative(item.get("path"))
        for item in frontend.get("files", [])
        if isinstance(item, Mapping)
    }
    unknown_paths = sorted(selected_paths - declared_paths)
    if unknown_paths:
        raise BuildArtifactError("frontend artifact closure references unknown files: " + ", ".join(unknown_paths))
    records: list[dict[str, Any]] = []
    for raw in frontend.get("files", []):
        if not isinstance(raw, Mapping):
            raise BuildArtifactError("frontend manifest file entry is invalid")
        path = _safe_relative(raw.get("path"))
        if path not in selected_paths:
            continue
        file_path = _safe_file(root, path)
        if file_path.is_symlink() or not file_path.is_file():
            raise BuildArtifactError(f"published build artifact is missing: {path}")
        checksum = sha256_file(file_path)
        declared = raw.get("sha256")
        if not isinstance(declared, str) or declared != checksum:
            raise BuildArtifactError(f"published build artifact changed: {path}")
        records.append(
            {
                "url": _served_url(raw, path),
                "path": path,
                "source": "build",
                "origin": "page",
                "role": _role(raw.get("role"), path),
                "size": file_path.stat().st_size,
                "sha256": checksum,
                "page_ids": [page_id] if isinstance(page_id, str) and page_id else [],
            }
        )
    observed_paths = {str(item["path"]) for item in records}
    missing_paths = sorted(selected_paths - observed_paths)
    if missing_paths:
        raise BuildArtifactError("frontend artifact closure files are not published: " + ", ".join(missing_paths))
    if not records:
        raise BuildArtifactError("build artifact closure is empty")
    records.sort(key=lambda item: (item["url"], item["path"]))
    body = {
        "schema_version": "1.0",
        "kind": "build_artifact_manifest",
        "project_id": frontend.get("project_id"),
        "revision": revision,
        "page_id": page_id,
        "files": records,
    }
    try:
        validate_document(body, "build-artifact-manifest.schema.json")
    except Exception as exc:
        raise BuildArtifactError("build artifact manifest is invalid") from exc
    return {
        **body,
        "manifest_sha256": "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest(),
    }


def verify_artifact_manifest(root: Path, manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Re-read every build byte and return the verified manifest."""

    _reject_symlink_components(Path(root))
    if not isinstance(manifest, Mapping):
        raise BuildArtifactError("build artifact manifest must be an object")
    try:
        validate_document(dict(manifest), "build-artifact-manifest.schema.json")
    except Exception as exc:
        raise BuildArtifactError("build artifact manifest is invalid") from exc
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise BuildArtifactError("build artifact manifest has no files")
    for item in files:
        if not isinstance(item, Mapping):
            raise BuildArtifactError("build artifact file entry is invalid")
        path = _safe_relative(item.get("path"))
        file_path = _safe_file(Path(root), path)
        if file_path.is_symlink() or not file_path.is_file() or sha256_file(file_path) != item.get("sha256"):
            raise BuildArtifactError(f"published build artifact changed: {path}")
        if file_path.stat().st_size != item.get("size"):
            raise BuildArtifactError(f"published build artifact size changed: {path}")
    body = {key: manifest[key] for key in ("schema_version", "kind", "project_id", "revision", "page_id", "files")}
    expected = "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest()
    if manifest.get("manifest_sha256") not in {None, expected}:
        raise BuildArtifactError("build artifact manifest checksum is invalid")
    return {**body, "manifest_sha256": expected}


def compare_build_to_browser(
    manifest: Mapping[str, Any],
    browser_resources: list[Mapping[str, Any]],
    *,
    allowed_origins: list[str] | tuple[str, ...] = (),
    require_allowed_origin: bool = False,
) -> dict[str, Any]:
    """Compare served build URLs and browser bytes in both directions."""

    if not isinstance(manifest, Mapping) or not isinstance(manifest.get("files"), list):
        raise BuildArtifactError("build artifact manifest has no files")
    declared = [
        {
            "path": item.get("url"),
            "role": item.get("role"),
            "size": item.get("size"),
            "sha256": item.get("sha256"),
        }
        for item in manifest["files"]
        if isinstance(item, Mapping)
    ]
    try:
        return compare_resource_manifests(
            declared,
            browser_resources,
            allowed_origins=allowed_origins,
            require_allowed_origin=require_allowed_origin,
        )
    except ResourceManifestError as exc:
        raise BuildArtifactError("build artifact and browser resources differ") from exc


__all__ = [
    "BuildArtifactError",
    "build_artifact_manifest",
    "compare_build_to_browser",
    "verify_artifact_manifest",
]
