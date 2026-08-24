"""Small helpers for action records and safe action identifiers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

from .contracts import canonical_json


class ActionFormatError(ValueError):
    """Raised when an action identifier cannot be used as a filename."""


_SAFE_ACTION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PHASES = {"scope", "design", "assets", "frontend", "verification", "delivery", "user"}
_PHASE_KINDS = {
    "scope": {"author_file"},
    "design": {"author_file"},
    "assets": {"author_file", "generate_image"},
    "frontend": {"author_file"},
    "verification": {"execute"},
    "delivery": {"author_file"},
    "user": {"ask_user"},
}

_DEFAULT_STAGE_FILES = {
    "design": [".pixsembly/design/version.json"],
    "assets": [".pixsembly/assets/registry.json"],
    "frontend": [
        ".pixsembly/frontend/manifest.json",
        ".pixsembly/frontend/write-plan.json",
    ],
    "verification": [
        ".pixsembly/verification/criteria.json",
        ".pixsembly/verification/entrypoints.json",
        ".pixsembly/verification/acceptance.json",
        ".pixsembly/verification/cases.json",
        ".pixsembly/verification/final-report.json",
    ],
    "delivery": [
        ".pixsembly/delivery/manifest.json",
        ".pixsembly/delivery/runbook.md",
    ],
}

_ACTION_SPEC_FIELDS = (
    "schema_version",
    "project_id",
    "action_id",
    "kind",
    "phase",
    "scope_required",
    "inputs",
    "depends_on",
    "command",
    "output_contract",
)


def action_spec(action: Mapping[str, Any]) -> dict[str, Any]:
    """Return the immutable portion of an action record.

    Status, leases and result checksums describe what happened to an action;
    they are deliberately excluded.  The remaining fields define what the
    worker was allowed to run and where it could publish files.
    """

    return {field: action.get(field) for field in _ACTION_SPEC_FIELDS}


def action_spec_sha256(action: Mapping[str, Any]) -> str:
    """Return the checksum that binds an execution to its action definition."""

    return "sha256:" + hashlib.sha256(canonical_json(action_spec(action))).hexdigest()


def _default_phase(action_id: str, kind: str) -> str:
    """Assign a stage once, when the action record is created.

    Claiming code reads this stored value.  It does not infer permissions from
    the display name of an action each time it runs.
    """

    suffix = action_id.rsplit(":", 1)[-1].split("-retry-", 1)[0]
    if kind == "ask_user":
        return "user"
    if kind == "generate_image":
        return "assets"
    if kind == "execute":
        return "verification"
    if suffix.startswith("asset"):
        return "assets"
    for phase in ("scope", "design", "frontend", "verification", "delivery"):
        if suffix.startswith(phase):
            return phase
    return "frontend"


def _output_roots(action_id: str, kind: str, phase: str) -> list[str]:
    """Return the only project-owned locations this action may publish.

    The producer does not get to choose its destination at record time.  The
    task id and kind determine the owner before an agent is allowed to run.
    """

    if kind == "ask_user":
        return [".pixsembly/confirmations/"]
    owner = {
        "scope": ".pixsembly/scope/",
        "design": ".pixsembly/design/",
        "assets": ".pixsembly/assets/",
        "frontend": ".pixsembly/frontend/",
        "verification": ".pixsembly/verification/",
        "delivery": ".pixsembly/delivery/",
        "user": ".pixsembly/confirmations/",
    }.get(phase)
    if owner is None:
        raise ActionFormatError("phase has no output directory")
    return [owner]


def validate_action_id(action_id: str) -> str:
    if not isinstance(action_id, str) or _SAFE_ACTION_ID.fullmatch(action_id) is None:
        raise ActionFormatError("action_id contains unsafe characters")
    return action_id


def new_action(
    *,
    project_id: str,
    action_id: str,
    kind: str,
    inputs: list[dict[str, Any]],
    command: dict[str, Any] | None = None,
    depends_on: list[str] | None = None,
    phase: str | None = None,
) -> dict[str, Any]:
    validate_action_id(action_id)
    if kind not in {"ask_user", "author_file", "generate_image", "execute"}:
        raise ActionFormatError("kind is unsupported")
    selected_phase = phase or _default_phase(action_id, kind)
    if selected_phase not in _PHASES:
        raise ActionFormatError("phase is unsupported")
    if kind not in _PHASE_KINDS[selected_phase]:
        raise ActionFormatError(f"{kind} action is not valid in the {selected_phase} phase")
    action = {
        "schema_version": "2.0",
        "project_id": project_id,
        "action_id": action_id,
        "kind": kind,
        "phase": selected_phase,
        "scope_required": selected_phase not in {"scope", "user"},
        "status": "ready",
        "inputs": inputs,
        "lease": None,
        "depends_on": list(depends_on or []),
        "waiting_for_user": kind == "ask_user",
        "result_sha256": None,
        "completed_at": None,
        "output_contract": {
            "producer": kind,
            "allowed_output_roots": _output_roots(action_id, kind, selected_phase),
            "required_files": [],
        },
    }
    if command is not None:
        if not isinstance(command, dict):
            raise ActionFormatError("command must be an object")
        action["command"] = dict(command)
    action["action_spec_sha256"] = action_spec_sha256(action)
    return action


def default_action_graph(
    *,
    project_id: str,
    inputs: list[dict[str, Any]],
    verification_command: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Create the standard post-scope task chain for a default project.

    An explicit ``actions`` list remains authoritative. This helper is used
    only after scope confirmation for descriptors that omitted an action list.
    The verification command is copied from the confirmed scope command so
    the generated task cannot acquire broader permission later.
    """

    phases = (
        ("design", "author_file"),
        ("assets", "author_file"),
        ("frontend", "author_file"),
        ("verification", "execute"),
        ("delivery", "author_file"),
    )
    previous = f"{project_id}:scope"
    actions: list[dict[str, Any]] = []
    for phase, kind in phases:
        action_id = f"{project_id}:{phase}"
        action = new_action(
            project_id=project_id,
            action_id=action_id,
            kind=kind,
            inputs=list(inputs),
            command=dict(verification_command) if phase == "verification" and verification_command else None,
            depends_on=[previous],
            phase=phase,
        )
        action["output_contract"]["required_files"] = list(_DEFAULT_STAGE_FILES[phase])
        action["action_spec_sha256"] = action_spec_sha256(action)
        actions.append(action)
        previous = action_id
    return actions
