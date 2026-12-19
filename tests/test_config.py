from pathlib import Path

import pytest
from pydantic import ValidationError

from codemind.config import Settings


def test_example_env_defaults_to_empty_allowed_local_roots(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEMIND_ALLOWED_LOCAL_ROOTS", raising=False)
    example = Path(__file__).resolve().parents[1] / ".env.example"
    env_file = tmp_path / ".env"
    env_file.write_bytes(example.read_bytes())

    assert Settings(_env_file=env_file).allowed_local_roots == []


def test_empty_allowed_local_roots_in_legacy_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEMIND_ALLOWED_LOCAL_ROOTS", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("CODEMIND_ALLOWED_LOCAL_ROOTS=\n", encoding="utf-8")

    assert Settings(_env_file=env_file).allowed_local_roots == []


def test_empty_allowed_local_roots_overrides_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text('CODEMIND_ALLOWED_LOCAL_ROOTS=["/tmp/src"]\n', encoding="utf-8")
    monkeypatch.setenv("CODEMIND_ALLOWED_LOCAL_ROOTS", "")

    assert Settings(_env_file=env_file).allowed_local_roots == []


def test_malformed_allowed_local_roots_is_rejected(monkeypatch):
    monkeypatch.setenv("CODEMIND_ALLOWED_LOCAL_ROOTS", "not-json")

    with pytest.raises(ValidationError, match="allowed_local_roots"):
        Settings(_env_file=None)


def test_allowed_local_roots_accepts_json_list(monkeypatch):
    monkeypatch.setenv("CODEMIND_ALLOWED_LOCAL_ROOTS", '["/tmp/src"]')

    assert Settings(_env_file=None).allowed_local_roots == ["/tmp/src"]
