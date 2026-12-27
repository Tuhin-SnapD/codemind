# End-to-end walkthrough

One repository through the whole path: register it, ingest two commits, search the index, trace a route to its handler, and diff the two commits. Every response below was produced by the script in this directory against a fresh SQLite instance with no optional adapters, so the values are the ones you should see too.

## Run it

The instance needs to be allowed to read the directory the fixture is created in, so start it with that root allowed:

```bash
CODEMIND_ALLOWED_LOCAL_ROOTS='["/tmp"]' uvicorn codemind.main:app
```

Then, from the repository root:

```bash
bash examples/walkthrough/run.sh
python examples/walkthrough/run.py
```

Both print one PASS or FAIL line per step and end with `Summary: 6/6 steps passed`. Set `CODEMIND_URL` if the API is not on `http://127.0.0.1:8000`, and `CODEMIND_WALKTHROUGH_DIR` to create the fixture somewhere inside your allowed roots.

The fixture is a two-commit repository with `app.py` and `tests/test_app.py`. Both commits are dated `2026-01-01`, so their hashes are stable and the two below are the ones you will get:

| Commit | Hash |
|---|---|
| first, `add item lookup and route` | `93839b5352c839ada97de7e74d35cc80ebf2a1d8` |
| second, `add describe helper and list route` | `5c1c5a4fb1a0b266643481535d67b2f5134cd125` |

## Step 1: register the repository

```bash
curl -X POST http://127.0.0.1:8000/api/v1/repositories \
  -H 'Content-Type: application/json' \
  -d '{"name": "walkthrough-items", "source_type": "local", "source": "<fixture path>"}'
```

`201 Created`:

```json
{
  "id": "4eab259d-3ca1-4020-9c24-bfa2cfcb7554",
  "organization_id": "d3cfb45a-33ac-4117-897a-ba0becd38b30",
  "name": "walkthrough-items",
  "source_type": "local",
  "default_branch": null,
  "visibility": "local",
  "is_active": true,
  "github_full_name": null,
  "created_at": "2026-12-27T21:59:21.225375"
}
```

Check: `201`, an `id`, and `source_type` `local`. The two ids are generated per run, so yours will differ; everything else is stable.

## Step 2: ingest the first commit

```bash
curl -X POST http://127.0.0.1:8000/api/v1/repositories/$REPOSITORY_ID/ingestions \
  -H 'Content-Type: application/json' \
  -d '{"ref": "93839b5352c839ada97de7e74d35cc80ebf2a1d8"}'
```

`202 Accepted` with the ingestion row. Ingestion is asynchronous, so poll `GET /api/v1/ingestions/{id}` until `state` is `succeeded` or `failed`:

```json
{
  "id": "74bc75b1-dcfa-41e1-b574-98907495eacc",
  "repository_id": "4eab259d-3ca1-4020-9c24-bfa2cfcb7554",
  "requested_ref": "93839b5352c839ada97de7e74d35cc80ebf2a1d8",
  "commit_hash": "93839b5352c839ada97de7e74d35cc80ebf2a1d8",
  "state": "succeeded",
  "files_indexed": 2,
  "symbols_indexed": 5,
  "files_reused": 0,
  "files_changed": 2,
  "files_deleted": 0,
  "files_skipped": 0,
  "error": null,
  "created_at": "2026-12-27T21:59:21.701399",
  "completed_at": "2026-12-27T21:59:21.722140"
}
```

Check: `state` `succeeded`, `commit_hash` equals the ref you asked for, `files_indexed` 2, `symbols_indexed` 5. A `ref` must be a branch name or a hexadecimal commit hash, which is why the walkthrough passes the hash.

## Step 3: ingest the second commit

Same request with `{"ref": "5c1c5a4fb1a0b266643481535d67b2f5134cd125"}`. The reuse counters are what to look at this time:

```json
{
  "state": "succeeded",
  "files_indexed": 2,
  "symbols_indexed": 7,
  "files_reused": 1,
  "files_changed": 1,
  "files_deleted": 0
}
```

Check: one file reused, one changed, and seven symbols instead of five, because the second commit adds `describe` and `list_items`.

## Step 4: search the index

```bash
curl "http://127.0.0.1:8000/api/v1/repositories/$REPOSITORY_ID/search?q=items&commit=5c1c5a4fb1a0b266643481535d67b2f5134cd125&limit=5"
```

`200 OK`, trimmed to the first result:

