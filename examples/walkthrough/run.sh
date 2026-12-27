#!/usr/bin/env bash
# Run the CodeMind walkthrough against a local instance and print a pass/fail summary.
set -u

BASE_URL="${CODEMIND_URL:-http://127.0.0.1:8000}"
BASE_URL="${BASE_URL%/}"
WORK_DIR="${CODEMIND_WALKTHROUGH_DIR:-${TMPDIR:-/tmp}}"
PASSED=0
FAILED=0

pass() { PASSED=$((PASSED + 1)); echo "PASS  $1: $2"; }
fail() { FAILED=$((FAILED + 1)); echo "FAIL  $1: $2"; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1], {'d': d}))" "$1"; }

REPO_DIR="$(mktemp -d "$WORK_DIR/codemind-walkthrough-XXXXXX")"
cleanup() { rm -rf "$REPO_DIR"; }
trap cleanup EXIT

mkdir -p "$REPO_DIR/tests"
cat > "$REPO_DIR/app.py" <<'PY'
from fastapi import FastAPI

app = FastAPI()

ITEMS = {"1": "first item", "2": "second item"}


def lookup(item_id: str) -> str:
    return ITEMS.get(item_id, "missing")


@app.get("/items/{item_id}")
def read_item(item_id: str) -> dict:
    return {"item_id": item_id, "value": lookup(item_id)}
PY
cat > "$REPO_DIR/tests/test_app.py" <<'PY'
from fastapi.testclient import TestClient

from app import app


def test_read_item() -> None:
    client = TestClient(app)
    response = client.get("/items/1")
    assert response.status_code == 200
    assert response.json()["value"] == "first item"
PY
export GIT_AUTHOR_DATE="2026-01-01T00:00:00 +0000"
export GIT_COMMITTER_DATE="$GIT_AUTHOR_DATE"
git -C "$REPO_DIR" init -q -b main
git -C "$REPO_DIR" config user.email walkthrough@example.com
git -C "$REPO_DIR" config user.name Walkthrough
git -C "$REPO_DIR" add .
git -C "$REPO_DIR" commit -q -m "add item lookup and route"
FIRST_COMMIT="$(git -C "$REPO_DIR" rev-parse HEAD)"
cat > "$REPO_DIR/app.py" <<'PY'
from fastapi import FastAPI

app = FastAPI()

ITEMS = {"1": "first item", "2": "second item"}


def lookup(item_id: str) -> str:
    return ITEMS.get(item_id, "missing")


def describe(item_id: str) -> dict:
    return {"item_id": item_id, "value": lookup(item_id), "source": "memory"}


@app.get("/items/{item_id}")
def read_item(item_id: str) -> dict:
    return describe(item_id)


@app.get("/items")
def list_items() -> dict:
    return {"item_ids": sorted(ITEMS)}
PY
git -C "$REPO_DIR" commit -q -am "add describe helper and list route"
SECOND_COMMIT="$(git -C "$REPO_DIR" rev-parse HEAD)"

echo "CodeMind walkthrough against $BASE_URL"
echo "Fixture repository: $REPO_DIR"

CREATED="$(curl -sS -X POST "$BASE_URL/api/v1/repositories" \
  -H 'Content-Type: application/json' \
  -d "{\"name\": \"walkthrough-items\", \"source_type\": \"local\", \"source\": \"$REPO_DIR\"}")"
REPOSITORY_ID="$(echo "$CREATED" | json 'd.get("id", "")')"
if [ -n "$REPOSITORY_ID" ]; then
  pass "1 register" "id=$REPOSITORY_ID"
else
  fail "1 register" "$CREATED"
  echo
  echo "Summary: $PASSED/$((PASSED + FAILED)) steps passed"
  exit 1
fi

ingest() {
  local label="$1" ref="$2" queued ingestion_id state commit files symbols
  queued="$(curl -sS -X POST "$BASE_URL/api/v1/repositories/$REPOSITORY_ID/ingestions" \
    -H 'Content-Type: application/json' -d "{\"ref\": \"$ref\"}")"
  ingestion_id="$(echo "$queued" | json 'd.get("id", "")')"
  state=""
  for _ in $(seq 1 120); do
    ingestion="$(curl -sS "$BASE_URL/api/v1/ingestions/$ingestion_id")"
    state="$(echo "$ingestion" | json 'd.get("state", "")')"
    [ "$state" = "succeeded" ] && break
    [ "$state" = "failed" ] && break
    sleep 1
  done
  commit="$(echo "$ingestion" | json 'd.get("commit_hash")')"
  files="$(echo "$ingestion" | json 'd.get("files_indexed")')"
  symbols="$(echo "$ingestion" | json 'd.get("symbols_indexed")')"
  if [ "$state" = "succeeded" ] && [ "$commit" = "$ref" ]; then
    pass "$label" "state=$state files_indexed=$files symbols_indexed=$symbols"
  else
    fail "$label" "state=$state error=$(echo "$ingestion" | json 'd.get("error")')"
  fi
}

ingest "2 ingest base" "$FIRST_COMMIT"
ingest "3 ingest head" "$SECOND_COMMIT"

SEARCH="$(curl -sS "$BASE_URL/api/v1/repositories/$REPOSITORY_ID/search?q=items&commit=$SECOND_COMMIT&limit=5")"
SEARCH_COUNT="$(echo "$SEARCH" | json 'len(d.get("results", []))')"
SEARCH_PATH="$(echo "$SEARCH" | json '(d.get("results") or [{}])[0].get("path")')"
SEARCH_COMMIT="$(echo "$SEARCH" | json '(d.get("results") or [{}])[0].get("commit_hash")')"
if [ "$SEARCH_COUNT" -gt 0 ] && [ "$SEARCH_COMMIT" = "$SECOND_COMMIT" ]; then
  pass "4 search" "results=$SEARCH_COUNT first_path=$SEARCH_PATH"
else
  fail "4 search" "$SEARCH"
fi

TRACES="$(curl -sS "$BASE_URL/api/v1/repositories/$REPOSITORY_ID/traces?commit=$SECOND_COMMIT")"
HANDLER="$(echo "$TRACES" | json 'next((r.get("handler", {}).get("name") for r in d.get("routes", []) if r.get("route") == "/items/{item_id}"), None)')"
ROUTE_COUNT="$(echo "$TRACES" | json 'len(d.get("routes", []))')"
if [ "$HANDLER" = "read_item" ]; then
  pass "5 trace" "routes=$ROUTE_COUNT handler=$HANDLER"
else
  fail "5 trace" "handler=$HANDLER"
fi

DIFF="$(curl -sS "$BASE_URL/api/v1/repositories/$REPOSITORY_ID/diff?base=$FIRST_COMMIT&target=$SECOND_COMMIT")"
DIFF_BASE="$(echo "$DIFF" | json 'd.get("base_commit")')"
FILES_MODIFIED="$(echo "$DIFF" | json 'd.get("summary", {}).get("files_modified")')"
SYMBOLS_ADDED="$(echo "$DIFF" | json 'd.get("summary", {}).get("symbols_added")')"
if [ "$DIFF_BASE" = "$FIRST_COMMIT" ] && [ "${FILES_MODIFIED:-0}" -ge 1 ]; then
  pass "6 diff" "files_modified=$FILES_MODIFIED symbols_added=$SYMBOLS_ADDED"
else
  fail "6 diff" "$DIFF"
fi

echo
echo "Summary: $PASSED/$((PASSED + FAILED)) steps passed"
[ "$FAILED" -eq 0 ] || exit 1
