from pathlib import Path

from codemind.config import Settings


def test_example_env_defaults_to_empty_allowed_local_roots(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEMIND_ALLOWED_LOCAL_ROOTS", raising=False)
    example = Path(__file__).resolve().parents[1] / ".env.example"
    env_file = tmp_path / ".env"
    env_file.write_bytes(example.read_bytes())

    assert Settings(_env_file=env_file).allowed_local_roots == []


def test_allowed_local_roots_accepts_json_list(monkeypatch):
    monkeypatch.setenv("CODEMIND_ALLOWED_LOCAL_ROOTS", '["/tmp/src"]')

    assert Settings(_env_file=None).allowed_local_roots == ["/tmp/src"]
