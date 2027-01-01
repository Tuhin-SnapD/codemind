"""The GitHub client, tested against real recorded responses with no network.

The cassette in ``tests/cassettes/github_public_repo.json`` was recorded from
live api.github.com calls made through ``GitHubClient``. Replaying it exercises
the client's request building and the shape of the payloads it parses without a
token, without network access and without touching GitHub's rate limit.
"""

from pathlib import Path

import pytest

from codemind.github.client import GitHubClient

understudy = pytest.importorskip("understudy", reason="install understudy to run cassette tests")

CASSETTE = Path(__file__).parent / "cassettes" / "github_public_repo.json"


def test_client_parses_recorded_github_payloads():
    assert CASSETTE.is_file(), f"missing cassette: {CASSETTE}"
    with understudy.Recorder(CASSETTE, mode="replay") as recorder:
        client = GitHubClient(token=None, base_url="https://api.github.com")
        client._request = recorder.tool(client._request, name="github.request")

        repository = client.get_repository("Tuhin-SnapD/codemind")
        branches = client.list_branches("Tuhin-SnapD/codemind", per_page=5)
        commits = client.list_commits("Tuhin-SnapD/codemind", per_page=3)
        issues = client.list_issues("Tuhin-SnapD/codemind", state="open", per_page=3)
        pull_requests = client.list_pull_requests("Tuhin-SnapD/codemind", state="all", per_page=3)

    assert repository["full_name"] == "Tuhin-SnapD/codemind"
    assert isinstance(repository["stargazers_count"], int)
    assert branches and len(branches) <= 5 and {"name", "commit"} <= set(branches[0])
    assert len(commits) == 3 and all(len(item["sha"]) == 40 for item in commits)
    assert isinstance(issues, list)
    assert len(pull_requests) <= 3 and all("number" in item for item in pull_requests)
    assert recorder.cassette.verify().ok


def test_replay_fails_when_the_call_changes():
    with understudy.Recorder(CASSETTE, mode="replay") as recorder:
        client = GitHubClient(token=None, base_url="https://api.github.com")
        client._request = recorder.tool(client._request, name="github.request")
        with pytest.raises(understudy.CassetteMismatch):
            client.get_repository("Tuhin-SnapD/riftlog")
