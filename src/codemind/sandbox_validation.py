"""Pure request validation for the sandbox runner.

This module deliberately imports neither FastAPI nor Docker, so the
security-sensitive rules that guard a sandbox execution can be unit
tested in any environment. The HTTP layer in ``sandbox_service``
translates :class:`SandboxValidationError` into an HTTP response with
the same status code and detail.
"""

from __future__ import annotations

import base64
import io
import json
import tarfile
from hmac import compare_digest

MAX_ARCHIVE_BYTES = 80 * 1024 * 1024
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_ARCHIVE_FILES = 20_000
ALLOWED_COMMANDS = frozenset({"pytest", "python"})
MAX_COMMAND_PARTS = 16
MAX_COMMAND_PART_LENGTH = 512
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 300


class SandboxValidationError(ValueError):
    """A sandbox request failed validation.

    ``status_code`` and ``detail`` are the HTTP response the runner has
    always returned for the failure, carried here so the transport
    layer does not need to know the individual rules.
    """

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def require_authorized(authorization: str | None, expected_token: str) -> None:
    """Reject the request unless it carries the configured bearer token.

    An empty ``expected_token`` means the runner is not configured, in
    which case every request is rejected.
    """
    supplied = (authorization or "").removeprefix("Bearer ").strip()
    if not expected_token or not compare_digest(supplied, expected_token):
        raise SandboxValidationError(401, "Unauthorized")


def validate_content_length(content_length: int) -> None:
    """Reject a declared archive size outside the accepted range."""
    if content_length <= 0 or content_length > MAX_ARCHIVE_BYTES:
        raise SandboxValidationError(413, "Archive size is invalid")


def validate_archive_length(archive_bytes: bytes, content_length: int) -> None:
    """Reject an archive whose actual size differs from the declared size."""
    if len(archive_bytes) != content_length:
        raise SandboxValidationError(413, "Archive size is invalid")


def parse_execution_settings(command_header: str, timeout_header: str) -> tuple[list[str], int]:
    """Decode and validate the command and timeout request headers.

    The command header is the URL-safe base64 encoding of a JSON array
    of strings whose first element is an allowed executable. Returns
    the command and the timeout in seconds.
    """
    try:
        command = json.loads(base64.urlsafe_b64decode(command_header).decode())
    except ValueError as exc:
        raise SandboxValidationError(422, "Invalid sandbox command") from exc
    if (
        not isinstance(command, list)
        or not command
        or len(command) > MAX_COMMAND_PARTS
        or command[0] not in ALLOWED_COMMANDS
        or any(
            not isinstance(part, str) or len(part) > MAX_COMMAND_PART_LENGTH or "\x00" in part
            for part in command
        )
    ):
        raise SandboxValidationError(422, "Invalid sandbox command")
    try:
        timeout = int(timeout_header)
    except ValueError as exc:
        raise SandboxValidationError(422, "Invalid sandbox timeout") from exc
    if timeout < MIN_TIMEOUT_SECONDS or timeout > MAX_TIMEOUT_SECONDS:
        raise SandboxValidationError(422, "Invalid sandbox timeout")
    return command, timeout


def validate_archive(archive_bytes: bytes) -> None:
    """Reject an uncompressed tar archive that is unsafe to extract.

    Only regular files and directories with plain relative paths are
    accepted, subject to per-file, total-size and entry-count limits.
    """
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as archive:
            entries = archive.getmembers()
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise SandboxValidationError(400, "Invalid sandbox archive") from exc
    if len(entries) > MAX_ARCHIVE_FILES:
        raise SandboxValidationError(400, "Sandbox archive contains too many files")
    total_size = 0
    for entry in entries:
        parts = entry.name.replace("\\", "/").split("/")
        if entry.name.startswith("/") or any(part in {"", ".", ".."} for part in parts):
            raise SandboxValidationError(400, "Sandbox archive contains an unsafe path")
        if not (entry.isfile() or entry.isdir()):
            raise SandboxValidationError(400, "Sandbox archive contains an unsupported entry")
        if entry.size > MAX_FILE_BYTES:
            raise SandboxValidationError(400, "Sandbox archive contains an oversized file")
        total_size += entry.size
        if total_size > MAX_ARCHIVE_BYTES:
            raise SandboxValidationError(400, "Sandbox archive is too large")
