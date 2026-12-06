"""Synchronization services for GitHub App installations, repositories, and webhook events."""

import json
import re
from datetime import UTC, datetime
from urllib.parse import urlparse

from git import Repo as GitRepo
from sqlalchemy import select
from sqlalchemy.orm import Session

from codemind.github.app_auth import get_installation_token_for_repository
from codemind.github.client import GitHubClient
from codemind.models import (
    GitHubBranch,
    GitHubCommit,
    GitHubInstallation,
    GitHubIssue,
    GitHubPullRequest,
    GitHubRelease,
    Ingestion,
    Repository,
    WebhookDelivery,
)

_GITHUB_PATH_RE = re.compile(r"^/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def extract_github_full_name(repo: Repository) -> str | None:
    """Resolve owner/name from repository metadata or GitHub HTTPS source URL."""
    if repo.github_full_name:
        return repo.github_full_name
    if repo.source_type != "github":
        return None
    parsed = urlparse(repo.source)
    match = _GITHUB_PATH_RE.match(parsed.path)
    return match.group(1) if match else None


def _upsert_branch(
    db: Session,
    repository_id: str,
    *,
    name: str,
    head_sha: str,
    is_default: bool = False,
    protected: bool = False,
) -> GitHubBranch:
    row = db.scalar(
        select(GitHubBranch).where(
            GitHubBranch.repository_id == repository_id, GitHubBranch.name == name
        )
    )
    if row is None:
        row = GitHubBranch(
            repository_id=repository_id,
            name=name,
            head_sha=head_sha,
            is_default=is_default,
            protected=protected,
        )
        db.add(row)
    else:
        row.head_sha = head_sha
        row.is_default = is_default or row.is_default
        row.protected = protected
        row.synced_at = _utcnow()
    return row


def _upsert_commit(
    db: Session,
    repository_id: str,
    *,
    sha: str,
    author_name: str | None,
    author_email: str | None,
    message: str,
    committed_at: datetime | None,
) -> GitHubCommit:
    row = db.scalar(
        select(GitHubCommit).where(
            GitHubCommit.repository_id == repository_id, GitHubCommit.sha == sha
        )
    )
    if row is None:
        row = GitHubCommit(
            repository_id=repository_id,
            sha=sha,
            author_name=author_name,
            author_email=author_email,
            message=message,
            committed_at=committed_at,
        )
        db.add(row)
    else:
        row.author_name = author_name or row.author_name
        row.author_email = author_email or row.author_email
        row.message = message or row.message
        row.committed_at = committed_at or row.committed_at
        row.synced_at = _utcnow()
    return row


def _upsert_pull_request(
    db: Session,
    repository_id: str,
    pr_data: dict,
) -> GitHubPullRequest:
    number = int(pr_data["number"])
    merged = bool(pr_data.get("merged") or pr_data.get("merged_at"))
    state = "merged" if merged else str(pr_data.get("state") or "open")
    base = pr_data.get("base") or {}
    head = pr_data.get("head") or {}
    user = pr_data.get("user") or {}

    row = db.scalar(
        select(GitHubPullRequest).where(
            GitHubPullRequest.repository_id == repository_id,
            GitHubPullRequest.number == number,
        )
    )
    if row is None:
        row = GitHubPullRequest(
            repository_id=repository_id,
            number=number,
            github_pr_id=pr_data.get("id"),
            title=str(pr_data.get("title") or f"PR #{number}")[:512],
            body=str(pr_data.get("body") or ""),
            state=state,
            draft=bool(pr_data.get("draft", False)),
            author_login=user.get("login"),
            base_ref=str(base.get("ref") or "main"),
            base_sha=str(base.get("sha") or ""),
            head_ref=str(head.get("ref") or ""),
            head_sha=str(head.get("sha") or ""),
            merge_commit_sha=pr_data.get("merge_commit_sha"),
            html_url=pr_data.get("html_url"),
            changed_files_count=int(pr_data.get("changed_files") or 0),
            additions=int(pr_data.get("additions") or 0),
            deletions=int(pr_data.get("deletions") or 0),
        )
        db.add(row)
    else:
        row.github_pr_id = pr_data.get("id") or row.github_pr_id
        row.title = str(pr_data.get("title") or row.title)[:512]
        row.body = str(pr_data.get("body") if pr_data.get("body") is not None else row.body)
        row.state = state
        row.draft = bool(pr_data.get("draft", row.draft))
        row.author_login = user.get("login") or row.author_login
        row.base_ref = str(base.get("ref") or row.base_ref)
        row.base_sha = str(base.get("sha") or row.base_sha)
        row.head_ref = str(head.get("ref") or row.head_ref)
        row.head_sha = str(head.get("sha") or row.head_sha)
        row.merge_commit_sha = pr_data.get("merge_commit_sha") or row.merge_commit_sha
        row.html_url = pr_data.get("html_url") or row.html_url
        if "changed_files" in pr_data:
            row.changed_files_count = int(pr_data.get("changed_files") or 0)
        if "additions" in pr_data:
            row.additions = int(pr_data.get("additions") or 0)
        if "deletions" in pr_data:
            row.deletions = int(pr_data.get("deletions") or 0)
        row.updated_at = _utcnow()
    return row


def _upsert_issue(db: Session, repository_id: str, issue_data: dict) -> GitHubIssue:
    number = int(issue_data["number"])
    user = issue_data.get("user") or {}
    labels = [
        label.get("name") if isinstance(label, dict) else str(label)
        for label in issue_data.get("labels", [])
    ]
    row = db.scalar(
        select(GitHubIssue).where(
            GitHubIssue.repository_id == repository_id, GitHubIssue.number == number
        )
    )
    if row is None:
        row = GitHubIssue(
            repository_id=repository_id,
            number=number,
            github_issue_id=issue_data.get("id"),
            title=str(issue_data.get("title") or f"Issue #{number}")[:512],
            body=str(issue_data.get("body") or ""),
            state=str(issue_data.get("state") or "open"),
            author_login=user.get("login"),
            labels_json=json.dumps([item for item in labels if item]),
            html_url=issue_data.get("html_url"),
        )
        db.add(row)
    else:
        row.title = str(issue_data.get("title") or row.title)[:512]
        row.body = str(issue_data.get("body") if issue_data.get("body") is not None else row.body)
        row.state = str(issue_data.get("state") or row.state)
        row.author_login = user.get("login") or row.author_login
        row.labels_json = json.dumps([item for item in labels if item])
        row.html_url = issue_data.get("html_url") or row.html_url
        row.updated_at = _utcnow()
    return row


def _upsert_release(db: Session, repository_id: str, release_data: dict) -> GitHubRelease:
    tag_name = str(release_data["tag_name"])
    row = db.scalar(
        select(GitHubRelease).where(
            GitHubRelease.repository_id == repository_id,
            GitHubRelease.tag_name == tag_name,
        )
    )
    if row is None:
        row = GitHubRelease(
            repository_id=repository_id,
            github_release_id=release_data.get("id"),
            tag_name=tag_name,
            name=release_data.get("name"),
            body=str(release_data.get("body") or ""),
            target_commitish=release_data.get("target_commitish"),
            draft=bool(release_data.get("draft", False)),
            prerelease=bool(release_data.get("prerelease", False)),
            published_at=_parse_dt(release_data.get("published_at")),
            html_url=release_data.get("html_url"),
        )
        db.add(row)
    else:
        row.name = release_data.get("name") or row.name
        row.body = str(
            release_data.get("body") if release_data.get("body") is not None else row.body
        )
        row.target_commitish = release_data.get("target_commitish") or row.target_commitish
        row.draft = bool(release_data.get("draft", row.draft))
        row.prerelease = bool(release_data.get("prerelease", row.prerelease))
        row.published_at = _parse_dt(release_data.get("published_at")) or row.published_at
        row.html_url = release_data.get("html_url") or row.html_url
        row.synced_at = _utcnow()
    return row


def _upsert_repo_from_github(
    db: Session,
    installation: GitHubInstallation,
    repo_data: dict,
) -> Repository:
    full_name = str(repo_data["full_name"])
    github_repo_id = repo_data.get("id")
    existing = None
    if github_repo_id is not None:
        existing = db.scalar(
            select(Repository).where(Repository.github_repo_id == int(github_repo_id))
        )
    if existing is None:
        existing = db.scalar(select(Repository).where(Repository.github_full_name == full_name))
    if existing is None:
        html_url = f"https://github.com/{full_name}"
        existing = db.scalar(select(Repository).where(Repository.source == html_url))

    visibility = "private" if repo_data.get("private") else "public"
    default_branch = repo_data.get("default_branch")
    if existing is None:
        existing = Repository(
            organization_id=installation.organization_id,
            name=repo_data.get("name") or full_name.split("/")[-1],
            source=f"https://github.com/{full_name}",
            source_type="github",
            default_branch=default_branch,
            visibility=visibility,
            is_active=True,
            github_installation_id=installation.id,
            github_repo_id=github_repo_id,
            github_full_name=full_name,
        )
        db.add(existing)
        db.flush()
    else:
        existing.github_installation_id = installation.id
        existing.github_repo_id = github_repo_id or existing.github_repo_id
        existing.github_full_name = full_name
        existing.visibility = visibility
        if default_branch:
            existing.default_branch = default_branch
        if installation.organization_id and not existing.organization_id:
            existing.organization_id = installation.organization_id
    return existing


def sync_installation_repositories(
    db: Session,
    installation: GitHubInstallation,
    *,
    client: GitHubClient | None = None,
    repositories_payload: list[dict] | None = None,
) -> dict:
    """Sync GitHub App installation repositories into canonical Repository records."""
    if repositories_payload is None:
        if client is None:
            from codemind.github.app_auth import get_installation_access_token

            token = get_installation_access_token(installation.installation_id)
            client = GitHubClient(token=token)
        repositories_payload = client.list_installation_repositories()

    synced_ids: list[str] = []
    for repo_data in repositories_payload:
        repo = _upsert_repo_from_github(db, installation, repo_data)
        synced_ids.append(repo.id)
    installation.last_synced_at = _utcnow()
    db.commit()
    return {
        "installation_id": installation.installation_id,
        "repositories_synced": len(synced_ids),
        "repository_ids": synced_ids,
    }


def _sync_local_git_repository(db: Session, repo: Repository) -> dict:
    git_repo = GitRepo(repo.source, search_parent_directories=False)
    active_name = None
    try:
        if not git_repo.head.is_detached:
            active_name = git_repo.active_branch.name
    except Exception:
        active_name = None

    branch_count = 0
    for head in git_repo.heads:
        is_default = (
            head.name == repo.default_branch
            or (repo.default_branch is None and head.name == active_name)
        )
        _upsert_branch(
            db,
            repo.id,
            name=head.name,
            head_sha=head.commit.hexsha,
            is_default=is_default,
            protected=False,
        )
        branch_count += 1
    if active_name and not repo.default_branch:
        repo.default_branch = active_name

    commit_count = 0
    for commit in git_repo.iter_commits(max_count=25):
        _upsert_commit(
            db,
            repo.id,
            sha=commit.hexsha,
            author_name=commit.author.name if commit.author else None,
            author_email=commit.author.email if commit.author else None,
            message=(commit.message or "").strip(),
            committed_at=datetime.fromtimestamp(commit.committed_date, tz=UTC),
        )
        commit_count += 1

    db.commit()
    return {
        "repository_id": repo.id,
        "mode": "local_git",
        "branches": branch_count,
        "commits": commit_count,
        "pull_requests": db.query(GitHubPullRequest).filter_by(repository_id=repo.id).count(),
        "issues": db.query(GitHubIssue).filter_by(repository_id=repo.id).count(),
        "releases": db.query(GitHubRelease).filter_by(repository_id=repo.id).count(),
    }


def sync_repository_metadata(
    db: Session,
    repo: Repository,
    *,
    client: GitHubClient | None = None,
) -> dict:
    """Sync branches, commits, pull requests, issues, and releases for a repository."""
    if repo.source_type == "local":
        return _sync_local_git_repository(db, repo)

    full_name = extract_github_full_name(repo)
    if not full_name:
        raise ValueError(f"Repository {repo.id} does not map to a GitHub owner/name")
    repo.github_full_name = full_name

    if client is None:
        token = get_installation_token_for_repository(db, repo)
        client = GitHubClient(token=token)

    repo_meta = client.get_repository(full_name)
    default_branch = repo_meta.get("default_branch") or repo.default_branch
    if default_branch:
        repo.default_branch = default_branch
    if repo_meta.get("id"):
        repo.github_repo_id = int(repo_meta["id"])
    if "private" in repo_meta:
        repo.visibility = "private" if repo_meta["private"] else "public"

    branches = client.list_branches(full_name)
    for b in branches:
        commit_obj = b.get("commit") or {}
        if b.get("name") and commit_obj.get("sha"):
            _upsert_branch(
                db,
                repo.id,
                name=str(b["name"]),
                head_sha=str(commit_obj["sha"]),
                is_default=(b["name"] == default_branch),
                protected=bool(b.get("protected", False)),
            )

    commits = client.list_commits(full_name)
    for c in commits:
        sha = c.get("sha")
        if not sha:
            continue
        commit_inner = c.get("commit") or {}
        author_inner = commit_inner.get("author") or {}
        _upsert_commit(
            db,
            repo.id,
            sha=str(sha),
            author_name=author_inner.get("name"),
            author_email=author_inner.get("email"),
            message=str(commit_inner.get("message") or ""),
            committed_at=_parse_dt(author_inner.get("date")),
        )

    prs = client.list_pull_requests(full_name, state="all")
    for pr in prs:
        _upsert_pull_request(db, repo.id, pr)

    issues = client.list_issues(full_name, state="all")
    for issue in issues:
        _upsert_issue(db, repo.id, issue)

    releases = client.list_releases(full_name)
    for release in releases:
        if release.get("tag_name"):
            _upsert_release(db, repo.id, release)

    db.commit()
    return {
        "repository_id": repo.id,
        "mode": "github_api",
        "branches": len(branches),
        "commits": len(commits),
        "pull_requests": len(prs),
        "issues": len(issues),
        "releases": len(releases),
    }


def _find_repository_for_webhook(db: Session, payload: dict) -> Repository | None:
    repo_payload = payload.get("repository") or {}
    gh_id = repo_payload.get("id")
    full_name = repo_payload.get("full_name")
    repo = None
    if gh_id is not None:
        repo = db.scalar(select(Repository).where(Repository.github_repo_id == int(gh_id)))
    if repo is None and full_name:
        repo = db.scalar(select(Repository).where(Repository.github_full_name == str(full_name)))
    if repo is None and full_name:
        repo = db.scalar(
            select(Repository).where(Repository.source == f"https://github.com/{full_name}")
        )
    if repo is None and full_name:
        short_name = str(full_name).split("/")[-1]
        repo = db.scalar(select(Repository).where(Repository.name == short_name))
    return repo


def _enqueue_ingestion_if_needed(
    db: Session,
    repo: Repository,
    *,
    requested_ref: str,
    commit_hash: str | None = None,
    idempotency_key: str,
) -> str | None:
    if commit_hash:
        existing_success = db.scalar(
            select(Ingestion).where(
                Ingestion.repository_id == repo.id,
                Ingestion.commit_hash == commit_hash,
                Ingestion.state == "succeeded",
            )
        )
        if existing_success is not None:
            return None

    from codemind.worker import enqueue_job

    ingestion = Ingestion(
        repository_id=repo.id,
        requested_ref=requested_ref,
        state="queued",
    )
    db.add(ingestion)
    db.flush()
    job = enqueue_job(
        db,
        job_type="ingest_repository",
        repository_id=repo.id,
        ingestion_id=ingestion.id,
        payload={"requested_ref": requested_ref, "trigger": "github_webhook"},
        idempotency_key=idempotency_key,
    )
    return job.id


def apply_webhook_payload(
    db: Session,
    delivery: WebhookDelivery,
    *,
    enqueue_ingestion: bool = True,
) -> dict:
    """Apply a persisted GitHub webhook delivery idempotently."""
    payload = json.loads(delivery.payload_json)
    event = delivery.event_name
    action = delivery.action

    if event == "ping":
        delivery.status = "processed"
        delivery.processed_at = _utcnow()
        db.commit()
        return {"event": "ping", "zen": payload.get("zen", "")}

    if event == "installation":
        inst_data = payload.get("installation") or {}
        inst_num = inst_data.get("id")
        if inst_num is None:
            delivery.status = "ignored"
            delivery.processed_at = _utcnow()
            db.commit()
            return {"event": "installation", "ignored": True}

        account = inst_data.get("account") or {}
        inst = db.scalar(
            select(GitHubInstallation).where(GitHubInstallation.installation_id == int(inst_num))
        )
        new_status = "active"
        if action in {"deleted", "uninstall"}:
            new_status = "removed"
        elif action == "suspend":
            new_status = "suspended"

        if inst is None:
            inst = GitHubInstallation(
                installation_id=int(inst_num),
                account_login=str(account.get("login") or f"installation-{inst_num}"),
                account_type=str(account.get("type") or "Organization"),
                target_type=str(inst_data.get("target_type") or "Organization"),
                repository_selection=str(inst_data.get("repository_selection") or "all"),
                permissions_json=json.dumps(inst_data.get("permissions") or {}),
                status=new_status,
            )
            db.add(inst)
            db.flush()
        else:
            inst.status = new_status
            inst.repository_selection = str(
                inst_data.get("repository_selection") or inst.repository_selection
            )
            if inst_data.get("permissions"):
                inst.permissions_json = json.dumps(inst_data["permissions"])

        if action in {"created", "unsuspend"} and payload.get("repositories"):
            for repo_data in payload["repositories"]:
                _upsert_repo_from_github(db, inst, repo_data)

        delivery.status = "processed"
        delivery.processed_at = _utcnow()
        db.commit()
        return {
            "event": "installation",
            "installation_id": inst.installation_id,
            "status": inst.status,
        }

    if event == "installation_repositories":
        inst_data = payload.get("installation") or {}
        inst_num = inst_data.get("id")
        inst = (
            db.scalar(
                select(GitHubInstallation).where(
                    GitHubInstallation.installation_id == int(inst_num)
                )
            )
            if inst_num is not None
            else None
        )
        added = 0
        if inst is not None:
            for repo_data in payload.get("repositories_added", []):
                _upsert_repo_from_github(db, inst, repo_data)
                added += 1
            for repo_data in payload.get("repositories_removed", []):
                target = db.scalar(
                    select(Repository).where(
                        Repository.github_full_name == repo_data.get("full_name")
                    )
                )
                if target is not None:
                    target.github_installation_id = None
        delivery.status = "processed"
        delivery.processed_at = _utcnow()
        db.commit()
        return {"event": "installation_repositories", "added": added}

    repo = _find_repository_for_webhook(db, payload)
    if repo is None:
        delivery.status = "ignored"
        delivery.error = "No matching registered repository found"
        delivery.processed_at = _utcnow()
        db.commit()
        return {"event": event, "ignored": True, "reason": delivery.error}

    triggered_job_id: str | None = None

    if event == "push":
        ref = str(payload.get("ref") or "")
        branch_name = ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else ref
        head_sha = str(payload.get("after") or "")
        if branch_name and head_sha and not head_sha.startswith("0000000"):
            _upsert_branch(
                db,
                repo.id,
                name=branch_name,
                head_sha=head_sha,
                is_default=(branch_name == repo.default_branch),
            )
        for commit in payload.get("commits", []):
            sha = commit.get("id")
            if not sha:
                continue
            author = commit.get("author") or {}
            _upsert_commit(
                db,
                repo.id,
                sha=str(sha),
                author_name=author.get("name"),
                author_email=author.get("email"),
                message=str(commit.get("message") or ""),
                committed_at=_parse_dt(commit.get("timestamp")),
            )
        if (
            enqueue_ingestion
            and repo.source_type == "github"
            and head_sha
            and not head_sha.startswith("0000000")
        ):
            triggered_job_id = _enqueue_ingestion_if_needed(
                db,
                repo,
                requested_ref=head_sha,
                commit_hash=head_sha,
                idempotency_key=f"webhook-push:{repo.id}:{head_sha}",
            )

    elif event == "pull_request":
        pr_data = payload.get("pull_request") or {}
        if pr_data.get("number") is not None:
            pr_row = _upsert_pull_request(db, repo.id, pr_data)
            if (
                enqueue_ingestion
                and repo.source_type == "github"
                and action in {"opened", "reopened", "synchronize"}
                and pr_row.head_sha
            ):
                triggered_job_id = _enqueue_ingestion_if_needed(
                    db,
                    repo,
                    requested_ref=pr_row.head_sha,
                    commit_hash=pr_row.head_sha,
                    idempotency_key=f"webhook-pr:{repo.id}:{pr_row.number}:{pr_row.head_sha}",
                )

    elif event == "issues":
        issue_data = payload.get("issue") or {}
        if issue_data.get("number") is not None:
            _upsert_issue(db, repo.id, issue_data)

    elif event == "release":
        release_data = payload.get("release") or {}
        if release_data.get("tag_name"):
            _upsert_release(db, repo.id, release_data)

    elif event == "check_run" and action in {"rerequested", "requested_action"}:
        check_data = payload.get("check_run") or {}
        head_sha = str(check_data.get("head_sha") or "")
        prs = check_data.get("pull_requests") or []
        pr_number = prs[0].get("number") if prs and isinstance(prs[0], dict) else None
        if head_sha or pr_number is not None:
            from codemind.worker import enqueue_job

            pr_job = enqueue_job(
                db,
                job_type="pr_analyze",
                repository_id=repo.id,
                payload={
                    "repository_id": repo.id,
                    "pr_number": pr_number,
                    "head_commit": head_sha or None,
                    "publish_check": True,
                    "requested_action": (payload.get("requested_action") or {}).get(
                        "identifier"
                    ),
                },
            )
            triggered_job_id = triggered_job_id or pr_job.id

    elif event == "workflow_run":
        wf_run = payload.get("workflow_run") or {}
        if wf_run:
            from codemind.cicd_intel.workflows import upsert_ci_workflow_run

            upsert_ci_workflow_run(db, repo.id, wf_run)

    delivery.status = "processed"
    delivery.processed_at = _utcnow()
    db.commit()
    return {
        "event": event,
        "action": action,
        "repository_id": repo.id,
        "triggered_ingestion_job_id": triggered_job_id,
    }
