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
    assert completed["files_skipped"] == 0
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


def test_cross_file_resolution_and_route_traces(tmp_path, monkeypatch, api_client):
    source = tmp_path / "crossfile"
    (source / "pkg").mkdir(parents=True)
    (source / "tests").mkdir()
    (source / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (source / "pkg" / "service.py").write_text(
        "def compute_total(x):\n    return x * 2\n",
        encoding="utf-8",
    )
    (source / "pkg" / "api.py").write_text(
        "from pkg.service import compute_total\n\n"
        "@app.get('/api/v1/total')\n"
        "def get_total():\n"
        "    return compute_total(21)\n",
        encoding="utf-8",
    )
    (source / "tests" / "test_total.py").write_text(
        "from pkg.service import compute_total\n\n"
        "def test_total_endpoint(client):\n"
        "    assert compute_total(2) == 4\n"
        "    return '/api/v1/total'\n",
        encoding="utf-8",
    )

    repo = Repo.init(source)
    writer = repo.config_writer()
    writer.set_value("user", "name", "CodeMind Test")
    writer.set_value("user", "email", "codemind@example.invalid")
    writer.release()
    repo.index.add(["pkg/__init__.py", "pkg/service.py", "pkg/api.py", "tests/test_total.py"])
    repo.index.commit("crossfile fixture")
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
        json={"name": "crossfile", "source_type": "local", "source": str(source)},
    )
    assert created.status_code == 201
    repo_id = created.json()["id"]
    job = api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={"ref": "HEAD"}).json()
    assert api_client.get(f"/api/v1/ingestions/{job['id']}").json()["state"] == "succeeded"

    target = api_client.get(f"/api/v1/repositories/{repo_id}/symbols?q=compute_total").json()[0]
    callers = api_client.get(
        f"/api/v1/repositories/{repo_id}/symbols/{target['id']}/callers"
    ).json()
    caller_names = {row["qualified_name"] for row in callers}
    assert {"get_total", "test_total_endpoint"}.issubset(caller_names)
    assert any(row["confidence"] == "cross_file_import" for row in callers)

    traces_resp = api_client.get(f"/api/v1/repositories/{repo_id}/traces")
    assert traces_resp.status_code == 200
    routes = traces_resp.json()["routes"]
    assert len(routes) == 1
    assert routes[0]["method"] == "GET"
    assert routes[0]["route"] == "/api/v1/total"
    assert routes[0]["handler"]["name"] == "get_total"
    assert any(c["name"] == "compute_total" for c in routes[0]["callees"])
    assert any(t["name"] == "test_total_endpoint" for t in routes[0]["tests"])


def test_stacked_route_decorators_emit_all_traces(tmp_path, monkeypatch, api_client):
    source = tmp_path / "stacked_routes"
    (source / "pkg").mkdir(parents=True)
    (source / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (source / "pkg" / "api.py").write_text(
        "@router.get('/items/{item_id}')\n"
        "@router.get('/legacy/items/{item_id}')\n"
        "def get_item(item_id):\n"
        "    return item_id\n\n"
        "@router.get('/orders')\n"
        "@router.get('/legacy/orders')\n"
        "@router.post('/orders')\n"
        "def handle_orders():\n"
        "    return 'ok'\n",
        encoding="utf-8",
    )
    (source / "pkg" / "routes.js").write_text(
        "function registerRoutes(router) {\n"
        "  router.get('/js/items', () => 'items');\n"
        "  router.post('/js/items', () => 'created');\n"
        "}\n",
        encoding="utf-8",
    )

    repo = Repo.init(source)
    writer = repo.config_writer()
    writer.set_value("user", "name", "CodeMind Test")
    writer.set_value("user", "email", "codemind@example.invalid")
    writer.release()
    repo.index.add(["pkg/__init__.py", "pkg/api.py", "pkg/routes.js"])
    repo.index.commit("stacked route decorators fixture")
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
        json={"name": "stacked_routes", "source_type": "local", "source": str(source)},
    )
    assert created.status_code == 201
    repo_id = created.json()["id"]
    job = api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={"ref": "HEAD"}).json()
    assert api_client.get(f"/api/v1/ingestions/{job['id']}").json()["state"] == "succeeded"

    traces_resp = api_client.get(f"/api/v1/repositories/{repo_id}/traces")
    assert traces_resp.status_code == 200
    routes = traces_resp.json()["routes"]

    item_routes = [r for r in routes if r["handler"]["name"] == "get_item"]
    assert [(r["method"], r["route"]) for r in item_routes] == [
        ("GET", "/items/{item_id}"),
        ("GET", "/legacy/items/{item_id}"),
    ]
    assert len({r["handler"]["symbol_id"] for r in item_routes}) == 1

    order_routes = [r for r in routes if r["handler"]["name"] == "handle_orders"]
    assert [(r["method"], r["route"]) for r in order_routes] == [
        ("GET", "/orders"),
        ("GET", "/legacy/orders"),
        ("POST", "/orders"),
    ]
    assert len({r["handler"]["symbol_id"] for r in order_routes}) == 1

    js_routes = [r for r in routes if r["handler"]["name"] == "registerRoutes"]
    assert [(r["method"], r["route"]) for r in js_routes] == [
        ("GET", "/js/items"),
        ("POST", "/js/items"),
    ]
    assert len({r["handler"]["symbol_id"] for r in js_routes}) == 1


