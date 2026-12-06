import base64
import hashlib
import hmac
import json
from types import SimpleNamespace

from git import Repo

from codemind.worker import run_worker_once


def _make_hs256_jwt(payload: dict, secret: str) -> str:
    def _b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
    body = _b64(json.dumps(payload).encode("utf-8"))
    sig = hmac.new(
        secret.encode("utf-8"), f"{header}.{body}".encode("ascii"), hashlib.sha256
    ).digest()
    return f"{header}.{body}.{_b64(sig)}"


def test_durable_worker_executes_job_with_idempotency_and_outbox(tmp_path, monkeypatch, api_client):
    source = tmp_path / "durable"
    source.mkdir()
    (source / "mod.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    repo = Repo.init(source)
    writer = repo.config_writer()
    writer.set_value("user", "name", "CodeMind Test")
    writer.set_value("user", "email", "codemind@example.invalid")
    writer.release()
    repo.index.add(["mod.py"])
    repo.index.commit("durable init")

    monkeypatch.setattr(
        "codemind.ingestion.get_settings",
        lambda: SimpleNamespace(
            allowed_local_roots=[str(tmp_path)],
            max_repository_files=100,
            max_file_bytes=100_000,
            max_total_bytes=1_000_000,
        ),
    )
    monkeypatch.setattr(
        "codemind.main.get_settings",
        lambda: SimpleNamespace(
            auth_mode="local_dev",
            jwt_hs256_secret="",
            jwt_issuer="",
            jwt_audience="",
            worker_inline_fallback=False,
        ),
    )

    repo_id = api_client.post(
        "/api/v1/repositories",
        json={"name": "durable", "source_type": "local", "source": str(source)},
    ).json()["id"]

    first = api_client.post(
        f"/api/v1/repositories/{repo_id}/ingestions",
        json={"ref": "HEAD"},
        headers={"Idempotency-Key": "same-key-1"},
    )
    second = api_client.post(
        f"/api/v1/repositories/{repo_id}/ingestions",
        json={"ref": "HEAD"},
        headers={"Idempotency-Key": "same-key-1"},
    )
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["state"] == "queued"

    jobs_before = api_client.get("/api/v1/jobs").json()
    assert len(jobs_before) == 1
    assert jobs_before[0]["state"] == "queued"

    processed = run_worker_once("test-worker-1")
    assert processed is not None
    assert processed.state == "succeeded"

    ing_after = api_client.get(f"/api/v1/ingestions/{first.json()['id']}").json()
    assert ing_after["state"] == "succeeded"
    assert ing_after["files_indexed"] == 1

    outbox = api_client.get(f"/api/v1/outbox?repository_id={repo_id}").json()
    assert {item["adapter"] for item in outbox} == {"neo4j", "opensearch", "qdrant"}


def test_oidc_auth_and_cross_tenant_rbac_isolation_with_audit(tmp_path, monkeypatch, api_client):
    secret = "test-only-hs256-secret-key"
    monkeypatch.setattr(
        "codemind.security.get_settings",
        lambda: SimpleNamespace(
            auth_mode="oidc",
            jwt_hs256_secret=secret,
            jwt_issuer="",
            jwt_audience="",
        ),
    )
    monkeypatch.setattr(
        "codemind.main.get_settings",
        lambda: SimpleNamespace(
            auth_mode="oidc",
            jwt_hs256_secret=secret,
            jwt_issuer="",
            jwt_audience="",
            worker_inline_fallback=True,
        ),
    )

    assert api_client.get("/api/v1/repositories").status_code == 401
    assert (
        api_client.get(
            "/api/v1/repositories", headers={"Authorization": "Bearer bad.token.value"}
        ).status_code
        == 401
    )

    alice_token = _make_hs256_jwt({"sub": "alice", "name": "Alice"}, secret)
    bob_token = _make_hs256_jwt({"sub": "bob", "name": "Bob"}, secret)
    alice_headers = {"Authorization": f"Bearer {alice_token}"}
    bob_headers = {"Authorization": f"Bearer {bob_token}"}

    alice_org = api_client.post(
        "/api/v1/organizations",
        json={"slug": "org-alice", "name": "Alice Org"},
        headers=alice_headers,
    )
    assert alice_org.status_code == 201
    org_id = alice_org.json()["id"]

    source = tmp_path / "tenant_repo"
    source.mkdir()
    (source / "app.py").write_text("def secret_fn():\n    return 99\n", encoding="utf-8")
    repo = Repo.init(source)
    writer = repo.config_writer()
    writer.set_value("user", "name", "CodeMind Test")
    writer.set_value("user", "email", "codemind@example.invalid")
    writer.release()
    repo.index.add(["app.py"])
    repo.index.commit("tenant init")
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
        json={
            "name": "alice-private",
            "source_type": "local",
            "source": str(source),
            "organization_id": org_id,
            "visibility": "private",
        },
        headers=alice_headers,
    )
    assert created.status_code == 201
    repo_id = created.json()["id"]

    # Bob cannot see or access Alice's repository.
    assert api_client.get("/api/v1/repositories", headers=bob_headers).json() == []
    assert (
        api_client.get(f"/api/v1/repositories/{repo_id}/symbols", headers=bob_headers).status_code
        == 403
    )

    # Grant Bob viewer access: Bob can read/search, but cannot ingest or delete.
    bob_me = api_client.get("/api/v1/me", headers=bob_headers).json()
    bob_user_id = bob_me["user"]["id"]
    perm = api_client.put(
        f"/api/v1/repositories/{repo_id}/permissions",
        json={"principal_type": "user", "principal_id": bob_user_id, "role": "viewer"},
        headers=alice_headers,
    )
    assert perm.status_code == 200

    ingest = api_client.post(
        f"/api/v1/repositories/{repo_id}/ingestions",
        json={"ref": "HEAD"},
        headers=alice_headers,
    )
    assert ingest.status_code == 202

    assert (
        api_client.get(f"/api/v1/repositories/{repo_id}/symbols", headers=bob_headers).status_code
        == 200
    )
    assert (
        api_client.post(
            f"/api/v1/repositories/{repo_id}/ingestions",
            json={"ref": "HEAD"},
            headers=bob_headers,
        ).status_code
        == 403
    )
    assert (
        api_client.delete(f"/api/v1/repositories/{repo_id}", headers=bob_headers).status_code
        == 403
    )

    # Audit log captures both allowed and denied actions.
    audit_actions = {
        (ev["action"], ev["outcome"])
        for ev in api_client.get("/api/v1/audit-events", headers=alice_headers).json()
    }
    assert ("repository.create", "succeeded") in audit_actions
    assert ("authorization.denied", "denied") in audit_actions


def test_retry_failed_job_endpoint(api_client):
    # Create an ingestion referencing a missing local repo to fail the job, then retry.
    created = api_client.post(
        "/api/v1/repositories",
        json={"name": "missing-repo", "source_type": "local", "source": "/does/not/exist"},
    )
    assert created.status_code == 201
    repo_id = created.json()["id"]
    api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={"ref": "HEAD"})
    jobs = api_client.get(f"/api/v1/jobs?repository_id={repo_id}").json()
    assert len(jobs) == 1
    retried = api_client.post(f"/api/v1/jobs/{jobs[0]['id']}/retry")
    assert retried.status_code == 200
    assert retried.json()["id"] == jobs[0]["id"]
