"""Record image-generation attempts without placing credentials in requests."""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image

from .contracts import validate_document
from .receipt_crypto import ReceiptError, verify_image_service_receipt


class ImageToolError(RuntimeError):
    """Raised when an image request is unsafe or cannot be written."""


_SECRET_PATTERNS = (
    re.compile(r"(?i)(?:api[_-]?key|secret|token|password)\s*[:=]"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
)


@dataclass(frozen=True)
class ImageToolRequest:
    prompt: str
    output_path: Path
    refs: tuple[Path, ...] = field(default_factory=tuple)
    model: str = ""
    action_id: str = ""
    expected_size: tuple[int, int] | None = None
    allow_transparency: bool = True


@dataclass(frozen=True)
class ImageServiceResponse:
    """Bytes and the signed record returned by the external image service."""

    data: bytes
    receipt: Mapping[str, object]


class ImageTool:
    """Validate an external image-service response before publishing bytes."""

    def __init__(
        self,
        *,
        runner: Callable[[ImageToolRequest], bytes] | None = None,
        service_client: Callable[[ImageToolRequest], ImageServiceResponse] | None = None,
        output_root: Path | None = None,
        allow_overwrite: bool = False,
        production: bool = False,
        service_receipt: Mapping[str, object] | None = None,
    ) -> None:
        self._runner = runner or self._unavailable_runner
        self._service_client = service_client
        self._output_root = output_root.resolve() if output_root is not None else None
        self._allow_overwrite = bool(allow_overwrite)
        self._production = bool(production)
        self._service_receipt = dict(service_receipt) if isinstance(service_receipt, Mapping) else None
        self.calls: list[dict[str, object]] = []

    @staticmethod
    def _unavailable_runner(request: ImageToolRequest) -> bytes:
        raise ImageToolError("no image tool provider is configured")

    def _check_request(self, request: ImageToolRequest) -> None:
        if not isinstance(request, ImageToolRequest):
            raise ImageToolError("request must be an ImageToolRequest")
        if not isinstance(request.prompt, str) or not request.prompt.strip():
            raise ImageToolError("prompt must be a non-empty string")
        if self._output_root is None:
            raise ImageToolError("output_root is required for image generation")
        if any(pattern.search(request.prompt) for pattern in _SECRET_PATTERNS):
            raise ImageToolError("prompt must not contain credentials")
        if not isinstance(request.output_path, Path) or not request.output_path.is_absolute() or request.output_path.is_dir() or request.output_path.is_symlink():
            raise ImageToolError("output_path must be a file path")
        if request.output_path.exists() and not self._allow_overwrite:
            raise ImageToolError("output_path already exists")
        if self._output_root is not None:
            try:
                request.output_path.resolve(strict=False).relative_to(self._output_root)
            except ValueError as exc:
                raise ImageToolError("output_path must stay inside the configured output root") from exc
        # Check every existing component.  A check of only the immediate
        # parent still allows ``tmp/link/new/hero.png`` to escape through a
        # symlink in ``tmp/link``.
        missing: list[Path] = []
        current = request.output_path.parent
        while not current.exists() and current != current.parent:
            missing.append(current)
            current = current.parent
        if current.is_symlink() and not (current.parent == current.parent.parent and current.name in {"var", "tmp"}):
            raise ImageToolError("output path contains an unsafe parent")
        if not current.is_dir():
            raise ImageToolError("output path contains an unsafe parent")
        for component in reversed(missing):
            component.mkdir()
        current = request.output_path.parent
        while current != current.parent:
            system_alias = current.is_symlink() and current.parent == current.parent.parent and current.name in {"var", "tmp"}
            if (current.is_symlink() and not system_alias) or not current.is_dir():
                raise ImageToolError("output path contains a symbolic-link directory")
            current = current.parent
        if request.expected_size is not None:
            if (
                not isinstance(request.expected_size, tuple)
                or len(request.expected_size) != 2
                or any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in request.expected_size)
            ):
                raise ImageToolError("expected_size must contain two positive integers")
        for ref in request.refs:
            if not isinstance(ref, Path) or ref.is_symlink() or not ref.is_file():
                raise ImageToolError("reference image must be a regular file")
            ref_parent = ref.parent
            while ref_parent != ref_parent.parent:
                system_alias = ref_parent.is_symlink() and ref_parent.parent == ref_parent.parent.parent and ref_parent.name in {"var", "tmp"}
                if ref_parent.is_symlink() and not system_alias:
                    raise ImageToolError("reference image path contains a symbolic-link directory")
                ref_parent = ref_parent.parent
            try:
                with Image.open(ref) as image:
                    image.verify()
            except Exception as exc:
                raise ImageToolError("reference image cannot be decoded") from exc

    @staticmethod
    def _decode_output(data: bytes) -> tuple[bytes, dict[str, object]]:
        try:
            with Image.open(io.BytesIO(data)) as image:
                width, height = image.size
                if width <= 0 or height <= 0 or width * height > 100_000_000:
                    raise ImageToolError("image dimensions must be positive")
                has_alpha = "A" in image.getbands() or (image.mode == "P" and "transparency" in image.info)
                format_name = str(image.format or "").lower()
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                image.load()
        except ImageToolError:
            raise
        except Exception as exc:
            raise ImageToolError("image provider returned undecodable image bytes") from exc
        return data, {"width": width, "height": height, "has_alpha": bool(has_alpha), "format": format_name}

    @staticmethod
    def _open_directory_fd(path: Path) -> int:
        """Open every directory component without following a symlink."""

        resolved = Path(path).resolve(strict=True)
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(os.sep, flags)
        try:
            for part in resolved.parts[1:]:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            return fd
        except Exception:
            os.close(fd)
            raise

    @staticmethod
    def _read_published(path: Path) -> tuple[bytes, os.stat_result]:
        """Read a published image and make replacement visible to the caller."""

        directory_fd = ImageTool._open_directory_fd(path.parent)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path.name, flags, dir_fd=directory_fd)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise ImageToolError("generated output is not a regular file")
            chunks: list[bytes] = []
            while True:
                chunk = os.read(fd, 1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
            after = os.fstat(fd)
        finally:
            os.close(fd)
        if (before.st_dev, before.st_ino, before.st_size) != (after.st_dev, after.st_ino, after.st_size):
            os.close(directory_fd)
            raise ImageToolError("generated output changed while reading")
        try:
            visible = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
        except OSError as exc:
            os.close(directory_fd)
            raise ImageToolError("generated output disappeared after publication") from exc
        os.close(directory_fd)
        if not stat.S_ISREG(visible.st_mode) or (visible.st_dev, visible.st_ino) != (before.st_dev, before.st_ino):
            raise ImageToolError("generated output was replaced after publication")
        return b"".join(chunks), before

    @staticmethod
    def _action_id(base: str, attempt: int) -> str:
        if attempt == 0 and base:
            return base
        prefix = base or "image"
        return f"{prefix}-retry-{attempt}-{uuid.uuid4().hex[:12]}"

    def generate(self, request: ImageToolRequest, *, retries: int = 0) -> dict[str, object]:
        self._check_request(request)
        if not isinstance(retries, int) or isinstance(retries, bool) or retries < 0:
            raise ImageToolError("retries must be a non-negative integer")
        if self._production and self._service_client is None and self._service_receipt is None:
            return {
                "schema_version": "2.0",
                "status": "runtime_unavailable",
                "action_id": request.action_id or "image",
                "attempts": 0,
                "attempt_action_ids": [],
                "call_count": len(self.calls),
                "output_path": str(request.output_path),
                "errors": ["production image service is unavailable"],
            }
        action_ids: list[str] = []
        errors: list[str] = []
        prompt_hash = "sha256:" + hashlib.sha256(request.prompt.encode("utf-8")).hexdigest()
        for attempt in range(retries + 1):
            action_id = self._action_id(request.action_id, attempt)
            action_ids.append(action_id)
            call = {
                "action_id": action_id,
                "attempt": attempt + 1,
                "prompt_sha256": prompt_hash,
                "model": request.model,
                "output_path": str(request.output_path),
            }
            self.calls.append(call)
            try:
                if self._production and self._service_client is None:
                    raise ImageToolError("production image generation requires an external image service client")
                service_receipt: Mapping[str, object] | None = None
                if self._service_client is not None:
                    response = self._service_client(request)
                    if not isinstance(response, ImageServiceResponse):
                        raise ImageToolError("image service returned an invalid response")
                    data = response.data
                    service_receipt = response.receipt
                else:
                    data = self._runner(request)
                if not isinstance(data, bytes) or not data:
                    raise ImageToolError("image provider returned no bytes")
                data, image_metadata = self._decode_output(data)
                if request.expected_size is not None and (image_metadata["width"], image_metadata["height"]) != request.expected_size:
                    raise ImageToolError("generated image dimensions do not match expected_size")
                if not request.allow_transparency and image_metadata["has_alpha"]:
                    raise ImageToolError("generated image must be opaque")
                output_bytes = data
                output_sha256 = "sha256:" + hashlib.sha256(output_bytes).hexdigest()
                receipt = dict(service_receipt or self._service_receipt) if (service_receipt or self._service_receipt) is not None else {
                    "schema_version": "2.0",
                    "kind": "image_service_receipt",
                    "source": "injected-image-provider",
                    "test_only": True,
                    "request_id": action_id,
                    "action_id": action_id,
                    "prompt_sha256": prompt_hash,
                    "model": request.model,
                    "status": "passed",
                    "output_path": str(request.output_path),
                    "output_sha256": output_sha256,
                    "width": image_metadata["width"],
                    "height": image_metadata["height"],
                    "format": image_metadata["format"],
                    "has_alpha": image_metadata["has_alpha"],
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                for field_name, expected in {
                    "request_id": action_id,
                    "action_id": action_id,
                    "prompt_sha256": prompt_hash,
                    "output_path": str(request.output_path),
                    "output_sha256": output_sha256,
                    "width": image_metadata["width"],
                    "height": image_metadata["height"],
                    "format": image_metadata["format"],
                    "has_alpha": image_metadata["has_alpha"],
                }.items():
                    if receipt.get(field_name) != expected:
                        raise ImageToolError(f"image service receipt does not match {field_name}")
                try:
                    validate_document(receipt, "image-service-receipt.schema.json")
                except Exception as exc:
                    raise ImageToolError("image service receipt is invalid") from exc
                if self._production and receipt.get("source") != "pixsembly-image-service":
                    raise ImageToolError("production image service receipt is not from the image service")
                if self._production:
                    try:
                        verify_image_service_receipt(receipt)
                    except ReceiptError as exc:
                        raise ImageToolError("production image service receipt signature is invalid") from exc

                # Do not publish provider bytes until the service record has
                # been checked. A failed or forged production record must not
                # leave an image that later code could mistake for a result.
                parent = request.output_path.parent.resolve(strict=True)
                directory_fd = self._open_directory_fd(parent)
                temporary_name = f".{request.output_path.name}.{uuid.uuid4().hex}.tmp"
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(temporary_name, flags, 0o644, dir_fd=directory_fd)
                try:
                    offset = 0
                    while offset < len(output_bytes):
                        offset += os.write(fd, output_bytes[offset:])
                    os.fsync(fd)
                finally:
                    os.close(fd)
                target_name = request.output_path.name
                try:
                    existing = os.stat(target_name, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    existing = None
                if existing is not None and not self._allow_overwrite:
                    os.unlink(temporary_name, dir_fd=directory_fd)
                    os.close(directory_fd)
                    raise ImageToolError("output_path changed while generating")
                if existing is not None and stat.S_ISLNK(existing.st_mode):
                    os.unlink(temporary_name, dir_fd=directory_fd)
                    os.close(directory_fd)
                    raise ImageToolError("output_path must not be a symbolic link")
                if self._allow_overwrite:
                    os.replace(temporary_name, target_name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
                else:
                    # A hard link with an exclusive destination prevents a
                    # late-created file from being overwritten between the
                    # existence check and publication.  Both lookups happen
                    # relative to the already-opened parent directory.
                    try:
                        os.link(Path(temporary_name), Path(target_name), src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
                    except FileExistsError as exc:
                        raise ImageToolError("output_path changed while generating") from exc
                    finally:
                        try:
                            os.unlink(temporary_name, dir_fd=directory_fd)
                        except FileNotFoundError:
                            pass
                os.close(directory_fd)
                # The bytes that are actually present at the destination are
                # the only bytes that may be recorded.  Re-open the published
                # file after the rename so a concurrent replacement cannot
                # make the metadata describe a different image.
                published, _published_identity = self._read_published(request.output_path)
                published, published_metadata = self._decode_output(published)
                if published != output_bytes:
                    raise ImageToolError("generated output changed after publication")
                if published_metadata != image_metadata:
                    raise ImageToolError("generated output metadata changed after publication")
                result = {
                    "schema_version": "2.0",
                    "status": "passed",
                    "action_id": action_id,
                    "attempts": attempt + 1,
                    "attempt_action_ids": action_ids,
                    "call_count": len(self.calls),
                    "output_path": str(request.output_path),
                    "output_sha256": output_sha256,
                    **published_metadata,
                    "errors": errors,
                    "service_receipt": receipt,
                }
                return result
            except Exception as exc:
                safe_error = re.sub(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*[^\s,;]+", r"\1=[redacted]", str(exc))
                safe_error = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "[redacted]", safe_error)
                errors.append(safe_error)
                call["error"] = safe_error
                if attempt == retries:
                    return {
                        "schema_version": "2.0",
                        "status": "failed",
                        "action_id": action_id,
                        "attempts": attempt + 1,
                        "attempt_action_ids": action_ids,
                        "call_count": len(self.calls),
                        "output_path": str(request.output_path),
                        "errors": errors,
                    }
        raise AssertionError("unreachable")


__all__ = ["ImageServiceResponse", "ImageTool", "ImageToolError", "ImageToolRequest"]