def test_commit_time_machine_diff(tmp_path, monkeypatch, api_client):
    source = tmp_path / "timemachine"
    source.mkdir()
    (source / "app.py").write_text(
        "def run():\n    return old_fn()\n\ndef old_fn():\n    return 1\n",
        encoding="utf-8",
    )
    repo = Repo.init(source)
    writer = repo.config_writer()
    writer.set_value("user", "name", "CodeMind Test")
    writer.set_value("user", "email", "codemind@example.invalid")
    writer.release()
    repo.index.add(["app.py"])
    c1 = repo.index.commit("v1").hexsha

    (source / "app.py").write_text(
        "def run():\n    return new_fn() + new_fn()\n\ndef new_fn():\n    return 2\n",
        encoding="utf-8",
    )
    repo.index.add(["app.py"])
    c2 = repo.index.commit("v2").hexsha

    monkeypatch.setattr(
        "codemind.ingestion.get_settings",
        lambda: SimpleNamespace(
            allowed_local_roots=[str(tmp_path)],
            max_repository_files=100,
            max_file_bytes=100_000,
            max_total_bytes=1_000_000,
        ),
    )

    repo_id = api_client.post(
        "/api/v1/repositories",
        json={"name": "timemachine", "source_type": "local", "source": str(source)},
    ).json()["id"]
    j1 = api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={"ref": c1}).json()
    j2 = api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={"ref": c2}).json()
    assert api_client.get(f"/api/v1/ingestions/{j1['id']}").json()["state"] == "succeeded"
    assert api_client.get(f"/api/v1/ingestions/{j2['id']}").json()["state"] == "succeeded"

    ingestions = api_client.get(f"/api/v1/repositories/{repo_id}/ingestions").json()
    assert len(ingestions) == 2

    diff = api_client.get(f"/api/v1/repositories/{repo_id}/diff?base={c1[:10]}&target={c2[:10]}")
    assert diff.status_code == 200
    body = diff.json()
    assert body["summary"]["symbols_added"] == 1
    assert body["summary"]["symbols_removed"] == 1
    assert body["summary"]["symbols_modified"] == 1
    assert body["symbols"]["added"][0]["name"] == "new_fn"
    assert body["symbols"]["removed"][0]["name"] == "old_fn"
    assert body["symbols"]["modified"][0]["name"] == "run"
    assert any(e["target_name"] == "new_fn" for e in body["edges"]["added"])
    assert any(e["target_name"] == "old_fn" for e in body["edges"]["removed"])


def test_codebase_xray_metrics(tmp_path, monkeypatch, api_client):
    source = tmp_path / "xray"
    source.mkdir()
    (source / "core.py").write_text(
        "def hub():\n    return 1\n\n"
        "def caller_one():\n    return hub()\n\n"
        "def caller_two():\n    return hub()\n\n"
        "def unused_helper():\n    return ext_call()\n",
        encoding="utf-8",
    )
    repo = Repo.init(source)
    writer = repo.config_writer()
    writer.set_value("user", "name", "CodeMind Test")
    writer.set_value("user", "email", "codemind@example.invalid")
    writer.release()
    repo.index.add(["core.py"])
    repo.index.commit("xray fixture")
    monkeypatch.setattr(
        "codemind.ingestion.get_settings",
        lambda: SimpleNamespace(
            allowed_local_roots=[str(tmp_path)],
            max_repository_files=100,
            max_file_bytes=100_000,
            max_total_bytes=1_000_000,
        ),
    )

    repo_id = api_client.post(
        "/api/v1/repositories",
        json={"name": "xray", "source_type": "local", "source": str(source)},
    ).json()["id"]
    job = api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={"ref": "HEAD"}).json()
    assert api_client.get(f"/api/v1/ingestions/{job['id']}").json()["state"] == "succeeded"

    xray = api_client.get(f"/api/v1/repositories/{repo_id}/xray")
    assert xray.status_code == 200
    data = xray.json()
    assert data["overview"]["files"] == 1
    assert data["overview"]["symbols"] == 4
    assert data["overview"]["resolved_calls"] == 2
    assert data["overview"]["unresolved_calls"] == 1
    assert data["hubs"][0]["name"] == "hub"
    assert data["hubs"][0]["fan_in"] == 2
    orphan_names = {item["name"] for item in data["orphans"]}
    assert "unused_helper" in orphan_names
    assert data["unresolved_files"][0]["path"] == "core.py"
    assert data["unresolved_files"][0]["unresolved_calls"] == 1


def test_file_lookup_by_path_and_repository_deletion(tmp_path, monkeypatch, api_client):
    source = tmp_path / "cleanup"
    source.mkdir()
    (source / "mod.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    repo = Repo.init(source)
    writer = repo.config_writer()
    writer.set_value("user", "name", "CodeMind Test")
    writer.set_value("user", "email", "codemind@example.invalid")
    writer.release()
    repo.index.add(["mod.py"])
    commit_hash = repo.index.commit("init").hexsha
    monkeypatch.setattr(
        "codemind.ingestion.get_settings",
        lambda: SimpleNamespace(
            allowed_local_roots=[str(tmp_path)],
            max_repository_files=100,
            max_file_bytes=100_000,
            max_total_bytes=1_000_000,
        ),
    )

    repo_id = api_client.post(
        "/api/v1/repositories",
        json={"name": "cleanup", "source_type": "local", "source": str(source)},
    ).json()["id"]
    job = api_client.post(f"/api/v1/repositories/{repo_id}/ingestions", json={"ref": "HEAD"}).json()
    assert api_client.get(f"/api/v1/ingestions/{job['id']}").json()["state"] == "succeeded"

    file_resp = api_client.get(
        f"/api/v1/repositories/{repo_id}/file?path=mod.py&commit={commit_hash[:8]}"
    )
    assert file_resp.status_code == 200
    assert file_resp.json()["path"] == "mod.py"
    assert "def greet():" in file_resp.json()["content"]

    deleted = api_client.delete(f"/api/v1/repositories/{repo_id}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": repo_id}
    assert api_client.get("/api/v1/repositories").json() == []
