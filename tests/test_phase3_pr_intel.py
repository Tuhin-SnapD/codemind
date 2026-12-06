import json
from pathlib import Path

import httpx
from git import Repo

import codemind.main as main_mod
from codemind.config import get_settings
from codemind.github.client import GitHubClient
from codemind.github.webhooks import compute_webhook_signature
from codemind.models import PRAnalysis, Repository
from codemind.pr_intel.checks import publish_pr_check_run


def test_pr_intelligence_analysis_rules_and_check_runs(
    api_client, tmp_path: Path, monkeypatch
) -> None:
    repo_dir = tmp_path / "shop"
    (repo_dir / "src").mkdir(parents=True)
    (repo_dir / "tests").mkdir(parents=True)

    git_repo = Repo.init(repo_dir)
    git_repo.config_writer().set_value("user", "name", "Dev").release()
    git_repo.config_writer().set_value("user", "email", "dev@example.com").release()

    (repo_dir / "src" / "repo.py").write_text(
        "def save_order(order_id: str) -> str:\n    return order_id\n",
        encoding="utf-8",
    )
    (repo_dir / "src" / "service.py").write_text(
        "from src.repo import save_order\n\n"
        "def process_checkout(order_id: str) -> str:\n"
        "    return save_order(order_id)\n\n"
        "def legacy_helper() -> int:\n"
        "    return 1\n",
        encoding="utf-8",
    )
    (repo_dir / "src" / "routes.py").write_text(
        "from fastapi import APIRouter\n"
        "from src.service import process_checkout\n\n"
        "router = APIRouter()\n\n"
        "@router.get('/checkout')\n"
        "def checkout_route(order_id: str) -> str:\n"
        "    return process_checkout(order_id)\n",
        encoding="utf-8",
    )
    (repo_dir / "tests" / "test_service.py").write_text(
        "from src.service import process_checkout\n\n"
        "def test_process_checkout() -> None:\n"
        "    assert process_checkout('ord-1') == 'ord-1'\n",
        encoding="utf-8",
    )
    git_repo.index.add(
        [
            "src/repo.py",
            "src/service.py",
            "src/routes.py",
            "tests/test_service.py",
        ]
    )
    c1 = git_repo.index.commit("initial baseline")

    # Commit 2 modifies service.py (both process_checkout and helper)
    (repo_dir / "src" / "service.py").write_text(
        "from src.repo import save_order\n\n"
        "def process_checkout(order_id: str) -> str:\n"
        "    normalized = order_id.strip()\n"
        "    return save_order(normalized)\n\n"
        "def legacy_helper() -> int:\n"
        "    return 42\n",
        encoding="utf-8",
    )
    (repo_dir / "src" / "orphan_mod.py").write_text(
        "def untouched_by_tests() -> str:\n    return 'x'\n",
        encoding="utf-8",
    )
    git_repo.index.add(["src/service.py", "src/orphan_mod.py"])
    c2 = git_repo.index.commit("feat: normalize order and add orphan helper")

    monkeypatch.setenv("CODEMIND_ALLOWED_LOCAL_ROOTS", json.dumps([str(tmp_path)]))
    get_settings.cache_clear()

    try:
        reg = api_client.post(
            "/api/v1/repositories",
            json={"name": "shop", "source_type": "local", "source": str(repo_dir)},
        )
        assert reg.status_code == 201
        repo_id = reg.json()["id"]

        # Index base commit then head commit
        ing1 = api_client.post(
            f"/api/v1/repositories/{repo_id}/ingestions",
            json={"ref": c1.hexsha},
        )
        assert ing1.status_code == 202
        ing2 = api_client.post(
            f"/api/v1/repositories/{repo_id}/ingestions",
            json={"ref": c2.hexsha},
        )
        assert ing2.status_code == 202

        # Add an architecture boundary rule forbidding src/service.py -> src/repo.py
        rule_res = api_client.post(
            f"/api/v1/repositories/{repo_id}/architecture-rules",
            json={
                "name": "Service must not bypass repository adapter",
                "source_pattern": "src/service.py",
                "forbidden_target_pattern": "src/repo.py",
                "severity": "failure",
                "description": "Isolate direct DB calls",
            },
        )
        assert rule_res.status_code == 201
        rule_id = rule_res.json()["id"]
        assert len(
            api_client.get(f"/api/v1/repositories/{repo_id}/architecture-rules").json()
        ) == 1

        # Run PR intelligence analysis across base -> head
        pr_res = api_client.post(
            f"/api/v1/repositories/{repo_id}/pr-analyses",
            json={"base_commit": c1.hexsha, "head_commit": c2.hexsha, "publish_check": True},
        )
        assert pr_res.status_code == 201
        data = pr_res.json()

        assert data["head_commit"] == c2.hexsha
        assert sum(item["points"] for item in data["risk_breakdown"]) == data["risk_score"]
        assert any(s["name"] == "process_checkout" for s in data["impacted_symbols"])
        assert any(s["name"] == "untouched_by_tests" for s in data["impacted_symbols"])
        assert any(r["route"] == "/checkout" for r in data["impacted_routes"])
        assert any(
            "test_service.py" in (t.get("path") or "") for t in data["recommended_tests"]
        )
        assert any(
            g["qualified_name"].endswith("untouched_by_tests")
            for g in data["coverage_gaps"]
        )
        assert any(v["rule_id"] == rule_id for v in data["architecture_violations"])

        # Verify GitHub Check Run created with inline annotations and rerun support
        checks = api_client.get(f"/api/v1/repositories/{repo_id}/check-runs").json()
        assert len(checks) == 1
        chk = checks[0]
        assert chk["conclusion"] == "action_required"
        assert len(chk["annotations"]) >= 2
        assert any("Evidence:" in ann["message"] for ann in chk["annotations"])

        rerun = api_client.post(f"/api/v1/repositories/{repo_id}/check-runs/{chk['id']}/rerun")
        assert rerun.status_code == 201
        assert rerun.json()["id"] != chk["id"]

        # Verify architecture rule delete works
        del_res = api_client.delete(
            f"/api/v1/repositories/{repo_id}/architecture-rules/{rule_id}"
        )
        assert del_res.status_code == 204
    finally:
        get_settings.cache_clear()


