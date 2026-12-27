#!/usr/bin/env python3
"""Run the CodeMind walkthrough against a local instance and print a pass/fail summary."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_URL = os.getenv("CODEMIND_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT = float(os.getenv("CODEMIND_WALKTHROUGH_TIMEOUT", "120"))

APP_V1 = """from fastapi import FastAPI

app = FastAPI()

ITEMS = {"1": "first item", "2": "second item"}


def lookup(item_id: str) -> str:
    return ITEMS.get(item_id, "missing")


@app.get("/items/{item_id}")
def read_item(item_id: str) -> dict:
    return {"item_id": item_id, "value": lookup(item_id)}
"""

APP_V2 = """from fastapi import FastAPI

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
"""

TESTS_V1 = """from fastapi.testclient import TestClient

from app import app


def test_read_item() -> None:
    client = TestClient(app)
    response = client.get("/items/1")
    assert response.status_code == 200
    assert response.json()["value"] == "first item"
"""


def request(method: str, path: str, params: dict | None = None, body: dict | None = None):
    url = f"{BASE_URL}{path}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


FIXED_DATE = "2026-01-01T00:00:00 +0000"


def git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_DATE=FIXED_DATE, GIT_COMMITTER_DATE=FIXED_DATE)
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def build_fixture() -> tuple[Path, str, str]:
    root = Path(os.getenv("CODEMIND_WALKTHROUGH_DIR", tempfile.gettempdir()))
    root.mkdir(parents=True, exist_ok=True)
    repo = Path(tempfile.mkdtemp(prefix="codemind-walkthrough-", dir=root))
    (repo / "tests").mkdir()
    (repo / "app.py").write_text(APP_V1, encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text(TESTS_V1, encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "walkthrough@example.com")
    git(repo, "config", "user.name", "Walkthrough")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "add item lookup and route")
    first = git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text(APP_V2, encoding="utf-8")
    git(repo, "commit", "-q", "-am", "add describe helper and list route")
    second = git(repo, "rev-parse", "HEAD")
    return repo, first, second


def wait_for_ingestion(ingestion_id: str) -> dict:
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        _, payload = request("GET", f"/api/v1/ingestions/{ingestion_id}")
        if payload.get("state") in {"succeeded", "failed"}:
            return payload
        time.sleep(0.5)
    return {"state": "timed_out"}


class Summary:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    def check(self, step: str, ok: bool, detail: str) -> None:
        if ok:
            self.passed += 1
            print(f"PASS  {step}: {detail}")
        else:
            self.failed += 1
            print(f"FAIL  {step}: {detail}")

    def finish(self) -> int:
        total = self.passed + self.failed
        print(f"\nSummary: {self.passed}/{total} steps passed")
        return 0 if self.failed == 0 else 1


def main() -> int:
    print(f"CodeMind walkthrough against {BASE_URL}")
    repo, first_commit, second_commit = build_fixture()
    summary = Summary()
    try:
        status, created = request(
            "POST",
            "/api/v1/repositories",
            body={
                "name": "walkthrough-items",
                "source_type": "local",
                "source": str(repo),
            },
        )
        repository_id = created.get("id", "")
        summary.check(
            "1 register",
            status == 201 and bool(repository_id),
            f"status={status} id={repository_id}",
        )
        if not repository_id:
            print(json.dumps(created, indent=2))
            return 1

        ingested = {}
        for label, ref in (
            ("2 ingest base", first_commit),
            ("3 ingest head", second_commit),
        ):
            status, queued = request(
                "POST",
                f"/api/v1/repositories/{repository_id}/ingestions",
                body={"ref": ref},
            )
            ingestion = wait_for_ingestion(queued.get("id", ""))
            ingested[ref] = ingestion
            summary.check(
                label,
                status == 202
                and ingestion.get("state") == "succeeded"
                and ingestion.get("commit_hash") == ref,
                f"status={status} state={ingestion.get('state')} "
                f"files_indexed={ingestion.get('files_indexed')} "
                f"symbols_indexed={ingestion.get('symbols_indexed')}",
            )

        status, search = request(
            "GET",
            f"/api/v1/repositories/{repository_id}/search",
            params={"q": "items", "commit": second_commit, "limit": 5},
        )
        results = search.get("results", [])
        first = results[0] if results else {}
        summary.check(
            "4 search",
            status == 200 and bool(results) and first.get("commit_hash") == second_commit,
            f"status={status} results={len(results)} first_path={first.get('path')} "
            f"lines={first.get('start_line')}-{first.get('end_line')} "
            f"channels={search.get('channels')}",
        )

        status, traces = request(
            "GET",
            f"/api/v1/repositories/{repository_id}/traces",
            params={"commit": second_commit},
        )
        routes = traces.get("routes", [])
        route = next((r for r in routes if r.get("route") == "/items/{item_id}"), {})
        handler = route.get("handler", {})
        summary.check(
            "5 trace",
            status == 200 and handler.get("name") == "read_item",
            f"status={status} routes={len(routes)} handler={handler.get('name')} "
            f"tests={[t.get('name') for t in route.get('tests', [])]}",
        )

        status, diff = request(
            "GET",
            f"/api/v1/repositories/{repository_id}/diff",
            params={"base": first_commit, "target": second_commit},
        )
        summary_ = diff.get("summary", {})
        summary.check(
            "6 diff",
            status == 200
            and diff.get("base_commit") == first_commit
            and diff.get("target_commit") == second_commit
            and summary_.get("files_modified", 0) >= 1,
            f"status={status} base={diff.get('base_commit')} target={diff.get('target_commit')} "
            f"files_modified={summary_.get('files_modified')} "
            f"symbols_added={summary_.get('symbols_added')} "
            f"symbols_modified={summary_.get('symbols_modified')}",
        )

        print("\nValues from this run:")
        print(json.dumps({"search": search, "traces": traces, "diff": diff}, indent=2)[:4000])
        return summary.finish()
    finally:
        shutil.rmtree(repo, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
