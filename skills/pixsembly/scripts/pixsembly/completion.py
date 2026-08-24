"""Mark a project completed only after reading its manifest again."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .contracts import read_json
from .delivery import DeliveryError, verify_completion_evidence, verify_manifest
from .locks import project_lock
from .state import StateError, _load_project, _load_queue, _refresh_completed_revision, _root, _save_project


_REQUIRED_PHASES = {"scope", "design", "assets", "frontend", "verification", "delivery"}


def _require_completed_phases(queue: list[dict[str, Any]]) -> None:
    """Require one completed action for every delivery phase.

    A final report can summarize a run, but it cannot create the work that the
    report describes.  The queue is checked separately so a project initialized
    with only the scope action cannot be completed by writing later files by
    hand.
    """

    completed_phases = {
        str(action.get("phase"))
        for action in queue
        if action.get("status") == "completed" and action.get("phase") in _REQUIRED_PHASES
    }
    missing = sorted(_REQUIRED_PHASES - completed_phases)
    if missing:
        raise DeliveryError("required action phases are missing or incomplete: " + ", ".join(missing))


def mark_completed(project_root: Path, manifest: Path | None = None, *, outcome: str | None = None) -> dict[str, Any]:
    root = _root(project_root)
    if outcome is not None:
        raise DeliveryError("completion outcome is calculated from the final report")
    expected_path = root / ".pixsembly/delivery/manifest.json"
    if manifest is not None and Path(manifest) != expected_path:
        raise DeliveryError("completion can only use .pixsembly/delivery/manifest.json")
    if expected_path.is_symlink() or not expected_path.is_file():
        raise DeliveryError("delivery manifest is missing")
    try:
        manifest_value = read_json(expected_path)
    except Exception as exc:
        raise DeliveryError("delivery manifest is invalid JSON") from exc
    with project_lock(root):
        project = _refresh_completed_revision(root)
        if project.get("status") not in {"ready", "stale", "abandoned", "completed"}:
            raise DeliveryError("project is not ready for completion")
        try:
            verify_manifest(
                root,
                manifest_value,
                expected_project_id=project["project_id"],
                expected_revision=project.get("revision", 0),
            )
        except DeliveryError:
            raise
        report = read_json(root / str(manifest_value["report_path"]))
        if manifest_value["status"] not in {"passed", "passed_with_waivers"}:
            raise DeliveryError("delivery manifest is not passed")
        evidence = verify_completion_evidence(root, report, manifest_value)
        # A manifest proves files and the final report, but the queue is the
        # source of truth for whether every requested operation actually
        # finished.  Failed/rejected/expired actions count only when their
        # explicit replacement has completed.
        queue = _load_queue(root)
        by_id = {item.get("action_id"): item for item in queue}
        unfinished: list[str] = []
        for action in queue:
            if action.get("status") == "completed":
                continue
            replacement_id = action.get("superseded_by")
            replacement = by_id.get(replacement_id) if isinstance(replacement_id, str) else None
            if replacement is None or replacement.get("status") != "completed":
                unfinished.append(str(action.get("action_id")))
        if unfinished:
            raise DeliveryError("unfinished actions remain: " + ", ".join(sorted(unfinished)))
        _require_completed_phases(queue)
        from .scope import load_authorization

        try:
            load_authorization(root)
        except Exception as exc:
            raise DeliveryError("active scope authorization is missing or stale") from exc
        if project.get("status") == "completed":
            if project.get("completion_outcome") != manifest_value["status"]:
                raise DeliveryError("completed project outcome does not match manifest")
            return {
                "status": "completed",
                "project_id": project["project_id"],
                "completion_outcome": report["status"],
                "evidence": evidence,
            }
        project["status"] = "completed"
        project["completion_outcome"] = manifest_value["status"]
        project["completion_sources"] = evidence.get("sources", {})
        project["current_action_id"] = None
        _save_project(root, project)
        return {
            "status": "completed",
            "project_id": project["project_id"],
            "completion_outcome": report["status"],
            "evidence": evidence,
        }


__all__ = ["complete_project", "mark_completed"]

complete_project = mark_completed
