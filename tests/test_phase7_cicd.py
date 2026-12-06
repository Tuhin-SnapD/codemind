import json
from pathlib import Path

from git import Repo

from codemind.cicd_intel.workflows import parse_workflow_yaml
from codemind.config import get_settings


def test_workflow_yaml_parser_handles_yaml_on_boolean() -> None:
    wf = parse_workflow_yaml(
        ".github/workflows/ci.yml",
        "name: CI Pipeline\n"
        "on: [push, pull_request]\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - name: Run suite\n"
        "        run: python -m pytest -q\n",
    )
    assert wf is not None
    assert wf["name"] == "CI Pipeline"
    assert wf["triggers"] == ["push", "pull_request"]
    assert wf["jobs"][0]["test_commands"] == ["python -m pytest -q"]


def test_cicd_failure_correlation_flaky_detection_and_targeted_tests(
    api_client, tmp_path: Path, monkeypatch
) -> None:
    repo_dir = tmp_path / "cicd_app"
    (repo_dir / ".github" / "workflows").mkdir(parents=True)
    (repo_dir / "src").mkdir(parents=True)
    (repo_dir / "tests").mkdir(parents=True)

    (repo_dir / ".github" / "workflows" / "test.yml").write_text(
        "name: Tests\n"
        "on:\n"
        "  push:\n"
        "    branches: [main]\n"
        "jobs:\n"
        "  unit:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: pytest tests/test_calc.py\n",
        encoding="utf-8",
    )
    (repo_dir / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
    )
    (repo_dir / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\n"
        "def test_add() -> None:\n"
        "    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )

    git_repo = Repo.init(repo_dir)
    git_repo.config_writer().set_value("user", "name", "CI").release()
    git_repo.config_writer().set_value("user", "email", "ci@example.com").release()
    git_repo.index.add(
        [".github/workflows/test.yml", "src/calc.py", "tests/test_calc.py"]
    )
    git_repo.index.commit("initial ci setup")

    # Commit 2 changes src/calc.py
    (repo_dir / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b + 0\n", encoding="utf-8"
    )
    git_repo.index.add(["src/calc.py"])
    c2 = git_repo.index.commit("touch calc")

    monkeypatch.setenv("CODEMIND_ALLOWED_LOCAL_ROOTS", json.dumps([str(tmp_path)]))
    get_settings.cache_clear()

    try:
        reg = api_client.post(
            "/api/v1/repositories",
            json={"name": "cicd_app", "source_type": "local", "source": str(repo_dir)},
        )
        repo_id = reg.json()["id"]
        api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={})

        # Sync runs: one failure and one success on identical c2 commit -> flaky + correlated!
        sync_res = api_client.post(
            f"/api/v1/repositories/{repo_id}/cicd/sync",
            json={
                "explicit_runs": [
                    {
                        "id": 1001,
                        "name": "Tests",
                        "head_branch": "main",
                        "head_sha": c2.hexsha,
                        "status": "completed",
                        "conclusion": "failure",
                        "failed_jobs": [{"job_name": "unit", "failed_steps": ["pytest"]}],
                    },
                    {
                        "id": 1002,
                        "name": "Tests",
                        "head_branch": "main",
                        "head_sha": c2.hexsha,
                        "status": "completed",
                        "conclusion": "success",
                    },
                ]
            },
        )
        assert sync_res.status_code == 200
        assert sync_res.json()["workflows_synced"] == 1
        assert sync_res.json()["runs_synced"] == 2

        intel = api_client.get(f"/api/v1/repositories/{repo_id}/cicd/intelligence")
        assert intel.status_code == 200
        data = intel.json()

        assert len(data["workflows"]) == 1
        assert data["workflows"][0]["name"] == "Tests"
        assert len(data["failure_correlations"]) == 1
        assert "src/calc.py" in data["failure_correlations"][0]["changed_files"]
        assert len(data["flaky_candidates"]) == 1
        assert "identical commit" in data["flaky_candidates"][0]["reason"]
        assert any("test_calc.py" in cmd for cmd in data["targeted_commands"])
    finally:
        get_settings.cache_clear()
