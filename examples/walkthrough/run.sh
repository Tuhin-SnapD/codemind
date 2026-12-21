#!/bin/bash

# CodeMind End-to-End Walkthrough
# This script runs a complete workflow and verifies responses

set -e

BASE_URL="${CODEMIND_URL:-http://127.0.0.1:8000}"
PASSED=0
FAILED=0

echo "CodeMind End-to-End Walkthrough"
echo "================================"
echo "Base URL: $BASE_URL"
echo ""

# Step 1: Register repository
echo "Step 1: Registering repository..."
RESPONSE=$(curl -s -X POST "$BASE_URL/api/v1/repositories" \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "walkthrough-test-repo",
    "source_type": "github",
    "source": "https://github.com/Tuhin-SnapD/codemind"
  }')

if echo "$RESPONSE" | grep -q '"id"'; then
    REPO_ID=$(echo "$RESPONSE" | grep -o '"id":"[^"]*"' | cut -d'"' -f4)
    echo "✓ Step 1: Repository registered (ID: $REPO_ID)"
    ((PASSED++))
else
    echo "✗ Step 1: Failed to register repository"
    echo "Response: $RESPONSE"
    ((FAILED++))
    exit 1
fi

# Step 2: Ingest commit
echo ""
echo "Step 2: Ingesting commit..."
RESPONSE=$(curl -s -X POST "$BASE_URL/api/v1/repositories/$REPO_ID/ingest" \
  -H 'Content-Type: application/json' \
  -d '{"commit_sha": "main"}')

if echo "$RESPONSE" | grep -q '"status":"completed"'; then
    COMMIT_SHA=$(echo "$RESPONSE" | grep -o '"commit_sha":"[^"]*"' | cut -d'"' -f4)
    echo "✓ Step 2: Commit ingested (SHA: $COMMIT_SHA)"
    ((PASSED++))
else
    echo "✗ Step 2: Failed to ingest commit"
    echo "Response: $RESPONSE"
    ((FAILED++))
fi

# Step 3: Search for symbols
echo ""
echo "Step 3: Searching for symbols..."
RESPONSE=$(curl -s -X POST "$BASE_URL/api/v1/repositories/$REPO_ID/search" \
  -H 'Content-Type: application/json' \
  -d '{
    "query": "def main",
    "search_type": "symbol",
    "limit": 10
  }')

if echo "$RESPONSE" | grep -q '"results"'; then
    echo "✓ Step 3: Search completed successfully"
    ((PASSED++))
else
    echo "✗ Step 3: Search failed"
    echo "Response: $RESPONSE"
    ((FAILED++))
fi

# Step 4: Trace route
echo ""
echo "Step 4: Tracing route..."
RESPONSE=$(curl -s -X POST "$BASE_URL/api/v1/repositories/$REPO_ID/trace" \
  -H 'Content-Type: application/json' \
  -d "{
    \"route\": \"/api/v1/health\",
    \"commit_sha\": \"$COMMIT_SHA\"
  }")

if echo "$RESPONSE" | grep -q '"route"'; then
    echo "✓ Step 4: Route traced successfully"
    ((PASSED++))
else
    echo "✗ Step 4: Route trace failed"
    echo "Response: $RESPONSE"
    ((FAILED++))
fi

# Step 5: Diff commits (using main vs a specific commit)
echo ""
echo "Step 5: Computing diff..."
RESPONSE=$(curl -s -X POST "$BASE_URL/api/v1/repositories/$REPO_ID/diff" \
  -H 'Content-Type: application/json' \
  -d "{
    \"base_commit\": \"$COMMIT_SHA\",
    \"head_commit\": \"$COMMIT_SHA\"
  }")

if echo "$RESPONSE" | grep -q '"base_commit"'; then
    echo "✓ Step 5: Diff computed successfully"
    ((PASSED++))
else
    echo "✗ Step 5: Diff computation failed"
    echo "Response: $RESPONSE"
    ((FAILED++))
fi

# Summary
echo ""
echo "================================"
echo "Summary: $PASSED/$((PASSED + FAILED)) steps passed"

if [ $FAILED -eq 0 ]; then
    echo "✓ All evidence verification checks passed"
    exit 0
else
    echo "✗ $FAILED step(s) failed"
    exit 1
fi
