"""Canonical resource identities and exact comparison for page runs."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit


class ResourceManifestError(ValueError):
    """Raised when a resource manifest cannot be trusted or compared."""


_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")


def normalize_resource_identity(value: Any) -> str:
    """Normalize a URL or project-relative resource path to a stable key."""

    if not isinstance(value, str) or not value or "\\" in value:
        raise ResourceManifestError("resource identity is invalid")
    parsed = urlsplit(value)
    if parsed.scheme and parsed.scheme not in {"http", "https"}:
        raise ResourceManifestError("resource URL scheme is unsupported")
    path = parsed.path if (parsed.scheme or parsed.query or parsed.fragment) else value
    path = path.replace("\\", "/").lstrip("/")
    if path in {"", "."}:
        path = "index.html"
    if ".." in PurePosixPath(path).parts or "." in PurePosixPath(path).parts:
        raise ResourceManifestError("resource path is unsafe")
    if parsed.scheme and not PurePosixPath(path).suffix and not path.startswith(("assets/", "static/")):
        # A route handled by a single-page app is served by the build index.
        path = "index.html"
    if path.startswith("public/"):
        path = path[7:]
    query = parsed.query
    # Cache-busting parameters do not change the logical file identity. Any
    # other query remains part of the identity and must be declared explicitly.
    if query:
        kept = [item for item in query.split("&") if item and not item.split("=", 1)[0] in {"v", "version", "hash", "cache"}]
        if kept:
            path += "?" + "&".join(sorted(kept))
    return path


def normalize_resource_origin(value: Any) -> str | None:
    """Return the fixed origin of an absolute resource URL, if present."""

    if not isinstance(value, str) or not value:
        raise ResourceManifestError("resource origin is invalid")
    parsed = urlsplit(value)
    if not parsed.scheme and not parsed.netloc:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        raise ResourceManifestError("resource URL origin is unsupported")
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _role(value: Any, *, content_type: str = "") -> str:
    raw = str(value or "").lower()
    if raw:
        return raw
    content = content_type.lower()
    if "javascript" in content or "ecmascript" in content:
        return "script"
    if "css" in content:
        return "stylesheet"
    if "font" in content:
        return "font"
    if "wasm" in content:
        return "wasm"
    return "asset"


def _entry(value: Mapping[str, Any], *, identity_field: str = "path") -> dict[str, Any]:
    raw_identity = value.get(identity_field)
    identity = normalize_resource_identity(raw_identity)
    origin = normalize_resource_origin(raw_identity)
    checksum = value.get("sha256")
    if not isinstance(checksum, str) or _SHA256.fullmatch(checksum) is None:
        raise ResourceManifestError(f"resource {identity} has no valid byte checksum")
    size = value.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ResourceManifestError(f"resource {identity} has no valid byte size")
    role = _role(value.get("role"), content_type=str(value.get("content_type", "")))
    return {"identity": identity, "origin": origin, "role": role, "sha256": checksum, "size": size}


def build_declared_manifest(files: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Normalize the build or registration file list."""

    result = [_entry(item) for item in files if isinstance(item, Mapping)]
    if len({item["identity"] for item in result}) != len(result):
        raise ResourceManifestError("declared resource identities are duplicated")
    return sorted(result, key=lambda item: item["identity"])


def build_browser_manifest(resources: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Normalize resources actually received by the browser."""

    result = [_entry(item, identity_field="url") for item in resources if isinstance(item, Mapping)]
    if len({item["identity"] for item in result}) != len(result):
        raise ResourceManifestError("browser resource identities are duplicated")
    return sorted(result, key=lambda item: item["identity"])


def compare_resource_manifests(
    declared: Iterable[Mapping[str, Any]],
    browser: Iterable[Mapping[str, Any]],
    *,
    allow_browser_extra: Iterable[str] = (),
    allowed_origins: Iterable[str] = (),
    require_allowed_origin: bool = False,
) -> dict[str, Any]:
    """Compare declared page files and browser bytes in both directions."""

    declared_values = build_declared_manifest(declared)
    browser_values = build_browser_manifest(browser)
    declared_by_id = {item["identity"]: item for item in declared_values}
    browser_by_id = {item["identity"]: item for item in browser_values}
    allowed_origin_values = {
        normalize_resource_origin(item) if "://" in str(item) else str(item).lower().rstrip("/")
        for item in allowed_origins
    }
    if require_allowed_origin and not allowed_origin_values:
        raise ResourceManifestError("resource comparison has no allowed origin")
    unexpected_origins = sorted(
        origin
        for origin in {item.get("origin") for item in browser_values if item.get("origin") is not None}
        if allowed_origin_values and origin not in allowed_origin_values
    )
    declared_origin_mismatches = sorted(
        item["identity"]
        for item in declared_values
        if item.get("origin") is not None
        and isinstance(browser_by_id.get(item["identity"]), Mapping)
        and browser_by_id[item["identity"]].get("origin") != item.get("origin")
    )
    allow = {normalize_resource_identity(item) for item in allow_browser_extra}
    missing = sorted(set(declared_by_id) - set(browser_by_id))
    extra = sorted(set(browser_by_id) - set(declared_by_id) - allow)
    changed = sorted(
        identity
        for identity in set(declared_by_id) & set(browser_by_id)
        if declared_by_id[identity]["sha256"] != browser_by_id[identity]["sha256"]
        or not _roles_match(declared_by_id[identity]["role"], browser_by_id[identity]["role"])
        or declared_by_id[identity]["size"] != browser_by_id[identity]["size"]
    )
    if unexpected_origins or declared_origin_mismatches:
        changed.extend(item for item in declared_origin_mismatches if item not in changed)
    if missing or extra or changed or unexpected_origins:
        raise ResourceManifestError(
            "resource manifests differ: "
            + "; ".join(
                part
                for part in (
                    f"missing={missing}" if missing else "",
                    f"extra={extra}" if extra else "",
                    f"changed={changed}" if changed else "",
                    f"unexpected_origins={unexpected_origins}" if unexpected_origins else "",
                )
                if part
            )
        )
    return {
        "declared": declared_values,
        "browser": browser_values,
        "missing": missing,
        "extra": extra,
        "changed": changed,
    }


def _roles_match(declared: str, observed: str) -> bool:
    if declared == observed:
        return True
    # Build manifests often use ``source``/``entrypoint`` while the browser
    # observes the served MIME category. Treat these as equivalent only for
    # the generic page-file roles; material roles remain exact.
    return declared in {"source", "entrypoint", "module"} and observed in {"script", "asset"}


__all__ = [
    "ResourceManifestError",
    "build_browser_manifest",
    "build_declared_manifest",
    "compare_resource_manifests",
    "normalize_resource_identity",
    "normalize_resource_origin",
]
