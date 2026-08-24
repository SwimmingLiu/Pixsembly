"""Sign and verify executor-owned runtime receipts."""

from __future__ import annotations

import base64
import hashlib
import re
import os
from pathlib import Path
from typing import Any, Mapping
from datetime import datetime, timedelta, timezone

from .contracts import canonical_json


_SHA256_PATTERN = re.compile(r"sha256:[0-9a-f]{64}$")


class ReceiptError(RuntimeError):
    """Raised when a production executor receipt cannot be trusted."""


KEY_ID = "pixsembly-v2-executor-ed25519"
# The public half is bundled with the Skill. The matching private key must be
# provided only to the separate executor process, never inside a project.
PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAy7e2epBAdrLSI/5w05c1bvaf7BmQmktEbAbMfUbZkSM=
-----END PUBLIC KEY-----
"""

NETWORK_POLICY_KEY_ID = "pixsembly-v2-network-policy-ed25519"
NETWORK_CONTROLLER_ID = "pixsembly-network-controller-v1"
# This key is pinned independently from the executor key. The matching
# private key belongs to the proxy or firewall service and stays outside the
# project and coordinator process.
NETWORK_POLICY_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAEexcC6XRai6LpaaI3OcRd1HK81SXJ7oGBywnmFeCKnA=
-----END PUBLIC KEY-----
"""

BROWSER_SESSION_KEY_ID = "pixsembly-v2-browser-session-ed25519"
BROWSER_SESSION_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAanH8FZCPOIj29LSIMCd0PvmRp29c+5CetS7QK3bfHr0=
-----END PUBLIC KEY-----
"""

IMAGE_SERVICE_KEY_ID = "pixsembly-v2-image-service-ed25519"
IMAGE_SERVICE_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAb9ersRAo1Ca9sEIgThyEU9PtfK4BDizLD2ctwxyiQYU=
-----END PUBLIC KEY-----
"""

MEASUREMENT_SERVICE_KEY_ID = "pixsembly-v2-measurement-service-ed25519"
# The private half belongs to the independent measurement service and is not
# accepted from the project or coordinator process.
MEASUREMENT_SERVICE_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAM5eZXe6VZUUb0XLMDLWM8ywj7ImULwPc7IYBWFh9JBI=
-----END PUBLIC KEY-----
"""

SCENE_RENDERER_KEY_ID = "pixsembly-v2-scene-renderer-ed25519"
SCENE_RECEIPT_PAYLOAD_VERSION = "1.0"
# The private half belongs to the separately operated renderer service.  It is
# never read from a project or accepted from the coordinator process.
SCENE_RENDERER_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAlhpkJv8clR8KahJ81YopzNcoxtHH67FwgNLkWtKaQdU=
-----END PUBLIC KEY-----
"""

# The registry authority is pinned separately from the renderer receipt key.
# Deployments may rotate the key by changing the bundled value in a reviewed
# Skill release; a project or coordinator cannot replace it through an
# environment variable.
SCENE_RENDERER_REGISTRATION_KEY_ID = "pixsembly-v2-scene-renderer-registration-ed25519"
SCENE_RENDERER_REGISTRATION_PUBLIC_KEY_PEM = SCENE_RENDERER_PUBLIC_KEY_PEM


def _sha256_value(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(value)).hexdigest()


def scene_renderer_response_binding(response: Mapping[str, Any]) -> dict[str, Any]:
    """Return the response summaries that a renderer receipt must sign.

    The renderer receipt is embedded in the response, and the independent
    execution receipt is attached by a separate process. Both are excluded
    from the renderer response digest to avoid a circular dependency; the
    execution receipt separately signs this digest and the renderer receipt
    signs the response body, actions and outputs.
    """

    if not isinstance(response, Mapping):
        raise ReceiptError("scene renderer response is invalid")
    response_without_receipt = {
        str(key): value
        for key, value in response.items()
        if key not in {"receipt", "execution_receipt"}
    }
    actions = response.get("actions")
    if not isinstance(actions, list):
        raise ReceiptError("scene renderer response actions are invalid")
    action_digests: list[dict[str, Any]] = []
    for action in actions:
        if not isinstance(action, Mapping) or not isinstance(action.get("sequence"), int):
            raise ReceiptError("scene renderer response action is invalid")
        action_digests.append(
            {
                "sequence": action["sequence"],
                "sha256": _sha256_value(
                    {
                        "action": action.get("action"),
                        "status": action.get("status"),
                        "parameters": action.get("parameters"),
                        "requested_at_ms": action.get("requested_at_ms"),
                        "sample_point": action.get("sample_point"),
                        "output_path": action.get("output_path"),
                        "error": action.get("error"),
                        "observation": action.get("observation"),
                    }
                ),
            }
        )
    outputs = response.get("outputs")
    if not isinstance(outputs, list):
        raise ReceiptError("scene renderer response outputs are invalid")
    output_files: list[dict[str, Any]] = []
    for output in outputs:
        if not isinstance(output, Mapping) or not isinstance(output.get("path"), str) or not isinstance(output.get("sha256"), str):
            raise ReceiptError("scene renderer response output is invalid")
        output_files.append(
            {
                "path": output["path"],
                "sha256": output["sha256"],
                "kind": output.get("kind"),
                "size": output.get("size"),
                "source_action_sequence": output.get("source_action_sequence"),
            }
        )
    return {
        "response_payload_sha256": _sha256_value(response_without_receipt),
        "action_observation_sha256s": sorted(action_digests, key=lambda item: item["sequence"]),
        "output_manifest_sha256": _sha256_value(output_files),
    }


def _ed25519() -> Any:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
        from cryptography.hazmat.primitives import serialization
    except ImportError as exc:
        raise ReceiptError("cryptography is required for production executor receipts") from exc
    return Ed25519PrivateKey, Ed25519PublicKey, serialization