def test_publish_check_run_to_github_rest_and_check_rerequest_webhook(
    api_client, monkeypatch
) -> None:
    secret = "check-webhook-secret"
    monkeypatch.setenv("CODEMIND_GITHUB_WEBHOOK_SECRET", secret)
    get_settings.cache_clear()

    try:
        # Register repo + PR + check publish using MockTransport
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/repos/acme/api-gw/check-runs":
                captured["payload"] = json.loads(request.content.decode("utf-8"))
                return httpx.Response(201, json={"id": 998877, "status": "completed"})
            return httpx.Response(404)

        with main_mod.SessionLocal() as db:
            repo = Repository(
                name="api-gw",
                source="https://github.com/acme/api-gw",
                source_type="github",
                github_full_name="acme/api-gw",
            )
            db.add(repo)
            db.commit()
            db.refresh(repo)

            analysis = PRAnalysis(
                repository_id=repo.id,
                base_commit="1" * 40,
                head_commit="2" * 40,
                risk_score=35,
                risk_level="medium",
                summary_markdown="Summary",
            )
            db.add(analysis)
            db.commit()
            db.refresh(analysis)

            with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
                gh = GitHubClient(token="ghs_test", http_client=hc)
                chk = publish_pr_check_run(db, repo, analysis, client=gh)
                assert chk.published_to_github is True
                assert chk.github_check_run_id == 998877
                assert captured["payload"]["head_sha"] == "2" * 40
                assert captured["payload"]["actions"][0]["identifier"] == "rerun_analysis"

        # Simulate check_run rerequested webhook
        wh_body = json.dumps(
            {
                "action": "rerequested",
                "repository": {"full_name": "acme/api-gw"},
                "check_run": {"id": 998877, "head_sha": "2" * 40, "pull_requests": []},
            }
        ).encode("utf-8")
        sig = compute_webhook_signature(secret, wh_body)
        wh = api_client.post(
            "/api/v1/github/webhooks",
            content=wh_body,
            headers={
                "X-GitHub-Event": "check_run",
                "X-GitHub-Delivery": "deliv-check-rerun-1",
                "X-Hub-Signature-256": sig,
            },
        )
        assert wh.status_code == 202
        assert wh.json()["event_name"] == "check_run"
    finally:
        get_settings.cache_clear()
