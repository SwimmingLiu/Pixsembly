"""Confirmation event checks shared by the installed Skill."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Callable, Mapping

from .contracts import ContractError, canonical_json


class EventError(ValueError):
    """Raised when an event does not match its confirmation request."""


class ConfirmationRequest(dict):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.consumed = False


_EVENT_FIELDS = {
    "event_id",
    "action_id",
    "nonce",
    "assurance",
    "content_sha256",
    "signature",
    "response_text",
    "host_message_id",
    "reason",
}


def consume_event(
    request: ConfirmationRequest,
    event: Mapping[str, Any],
    *,
    signature_verifier: Callable[[Mapping[str, str], str], bool] | None = None,
) -> dict[str, Any]:
    if request.consumed:
        raise EventError("confirmation request already consumed")
    if not isinstance(event, Mapping) or set(event) - _EVENT_FIELDS:
        raise EventError("confirmation event contains unknown fields")
    required = ("event_id", "action_id", "nonce", "assurance", "content_sha256")
    if any(not isinstance(event.get(field), str) or not event[field] for field in required):
        raise EventError("confirmation event is missing required fields")
    for field in ("action_id", "nonce", "content_sha256"):
        if event[field] != request[field]:
            raise EventError(f"{field} does not match confirmation request")
    assurance = event["assurance"]
    if assurance == "verified_host_event":
        signature = event.get("signature")
        if not isinstance(signature, str) or not signature:
            raise EventError("host event signature is required")
        if signature_verifier is None:
            raise EventError("a host signature verifier is required")
        payload = {
            "event_id": event["event_id"],
            "action_id": event["action_id"],
            "nonce": event["nonce"],
            "content_sha256": event["content_sha256"],
        }
        if not signature_verifier(payload, signature):
            raise EventError("host event signature is invalid")
        limitations = {"not_cryptographic_proof": False}
    elif assurance == "declared_user_response":
        if not isinstance(event.get("response_text"), str) or not event["response_text"]:
            raise EventError("response_text is required")
        if not isinstance(event.get("host_message_id"), str) or not event["host_message_id"]:
            raise EventError("host_message_id is required")
        limitations = {"not_cryptographic_proof": True}
    else:
        raise EventError("unsupported assurance")
    request.consumed = True
    result = {
        "schema_version": "2.0",
        "project_id": request.get("project_id"),
        "action_id": request["action_id"],
        "confirmation_type": request["confirmation_type"],
        "event_id": event["event_id"],
        "nonce": request["nonce"],
        "assurance": assurance,
        "content_sha256": request["content_sha256"],
        "files": deepcopy(request.get("files", {})),
        "limitations": limitations,
    }
    if assurance == "declared_user_response":
        result["response_text"] = event["response_text"]
        result["host_message_id"] = event["host_message_id"]
    return result
