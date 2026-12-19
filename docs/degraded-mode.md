# Running CodeMind without projections

Leave `CODEMIND_OPENSEARCH_URL`, `CODEMIND_QDRANT_URL` and `CODEMIND_NEO4J_URL`
unset or empty, including in `.env`. With Git and the development dependencies
installed, run `python -m pytest tests/test_degraded_mode.py`. The test uses a
local two-commit repository, SQLite and the inline worker. It needs neither
an embedding server nor a running API server.

| Missing adapter | What changes | How to tell |
| --- | --- | --- |
| OpenSearch | No BM25 contribution to ranking. Database lexical and symbol-name matches still work. | Search reports `channels.opensearch_bm25: disabled`, not `ready_no_matches` (a configured search that returned no hits). |
| Qdrant | No dense similarity ranking. A query that shares no terms with the implementation may miss it. | `channels.qdrant_dense` is `disabled`. With a Qdrant URL but no Ollama URL it is `waiting_for_ollama`. |
| Neo4j | Symbol graphs traverse database relationships instead of the graph projection. The depth limit does **not** change: request 1–3 hops (default 2). Route traces independently follow callees up to two hops. | The graph endpoint reports `graph_backend: postgresql` for the relational fallback, even on local SQLite. Check `truncated` before assuming the graph is complete. |

For an indexed commit, use a query with searchable terms to inspect search
channels. To inspect indexing rather than query results, check
`GET /api/v1/outbox?repository_id=...` for `disabled` rows by adapter.

Symbol lookup, route traces and diffs read the canonical database. Match
`repository_id` and `commit_hash` before comparing a search hit with a symbol
or trace. For a diff, read removed symbols against `base_commit` and added
symbols against `target_commit`. Each symbol's `path`, `start_line` and
`end_line` refer to that revision, not necessarily the current checkout.
