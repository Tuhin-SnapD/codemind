# CodeMind End-to-End Walkthrough

This walkthrough demonstrates a complete CodeMind workflow from repository registration to evidence tracing. Each step shows the exact request and expected response shape.

## Prerequisites

- CodeMind running locally (see main [README](../../README.md#quickstart))
- SQLite database initialized
- No optional adapters required

## Quick Start

Run the automated walkthrough:

```bash
# From repository root
./examples/walkthrough/run.sh
```

Or run the Python version:

```bash
python examples/walkthrough/run.py
```

## Step-by-Step Walkthrough

### Step 1: Register a Repository

**Request:**
```bash
curl -X POST http://127.0.0.1:8000/api/v1/repositories \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "test-repo",
    "source_type": "github",
    "source": "https://github.com/Tuhin-SnapD/codemind"
  }'
```

**Expected Response:**
```json
{
  "id": "<uuid>",
  "name": "test-repo",
  "source_type": "github",
  "source": "https://github.com/Tuhin-SnapD/codemind",
  "status": "pending",
  "created_at": "<timestamp>"
}
```

**Key Fields to Verify:**
- `id` is a valid UUID
- `status` is `"pending"` initially
- `name` matches what you submitted

### Step 2: Ingest a Commit

**Request:**
```bash
REPO_ID="<uuid-from-step-1>"
COMMIT_SHA="main"

curl -X POST "http://127.0.0.1:8000/api/v1/repositories/${REPO_ID}/ingest" \
  -H 'Content-Type: application/json' \
  -d "{\"commit_sha\": \"${COMMIT_SHA}\"}"
```

**Expected Response:**
```json
{
  "ingestion_id": "<uuid>",
  "repository_id": "<uuid>",
  "commit_sha": "<40-char-hex>",
  "status": "completed",
  "files_indexed": "<number>",
  "symbols_extracted": "<number>",
  "created_at": "<timestamp>"
}
```

**Key Fields to Verify:**
- `commit_sha` is a 40-character hex string
- `status` is `"completed"`
- `files_indexed` > 0
- `symbols_extracted` > 0

### Step 3: Search for Symbols

**Request:**
```bash
curl -X POST "http://127.0.0.1:8000/api/v1/repositories/${REPO_ID}/search" \
  -H 'Content-Type: application/json' \
  -d '{
    "query": "def main",
    "search_type": "symbol",
    "limit": 10
  }'
```

**Expected Response:**
```json
{
  "results": [
    {
      "symbol_name": "main",
      "symbol_type": "function",
      "file_path": "src/codemind/main.py",
      "line_start": "<number>",
      "line_end": "<number>",
      "commit_sha": "<40-char-hex>",
      "confidence": "<0.0-1.0>"
    }
  ],
  "total_results": "<number>",
  "query_time_ms": "<number>"
}
```

**Key Fields to Verify:**
- `results` is an array (may be empty for some queries)
- Each result has `symbol_name`, `file_path`, `line_start`, `line_end`
- `commit_sha` matches the ingested commit
- `confidence` is between 0.0 and 1.0

### Step 4: Trace a Route

**Request:**
```bash
curl -X POST "http://127.0.0.1:8000/api/v1/repositories/${REPO_ID}/trace" \
  -H 'Content-Type: application/json' \
  -d '{
    "route": "/api/v1/health",
    "commit_sha": "<ingested-commit-sha>"
  }'
```

**Expected Response:**
```json
{
  "route": "/api/v1/health",
  "handler": {
    "file_path": "src/codemind/main.py",
    "function_name": "health_check",
    "line_start": "<number>",
    "line_end": "<number>"
  },
  "dependencies": [
    {
      "type": "function_call",
      "target": "<function_name>",
      "file_path": "<path>",
      "line": "<number>"
    }
  ],
  "commit_sha": "<40-char-hex>"
}
```

**Key Fields to Verify:**
- `route` matches your query
- `handler` has file path and function name
- `dependencies` is an array (may be empty)
- All file paths exist in the repository

### Step 5: Diff Commits

**Request:**
```bash
curl -X POST "http://127.0.0.1:8000/api/v1/repositories/${REPO_ID}/diff" \
  -H 'Content-Type: application/json' \
  -d '{
    "base_commit": "<older-commit-sha>",
    "head_commit": "<newer-commit-sha>"
  }'
```

**Expected Response:**
```json
{
  "base_commit": "<40-char-hex>",
  "head_commit": "<40-char-hex>",
  "files_changed": "<number>",
  "additions": "<number>",
  "deletions": "<number>",
  "changes": [
    {
      "file_path": "<path>",
      "status": "modified|added|deleted",
      "additions": "<number>",
      "deletions": "<number>",
      "hunks": "<number>"
    }
  ]
}
```

**Key Fields to Verify:**
- Both commit SHAs are 40-character hex strings
- `files_changed` >= 0
- `additions` and `deletions` are non-negative integers
- `changes` array has one entry per changed file

## Evidence Verification

Every response should include commit-pinned evidence. Verify:

1. **Commit SHA**: All responses reference a specific commit (40-char hex)
2. **File Paths**: Paths exist in the repository at that commit
3. **Line Numbers**: Line ranges are valid for the file at that commit
4. **Symbol Names**: Symbols exist in the specified files

## Troubleshooting

### Repository Not Found
```json
{"detail": "Repository not found"}
```
**Solution**: Ensure you registered the repository and use the correct `REPO_ID`

### Commit Not Indexed
```json
{"detail": "Commit not found"}
```
**Solution**: Run the ingest step first and wait for completion

### Empty Search Results
```json
{"results": [], "total_results": 0}
```
**Solution**: This is normal for some queries. Try different search terms.

## Running the Automated Test

The `run.sh` and `run.py` scripts will:

1. Start a fresh SQLite instance
2. Register a test repository
3. Ingest a specific commit
4. Run all API requests
5. Verify response shapes
6. Print a pass/fail summary

**Expected Output:**
```
✓ Step 1: Repository registered (ID: ...)
✓ Step 2: Commit ingested (SHA: ...)
✓ Step 3: Search returned results
✓ Step 4: Route traced successfully
✓ Step 5: Diff computed successfully

Summary: 5/5 steps passed
✓ All evidence verification checks passed
```

## Next Steps

- Explore the [API documentation](http://127.0.0.1:8000/docs)
- Read the [architecture plan](../../docs/architecture-plan.md)
- Check [degraded mode](../../docs/degraded-mode.md) for running without optional adapters

---

**Note**: This walkthrough is designed to run against a fresh SQLite instance with no external dependencies. All examples use stable values that won't change between runs.
