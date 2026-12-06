"""Bounded GitHub REST API client."""

import httpx

from codemind.config import get_settings


class GitHubApiError(Exception):
    """Raised when GitHub REST API calls fail or return unexpected status codes."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class GitHubClient:
    """Minimal, bounded GitHub REST v3 client backed by httpx."""

    def __init__(
        self,
        *,
        token: str | None = None,
        base_url: str | None = None,
        timeout: int | None = None,
        http_client: httpx.Client | None = None,
    ):
        settings = get_settings()
        self.token = token
        self.base_url = (base_url or settings.github_api_url).rstrip("/")
        self.timeout = timeout or settings.github_timeout_seconds
        self._external_client = http_client

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "CodeMind-2.0",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ) -> dict | list:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        owns = self._external_client is None
        client = self._external_client or httpx.Client(timeout=self.timeout)
        try:
            response = client.request(
                method, url, headers=self._headers(), params=params, json=json_body
            )
        except httpx.HTTPError as exc:
            raise GitHubApiError(f"GitHub HTTP error for {path}: {exc}") from exc
        finally:
            if owns:
                client.close()

        if response.status_code >= 400:
            raise GitHubApiError(
                f"GitHub API {method} {path} returned {response.status_code}: "
                f"{response.text[:300]}",
                status_code=response.status_code,
            )
        if not response.content:
            return {}
        return response.json()

    def list_installation_repositories(self, *, per_page: int = 50) -> list[dict]:
        data = self._request("GET", "/installation/repositories", params={"per_page": per_page})
        if isinstance(data, dict):
            return list(data.get("repositories", []))
        return []

    def get_repository(self, full_name: str) -> dict:
        data = self._request("GET", f"/repos/{full_name}")
        return data if isinstance(data, dict) else {}

    def list_branches(self, full_name: str, *, per_page: int = 50) -> list[dict]:
        data = self._request(
            "GET", f"/repos/{full_name}/branches", params={"per_page": per_page}
        )
        return list(data) if isinstance(data, list) else []

    def list_commits(
        self, full_name: str, *, sha: str | None = None, per_page: int = 30
    ) -> list[dict]:
        params: dict[str, object] = {"per_page": per_page}
        if sha:
            params["sha"] = sha
        data = self._request("GET", f"/repos/{full_name}/commits", params=params)
        return list(data) if isinstance(data, list) else []

    def list_pull_requests(
        self, full_name: str, *, state: str = "all", per_page: int = 30
    ) -> list[dict]:
        data = self._request(
            "GET",
            f"/repos/{full_name}/pulls",
            params={"state": state, "sort": "updated", "direction": "desc", "per_page": per_page},
        )
        return list(data) if isinstance(data, list) else []

    def get_pull_request_files(
        self, full_name: str, number: int, *, per_page: int = 100
    ) -> list[dict]:
        data = self._request(
            "GET",
            f"/repos/{full_name}/pulls/{number}/files",
            params={"per_page": per_page},
        )
        return list(data) if isinstance(data, list) else []

    def list_issues(
        self, full_name: str, *, state: str = "all", per_page: int = 30
    ) -> list[dict]:
        data = self._request(
            "GET",
            f"/repos/{full_name}/issues",
            params={"state": state, "sort": "updated", "direction": "desc", "per_page": per_page},
        )
        if not isinstance(data, list):
            return []
        return [item for item in data if "pull_request" not in item]

    def list_releases(self, full_name: str, *, per_page: int = 20) -> list[dict]:
        data = self._request(
            "GET", f"/repos/{full_name}/releases", params={"per_page": per_page}
        )
        return list(data) if isinstance(data, list) else []

    def create_check_run(self, full_name: str, payload: dict) -> dict:
        data = self._request("POST", f"/repos/{full_name}/check-runs", json_body=payload)
        return data if isinstance(data, dict) else {}

    def update_check_run(self, full_name: str, check_run_id: int, payload: dict) -> dict:
        data = self._request(
            "PATCH", f"/repos/{full_name}/check-runs/{check_run_id}", json_body=payload
        )
        return data if isinstance(data, dict) else {}

    def list_workflow_runs(self, full_name: str, *, per_page: int = 20) -> list[dict]:
        data = self._request(
            "GET", f"/repos/{full_name}/actions/runs", params={"per_page": per_page}
        )
        if isinstance(data, dict):
            return list(data.get("workflow_runs", []))
        return []

    def list_workflow_run_jobs(
        self, full_name: str, run_id: int, *, per_page: int = 30
    ) -> list[dict]:
        data = self._request(
            "GET",
            f"/repos/{full_name}/actions/runs/{run_id}/jobs",
            params={"per_page": per_page},
        )
        if isinstance(data, dict):
            return list(data.get("jobs", []))
        return []
