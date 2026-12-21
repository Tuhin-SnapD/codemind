"""Characterization tests for the sandbox runner's request validation.

These tests pin the behavior the runner has today -- limits, status
codes and detail messages included -- rather than a wishlist. They
import only :mod:`codemind.sandbox_validation`, so they run without
the Docker SDK installed.
"""

import ast
import base64
import io
import json
import tarfile
from collections.abc import Callable
from pathlib import Path

import pytest

from codemind import sandbox_validation
from codemind.sandbox_validation import (
    MAX_ARCHIVE_BYTES,
    MAX_COMMAND_PART_LENGTH,
    MAX_COMMAND_PARTS,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TIMEOUT_SECONDS,
    SandboxValidationError,
    parse_execution_settings,
    require_authorized,
    validate_archive,
    validate_archive_length,
    validate_content_length,
)

TOKEN = "secret-token"


def assert_rejected(
    status_code: int, detail: str, validate: Callable[..., object], *args
) -> None:
    with pytest.raises(SandboxValidationError) as excinfo:
        validate(*args)
    assert excinfo.value.status_code == status_code
    assert excinfo.value.detail == detail


def command_header(command: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(command).encode()).decode()


def file_entry(name: str, data: bytes = b"content") -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


def directory_entry(name: str) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    return info, b""


def special_entry(
    name: str, entry_type: bytes, linkname: str = ""
) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.type = entry_type
    info.linkname = linkname
    return info, b""


def archive_of(*entries: tuple[tarfile.TarInfo, bytes], mode: str = "w") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode=mode) as archive:
        for info, data in entries:
            archive.addfile(info, io.BytesIO(data) if info.isfile() else None)
    return buffer.getvalue()


