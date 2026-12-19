import json
from pathlib import Path
from types import SimpleNamespace

from git import Repo

from codemind.config import get_settings
from codemind.eng_intel.analyzer import match_codeowners, parse_codeowners_text


def test_engineering_intelligence_churn_codeowners_drift_and_contracts(
    api_client, tmp_path: Path, monkeypatch
) -> None:
    repo_dir = tmp_path / "eng_repo"
    (repo_dir / ".github").mkdir(parents=True)
    (repo_dir / "src").mkdir(parents=True)

    git_repo = Repo.init(repo_dir)
    git_repo.config_writer().set_value("user", "name", "Alice").release()
    git_repo.config_writer().set_value("user", "email", "alice@example.com").release()

    (repo_dir / ".github" / "CODEOWNERS").write_text(
        "src/api.py @api-team\n", encoding="utf-8"
    )
    (repo_dir / "src" / "db.py").write_text(
        "def query_db() -> str:\n    return 'rows'\n", encoding="utf-8"
    )
    (repo_dir / "src" / "api.py").write_text(
        "from fastapi import APIRouter\n"
        "from src.db import query_db\n\n"
        "router = APIRouter()\n\n"
        "@router.get('/items')\n"
        "def list_items(limit: int = 10) -> str:\n"
        "    return query_db()\n\n"
        "@router.delete('/legacy')\n"
        "def legacy_endpoint() -> str:\n"
        "    return 'old'\n",
        encoding="utf-8",
    )
    git_repo.index.add([".github/CODEOWNERS", "src/db.py", "src/api.py"])
    c1 = git_repo.index.commit("initial api and db")

    # Commit 2: bug fix touching src/api.py, changing /items signature, removing /legacy
    (repo_dir / "src" / "api.py").write_text(
        "from fastapi import APIRouter\n"
        "from src.db import query_db\n\n"
        "router = APIRouter()\n\n"
        "@router.get('/items')\n"
        "def list_items(limit: int = 10, cursor: str = '') -> str:\n"
        "    return query_db()\n\n"
        "@router.post('/items')\n"
        "def create_item() -> str:\n"
        "    return 'ok'\n",
        encoding="utf-8",
    )
    git_repo.index.add(["src/api.py"])
    git_repo.index.commit("fix: patch pagination bug in /items")

    # Commit 3: another bugfix commit on src/api.py
    (repo_dir / "src" / "api.py").write_text(
        "from fastapi import APIRouter\n"
        "from src.db import query_db\n\n"
        "router = APIRouter()\n\n"
        "@router.get('/items')\n"
        "def list_items(limit: int = 10, cursor: str = '') -> str:\n"
        "    if limit <= 0:\n"
        "        return ''\n"
        "    return query_db()\n\n"
        "@router.post('/items')\n"
        "def create_item() -> str:\n"
        "    return 'ok'\n",
        encoding="utf-8",
    )
    git_repo.index.add(["src/api.py"])
    c3 = git_repo.index.commit("hotfix: guard non-positive limit crash")

    monkeypatch.setenv("CODEMIND_ALLOWED_LOCAL_ROOTS", json.dumps([str(tmp_path)]))
    get_settings.cache_clear()

    try:
        reg = api_client.post(
            "/api/v1/repositories",
            json={"name": "eng_repo", "source_type": "local", "source": str(repo_dir)},
        )
        repo_id = reg.json()["id"]
        api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={"ref": c1.hexsha})
        api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={"ref": c3.hexsha})

        # Add an architecture rule to detect drift
        rule = api_client.post(
            f"/api/v1/repositories/{repo_id}/architecture-rules",
            json={
                "name": "API must not call DB directly",
                "source_pattern": "src/api.py",
                "forbidden_target_pattern": "src/db.py",
                "severity": "failure",
            },
        )
        assert rule.status_code == 201

        analyze = api_client.post(
            f"/api/v1/repositories/{repo_id}/engineering/analyze",
            json={"base_commit": c1.hexsha, "target_commit": c3.hexsha},
        )
        assert analyze.status_code == 201
        data = analyze.json()

        assert data["summary"]["commits_scanned"] == 3
        assert data["summary"]["bugfix_commits_scanned"] == 2
        assert data["summary"]["codeowners_rules"] == 1

        api_hotspot = next(h for h in data["hotspots"] if h["path"] == "src/api.py")
        assert api_hotspot["change_count"] == 3
        assert api_hotspot["bugfix_commits"] == 2
        assert api_hotspot["owners"] == ["@api-team"]

        # src/db.py has no CODEOWNERS match
        assert any(g["path"] == "src/db.py" for g in data["ownership_gaps"])

        # Architecture drift detects preexisting violation on src/api.py -> src/db.py
        assert any(v["source_path"] == "src/api.py" for v in data["architecture_drift"])

        # API contract changes: signature_changed on GET /items + DELETE/POST diff
        changes = {
            (c["method"], c["route"]): c["change_type"] for c in data["contract_changes"]
        }
        assert changes[("GET", "/items")] == "signature_changed"
        assert changes[("DELETE", "/legacy")] == "removed_endpoint"
        assert changes[("POST", "/items")] == "added_endpoint"

        # Update CODEOWNERS via API and recheck
        up = api_client.post(
            f"/api/v1/repositories/{repo_id}/engineering/codeowners",
            json={"content": "* @platform-all\n"},
        )
        assert up.status_code == 200
        assert up.json()[0]["owners"] == ["@platform-all"]
    finally:
        get_settings.cache_clear()


def test_codeowners_section_headers_are_not_parsed_as_patterns() -> None:
    content = "\n".join(
        [
            "* @org/core",
            "[Docs]",
            "docs/ @org/docs",
            "^[Optional][2] @org/reviewers",
            "/src/api/ @alice @bob",
            "*.md",
        ]
    )

    rules = parse_codeowners_text(content)

    assert [rule["pattern"] for rule in rules] == ["*", "docs/", "/src/api/"]
    assert all(rule["owners"] for rule in rules)
    assert not any(rule["pattern"].startswith(("[", "^[")) for rule in rules)

    rows = [
        SimpleNamespace(pattern=rule["pattern"], owners_json=json.dumps(rule["owners"]))
        for rule in rules
    ]
    assert match_codeowners("docs/guide.md", rows) == ["@org/docs"]
    assert match_codeowners("src/api/routes.py", rows) == ["@alice", "@bob"]
    # "[Docs]" used to be read as an fnmatch character class that matched "D".
    assert match_codeowners("D", rows) == ["@org/core"]
    assert match_codeowners("README.md", rows) == ["@org/core"]