```json
{
  "repository_id": "4eab259d-3ca1-4020-9c24-bfa2cfcb7554",
  "query": "items",
  "commit_hash": "5c1c5a4fb1a0b266643481535d67b2f5134cd125",
  "channels": {
    "database_lexical": "available",
    "symbol_name": "available",
    "opensearch_bm25": "disabled",
    "qdrant_dense": "disabled"
  },
  "results": [
    {
      "score": 0.01639344262295082,
      "kind": "file",
      "path": "app.py",
      "commit_hash": "5c1c5a4fb1a0b266643481535d67b2f5134cd125",
      "start_line": 3,
      "end_line": 8,
      "source": "app = FastAPI()\n\nITEMS = {\"1\": \"first item\", \"2\": \"second item\"}\n\n\ndef lookup(item_id: str) -> str:",
      "channels": ["database_lexical"]
    }
  ]
}
```

Check: five results, every one pinned to the commit you searched, `path` and `start_line`/`end_line` pointing at the quoted `source`, and `channels` saying which retrieval channel answered. `opensearch_bm25` and `qdrant_dense` read `disabled` because no adapter is configured.

## Step 5: trace a route

```bash
curl "http://127.0.0.1:8000/api/v1/repositories/$REPOSITORY_ID/traces?commit=5c1c5a4fb1a0b266643481535d67b2f5134cd125"
```

`200 OK` with every route in the commit. The one this walkthrough follows:

```json
{
  "method": "GET",
  "route": "/items/{item_id}",
  "handler": {
    "symbol_id": "cfe90244-8183-4ed7-87b4-aee194ef782b",
    "name": "read_item",
    "path": "app.py",
    "start_line": 16,
    "end_line": 18
  },
  "callees": [
    {
      "name": "describe",
      "kind": "function",
      "path": "app.py",
      "start_line": 12,
      "end_line": 13,
      "hop": 1,
      "confidence": "same_file_unique"
    },
    {
      "name": "lookup",
      "kind": "function",
      "path": "app.py",
      "start_line": 8,
      "end_line": 9,
      "hop": 2,
      "confidence": "same_file_unique"
    }
  ],
  "tests": []
}
```

Check: the handler is `read_item`, and the callees reach `describe` at hop 1 and `lookup` at hop 2. `tests` is empty for this fixture because its test does not call the route in a way the tracer can follow; on a repository with route tests you will see the test symbols here instead.

## Step 6: diff the two commits

```bash
curl "http://127.0.0.1:8000/api/v1/repositories/$REPOSITORY_ID/diff?base=93839b5352c839ada97de7e74d35cc80ebf2a1d8&target=5c1c5a4fb1a0b266643481535d67b2f5134cd125"
```

`200 OK`, trimmed:

```json
{
  "repository_id": "4eab259d-3ca1-4020-9c24-bfa2cfcb7554",
  "base_commit": "93839b5352c839ada97de7e74d35cc80ebf2a1d8",
  "target_commit": "5c1c5a4fb1a0b266643481535d67b2f5134cd125",
  "summary": {
    "files_added": 0,
    "files_removed": 0,
    "files_modified": 1,
    "symbols_added": 2,
    "symbols_removed": 0,
    "symbols_modified": 1,
    "edges_added": 2,
    "edges_removed": 1
  },
  "files": {
    "added": [],
    "removed": [],
    "modified": ["app.py"]
  },
  "symbols": {
    "added": [
      {"name": "describe", "kind": "function", "path": "app.py", "start_line": 12, "end_line": 13, "target_callers": 1},
      {"name": "list_items", "kind": "function", "path": "app.py", "start_line": 21, "end_line": 23, "target_callers": 0}
    ],
    "modified": [
      {"name": "read_item", "kind": "function", "path": "app.py", "start_line": 16, "end_line": 18, "source_changed": true, "base_lines": 3, "target_lines": 3, "base_callers": 0, "target_callers": 0, "caller_delta": 0}
    ]
  }
}
```

Check: `base_commit` and `target_commit` are the two you asked for, `files.modified` is `["app.py"]`, and the added symbols are the two functions the second commit introduced. The response also carries an `edges` list of call edges added and removed.

## What a change must not break

- Every search result and every diff entry carries the commit it was answered from, and it is the commit you asked for.
- `start_line` and `end_line` bracket the text in `source`, so a reader can open the file at that commit and land on the same lines.
- `channels` names the retrieval channels that actually answered, so a degraded index is visible rather than silent.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `422 Ref must be a branch name or hexadecimal commit hash` | the `ref` was something like `HEAD~1`; pass a branch name or a full hash |
| `403` or a path rejected at registration | the fixture directory is outside `CODEMIND_ALLOWED_LOCAL_ROOTS` |
| `409 Index at least two commits to compare changes` | `diff` without `base` and `target` needs two successful ingestions |
| `state: failed` on an ingestion | read `error` on the ingestion row; the usual cause is a source path the process cannot read |

## Where to go next

- `docs/architecture-plan.md` for how the pieces fit.
- `docs/degraded-mode.md` for what runs without OpenSearch, Qdrant, Ollama or Neo4j.
- `http://127.0.0.1:8000/docs` for the full API surface.