def test_validation_module_imports_neither_docker_nor_fastapi() -> None:
    tree = ast.parse(Path(sandbox_validation.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported.isdisjoint({"docker", "fastapi"})


def test_validation_limits_are_unchanged() -> None:
    assert MAX_ARCHIVE_BYTES == 80_000_000
    assert MAX_FILES == 20_000
    assert MAX_FILE_BYTES == 20_000_000
    assert MAX_TIMEOUT_SECONDS == 300
    assert sandbox_validation.ALLOWED_COMMANDS == {"python", "python3", "pytest"}


@pytest.mark.parametrize("authorization", [f"Bearer {TOKEN}", TOKEN])
def test_require_authorized_accepts_the_configured_token(authorization: str) -> None:
    require_authorized(authorization, TOKEN)


@pytest.mark.parametrize(
    "authorization",
    [
        "",
        "Bearer",
        "Bearer ",
        f"bearer {TOKEN}",
        "Bearer  " + TOKEN,
        f"Bearer {TOKEN} ",
        "Bearer wrong-token",
    ],
)
def test_require_authorized_rejects_other_credentials(authorization: str) -> None:
    assert_rejected(401, "Unauthorized", require_authorized, authorization, TOKEN)


@pytest.mark.parametrize("authorization", [f"Bearer {TOKEN}", TOKEN, "", "Bearer "])
def test_require_authorized_rejects_everything_when_unconfigured(authorization: str) -> None:
    assert_rejected(401, "Unauthorized", require_authorized, authorization, "")


@pytest.mark.parametrize("executable", ["python", "python3", "pytest"])
def test_parse_execution_settings_accepts_allowed_commands(executable: str) -> None:
    command, timeout = parse_execution_settings(command_header([executable, "-q"]), "120")
    assert command == [executable, "-q"]
    assert timeout == 120


def test_parse_execution_settings_accepts_the_documented_boundaries() -> None:
    command = ["pytest"] + ["x" * MAX_COMMAND_PART_LENGTH] * (MAX_COMMAND_PARTS - 1)
    assert parse_execution_settings(command_header(command), "1") == (command, 1)
    assert parse_execution_settings(command_header(["pytest"]), "300") == (["pytest"], 300)


@pytest.mark.parametrize(
    ("header", "timeout"),
    [
        ("", "120"),
        (base64.urlsafe_b64encode(b"not json").decode(), "120"),
        (base64.urlsafe_b64encode(b"\xff\xfe").decode(), "120"),
        (command_header(["pytest"]), ""),
        (command_header(["pytest"]), "abc"),
        (command_header(["pytest"]), "1.5"),
    ],
)
def test_parse_execution_settings_rejects_undecodable_settings(
    header: str, timeout: str
) -> None:
    assert_rejected(
        422, "Invalid sandbox execution settings", parse_execution_settings, header, timeout
    )


@pytest.mark.parametrize(
    "command",
    [
        {"command": "pytest"},
        "pytest",
        42,
        [],
        ["pytest"] * (MAX_COMMAND_PARTS + 1),
        ["bash", "-c", "id"],
        ["/usr/bin/pytest"],
        ["Pytest"],
        [123],
        ["pytest", 42],
        ["pytest", None],
        ["pytest", "x" * (MAX_COMMAND_PART_LENGTH + 1)],
        ["pytest", "a\x00b"],
    ],
)
def test_parse_execution_settings_rejects_unsupported_commands(command: object) -> None:
    assert_rejected(
        422,
        "Unsupported sandbox execution settings",
        parse_execution_settings,
        command_header(command),
        "120",
    )


@pytest.mark.parametrize("timeout", ["0", "-1", "301"])
def test_parse_execution_settings_rejects_out_of_range_timeouts(timeout: str) -> None:
    assert_rejected(
        422,
        "Unsupported sandbox execution settings",
        parse_execution_settings,
        command_header(["pytest"]),
        timeout,
    )


@pytest.mark.parametrize("content_length", [1, MAX_ARCHIVE_BYTES])
def test_validate_content_length_accepts_the_documented_range(content_length: int) -> None:
    validate_content_length(content_length)


@pytest.mark.parametrize("content_length", [0, -1, MAX_ARCHIVE_BYTES + 1])
def test_validate_content_length_rejects_sizes_outside_the_range(content_length: int) -> None:
    assert_rejected(
        413, "Sandbox archive size is invalid", validate_content_length, content_length
    )


def test_validate_archive_length_requires_an_exact_match() -> None:
    validate_archive_length(b"archive", 7)
    for declared in (6, 8):
        assert_rejected(
            422,
            "Sandbox archive length did not match",
            validate_archive_length,
            b"archive",
            declared,
        )


def test_validate_archive_accepts_files_and_directories() -> None:
    validate_archive(
        archive_of(
            directory_entry("pkg"),
            file_entry("pkg/__init__.py", b""),
            file_entry("pkg/module.py"),
            file_entry("tests/test_module.py"),
        )
    )


def test_validate_archive_accepts_an_empty_archive() -> None:
    validate_archive(archive_of())


def test_validate_archive_treats_a_drive_letter_as_a_plain_relative_name() -> None:
    # The runner extracts on Linux, where "C:" is an ordinary directory
    # name under the workspace rather than a drive reference.
    validate_archive(archive_of(file_entry("C:/workspace/module.py")))


@pytest.mark.parametrize(
    "name",
    [
        "../escape.py",
        "pkg/../../escape.py",
        "/absolute.py",
        "pkg//module.py",
        "pkg/./module.py",
        "./module.py",
        r"..\escape.py",
        r"pkg\..\escape.py",
        r"\absolute.py",
        r"\\server\share\file.py",
    ],
)
def test_validate_archive_rejects_unsafe_paths(name: str) -> None:
    assert_rejected(
        422,
        "Sandbox archive contains an unsafe path",
        validate_archive,
        archive_of(file_entry(name)),
    )


@pytest.mark.parametrize(
    "entry",
    [
        special_entry("link.py", tarfile.SYMTYPE, "/etc/passwd"),
        special_entry("link.py", tarfile.SYMTYPE, "module.py"),
        special_entry("link.py", tarfile.LNKTYPE, "/etc/passwd"),
        special_entry("pipe", tarfile.FIFOTYPE),
        special_entry("device", tarfile.CHARTYPE),
        special_entry("device", tarfile.BLKTYPE),
    ],
    ids=[
        "symlink-absolute",
        "symlink-relative",
        "hardlink",
        "fifo",
        "char-device",
        "block-device",
    ],
)
def test_validate_archive_rejects_non_regular_entries(entry: tuple[tarfile.TarInfo, bytes]) -> None:
    assert_rejected(
        422,
        "Sandbox archive may contain only regular files",
        validate_archive,
        archive_of(entry),
    )


@pytest.mark.parametrize(
    "archive_bytes",
    [b"", b"this is not a tar archive", archive_of(file_entry("module.py"), mode="w:gz")],
    ids=["empty", "garbage", "gzip-compressed"],
)
def test_validate_archive_rejects_non_tar_input(archive_bytes: bytes) -> None:
    assert_rejected(
        422, "Sandbox input is not a valid tar archive", validate_archive, archive_bytes
    )


def test_validate_archive_rejects_too_many_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_validation, "MAX_FILES", 2)
    # The current limit is MAX_FILES + 1 entries, so three entries pass.
    validate_archive(archive_of(file_entry("a.py"), file_entry("b.py"), file_entry("c.py")))
    assert_rejected(
        413,
        "Sandbox archive has too many files",
        validate_archive,
        archive_of(
            file_entry("a.py"),
            file_entry("b.py"),
            file_entry("c.py"),
            file_entry("d.py"),
        ),
    )


def test_validate_archive_rejects_an_oversized_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_validation, "MAX_FILE_BYTES", 4)
    validate_archive(archive_of(file_entry("module.py", b"1234")))
    assert_rejected(
        413,
        "Sandbox archive contains an oversized file",
        validate_archive,
        archive_of(file_entry("module.py", b"12345")),
    )


def test_validate_archive_rejects_an_oversized_total(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_validation, "MAX_ARCHIVE_BYTES", 8)
    validate_archive(archive_of(file_entry("a.py", b"1234"), file_entry("b.py", b"1234")))
    assert_rejected(
        413,
        "Sandbox archive exceeds the size limit",
        validate_archive,
        archive_of(file_entry("a.py", b"12345"), file_entry("b.py", b"1234")),
    )
