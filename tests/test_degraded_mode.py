from unittest.mock import Mock

from git import Repo

from codemind.config import get_settings


def test_commit_evidence_without_projections(tmp_path, monkeypatch, api_client):
    settings = get_settings()
    monkeypatch.setattr(settings, "allowed_local_roots", [str(tmp_path)])
    monkeypatch.setattr(settings, "worker_inline_fallback", True)
    for field in ("opensearch_url", "qdrant_url", "ollama_url", "neo4j_url"):
        monkeypatch.setattr(settings, field, "")
    request = Mock(side_effect=AssertionError("Unexpected projection request"))
    monkeypatch.setattr("codemind.retrieval.urlopen", request)

    source = tmp_path / "sample"
    repo = Repo.init(source)
    with repo.config_writer() as writer:
        writer.set_value("user", "name", "CodeMind Test")
        writer.set_value("user", "email", "codemind@example.invalid")

    def commit(helper):
        (source / "app.py").write_text(
            "@app.get('/total')\n"
            "def total():\n"
            f"    return {helper}()\n\n"
            f"def {helper}():\n"
            "    return 42\n",
            encoding="utf-8",
        )
        repo.index.add(["app.py"])
        return repo.index.commit(helper).hexsha

    base = commit("subtotal")
    target = commit("calculate")
    created = api_client.post(
        "/api/v1/repositories",
        json={"name": "sample", "source_type": "local", "source": str(source)},
    )
    assert created.status_code == 201
    repo_id = created.json()["id"]
    root = f"/api/v1/repositories/{repo_id}"
    empty = api_client.get(f"{root}/search", params={"q": "subtotal"}).json()
    assert empty["repository_id"] == repo_id
    assert empty["commit_hash"] is None and not empty["results"]

    for revision in (base, target):
        job = api_client.post(f"{root}/ingestions", json={"ref": revision})
        assert job.status_code == 202
        ingestion = api_client.get(f"/api/v1/ingestions/{job.json()['id']}").json()
        assert ingestion["state"] == "succeeded"
        assert ingestion["commit_hash"] == revision

    outbox = api_client.get("/api/v1/outbox", params={"repository_id": repo_id}).json()
    assert {row["adapter"] for row in outbox} == {"opensearch", "qdrant", "neo4j"}
    assert all(row["state"] == "disabled" for row in outbox)

    # Ask for the older snapshot after indexing HEAD: a latest-only lookup must fail.
    query = {"q": "subtotal", "commit": base}
    search = api_client.get(f"{root}/search", params=query).json()
    (hit,) = [row for row in search["results"] if row.get("symbol_name") == "subtotal"]
    symbol = api_client.get(f"{root}/symbols/{hit['symbol_id']}").json()
    trace = api_client.get(f"{root}/traces", params={"commit": base}).json()
    (route,) = trace["routes"]
    assert route["route"] == "/total"
    (callee,) = route["callees"]
    diff = api_client.get(f"{root}/diff", params={"base": base, "target": target}).json()
    (removed,) = diff["symbols"]["removed"]
    (added,) = diff["symbols"]["added"]
    assert trace["repository_id"] == diff["repository_id"] == repo_id
    assert search["commit_hash"] == hit["commit_hash"] == symbol["commit_hash"] == base
    assert trace["commit_hash"] == diff["base_commit"] == base
    assert diff["target_commit"] == target
    assert symbol["id"] == callee["symbol_id"] == hit["symbol_id"]
    assert removed["name"] == symbol["name"] == "subtotal"
    assert added["name"] == "calculate"
    for item in (hit, symbol, callee, removed, added):
        assert (item["path"], item["start_line"], item["end_line"]) == ("app.py", 5, 6)

    graph = api_client.get(f"{root}/symbols/{symbol['id']}/graph").json()
    assert graph["graph_backend"] == "postgresql"
    assert graph["edges"]
    request.assert_not_called()
    no_terms = api_client.get(f"{root}/search", params={"q": "!!", "commit": base}).json()
    assert no_terms["commit_hash"] == base and not no_terms["results"]
    assert (
        empty["channels"]
        == no_terms["channels"]
        == search["channels"]
        == {
            "database_lexical": "available",
            "symbol_name": "available",
            "opensearch_bm25": "disabled",
            "qdrant_dense": "disabled",
        }
    )
    assert search["repository_id"] == symbol["repository_id"] == repo_id

    # A configured adapter with zero matches is distinct from a disabled adapter.
    monkeypatch.setattr(settings, "opensearch_url", "https://search.invalid")
    adapter = Mock(return_value=[])
    monkeypatch.setattr("codemind.main.search_opensearch", adapter)
    skipped = api_client.get(f"{root}/search", params={"q": "!!"}).json()
    adapter.assert_not_called()
    assert skipped["channels"]["opensearch_bm25"] == "not_queried"
    configured = api_client.get(f"{root}/search", params=query).json()
    adapter.assert_called_once()
    assert configured["channels"]["opensearch_bm25"] == "ready_no_matches"
    for field in ("repository_id", "commit_hash", "results"):
        assert configured[field] == search[field]
