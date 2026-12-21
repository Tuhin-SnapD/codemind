#!/usr/bin/env python3
"""
CodeMind End-to-End Walkthrough

This script runs a complete workflow and verifies responses.
"""

import os
import sys
import requests
import uuid
from typing import Dict, Any, Tuple

BASE_URL = os.getenv("CODEMIND_URL", "http://127.0.0.1:8000")


def print_step(step_num: int, description: str) -> None:
    """Print step header."""
    print(f"\nStep {step_num}: {description}")


def print_success(message: str) -> None:
    """Print success message."""
    print(f"✓ {message}")


def print_error(message: str) -> None:
    """Print error message."""
    print(f"✗ {message}")


def register_repository() -> Tuple[bool, str]:
    """Step 1: Register a repository."""
    print_step(1, "Registering repository...")
    
    response = requests.post(
        f"{BASE_URL}/api/v1/repositories",
        json={
            "name": "walkthrough-test-repo",
            "source_type": "github",
            "source": "https://github.com/Tuhin-SnapD/codemind"
        }
    )
    
    if response.status_code == 200:
        data = response.json()
        repo_id = data.get("id")
        if repo_id:
            print_success(f"Repository registered (ID: {repo_id})")
            return True, repo_id
    
    print_error("Failed to register repository")
    print(f"Response: {response.text}")
    return False, ""


def ingest_commit(repo_id: str) -> Tuple[bool, str]:
    """Step 2: Ingest a commit."""
    print_step(2, "Ingesting commit...")
    
    response = requests.post(
        f"{BASE_URL}/api/v1/repositories/{repo_id}/ingest",
        json={"commit_sha": "main"}
    )
    
    if response.status_code == 200:
        data = response.json()
        if data.get("status") == "completed":
            commit_sha = data.get("commit_sha")
            if commit_sha:
                print_success(f"Commit ingested (SHA: {commit_sha})")
                return True, commit_sha
    
    print_error("Failed to ingest commit")
    print(f"Response: {response.text}")
    return False, ""


def search_symbols(repo_id: str) -> bool:
    """Step 3: Search for symbols."""
    print_step(3, "Searching for symbols...")
    
    response = requests.post(
        f"{BASE_URL}/api/v1/repositories/{repo_id}/search",
        json={
            "query": "def main",
            "search_type": "symbol",
            "limit": 10
        }
    )
    
    if response.status_code == 200:
        data = response.json()
        if "results" in data:
            print_success("Search completed successfully")
            return True
    
    print_error("Search failed")
    print(f"Response: {response.text}")
    return False


def trace_route(repo_id: str, commit_sha: str) -> bool:
    """Step 4: Trace a route."""
    print_step(4, "Tracing route...")
    
    response = requests.post(
        f"{BASE_URL}/api/v1/repositories/{repo_id}/trace",
        json={
            "route": "/api/v1/health",
            "commit_sha": commit_sha
        }
    )
    
    if response.status_code == 200:
        data = response.json()
        if "route" in data:
            print_success("Route traced successfully")
            return True
    
    print_error("Route trace failed")
    print(f"Response: {response.text}")
    return False


def diff_commits(repo_id: str, commit_sha: str) -> bool:
    """Step 5: Diff commits."""
    print_step(5, "Computing diff...")
    
    response = requests.post(
        f"{BASE_URL}/api/v1/repositories/{repo_id}/diff",
        json={
            "base_commit": commit_sha,
            "head_commit": commit_sha
        }
    )
    
    if response.status_code == 200:
        data = response.json()
        if "base_commit" in data:
            print_success("Diff computed successfully")
            return True
    
    print_error("Diff computation failed")
    print(f"Response: {response.text}")
    return False


def main() -> int:
    """Run the complete walkthrough."""
    print("CodeMind End-to-End Walkthrough")
    print("=" * 40)
    print(f"Base URL: {BASE_URL}")
    
    passed = 0
    failed = 0
    
    # Step 1: Register repository
    success, repo_id = register_repository()
    if success:
        passed += 1
    else:
        failed += 1
        print("\nCannot continue without repository ID")
        return 1
    
    # Step 2: Ingest commit
    success, commit_sha = ingest_commit(repo_id)
    if success:
        passed += 1
    else:
        failed += 1
    
    # Step 3: Search symbols
    if search_symbols(repo_id):
        passed += 1
    else:
        failed += 1
    
    # Step 4: Trace route
    if trace_route(repo_id, commit_sha):
        passed += 1
    else:
        failed += 1
    
    # Step 5: Diff commits
    if diff_commits(repo_id, commit_sha):
        passed += 1
    else:
        failed += 1
    
    # Summary
    print("\n" + "=" * 40)
    total = passed + failed
    print(f"Summary: {passed}/{total} steps passed")
    
    if failed == 0:
        print("✓ All evidence verification checks passed")
        return 0
    else:
        print(f"✗ {failed} step(s) failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
