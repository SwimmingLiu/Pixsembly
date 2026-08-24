"""Build a self-contained installation directory for the public pixsembly Skill."""

from __future__ import annotations

import argparse
import json
import hashlib
import re
import shutil
import os
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class BundleError(RuntimeError):
    pass


_SKILL_NAME = re.compile(r"^[a-z][a-z0-9-]{0,63}$")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _regular_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*"):
        if path.is_symlink():
            raise BundleError(f"installed Skill contains a symbolic link: {path}")
        if path.is_dir():
            if path.name == "__pycache__":
                raise BundleError(f"installed Skill contains __pycache__: {path}")
            continue
        if path.suffix in {".pyc", ".pyo"}:
            raise BundleError(f"installed Skill contains bytecode: {path}")
        if not path.is_file():
            raise BundleError(f"installed Skill contains a non-regular file: {path}")
        files.append(path)
    return sorted(files)


def _validate_source(
    source: Path,
    *,
    require_core: bool,
    require_requirements: bool = False,
    entrypoint: str | None = None,
) -> None:
    if not (source / "SKILL.md").is_file() or not (source / "scripts").is_dir():
        raise BundleError("source is not a complete Skill")
    if require_core and not (source / "schemas").is_dir():
        raise BundleError("source is not a complete pixsembly Skill")
    if (require_core or require_requirements) and not (source / "requirements.txt").is_file():
        raise BundleError("source Skill requirements.txt is missing")
    if entrypoint is not None:
        entrypoint_path = source / entrypoint
        if entrypoint_path.is_symlink() or not entrypoint_path.is_file() or not os.access(entrypoint_path, os.X_OK):
            raise BundleError(f"source Skill executable entrypoint is missing or not executable: {entrypoint}")
    if any(path.is_symlink() for path in source.rglob("*")):
        raise BundleError("source Skill must not contain symbolic links")


def _write_manifest(target: Path, skill_name: str) -> dict[str, Any]:
    records = [
        {
            "path": path.relative_to(target).as_posix(),
            "sha256": _sha256(path),
            "size": path.stat().st_size,
            "mode": stat.S_IMODE(path.stat().st_mode),
        }
        for path in _regular_files(target)
        if path.name != "manifest.json"
    ]
    manifest = {"schema_version": "2.0", "skill": skill_name, "files": records}
    (target / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    return manifest


def _copy_skill(
    source: Path,
    destination: Path,
    skill_name: str,
    *,
    require_core: bool,
    require_requirements: bool = False,
    entrypoint: str | None = None,
) -> dict[str, Any]:
    source = Path(source)
    destination = Path(destination)
    if not _SKILL_NAME.fullmatch(skill_name):
        raise BundleError(f"Skill name is unsafe: {skill_name}")
    _validate_source(
        source,
        require_core=require_core,
        require_requirements=require_requirements,
        entrypoint=entrypoint,
    )
    target = destination / skill_name
    if target.exists() or target.is_symlink():
        raise BundleError(f"destination already contains {skill_name}")
    shutil.copytree(
        source,
        target,
        symlinks=False,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    manifest = _write_manifest(target, skill_name)
    return {
        "name": skill_name,
        "path": str(target),
        "manifest_sha256": _sha256(target / "manifest.json"),
        "file_count": len(manifest["files"]),
    }


def build_skill_bundle(source: Path, destination: Path) -> dict[str, Any]:
    """Build the core pixsembly Skill, preserving the original one-Skill API."""

    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise BundleError("destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}.staging-", dir=destination.parent))
    try:
        result = _copy_skill(
            Path(source),
            staging,
            "pixsembly",
            require_core=True,
            entrypoint="bin/pixsembly",
        )
        verify_bundle(staging)
        os.replace(staging, destination)
        staging = Path()
        return {
            "schema_version": "2.0",
            "public_skills": ["pixsembly"],
            "path": str(destination / "pixsembly"),
            "manifest_sha256": _sha256(destination / "pixsembly/manifest.json"),
            "file_count": result["file_count"],
        }
    finally:
        if staging != Path() and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def build_public_skill_bundles(
    sources: Mapping[str, Path], destination: Path
) -> dict[str, Any]:
    """Build a release directory containing independently installable Skills."""

    if not isinstance(sources, Mapping) or not sources:
        raise BundleError("at least one public Skill source is required")
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise BundleError("destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}.staging-", dir=destination.parent))
    public_skills = sorted(str(name) for name in sources)
    if len(public_skills) != len(set(public_skills)) or any(
        not _SKILL_NAME.fullmatch(name) for name in public_skills
    ):
        raise BundleError("public Skill names are invalid")
    try:
        records = []
        for name in public_skills:
            records.append(
                _copy_skill(
                    Path(sources[name]),
                    staging,
                    name,
                    require_core=name == "pixsembly",
                    require_requirements=name in {"pixsembly", "pixsembly-cut"},
                    entrypoint="bin/pixsembly" if name == "pixsembly" else "bin/pixsembly-cut",
                )
            )
        release_manifest = {
            "schema_version": "2.0",
            "kind": "pixsembly-skill-release",
            "public_skills": public_skills,
            "skills": [
                {
                    "name": item["name"],
                    "manifest_sha256": item["manifest_sha256"],
                    "file_count": item["file_count"],
                }
                for item in records
            ],
        }
        (staging / "manifest.json").write_text(
            json.dumps(release_manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        verify_public_skill_bundles(staging, expected=tuple(public_skills))
        os.replace(staging, destination)
        staging = Path()
        return {
            **release_manifest,
            "path": str(destination),
            "manifest_sha256": _sha256(destination / "manifest.json"),
        }
    finally:
        if staging != Path() and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _read_manifest(target: Path, skill_name: str) -> dict[str, Any]:
    manifest_path = target / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise BundleError("installed Skill manifest is missing")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BundleError("installed Skill manifest is invalid") from exc
    if not isinstance(manifest, dict) or manifest.get("schema_version") != "2.0" or manifest.get("skill") != skill_name:
        raise BundleError("installed Skill manifest has invalid metadata")
    return manifest


def _verify_skill_target(
    target: Path,
    skill_name: str,
    *,
    require_core: bool,
    require_requirements: bool = False,
    entrypoint: str | None = None,
) -> bool:
    if not (target / "SKILL.md").is_file() or not (target / "scripts").is_dir():
        raise BundleError("installed Skill is incomplete")
    if require_core and not (target / "schemas").is_dir():
        raise BundleError("installed pixsembly Skill is incomplete")
    if (require_core or require_requirements) and not (target / "requirements.txt").is_file():
        raise BundleError("installed Skill requirements.txt is missing")
    manifest = _read_manifest(target, skill_name)
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise BundleError("installed Skill manifest has no files")
    expected: dict[str, tuple[str, int, int]] = {}
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("path"), str)
            or not isinstance(entry.get("sha256"), str)
            or not isinstance(entry.get("size"), int)
            or not isinstance(entry.get("mode"), int)
            or entry.get("mode") < 0
            or entry.get("mode") > 0o7777
        ):
            raise BundleError("installed Skill manifest contains an invalid file")
        path = Path(entry["path"])
        if path.is_absolute() or ".." in path.parts or path.name == "manifest.json" or path in {Path("."), Path("")}:
            raise BundleError("installed Skill manifest contains an unsafe path")
        if entry["path"] in expected:
            raise BundleError("installed Skill manifest contains a duplicate path")
        expected[entry["path"]] = (entry["sha256"], entry["size"], entry["mode"])
    actual_files = {
        path.relative_to(target).as_posix(): path
        for path in _regular_files(target)
        if path.name != "manifest.json"
    }
    if set(expected) != set(actual_files):
        raise BundleError("installed Skill manifest does not list exactly the installed files")
    for relative, path in actual_files.items():
        checksum, size, mode = expected[relative]
        if checksum != _sha256(path) or size != path.stat().st_size or mode != stat.S_IMODE(path.stat().st_mode):
            raise BundleError(f"installed Skill file changed: {relative}")
    if entrypoint is not None:
        entrypoint_path = target / entrypoint
        if entrypoint_path.is_symlink() or not entrypoint_path.is_file() or not os.access(entrypoint_path, os.X_OK):
            raise BundleError(f"installed Skill executable entrypoint is missing or not executable: {entrypoint}")
    return True


