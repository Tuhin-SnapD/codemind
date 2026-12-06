import json
import time
from pathlib import Path

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from git import Repo

import codemind.main as main_mod
from codemind.config import get_settings
from codemind.github.app_auth import (
    clear_token_cache,
    generate_app_jwt,
    get_installation_access_token,
)
from codemind.github.client import GitHubClient
from codemind.github.sync import sync_installation_repositories, sync_repository_metadata
from codemind.github.webhooks import compute_webhook_signature
from codemind.ingestion import _github_git_env
from codemind.models import GitHubInstallation, Repository
from codemind.security import _ensure_local_dev_identity


def _generate_rsa_pem() -> tuple[str, object]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    return pem, private_key.public_key()


def test_github_app_jwt_and_installation_token_exchange(monkeypatch) -> None:
    clear_token_cache()
    pem, pub_key = _generate_rsa_pem()
    monkeypatch.setenv("CODEMIND_GITHUB_APP_ID", "98765")
    monkeypatch.setenv("CODEMIND_GITHUB_PRIVATE_KEY_PEM", pem.replace("\n", "\\n"))
    get_settings.cache_clear()

    try:
        now_ts = int(time.time())
        token_jwt = generate_app_jwt(now=now_ts)
        decoded = jwt.decode(token_jwt, pub_key, algorithms=["RS256"])
        assert decoded["iss"] == "98765"
        assert decoded["exp"] == now_ts + 540

        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            assert request.url.path == "/app/installations/4242/access_tokens"
            assert request.headers["Authorization"].startswith("Bearer ")
            return httpx.Response(201, json={"token": "ghs_ephemeral_token_123"})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        tok1 = get_installation_access_token(4242, http_client=client)
        tok2 = get_installation_access_token(4242, http_client=client)
        assert tok1 == "ghs_ephemeral_token_123"
        assert tok2 == "ghs_ephemeral_token_123"
        assert calls == 1
    finally:
        clear_token_cache()
        get_settings.cache_clear()


def test_webhook_hmac_verification_and_replay_protection(api_client, monkeypatch) -> None:
    secret = "super-secret-webhook-key"
    monkeypatch.setenv("CODEMIND_GITHUB_WEBHOOK_SECRET", secret)
    get_settings.cache_clear()

    try:
        bad = api_client.post(
            "/api/v1/github/webhooks",
            content=b'{"zen":"keep it logically awesome"}',
            headers={
                "X-GitHub-Event": "ping",
                "X-GitHub-Delivery": "deliv-1",
                "X-Hub-Signature-256": "sha256=deadbeef",
            },
        )
        assert bad.status_code == 401

        payload = json.dumps(
            {
                "action": "created",
                "installation": {
                    "id": 7711,
                    "account": {"login": "acme-cloud", "type": "Organization"},
                    "repository_selection": "selected",
                },
                "repositories": [
                    {
                        "id": 1001,
                        "name": "private-payments",
                        "full_name": "acme-cloud/private-payments",
                        "private": True,
                        "default_branch": "main",
                    }
                ],
            }
        ).encode("utf-8")
        sig = compute_webhook_signature(secret, payload)

        ok = api_client.post(
            "/api/v1/github/webhooks",
            content=payload,
            headers={
                "X-GitHub-Event": "installation",
                "X-GitHub-Delivery": "deliv-inst-7711",
                "X-Hub-Signature-256": sig,
            },
        )
        assert ok.status_code == 202
        body = ok.json()
        assert body["duplicate"] is False
        assert body["event_name"] == "installation"

        replay = api_client.post(
            "/api/v1/github/webhooks",
            content=payload,
            headers={
                "X-GitHub-Event": "installation",
                "X-GitHub-Delivery": "deliv-inst-7711",
                "X-Hub-Signature-256": sig,
            },
        )
        assert replay.status_code == 202
        assert replay.json()["duplicate"] is True

        insts = api_client.get("/api/v1/github/installations").json()
        assert any(item["installation_id"] == 7711 for item in insts)
        repos = api_client.get("/api/v1/repositories").json()
        priv = next(r for r in repos if r["name"] == "private-payments")
        assert priv["github_full_name"] == "acme-cloud/private-payments"
        assert priv["visibility"] == "private"
        assert priv["source_type"] == "github"
    finally:
        get_settings.cache_clear()


def test_webhook_fails_closed_when_secret_unconfigured(api_client, monkeypatch) -> None:
    monkeypatch.setenv("CODEMIND_GITHUB_WEBHOOK_SECRET", "")
    get_settings.cache_clear()
    try:
        res = api_client.post(
            "/api/v1/github/webhooks",
            content=b'{"zen":"fail"}',
            headers={"X-GitHub-Event": "ping", "X-GitHub-Delivery": "deliv-no-secret"},
        )
        assert res.status_code == 503
    finally:
        get_settings.cache_clear()


