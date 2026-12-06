"""GitHub App JWT signing and installation access token exchange."""

import threading
import time

import httpx
import jwt
from sqlalchemy.orm import Session

from codemind.config import get_settings
from codemind.models import GitHubInstallation, Repository


class GitHubAuthError(Exception):
    """Raised when GitHub App authentication is misconfigured or rejected."""


_TOKEN_CACHE_LOCK = threading.Lock()
_TOKEN_CACHE: dict[int, tuple[str, float]] = {}


def clear_token_cache() -> None:
    """Clear in-memory GitHub installation tokens."""
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE.clear()


def normalize_pem(raw_pem: str) -> str:
    """Normalize inline or escaped private key PEM text."""
    text = raw_pem.strip()
    if (text.startswith('"') and text.endswith('"')) or (
        text.startswith("'") and text.endswith("'")
    ):
        text = text[1:-1]
    return text.replace("\\n", "\n").strip()


def generate_app_jwt(
    app_id: str | None = None,
    private_key_pem: str | None = None,
    *,
    now: int | None = None,
) -> str:
    """Generate a short-lived RS256 JWT for GitHub App authentication."""
    settings = get_settings()
    resolved_app_id = (app_id if app_id is not None else settings.github_app_id).strip()
    resolved_pem = normalize_pem(
        private_key_pem if private_key_pem is not None else settings.github_private_key_pem
    )
    if not resolved_app_id or not resolved_pem:
        raise GitHubAuthError(
            "GitHub App credentials are not configured "
            "(CODEMIND_GITHUB_APP_ID / CODEMIND_GITHUB_PRIVATE_KEY_PEM)"
        )
    ts = int(now if now is not None else time.time())
    payload = {
        "iat": ts - 60,
        "exp": ts + 540,
        "iss": resolved_app_id,
    }
    try:
        token = jwt.encode(payload, resolved_pem, algorithm="RS256")
    except Exception as exc:
        raise GitHubAuthError(f"Unable to sign GitHub App JWT: {exc}") from exc
    return token if isinstance(token, str) else token.decode("utf-8")


def get_installation_access_token(
    installation_id: int,
    *,
    force_refresh: bool = False,
    http_client: httpx.Client | None = None,
) -> str:
    """Exchange a GitHub App JWT for an ephemeral installation access token."""
    now = time.time()
    if not force_refresh:
        with _TOKEN_CACHE_LOCK:
            cached = _TOKEN_CACHE.get(installation_id)
            if cached and cached[1] - 60 > now:
                return cached[0]

    settings = get_settings()
    app_jwt = generate_app_jwt()
    base_url = settings.github_api_url.rstrip("/")
    url = f"{base_url}/app/installations/{installation_id}/access_tokens"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {app_jwt}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "CodeMind-2.0",
    }

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=settings.github_timeout_seconds)
    try:
        response = client.post(url, headers=headers)
    except httpx.HTTPError as exc:
        raise GitHubAuthError(f"Failed requesting GitHub installation token: {exc}") from exc
    finally:
        if owns_client:
            client.close()

    if response.status_code not in {200, 201}:
        raise GitHubAuthError(
            f"GitHub installation token request failed ({response.status_code}): "
            f"{response.text[:300]}"
        )
    data = response.json()
    token = data.get("token")
    if not token:
        raise GitHubAuthError("GitHub installation token response did not include a token")
    expires_at = now + 3000.0
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE[installation_id] = (token, expires_at)
    return token


def get_installation_token_for_repository(
    db: Session, repo: Repository, *, http_client: httpx.Client | None = None
) -> str | None:
    """Resolve an ephemeral installation token for a repository when App auth is active."""
    if not repo.github_installation_id:
        return None
    installation = db.get(GitHubInstallation, repo.github_installation_id)
    if installation is None or installation.status != "active":
        return None
    settings = get_settings()
    if not settings.github_app_id.strip() or not settings.github_private_key_pem.strip():
        return None
    return get_installation_access_token(
        installation.installation_id, http_client=http_client
    )