def verify_bundle(destination: Path) -> bool:
    target = Path(destination) / "pixsembly"
    _verify_skill_target(target, "pixsembly", require_core=True, entrypoint="bin/pixsembly")
    public = [path.name for path in Path(destination).iterdir() if path.is_dir()]
    if public != ["pixsembly"]:
        raise BundleError("installation exposes more than one public Skill")
    return True


def verify_public_skill_bundles(
    destination: Path, *, expected: tuple[str, ...] = ("pixsembly", "pixsembly-cut")
) -> bool:
    """Verify a multi-Skill release and each independently installed Skill."""

    destination = Path(destination)
    expected_names = tuple(sorted(expected))
    if any(not _SKILL_NAME.fullmatch(name) for name in expected_names):
        raise BundleError("expected public Skill names are invalid")
    public = tuple(sorted(path.name for path in destination.iterdir() if path.is_dir()))
    if public != expected_names:
        raise BundleError("release exposes an unexpected public Skill")
    root_files = [path for path in destination.iterdir() if path.is_file() or path.is_symlink()]
    if any(path.name != "manifest.json" or path.is_symlink() for path in root_files):
        raise BundleError("release contains an unexpected root file")
    release_manifest_path = destination / "manifest.json"
    if release_manifest_path.is_symlink() or not release_manifest_path.is_file():
        raise BundleError("release manifest is missing")
    try:
        release_manifest = json.loads(release_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BundleError("release manifest is invalid") from exc
    if not isinstance(release_manifest, dict) or release_manifest.get("schema_version") != "2.0" or release_manifest.get("kind") != "pixsembly-skill-release":
        raise BundleError("release manifest metadata is invalid")
    if release_manifest.get("public_skills") != list(expected_names):
        raise BundleError("release manifest public Skill list is invalid")
    records = release_manifest.get("skills")
    if not isinstance(records, list) or {item.get("name") for item in records if isinstance(item, dict)} != set(expected_names):
        raise BundleError("release manifest Skill records are invalid")
    for name in expected_names:
        _verify_skill_target(
            destination / name,
            name,
            require_core=name == "pixsembly",
            require_requirements=name in {"pixsembly", "pixsembly-cut"},
            entrypoint="bin/pixsembly" if name == "pixsembly" else "bin/pixsembly-cut",
        )
        record = next(item for item in records if isinstance(item, dict) and item.get("name") == name)
        if record.get("manifest_sha256") != _sha256(destination / name / "manifest.json"):
            raise BundleError(f"release manifest checksum is invalid: {name}")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument(
        "--pixsembly-cut-source",
        type=Path,
        help="Also build the independent pixsembly-cut Skill into a release directory.",
    )
    args = parser.parse_args(argv)
    if args.pixsembly_cut_source is not None:
        manifest = build_public_skill_bundles(
            {
                "pixsembly": args.source,
                "pixsembly-cut": args.pixsembly_cut_source,
            },
            args.destination,
        )
        verify_public_skill_bundles(args.destination)
    else:
        manifest = build_skill_bundle(args.source, args.destination)
        verify_bundle(args.destination)
    print(json.dumps(manifest, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