def _private_key_bytes() -> bytes | None:
    value = os.environ.get("PIXSEMBLY_EXECUTOR_PRIVATE_KEY")
    if value:
        return value.encode("utf-8")
    path = os.environ.get("PIXSEMBLY_EXECUTOR_PRIVATE_KEY_FILE")
    if not path:
        return None
    candidate = Path(path)
    if candidate.is_symlink() or not candidate.is_file():
        raise ReceiptError("executor private key file is missing or unsafe")
    try:
        return candidate.read_bytes()
    except OSError as exc:
        raise ReceiptError("executor private key cannot be read") from exc


def _network_private_key_bytes() -> bytes | None:
    value = os.environ.get("PIXSEMBLY_NETWORK_POLICY_PRIVATE_KEY")
    if value:
        return value.encode("utf-8")
    path = os.environ.get("PIXSEMBLY_NETWORK_POLICY_PRIVATE_KEY_FILE")
    if not path:
        return None
    candidate = Path(path)
    if candidate.is_symlink() or not candidate.is_file():
        raise ReceiptError("network policy private key file is missing or unsafe")
    try:
        return candidate.read_bytes()
    except OSError as exc:
        raise ReceiptError("network policy private key cannot be read") from exc


def _service_private_key_bytes(env_name: str, label: str) -> bytes | None:
    value = os.environ.get(env_name)
    if value:
        return value.encode("utf-8")
    path_value = os.environ.get(env_name + "_FILE")
    if not path_value:
        return None
    candidate = Path(path_value)
    if candidate.is_symlink() or not candidate.is_file():
        raise ReceiptError(f"{label} private key file is missing or unsafe")
    try:
        return candidate.read_bytes()
    except OSError as exc:
        raise ReceiptError(f"{label} private key cannot be read") from exc


def _public_key_bytes() -> bytes:
    """Return the verifier key shipped with this Skill.

    The public key is deliberately not configurable through the project or
    process environment.  Allowing the caller to replace it would let the
    same caller replace the private key and manufacture a self-consistent
    production receipt.
    """

    return PUBLIC_KEY_PEM


def _network_public_key_bytes() -> bytes:
    return NETWORK_POLICY_PUBLIC_KEY_PEM


def _browser_public_key_bytes() -> bytes:
    return BROWSER_SESSION_PUBLIC_KEY_PEM


def _image_public_key_bytes() -> bytes:
    return IMAGE_SERVICE_PUBLIC_KEY_PEM


def _measurement_public_key_bytes() -> bytes:
    return MEASUREMENT_SERVICE_PUBLIC_KEY_PEM


def _scene_registration_public_key_bytes() -> bytes:
    return SCENE_RENDERER_REGISTRATION_PUBLIC_KEY_PEM


def production_signing_available() -> bool:
    try:
        raw_key = _private_key_bytes()
        if raw_key is None:
            return False
        Ed25519PrivateKey, Ed25519PublicKey, serialization = _ed25519()
        private = serialization.load_pem_private_key(raw_key, password=None)
        public = serialization.load_pem_public_key(_public_key_bytes())
        if not isinstance(private, Ed25519PrivateKey) or not isinstance(public, Ed25519PublicKey):
            return False
        return private.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        ) == public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    except ReceiptError:
        return False
    except Exception:
        return False


