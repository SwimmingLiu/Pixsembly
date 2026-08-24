"""One shared coordinator for scene request persistence and attempt state.

Browser observation and renderer-specific response handling remain callbacks in
the workflow.  Request identity, attempt reuse, cancellation boundaries and
ledger transitions live here so a second caller cannot silently implement a
different recovery state machine.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from collections.abc import Mapping


@dataclass
class SceneCoordinator:
    root: Path
    request: dict[str, Any]
    request_meta: dict[str, Any]
    ledger: Any
    attempt: int

    @classmethod
    def prepare(
        cls,
        root: Path,
        request: Mapping[str, Any],
        *,
        persist: Any | None = None,
    ) -> "SceneCoordinator":
        from .renderer_bridge import RendererBridgeError, persist_renderer_request
        from .scene_execution import SceneExecutionError, SceneRunAttemptLedger

        try:
            request_meta = (
                persist(Path(root), request)
                if callable(persist)
                else persist_renderer_request(Path(root), request)
            )
        except RendererBridgeError as exc:
            raise SceneExecutionError(str(exc)) from exc
        attempt_value = request.get("attempt", 1)
        attempt = attempt_value if isinstance(attempt_value, int) and not isinstance(attempt_value, bool) else 1
        return cls(
            root=Path(root),
            request=dict(request),
            request_meta=dict(request_meta),
            ledger=SceneRunAttemptLedger(Path(root)),
            attempt=attempt,
        )

    @property
    def request_id(self) -> str:
        return str(self.request["request_id"])

    @property
    def execution_id(self) -> str:
        return str(self.request["execution_id"])

    @property
    def run_id(self) -> str:
        return str(self.request["run_id"])

    def events(self) -> list[dict[str, Any]]:
        return self.ledger.events(self.request_id, self.attempt)

    def _assert_identity(self, events: list[Mapping[str, Any]]) -> None:
        if not events:
            return
        latest = events[-1]
        if any(
            latest.get(field) != expected
            for field, expected in (
                ("request_sha256", self.request_meta.get("request_sha256")),
                ("execution_id", self.execution_id),
                ("run_id", self.run_id),
            )
        ):
            from .scene_execution import SceneExecutionError

            raise SceneExecutionError("scene renderer attempt is already bound to another run")

    def append(self, **fields: Any) -> dict[str, Any]:
        return self.ledger.append(
            request_id=self.request_id,
            request_sha256=str(self.request_meta["request_sha256"]),
            execution_id=self.execution_id,
            run_id=self.run_id,
            attempt=self.attempt,
            **fields,
        )

    def queue_if_needed(self) -> None:
        events = self.events()
        self._assert_identity(events)
        if not events:
            self.append(phase="queued")
            self.append(phase="waiting")

    def terminal_reuse(self, handoff: Any | None = None) -> dict[str, Any] | None:
        """Return a non-republishable result when an attempt already exists."""

        from .scene_execution import SceneExecutionError

        events = self.events()
        if not events:
            return None
        self._assert_identity(events)
        phases = [str(item.get("phase")) for item in events]
        if any(phase in {"cancel_requested", "cancelled", "late_response"} for phase in phases):
            late_path = handoff.wait(self.request_id, 0) if handoff is not None else None
            if late_path is not None and "late_response" not in phases:
                self.append(
                    phase="late_response",
                    outcome="not_run",
                    response_path=str(late_path),
                    diagnostic_path=str(late_path),
                    error={"code": "late_renderer_response", "message": "renderer response arrived after cancellation"},
                )
                events = self.events()
            latest = events[-1]
            return {
                "phase": latest.get("phase") if latest.get("phase") == "late_response" else "cancel_requested",
                "outcome": "not_run",
                "request": self.request_meta,
                "error": latest.get("error"),
            }
        latest = events[-1]
        if latest.get("phase") in {"published", "verified", "failed"}:
            return {
                "phase": latest.get("phase"),
                "outcome": latest.get("outcome") or "not_run",
                "request": self.request_meta,
                "error": latest.get("error"),
            }
        return None


__all__ = ["SceneCoordinator"]