def test_github_api_sync_and_ephemeral_git_env(api_client, monkeypatch) -> None:
    _ = api_client
    clear_token_cache()
    pem, _ = _generate_rsa_pem()
    monkeypatch.setenv("CODEMIND_GITHUB_APP_ID", "112233")
    monkeypatch.setenv("CODEMIND_GITHUB_PRIVATE_KEY_PEM", pem)
    get_settings.cache_clear()

    def gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/app/installations/555/access_tokens":
            return httpx.Response(201, json={"token": "ghs_secret_install_token"})
        if path == "/installation/repositories":
            return httpx.Response(
                200,
                json={
                    "repositories": [
                        {
                            "id": 9001,
                            "name": "ledger-core",
                            "full_name": "acme/ledger-core",
                            "private": True,
                            "default_branch": "main",
                        }
                    ]
                },
            )
        if path == "/repos/acme/ledger-core":
            return httpx.Response(
                200,
                json={
                    "id": 9001,
                    "full_name": "acme/ledger-core",
                    "private": True,
                    "default_branch": "main",
                },
            )
        if path == "/repos/acme/ledger-core/branches":
            return httpx.Response(
                200, json=[{"name": "main", "commit": {"sha": "a" * 40}, "protected": True}]
            )
        if path == "/repos/acme/ledger-core/commits":
            return httpx.Response(
                200,
                json=[
                    {
                        "sha": "a" * 40,
                        "commit": {
                            "message": "fix: idempotent capture",
                            "author": {
                                "name": "Ada",
                                "email": "ada@acme.test",
                                "date": "2026-12-01T10:00:00Z",
                            },
                        },
                    }
                ],
            )
        if path == "/repos/acme/ledger-core/pulls":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 701,
                        "number": 14,
                        "title": "Add idempotency lock",
                        "body": "Prevents double charge",
                        "state": "open",
                        "draft": False,
                        "user": {"login": "ada"},
                        "base": {"ref": "main", "sha": "b" * 40},
                        "head": {"ref": "fix/lock", "sha": "a" * 40},
                    }
                ],
            )
        if path == "/repos/acme/ledger-core/issues":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 801,
                        "number": 12,
                        "title": "Duplicate invoice race",
                        "state": "open",
                        "user": {"login": "ops"},
                        "labels": [{"name": "bug"}],
                    },
                    {
                        "id": 701,
                        "number": 14,
                        "title": "Add idempotency lock",
                        "pull_request": {},
                    },
                ],
            )
        if path == "/repos/acme/ledger-core/releases":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 901,
                        "tag_name": "v2.1.0",
                        "name": "Ledger v2.1.0",
                        "published_at": "2026-12-01T12:00:00Z",
                    }
                ],
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(gh_handler)) as http_client:
        with main_mod.SessionLocal() as db:
            _, org = _ensure_local_dev_identity(db)
            inst = GitHubInstallation(
                organization_id=org.id,
                installation_id=555,
                account_login="acme",
            )
            db.add(inst)
            db.commit()

            gh_client = GitHubClient(token="ghs_secret_install_token", http_client=http_client)
            sync_inst = sync_installation_repositories(db, inst, client=gh_client)
            assert sync_inst["repositories_synced"] == 1

            repo = db.get(Repository, sync_inst["repository_ids"][0])
            assert repo is not None
            assert repo.visibility == "private"
            assert "ghs_" not in repo.source

            get_installation_access_token(555, http_client=http_client)
            git_env = _github_git_env(db, repo)
            assert git_env.get("GIT_CONFIG_KEY_0") == "http.https://github.com/.extraheader"
            assert "AUTHORIZATION: basic " in git_env.get("GIT_CONFIG_VALUE_0", "")

            meta = sync_repository_metadata(db, repo, client=gh_client)
            assert meta == {
                "repository_id": repo.id,
                "mode": "github_api",
                "branches": 1,
                "commits": 1,
                "pull_requests": 1,
                "issues": 1,
                "releases": 1,
            }
    clear_token_cache()
    get_settings.cache_clear()


def test_local_repo_git_sync_and_webhook_simulator(api_client, tmp_path: Path, monkeypatch) -> None:
    repo_dir = tmp_path / "local_svc"
    repo_dir.mkdir()
    git_repo = Repo.init(repo_dir)
    git_repo.config_writer().set_value("user", "name", "Dev").release()
    git_repo.config_writer().set_value("user", "email", "dev@example.com").release()
    app_file = repo_dir / "service.py"
    app_file.write_text("def handle():\n    return 'ok'\n", encoding="utf-8")
    git_repo.index.add(["service.py"])
    c1 = git_repo.index.commit("initial commit")

    monkeypatch.setenv("CODEMIND_ALLOWED_LOCAL_ROOTS", json.dumps([str(tmp_path)]))
    get_settings.cache_clear()

    try:
        reg = api_client.post(
            "/api/v1/repositories",
            json={"name": "local_svc", "source_type": "local", "source": str(repo_dir)},
        )
        assert reg.status_code == 201
        repo_id = reg.json()["id"]

        sync_res = api_client.post(f"/api/v1/repositories/{repo_id}/github/sync")
        assert sync_res.status_code == 200
        assert sync_res.json()["mode"] == "local_git"
        assert sync_res.json()["commits"] >= 1

        sim_pr = api_client.post(
            "/api/v1/github/simulator/webhook",
            json={
                "event_name": "pull_request",
                "repository_id": repo_id,
                "action": "opened",
                "payload": {
                    "pull_request": {
                        "number": 9,
                        "title": "Simulate PR sync",
                        "state": "open",
                        "user": {"login": "dev"},
                        "base": {"ref": "main", "sha": c1.hexsha},
                        "head": {"ref": "feat/sim", "sha": c1.hexsha},
                    }
                },
            },
        )
        assert sim_pr.status_code == 202

        overview = api_client.get(f"/api/v1/repositories/{repo_id}/github/overview")
        assert overview.status_code == 200
        data = overview.json()
        assert len(data["branches"]) >= 1
        assert len(data["pull_requests"]) == 1
        assert data["pull_requests"][0]["number"] == 9

        # Direct installation registration endpoint also works cleanly
        inst_res = api_client.post(
            "/api/v1/github/installations",
            json={"installation_id": 884422, "account_login": "codemind-org"},
        )
        assert inst_res.status_code == 201
        assert inst_res.json()["installation_id"] == 884422
    finally:
        get_settings.cache_clear()
