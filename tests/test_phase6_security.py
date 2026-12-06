import json
from pathlib import Path

import httpx
from git import Repo

from codemind.config import get_settings
from codemind.security_intel.dependencies import parse_manifest_content, query_osv_batch


def test_multi_ecosystem_manifest_parsers_and_xxe_guard() -> None:
    py = parse_manifest_content(
        "requirements.txt",
        "fastapi==0.115.0\npyyaml>=6.0\n# comment\n-r base.txt\n",
    )
    assert {(d["package_name"], d["resolved_version"]) for d in py} == {
        ("fastapi", "0.115.0"),
        ("pyyaml", "6.0"),
    }

    js = parse_manifest_content(
        "package.json",
        json.dumps(
            {"dependencies": {"express": "^4.19.2"}, "devDependencies": {"vitest": "2.0.0"}}
        ),
    )
    assert any(d["ecosystem"] == "npm" and d["package_name"] == "express" for d in js)

    go = parse_manifest_content(
        "go.mod",
        "module example.com/app\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.10.0\n)\n",
    )
    assert go[0]["ecosystem"] == "Go" and go[0]["resolved_version"] == "v1.10.0"

    pom = parse_manifest_content(
        "pom.xml",
        "<project><dependencies><dependency>"
        "<groupId>org.apache.commons</groupId>"
        "<artifactId>commons-text</artifactId>"
        "<version>1.9</version>"
        "</dependency></dependencies></project>",
    )
    assert pom[0]["ecosystem"] == "Maven"
    assert pom[0]["package_name"] == "org.apache.commons:commons-text"

    # Reject XML DOCTYPE / ENTITY payloads cleanly
    xxe = parse_manifest_content(
        "pom.xml",
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><project/>',
    )
    assert xxe == []


def test_osv_query_batch_mock_and_reachability_separation(
    api_client, tmp_path: Path, monkeypatch
) -> None:
    repo_dir = tmp_path / "sec_app"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").write_text(
        '[project]\nname = "sec_app"\ndependencies = [\n'
        '  "pyyaml==5.4.1",\n'
        '  "unused-legacy-lib==1.0.0",\n'
        '  "fastapi==0.110.0",\n'
        "]\n",
        encoding="utf-8",
    )
    (repo_dir / "app.py").write_text(
        "from fastapi import APIRouter\n"
        "import yaml\n\n"
        "router = APIRouter()\n\n"
        "@router.post('/parse')\n"
        "def parse_yaml_endpoint(raw: str):\n"
        "    return yaml.safe_load(raw)\n",
        encoding="utf-8",
    )

    git_repo = Repo.init(repo_dir)
    git_repo.config_writer().set_value("user", "name", "Sec").release()
    git_repo.config_writer().set_value("user", "email", "sec@example.com").release()
    git_repo.index.add(["pyproject.toml", "app.py"])
    git_repo.index.commit("initial security fixture")

    monkeypatch.setenv("CODEMIND_ALLOWED_LOCAL_ROOTS", json.dumps([str(tmp_path)]))
    get_settings.cache_clear()

    try:
        # Test OSV batch adapter via MockTransport
        def osv_handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            results = []
            for q in payload["queries"]:
                if q["package"]["name"] == "pyyaml":
                    results.append(
                        {"vulns": [{"id": "CVE-2020-14343", "summary": "Arbitrary code exec"}]}
                    )
                else:
                    results.append({})
            return httpx.Response(200, json={"results": results})

        with httpx.Client(transport=httpx.MockTransport(osv_handler)) as hc:
            vulns, status = query_osv_batch(
                [
                    {"ecosystem": "PyPI", "package_name": "pyyaml", "resolved_version": "5.4.1"},
                    {"ecosystem": "PyPI", "package_name": "fastapi", "resolved_version": "0.110.0"},
                ],
                http_client=hc,
            )
            assert status == "osv_ok"
            assert len(vulns) == 1 and vulns[0]["advisory_id"] == "CVE-2020-14343"

        reg = api_client.post(
            "/api/v1/repositories",
            json={"name": "sec_app", "source_type": "local", "source": str(repo_dir)},
        )
        repo_id = reg.json()["id"]
        api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={})

        scan = api_client.post(
            f"/api/v1/repositories/{repo_id}/security/scan",
            json={
                "query_osv": False,
                "explicit_advisories": [
                    {
                        "advisory_id": "CVE-2020-14343",
                        "ecosystem": "PyPI",
                        "package_name": "pyyaml",
                        "installed_version": "5.4.1",
                        "severity": "critical",
                        "summary": "Unsafe YAML loader",
                    },
                    {
                        "advisory_id": "CVE-2024-9999",
                        "ecosystem": "PyPI",
                        "package_name": "unused-legacy-lib",
                        "installed_version": "1.0.0",
                        "severity": "medium",
                        "summary": "Unused declaration",
                    },
                ],
            },
        )
        assert scan.status_code == 201
        data = scan.json()
        assert data["summary"]["dependencies"] == 3
        assert data["summary"]["vulnerabilities"] == 2
        assert data["summary"]["reachable_exposure"] == 1

        by_pkg = {v["package_name"]: v for v in data["vulnerabilities"]}
        assert by_pkg["pyyaml"]["reachability_status"] == "reachable_route"
        assert by_pkg["pyyaml"]["is_imported"] is True
        assert by_pkg["pyyaml"]["is_called"] is True
        assert by_pkg["unused-legacy-lib"]["reachability_status"] == "declared_only"
        assert by_pkg["unused-legacy-lib"]["is_imported"] is False
    finally:
        get_settings.cache_clear()
