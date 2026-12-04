from types import SimpleNamespace

from git import Repo


def test_health_and_empty_repository_list(api_client):
    assert api_client.get("/api/v1/health/live").json() == {"status": "alive"}
    assert api_client.get("/api/v1/repositories").status_code == 200


def test_rejects_non_github_remote_before_registration(api_client):
    response = api_client.post(
        "/api/v1/repositories",
        json={"name": "unsafe", "source_type": "github", "source": "https://example.com/a/b"},
    )
    assert response.status_code == 422


def test_rejects_github_url_with_credentials(api_client):
    response = api_client.post(
        "/api/v1/repositories",
        json={
            "name": "unsafe",
            "source_type": "github",
            "source": "https://token@github.com/owner/repo.git",
        },
    )
    assert response.status_code == 422


def test_local_repository_ingestion_api_returns_commit_bound_symbol(
    tmp_path, monkeypatch, api_client
):
    source = tmp_path / "sample"
    source.mkdir()
    (source / "app.py").write_text(
        "def answer():\n    return validate()\n\ndef validate():\n    return 42\n",
        encoding="utf-8",
    )
    repo = Repo.init(source)
    writer = repo.config_writer()
    writer.set_value("user", "name", "CodeMind Test")
    writer.set_value("user", "email", "codemind@example.invalid")
    writer.release()
    repo.index.add(["app.py"])
    repo.index.commit("fixture")
    monkeypatch.setattr(
        "codemind.ingestion.get_settings",
        lambda: SimpleNamespace(
            allowed_local_roots=[str(tmp_path)],
            max_repository_files=100,
            max_file_bytes=100_000,
            max_total_bytes=1_000_000,
        ),
    )

    created = api_client.post(
        "/api/v1/repositories",
        json={"name": "sample", "source_type": "local", "source": str(source)},
    )
    assert created.status_code == 201
    repository_id = created.json()["id"]

    accepted = api_client.post(
        f"/api/v1/repositories/{repository_id}/ingestions",
        json={"ref": "HEAD"},
    )
    assert accepted.status_code == 202
    ingestion_id = accepted.json()["id"]

    completed = api_client.get(f"/api/v1/ingestions/{ingestion_id}").json()
    assert completed["state"] == "succeeded"
    assert completed["commit_hash"] == repo.head.commit.hexsha
    assert completed["files_indexed"] == 1
    assert completed["files_changed"] == 1
    assert completed["files_reused"] == 0
    assert completed["files_deleted"] == 0
    symbols = api_client.get(f"/api/v1/repositories/{repository_id}/symbols?q=validate").json()
    assert len(symbols) == 1
    assert symbols[0]["path"] == "app.py"
    assert symbols[0]["start_line"] == 4
    assert symbols[0]["commit_hash"] == repo.head.commit.hexsha

    callers = api_client.get(
        f"/api/v1/repositories/{repository_id}/symbols/{symbols[0]['id']}/callers"
    )
    assert callers.status_code == 200
    assert len(callers.json()) == 1
    assert callers.json()[0]["qualified_name"] == "answer"
    assert callers.json()[0]["call_start_line"] == 2
    assert callers.json()[0]["confidence"] == "same_file_unique"
    assert callers.json()[0]["evidence"] == "validate()"