def sign_runtime(runtime: Mapping[str, Any]) -> dict[str, str]:
    raw_key = _private_key_bytes()
    if raw_key is None:
        raise ReceiptError("executor signing key is not configured")
    Ed25519PrivateKey, _public, serialization = _ed25519()
    try:
        key = serialization.load_pem_private_key(raw_key, password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise TypeError("key is not Ed25519")
        signature = key.sign(canonical_json(dict(runtime)))
    except Exception as exc:
        raise ReceiptError("executor signing key is invalid") from exc
    return {"key_id": KEY_ID, "signature": base64.b64encode(signature).decode("ascii")}


def verify_signed_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    if receipt.get("source") != "pixsembly-executor":
        raise ReceiptError("runtime receipt is not from the production executor")
    if receipt.get("key_id") != KEY_ID or not isinstance(receipt.get("signature"), str):
        raise ReceiptError("runtime receipt signature metadata is missing")
    runtime = receipt.get("runtime")
    if not isinstance(runtime, Mapping):
        raise ReceiptError("runtime receipt has no runtime payload")
    _private, Ed25519PublicKey, serialization = _ed25519()
    try:
        public = serialization.load_pem_public_key(_public_key_bytes())
        if not isinstance(public, Ed25519PublicKey):
            raise TypeError("bundled key is not Ed25519")
        signature = base64.b64decode(receipt["signature"], validate=True)
        public.verify(signature, canonical_json(dict(runtime)))
    except Exception as exc:
        raise ReceiptError("runtime receipt signature is invalid") from exc
    return dict(runtime)


def verify_scene_execution_receipt(
    receipt: Mapping[str, Any],
    *,
    expected: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify the independent executor facts attached to a scene response."""

    try:
        from .contracts import validate_document

        validate_document(dict(receipt), "scene-execution-receipt.schema.json")
    except Exception as exc:
        raise ReceiptError("scene execution receipt is invalid") from exc
    runtime = verify_signed_receipt(receipt)
    for field, value in (expected or {}).items():
        if runtime.get(field) != value:
            raise ReceiptError(f"scene execution receipt binding does not match {field}")
    mode = runtime.get("network_mode")
    if mode == "offline":
        if runtime.get("network_enforced") is not True:
            raise ReceiptError("offline scene execution is not independently enforced")
    else:
        policy = runtime.get("network_policy_receipt")
        policy_sha = runtime.get("network_policy_receipt_sha256")
        if not isinstance(policy, Mapping) or not isinstance(policy_sha, str):
            raise ReceiptError("scene execution network receipt is missing")
        expected_policy_sha = "sha256:" + hashlib.sha256(canonical_json(dict(policy))).hexdigest()
        if policy_sha != expected_policy_sha:
            raise ReceiptError("scene execution network receipt checksum is invalid")
        try:
            verify_network_policy_receipt(policy, now=now)
        except TypeError:
            verify_network_policy_receipt(policy)
        if policy.get("execution_id") != runtime.get("execution_id"):
            raise ReceiptError("scene execution network policy is bound to another execution")
        if policy.get("network_instance_id") != runtime.get("network_instance_id"):
            raise ReceiptError("scene execution network instance does not match")
    try:
        started = datetime.fromisoformat(str(runtime["started_at"]).replace("Z", "+00:00"))
        ended = datetime.fromisoformat(str(runtime["ended_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError) as exc:
        raise ReceiptError("scene execution receipt timestamps are invalid") from exc
    if started.tzinfo is None or ended.tzinfo is None or ended < started:
        raise ReceiptError("scene execution receipt time range is invalid")
    return runtime


def sign_network_policy(receipt: Mapping[str, Any]) -> dict[str, str]:
    """Sign a complete network policy payload in the controller process."""

    raw_key = _network_private_key_bytes()
    if raw_key is None:
        raise ReceiptError("network policy signing key is not configured")
    Ed25519PrivateKey, _public, serialization = _ed25519()
    payload = dict(receipt)
    payload.pop("signature", None)
    payload.pop("sha256", None)
    payload["key_id"] = NETWORK_POLICY_KEY_ID
    try:
        key = serialization.load_pem_private_key(raw_key, password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise TypeError("key is not Ed25519")
        signature = key.sign(canonical_json(payload))
    except Exception as exc:
        raise ReceiptError("network policy signing key is invalid") from exc
    return {
        "key_id": NETWORK_POLICY_KEY_ID,
        "signature": base64.b64encode(signature).decode("ascii"),
    }


def verify_network_policy_receipt(
    receipt: Mapping[str, Any], *, now: datetime | None = None, clock_skew_seconds: int = 30
) -> dict[str, Any]:
    """Verify controller identity, signature, and the receipt validity window."""

    if receipt.get("source") != "pixsembly-network-controller":
        raise ReceiptError("network policy receipt is not from the configured controller")
    if receipt.get("controller_id") != NETWORK_CONTROLLER_ID:
        raise ReceiptError("network policy controller identity is not trusted")
    if receipt.get("key_id") != NETWORK_POLICY_KEY_ID or not isinstance(receipt.get("signature"), str):
        raise ReceiptError("network policy receipt signature metadata is missing")
    if receipt.get("enforced") is not True:
        raise ReceiptError("network policy receipt is not enforced")
    if not isinstance(receipt.get("execution_id"), str) or not receipt.get("execution_id"):
        raise ReceiptError("network policy receipt has no execution id")
    if not isinstance(receipt.get("action_spec_sha256"), str):
        raise ReceiptError("network policy receipt has no action specification")
    # The network name, concrete controller instance, and rules digest are
    # part of the source proof.  Accepting an older record without them would
    # let a signed policy describe only an intention, not the controller that
    # enforced it.
    network_name = receipt.get("network_name")
    instance_id = receipt.get("network_instance_id")
    rules_sha256 = receipt.get("rules_sha256")
    if (
        not isinstance(network_name, str)
        or re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", network_name) is None
        or not isinstance(instance_id, str)
        or not instance_id
        or not isinstance(rules_sha256, str)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", rules_sha256) is None
    ):
        raise ReceiptError("network policy receipt instance binding is invalid")
    expected_rules = {
        "mode": receipt.get("mode"),
        "network_name": network_name,
        "destinations": receipt.get("destinations"),
    }
    expected_rules_sha256 = "sha256:" + hashlib.sha256(canonical_json(expected_rules)).hexdigest()
    if rules_sha256 != expected_rules_sha256:
        raise ReceiptError("network policy receipt rules digest is invalid")
    issued_at = receipt.get("issued_at")
    expires_at = receipt.get("expires_at")
    try:
        issued = datetime.fromisoformat(str(issued_at).replace("Z", "+00:00"))
        expires = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReceiptError("network policy receipt timestamps are invalid") from exc
    if issued.tzinfo is None or expires.tzinfo is None or expires <= issued:
        raise ReceiptError("network policy receipt validity window is invalid")
    current = now or datetime.now(timezone.utc)
    if current < issued.astimezone(timezone.utc) - timedelta(seconds=clock_skew_seconds):
        raise ReceiptError("network policy receipt is not valid yet")
    if current > expires.astimezone(timezone.utc) + timedelta(seconds=clock_skew_seconds):
        raise ReceiptError("network policy receipt has expired")
    payload = dict(receipt)
    payload.pop("signature", None)
    payload.pop("sha256", None)
    _private, Ed25519PublicKey, serialization = _ed25519()
    try:
        public = serialization.load_pem_public_key(_network_public_key_bytes())
        if not isinstance(public, Ed25519PublicKey):
            raise TypeError("network policy key is not Ed25519")
        signature = base64.b64decode(receipt["signature"], validate=True)
        public.verify(signature, canonical_json(payload))
    except Exception as exc:
        raise ReceiptError("network policy receipt signature is invalid") from exc
    return dict(receipt)


def _sign_service_payload(
    payload: Mapping[str, Any], *, env_name: str, key_id: str, label: str
) -> dict[str, str]:
    raw_key = _service_private_key_bytes(env_name, label)
    if raw_key is None:
        raise ReceiptError(f"{label} signing key is not configured")
    Ed25519PrivateKey, _public, serialization = _ed25519()
    try:
        key = serialization.load_pem_private_key(raw_key, password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise TypeError("key is not Ed25519")
        signature = key.sign(canonical_json(dict(payload)))
    except Exception as exc:
        raise ReceiptError(f"{label} signing key is invalid") from exc
    return {"key_id": key_id, "signature": base64.b64encode(signature).decode("ascii")}


def _verify_service_signature(
    receipt: Mapping[str, Any], *, key_id: str, public_key: bytes, label: str, ignored_fields: set[str]
) -> dict[str, Any]:
    if receipt.get("key_id") != key_id or not isinstance(receipt.get("signature"), str):
        raise ReceiptError(f"{label} signature metadata is missing")
    payload = dict(receipt)
    for field in ignored_fields | {"signature", "key_id"}:
        payload.pop(field, None)
    _private, Ed25519PublicKey, serialization = _ed25519()
    try:
        public = serialization.load_pem_public_key(public_key)
        if not isinstance(public, Ed25519PublicKey):
            raise TypeError("bundled key is not Ed25519")
        signature = base64.b64decode(receipt["signature"], validate=True)
        public.verify(signature, canonical_json(payload))
    except Exception as exc:
        raise ReceiptError(f"{label} signature is invalid") from exc
    return dict(receipt)


def sign_browser_session(receipt: Mapping[str, Any]) -> dict[str, str]:
    payload = dict(receipt)
    payload.pop("signature", None)
    payload.pop("key_id", None)
    payload.pop("receipt_sha256", None)
    payload.pop("case_id", None)
    payload.pop("project_copy_files_sha256", None)
    payload.pop("evidence", None)
    payload.pop("evidence_binding", None)
    return _sign_service_payload(
        payload,
        env_name="PIXSEMBLY_BROWSER_SESSION_PRIVATE_KEY",
        key_id=BROWSER_SESSION_KEY_ID,
        label="browser session",
    )


def verify_browser_session_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    if receipt.get("source") != "playwright-container":
        raise ReceiptError("browser session receipt is not from the production browser service")
    for field in ("execution_id", "action_spec_sha256", "run_id", "session_id", "driver_sha256", "image_digest"):
        if not isinstance(receipt.get(field), str) or not receipt.get(field):
            raise ReceiptError("browser session receipt is missing its execution binding")
    return _verify_service_signature(
        receipt,
        key_id=BROWSER_SESSION_KEY_ID,
        public_key=_browser_public_key_bytes(),
        label="browser session",
        ignored_fields={"receipt_sha256", "case_id", "evidence", "project_copy_files_sha256", "evidence_binding"},
    )


def sign_browser_gpu_capabilities(record: Mapping[str, Any]) -> dict[str, str]:
    """Sign GPU/WebGL capabilities observed by the browser service."""

    payload = dict(record)
    payload.pop("signature", None)
    payload.pop("key_id", None)
    payload.pop("capability_sha256", None)
    return _sign_service_payload(
        payload,
        env_name="PIXSEMBLY_BROWSER_SESSION_PRIVATE_KEY",
        key_id=BROWSER_SESSION_KEY_ID,
        label="browser GPU capability",
    )


def verify_browser_gpu_capabilities(record: Mapping[str, Any]) -> dict[str, Any]:
    """Verify a browser-service GPU/WebGL observation and its run identity."""

    if record.get("source") != "playwright-container":
        raise ReceiptError("GPU capability record is not from the production browser service")
    for field in ("request_id", "execution_id", "run_id", "case_id", "session_id", "browser_version", "driver_sha256", "image_digest"):
        if not isinstance(record.get(field), str) or not record[field]:
            raise ReceiptError(f"GPU capability record is missing {field}")
    if record.get("webgl") not in {"webgl1", "webgl2"}:
        raise ReceiptError("GPU capability record has an invalid WebGL version")
    if not isinstance(record.get("context_id"), str) or not record["context_id"]:
        raise ReceiptError("GPU capability record has no context identity")
    if not isinstance(record.get("max_texture_size"), int) or record["max_texture_size"] <= 0:
        raise ReceiptError("GPU capability record has no maximum texture size")
    for field in ("driver_sha256",):
        if _SHA256_PATTERN.fullmatch(str(record.get(field))) is None:
            raise ReceiptError("GPU capability record has an invalid driver digest")
    if "@sha256:" not in str(record.get("image_digest")):
        raise ReceiptError("GPU capability record has an invalid image digest")
    return _verify_service_signature(
        record,
        key_id=BROWSER_SESSION_KEY_ID,
        public_key=_browser_public_key_bytes(),
        label="browser GPU capability",
        ignored_fields={"capability_sha256"},
    )


def _browser_evidence_binding_payload(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Build the payload the browser service must sign after a case finishes."""

    binding = receipt.get("evidence_binding")
    if not isinstance(binding, Mapping):
        binding = receipt
    required = (
        "source",
        "execution_id",
        "action_spec_sha256",
        "run_id",
        "session_id",
        "case_id",
        "project_copy_files_sha256",
        "result_sha256",
        "evidence",
    )
    values: dict[str, Any] = {}
    for field in required:
        if field in {"case_id", "project_copy_files_sha256", "result_sha256", "evidence"}:
            value = binding.get(field)
        else:
            value = receipt.get(field)
        if value is None:
            raise ReceiptError(f"browser evidence binding is missing {field}")
        values[field] = value
    if values["source"] != "playwright-container":
        raise ReceiptError("browser evidence binding is not from the production browser service")
    if (
        not isinstance(values["result_sha256"], str)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", values["result_sha256"]) is None
    ):
        raise ReceiptError("browser evidence binding has an invalid result digest")
    if not isinstance(values["evidence"], list) or not values["evidence"]:
        raise ReceiptError("browser evidence binding has no evidence files")
    evidence: list[dict[str, str]] = []
    for item in values["evidence"]:
        if (
            not isinstance(item, Mapping)
            or not isinstance(item.get("path"), str)
            or not item.get("path")
            or not isinstance(item.get("sha256"), str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", item["sha256"])
        ):
            raise ReceiptError("browser evidence binding contains an invalid evidence file")
        evidence.append({"path": item["path"], "sha256": item["sha256"]})
    values["evidence"] = evidence
    return values


def _browser_evidence_binding_signed_payload(receipt: Mapping[str, Any]) -> dict[str, Any]:
    values = _browser_evidence_binding_payload(receipt)
    return {"binding_type": "browser_evidence", **values}


def sign_browser_evidence_binding(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Sign the final case, project-copy and evidence-file binding."""

    payload = _browser_evidence_binding_signed_payload(receipt)
    signed = _sign_service_payload(
        payload,
        env_name="PIXSEMBLY_BROWSER_SESSION_PRIVATE_KEY",
        key_id=BROWSER_SESSION_KEY_ID,
        label="browser evidence",
    )
    return {
        "case_id": payload["case_id"],
        "project_copy_files_sha256": payload["project_copy_files_sha256"],
        "result_sha256": payload["result_sha256"],
        "evidence": payload["evidence"],
        "key_id": signed["key_id"],
        "signature": signed["signature"],
        "sha256": "sha256:" + hashlib.sha256(canonical_json(payload)).hexdigest(),
    }


def verify_browser_evidence_binding(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Verify the browser service's final binding over case evidence."""

    binding = receipt.get("evidence_binding")
    if not isinstance(binding, Mapping):
        raise ReceiptError("browser evidence binding is missing")
    payload = _browser_evidence_binding_signed_payload(receipt)
    expected_sha256 = "sha256:" + hashlib.sha256(canonical_json(payload)).hexdigest()
    if binding.get("sha256") != expected_sha256:
        raise ReceiptError("browser evidence binding digest is invalid")
    signed_receipt = {
        **payload,
        "key_id": binding.get("key_id"),
        "signature": binding.get("signature"),
    }
    _verify_service_signature(
        signed_receipt,
        key_id=BROWSER_SESSION_KEY_ID,
        public_key=_browser_public_key_bytes(),
        label="browser evidence",
        ignored_fields=set(),
    )
    return dict(binding)


def sign_image_service_receipt(receipt: Mapping[str, Any]) -> dict[str, str]:
    payload = dict(receipt)
    payload.pop("signature", None)
    payload.pop("key_id", None)
    return _sign_service_payload(
        payload,
        env_name="PIXSEMBLY_IMAGE_SERVICE_PRIVATE_KEY",
        key_id=IMAGE_SERVICE_KEY_ID,
        label="image service",
    )


def verify_image_service_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    if receipt.get("source") != "pixsembly-image-service" or receipt.get("test_only") is True:
        raise ReceiptError("image service receipt is not from the production service")
    if not isinstance(receipt.get("service_instance_id"), str) or not receipt.get("service_instance_id"):
        raise ReceiptError("image service receipt is missing its service instance binding")
    return _verify_service_signature(
        receipt,
        key_id=IMAGE_SERVICE_KEY_ID,
        public_key=_image_public_key_bytes(),
        label="image service",
        ignored_fields=set(),
    )


def sign_measurement_service_receipt(receipt: Mapping[str, Any]) -> dict[str, str]:
    payload = dict(receipt)
    payload.pop("signature", None)
    payload.pop("key_id", None)
    return _sign_service_payload(
        payload,
        env_name="PIXSEMBLY_MEASUREMENT_SERVICE_PRIVATE_KEY",
        key_id=MEASUREMENT_SERVICE_KEY_ID,
        label="measurement service",
    )


def verify_measurement_service_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    if receipt.get("source") != "pixsembly-measurement-service" or receipt.get("test_only") is True:
        raise ReceiptError("measurement service receipt is not from the production service")
    for field in ("service_instance_id", "measurement_id"):
        if not isinstance(receipt.get(field), str) or not receipt[field]:
            raise ReceiptError(f"measurement service receipt is missing its {field}")
    for field in ("input_sha256", "value_sha256"):
        if not isinstance(receipt.get(field), str) or _SHA256_PATTERN.fullmatch(receipt[field]) is None:
            raise ReceiptError(f"measurement service receipt has an invalid {field}")
    return _verify_service_signature(
        receipt,
        key_id=MEASUREMENT_SERVICE_KEY_ID,
        public_key=_measurement_public_key_bytes(),
        label="measurement service",
        ignored_fields=set(),
    )


def _registration_payload(record: Mapping[str, Any]) -> dict[str, Any]:
    payload = dict(record)
    for field in ("signature", "key_id", "registration_payload_sha256"):
        payload.pop(field, None)
    return payload


def sign_scene_renderer_registration(record: Mapping[str, Any]) -> dict[str, Any]:
    """Sign a renderer registration issued by the protected registry service."""

    payload = _registration_payload(record)
    payload["source"] = "pixsembly-renderer-registry"
    payload_digest = _sha256_value(payload)
    signed = _sign_service_payload(
        payload,
        env_name="PIXSEMBLY_SCENE_RENDERER_REGISTRY_PRIVATE_KEY",
        key_id=SCENE_RENDERER_REGISTRATION_KEY_ID,
        label="scene renderer registration",
    )
    return {
        "source": payload["source"],
        "key_id": signed["key_id"],
        "registration_payload_sha256": payload_digest,
        "signature": signed["signature"],
    }


def verify_scene_renderer_registration(
    record: Mapping[str, Any], *, now: datetime | None = None, clock_skew_seconds: int = 30
) -> dict[str, Any]:
    """Verify registry identity, payload digest and validity window."""

    if not isinstance(record, Mapping) or record.get("source") != "pixsembly-renderer-registry":
        raise ReceiptError("scene renderer registration is not from the protected registry")
    if record.get("key_id") != SCENE_RENDERER_REGISTRATION_KEY_ID:
        raise ReceiptError("scene renderer registration key is not trusted")
    expected_digest = _sha256_value({**_registration_payload(record), "source": record.get("source")})
    if record.get("registration_payload_sha256") != expected_digest:
        raise ReceiptError("scene renderer registration payload checksum is invalid")
    issued_at = record.get("issued_at")
    expires_at = record.get("expires_at")
    try:
        issued = datetime.fromisoformat(str(issued_at).replace("Z", "+00:00"))
        expires = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ReceiptError("scene renderer registration timestamps are invalid") from exc
    if issued.tzinfo is None or expires.tzinfo is None or expires <= issued:
        raise ReceiptError("scene renderer registration validity window is invalid")
    if expires - issued > timedelta(days=1):
        raise ReceiptError("scene renderer registration validity window is too long")
    current = now or datetime.now(timezone.utc)
    if current < issued.astimezone(timezone.utc) - timedelta(seconds=clock_skew_seconds):
        raise ReceiptError("scene renderer registration is not valid yet")
    if current > expires.astimezone(timezone.utc) + timedelta(seconds=clock_skew_seconds):
        raise ReceiptError("scene renderer registration has expired")
    return _verify_service_signature(
        record,
        key_id=SCENE_RENDERER_REGISTRATION_KEY_ID,
        public_key=_scene_registration_public_key_bytes(),
        label="scene renderer registration",
        ignored_fields={"registration_payload_sha256"},
    )


_SCENE_LIFECYCLE = ("prepare", "load", "ready", "state", "seek", "capture", "teardown")
_SCENE_METRICS = (
    "fps",
    "frame_ms",
    "draw_calls",
    "max_texture_size",
    "texture_memory_mb",
    "initial_ready_ms",
)


def _validate_scene_renderer_validity_window(
    receipt: Mapping[str, Any], *, now: datetime | None = None, clock_skew_seconds: int = 30
) -> None:
    """Require a short, signed validity window for production renderer receipts."""

    instance_id = receipt.get("service_instance_id")
    if not isinstance(instance_id, str) or re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", instance_id) is None:
        raise ReceiptError("scene renderer receipt service instance binding is invalid")
    issued_at = receipt.get("issued_at")
    expires_at = receipt.get("expires_at")
    try:
        issued = datetime.fromisoformat(str(issued_at).replace("Z", "+00:00"))
        expires = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReceiptError("scene renderer receipt timestamps are invalid") from exc
    if issued.tzinfo is None or expires.tzinfo is None or expires <= issued:
        raise ReceiptError("scene renderer receipt validity window is invalid")
    # A renderer receipt should remain useful for one execution, not become a
    # reusable production credential. One day is a hard upper bound in addition
    # to the request-specific expiry check.
    if expires - issued > timedelta(days=1):
        raise ReceiptError("scene renderer receipt validity window is too long")
    current = now or datetime.now(timezone.utc)
    if current < issued.astimezone(timezone.utc) - timedelta(seconds=clock_skew_seconds):
        raise ReceiptError("scene renderer receipt is not valid yet")
    if current > expires.astimezone(timezone.utc) + timedelta(seconds=clock_skew_seconds):
        raise ReceiptError("scene renderer receipt has expired")


def _scene_renderer_payload(receipt: Mapping[str, Any]) -> dict[str, Any]:
    payload = dict(receipt)
    payload.pop("signature", None)
    payload.pop("key_id", None)
    payload.pop("receipt_payload_sha256", None)
    payload.pop("payload_sha256", None)
    return payload


def _validate_scene_renderer_shape(receipt: Mapping[str, Any]) -> None:
    required = (
        "source",
        "project_id",
        "revision",
        "execution_id",
        "run_id",
        "scene_id",
        "scene_input_sha256",
        "renderer_id",
        "renderer_version",
        "runtime_sha256",
        "asset_sha256s",
        "font_sha256s",
        "scene_payload_sha256",
        "renderer_payload_sha256",
        "lifecycle",
        "metrics",
    )
    legacy_payload = "payload_sha256" in receipt and "renderer_payload_sha256" not in receipt
    if legacy_payload:
        # Accept old test fixtures during migration. Production receipts
        # signed by the current renderer must use the explicit fields.
        required = tuple(
            "payload_sha256" if field in {"scene_payload_sha256", "renderer_payload_sha256"} else field
            for field in required
        )
    else:
        required = (*required, "service_instance_id", "issued_at", "expires_at")
    if not legacy_payload and "receipt_payload_sha256" not in receipt:
        raise ReceiptError("scene renderer receipt is missing its receipt payload checksum")
    if not legacy_payload and receipt.get("receipt_payload_version") != SCENE_RECEIPT_PAYLOAD_VERSION:
        raise ReceiptError("scene renderer receipt payload version is invalid")
    if any(field not in receipt for field in required):
        raise ReceiptError("scene renderer receipt is missing its binding")
    if receipt.get("source") != "pixsembly-scene-renderer":
        raise ReceiptError("scene renderer receipt is not from the production renderer")
    checksum_fields = ("scene_input_sha256", "runtime_sha256")
    if legacy_payload:
        checksum_fields = (*checksum_fields, "payload_sha256")
    else:
        checksum_fields = (*checksum_fields, "scene_payload_sha256", "renderer_payload_sha256", "receipt_payload_sha256")
    for field in checksum_fields:
        if not isinstance(receipt.get(field), str) or _SHA256_PATTERN.fullmatch(receipt[field]) is None:
            raise ReceiptError(f"scene renderer receipt has an invalid {field}")
    if not isinstance(receipt.get("project_id"), str) or not receipt["project_id"]:
        raise ReceiptError("scene renderer receipt has no project id")
    if not isinstance(receipt.get("revision"), int) or isinstance(receipt["revision"], bool) or receipt["revision"] < 0:
        raise ReceiptError("scene renderer receipt has an invalid revision")
    for field in ("execution_id", "run_id", "scene_id", "renderer_id", "renderer_version"):
        if not isinstance(receipt.get(field), str) or not receipt[field]:
            raise ReceiptError(f"scene renderer receipt has no {field}")
    lifecycle = receipt.get("lifecycle")
    if lifecycle != list(_SCENE_LIFECYCLE):
        raise ReceiptError("scene renderer receipt lifecycle is incomplete or out of order")
    metrics = receipt.get("metrics")
    if not isinstance(metrics, Mapping) or set(metrics) != set(_SCENE_METRICS):
        raise ReceiptError("scene renderer receipt metrics are incomplete")
    if any(
        not isinstance(metrics[name], (int, float)) or isinstance(metrics[name], bool)
        for name in _SCENE_METRICS
    ):
        raise ReceiptError("scene renderer receipt metrics are invalid")
    for field in ("asset_sha256s", "font_sha256s"):
        values = receipt.get(field)
        if not isinstance(values, list) or any(
            not isinstance(value, str) or _SHA256_PATTERN.fullmatch(value) is None for value in values
        ) or len(values) != len(set(values)):
            raise ReceiptError(f"scene renderer receipt {field} are invalid")
    dependencies = receipt.get("asset_dependencies")
    if receipt.get("source") == "pixsembly-scene-renderer" and ("signature" in receipt or "key_id" in receipt) and not isinstance(dependencies, list):
        raise ReceiptError("scene renderer receipt asset dependencies are missing")
    if isinstance(dependencies, list):
        dependency_hashes: list[str] = []
        for dependency in dependencies:
            if not isinstance(dependency, Mapping) or any(
                not isinstance(dependency.get(field), str) or not dependency[field]
                for field in ("asset_key", "source", "path", "sha256")
            ):
                raise ReceiptError("scene renderer receipt asset dependency is invalid")
            if _SHA256_PATTERN.fullmatch(dependency["sha256"]) is None:
                raise ReceiptError("scene renderer receipt asset dependency checksum is invalid")
            dependency_hashes.append(dependency["sha256"])
        if sorted(set(dependency_hashes)) != sorted(receipt.get("asset_sha256s", [])):
            raise ReceiptError("scene renderer receipt asset dependency hashes do not match")
    if "signature" in receipt or "key_id" in receipt:
        checksum_field = "receipt_payload_sha256" if not legacy_payload else "payload_sha256"
        expected_payload_sha256 = "sha256:" + hashlib.sha256(canonical_json(_scene_renderer_payload(receipt))).hexdigest()
        if receipt.get(checksum_field) != expected_payload_sha256:
            raise ReceiptError("scene renderer receipt receipt payload checksum is invalid")
    response_digest = receipt.get("response_payload_sha256")
    if response_digest is not None and (
        not isinstance(response_digest, str) or _SHA256_PATTERN.fullmatch(response_digest) is None
    ):
        raise ReceiptError("scene renderer receipt response digest is invalid")
    action_digests = receipt.get("action_observation_sha256s")
    if action_digests is not None:
        if not isinstance(action_digests, list):
            raise ReceiptError("scene renderer receipt action observation digests are invalid")
        sequences: list[int] = []
        for item in action_digests:
            if (
                not isinstance(item, Mapping)
                or not isinstance(item.get("sequence"), int)
                or isinstance(item.get("sequence"), bool)
                or not isinstance(item.get("sha256"), str)
                or _SHA256_PATTERN.fullmatch(item["sha256"]) is None
            ):
                raise ReceiptError("scene renderer receipt action observation digest is invalid")
            sequences.append(item["sequence"])
        if sequences != sorted(set(sequences)):
            raise ReceiptError("scene renderer receipt action observation digests are not ordered")
    output_digest = receipt.get("output_manifest_sha256")
    if output_digest is not None and (
        not isinstance(output_digest, str) or _SHA256_PATTERN.fullmatch(output_digest) is None
    ):
        raise ReceiptError("scene renderer receipt output digest is invalid")
    request_id = receipt.get("request_id")
    if request_id is not None and (not isinstance(request_id, str) or not request_id):
        raise ReceiptError("scene renderer receipt request id is invalid")
    request_sha256 = receipt.get("request_sha256")
    if request_sha256 is not None and (
        not isinstance(request_sha256, str) or _SHA256_PATTERN.fullmatch(request_sha256) is None
    ):
        raise ReceiptError("scene renderer receipt request checksum is invalid")


def sign_scene_renderer_receipt(
    receipt: Mapping[str, Any], *, response: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Sign a renderer-owned receipt after its scene bindings are assembled."""

    payload = dict(receipt)
    payload.pop("signature", None)
    payload.pop("key_id", None)
    if response is not None:
        response_binding = scene_renderer_response_binding(response)
        for field, value in response_binding.items():
            if field in payload and payload[field] != value:
                raise ReceiptError(f"scene renderer receipt {field} does not match the response")
            payload[field] = value
        if isinstance(response.get("request_id"), str):
            payload.setdefault("request_id", response["request_id"])
    if "asset_dependencies" not in payload:
        payload["asset_dependencies"] = [
            {
                "asset_key": f"legacy:{index}",
                "source": "legacy.asset_sha256s",
                "path": f"legacy/{index}",
                "sha256": value,
            }
            for index, value in enumerate(payload.get("asset_sha256s", []))
        ]
    legacy_payload = (
        "scene_payload_sha256" not in payload
        and "renderer_payload_sha256" not in payload
        and "receipt_payload_sha256" not in payload
    )
    if legacy_payload:
        payload["payload_sha256"] = "sha256:" + hashlib.sha256(
            canonical_json(_scene_renderer_payload(payload))
        ).hexdigest()
    else:
        # The renderer owns these two input digests.  A caller may provide the
        # old digest while constructing a migration fixture, but a production
        # receipt must carry explicit scene and renderer digests.
        if "scene_payload_sha256" not in payload:
            if isinstance(payload.get("payload_sha256"), str):
                payload["scene_payload_sha256"] = payload["payload_sha256"]
            else:
                raise ReceiptError("scene renderer receipt is missing its scene payload checksum")
        if "renderer_payload_sha256" not in payload:
            payload["renderer_payload_sha256"] = "sha256:" + hashlib.sha256(
                canonical_json(
                    {
                        "scene_payload_sha256": payload["scene_payload_sha256"],
                        "renderer_id": payload.get("renderer_id"),
                        "renderer_version": payload.get("renderer_version"),
                    }
                )
            ).hexdigest()
        payload["receipt_payload_version"] = SCENE_RECEIPT_PAYLOAD_VERSION
        payload["receipt_payload_sha256"] = "sha256:" + hashlib.sha256(
            canonical_json(_scene_renderer_payload(payload))
        ).hexdigest()
    _validate_scene_renderer_shape({**payload, "source": "pixsembly-scene-renderer"})
    signed = _sign_service_payload(
        payload,
        env_name="PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY",
        key_id=SCENE_RENDERER_KEY_ID,
        label="scene renderer",
    )
    if legacy_payload:
        return {
            "payload_sha256": payload["payload_sha256"],
            "asset_dependencies": payload["asset_dependencies"],
            **signed,
        }
    return {
        "scene_payload_sha256": payload["scene_payload_sha256"],
        "renderer_payload_sha256": payload["renderer_payload_sha256"],
        "receipt_payload_version": payload["receipt_payload_version"],
        "receipt_payload_sha256": payload["receipt_payload_sha256"],
        **{
            field: payload[field]
            for field in ("request_id", "request_sha256")
            if field in payload
        },
        "asset_dependencies": payload["asset_dependencies"],
        **{
            field: payload[field]
            for field in (
                "response_payload_sha256",
                "action_observation_sha256s",
                "output_manifest_sha256",
            )
            if field in payload
        },
        **signed,
    }


def verify_scene_renderer_receipt(
    receipt: Mapping[str, Any], *, expected: Mapping[str, Any] | None = None,
    now: datetime | None = None, clock_skew_seconds: int = 30,
    response: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify a renderer receipt and its bindings to the current scene run."""

    _validate_scene_renderer_shape(receipt)
    if (
        receipt.get("source") == "pixsembly-scene-renderer"
        and "signature" in receipt
        and "receipt_payload_version" in receipt
    ):
        _validate_scene_renderer_validity_window(
            receipt,
            now=now,
            clock_skew_seconds=clock_skew_seconds,
        )
    for field, value in (expected or {}).items():
        if receipt.get(field) != value:
            raise ReceiptError(f"scene renderer receipt binding does not match {field}")
    if response is not None:
        response_binding = scene_renderer_response_binding(response)
        for field, value in response_binding.items():
            if receipt.get(field) != value:
                raise ReceiptError(f"scene renderer receipt does not bind response {field}")
    return _verify_service_signature(
        receipt,
        key_id=SCENE_RENDERER_KEY_ID,
        public_key=SCENE_RENDERER_PUBLIC_KEY_PEM,
        label="scene renderer",
        ignored_fields=set(),
    )


__all__ = [
    "KEY_ID",
    "BROWSER_SESSION_KEY_ID",
    "BROWSER_SESSION_PUBLIC_KEY_PEM",
    "IMAGE_SERVICE_KEY_ID",
    "IMAGE_SERVICE_PUBLIC_KEY_PEM",
    "MEASUREMENT_SERVICE_KEY_ID",
    "MEASUREMENT_SERVICE_PUBLIC_KEY_PEM",
    "SCENE_RENDERER_KEY_ID",
    "SCENE_RENDERER_PUBLIC_KEY_PEM",
    "SCENE_RENDERER_REGISTRATION_KEY_ID",
    "SCENE_RENDERER_REGISTRATION_PUBLIC_KEY_PEM",
    "NETWORK_CONTROLLER_ID",
    "NETWORK_POLICY_KEY_ID",
    "NETWORK_POLICY_PUBLIC_KEY_PEM",
    "PUBLIC_KEY_PEM",
    "ReceiptError",
    "production_signing_available",
    "sign_network_policy",
    "sign_browser_session",
    "sign_browser_evidence_binding",
    "sign_image_service_receipt",
    "sign_runtime",
    "verify_network_policy_receipt",
    "verify_browser_session_receipt",
    "sign_browser_gpu_capabilities",
    "verify_browser_gpu_capabilities",
    "verify_browser_evidence_binding",
    "verify_image_service_receipt",
    "sign_measurement_service_receipt",
    "verify_measurement_service_receipt",
    "scene_renderer_response_binding",
    "sign_scene_renderer_receipt",
    "verify_scene_renderer_receipt",
    "sign_scene_renderer_registration",
    "verify_scene_renderer_registration",
    "verify_signed_receipt",
    "verify_scene_execution_receipt",
]
