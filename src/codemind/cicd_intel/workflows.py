"""GitHub Actions workflow YAML parsing, run sync, failure correlation, and flaky detection."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from git import Repo as GitRepo
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from codemind.github.app_auth import get_installation_token_for_repository
from codemind.github.client import GitHubClient
from codemind.github.sync import extract_github_full_name
from codemind.investigation.tools import tool_find_related_tests
from codemind.models import (
    CIWorkflowDefinition,
    CIWorkflowRun,
    Ingestion,
    Repository,
    SourceFile,
    Symbol,
)

_TEST_CMD_RE = re.compile(
    r"\b(pytest|python\s+-m\s+pytest|npm\s+test|pnpm\s+test|vitest|jest|go\s+test|mvn\s+test|ruff\s+check)\b",
    re.IGNORECASE,
)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_workflow_yaml(path: str, content: str) -> dict[str, Any] | None:
    """Safely parse a GitHub Actions workflow YAML file without executing expressions."""
    try:
        doc = yaml.safe_load(content)
    except yaml.YAMLError:
        return None
    if not isinstance(doc, dict):
        return None

    # PyYAML (YAML 1.1) parses bare `on:` as boolean True key
    raw_on = doc.get("on") if "on" in doc else doc.get(True)
    if isinstance(raw_on, dict):
        triggers = [str(k) for k in raw_on.keys()]
    elif isinstance(raw_on, list):
        triggers = [str(x) for x in raw_on]
    elif isinstance(raw_on, str):
        triggers = [raw_on]
    else:
        triggers = []

    jobs_out: list[dict[str, Any]] = []
    raw_jobs = doc.get("jobs") or {}
    if isinstance(raw_jobs, dict):
        for job_id, job_cfg in raw_jobs.items():
            if not isinstance(job_cfg, dict):
                continue
            steps = job_cfg.get("steps") or []
            test_commands: list[str] = []
            for st in steps:
                if not isinstance(st, dict):
                    continue
                run_cmd = str(st.get("run") or "")
                for line in run_cmd.splitlines():
                    if _TEST_CMD_RE.search(line):
                        test_commands.append(line.strip()[:200])
            jobs_out.append(
                {
                    "job_id": str(job_id),
                    "name": str(job_cfg.get("name") or job_id),
                    "runs_on": str(job_cfg.get("runs-on") or "ubuntu-latest"),
                    "steps_count": len(steps) if isinstance(steps, list) else 0,
                    "test_commands": test_commands[:10],
                }
            )

    return {
        "path": path.replace("\\", "/"),
        "name": str(doc.get("name") or Path(path).stem),
        "triggers": triggers,
        "jobs": jobs_out,
    }


class WorkflowCollectionError(Exception):
    """Raised when workflow definitions cannot be collected from a repository."""


def collect_workflows_from_repo(
    repo: Repository,
    *,
    commit_hash: str | None = None,
    explicit_workflows: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Collect and parse `.github/workflows/*.yml` files from repository tree or overrides."""
    raw_files: dict[str, str] = {}
    if explicit_workflows:
        raw_files.update(explicit_workflows)
    elif repo.source_type == "local" and Path(repo.source).is_dir():
        try:
            git_repo = GitRepo(repo.source, search_parent_directories=False)
            commit = git_repo.commit(commit_hash or "HEAD")
            for blob in commit.tree.traverse():
                if getattr(blob, "type", "") != "blob":
                    continue
                bpath = str(blob.path).replace("\\", "/")
                if bpath.startswith(".github/workflows/") and (
                    bpath.endswith(".yml") or bpath.endswith(".yaml")
                ):
                    raw_files[bpath] = blob.data_stream.read().decode("utf-8", errors="replace")
        except Exception as exc:
            target = commit_hash or "HEAD"
            raise WorkflowCollectionError(
                f"Failed to collect workflows from {repo.source} at {target}: {exc}"
            ) from exc

    parsed: list[dict[str, Any]] = []
    for wf_path, content in sorted(raw_files.items()):
        item = parse_workflow_yaml(wf_path, content)
        if item:
            parsed.append(item)
    return parsed


def upsert_ci_workflow_run(
    db: Session,
    repository_id: str,
    run_data: dict[str, Any],
    *,
    failed_jobs: list[dict[str, Any]] | None = None,
) -> CIWorkflowRun:
    """Upsert a GitHub Actions workflow run record."""
    gh_run_id = run_data.get("id") or run_data.get("github_run_id")
    existing = (
        db.scalar(
            select(CIWorkflowRun).where(
                CIWorkflowRun.repository_id == repository_id,
                CIWorkflowRun.github_run_id == int(gh_run_id),
            )
        )
        if gh_run_id is not None
        else None
    )
    wf_name = str(run_data.get("name") or run_data.get("workflow_name") or "CI")
    wf_path = run_data.get("path") or run_data.get("workflow_path")
    head_branch = run_data.get("head_branch")
    head_sha = run_data.get("head_sha")
    status = str(run_data.get("status") or "completed")
    conclusion = run_data.get("conclusion")
    jobs_payload = (
        failed_jobs if failed_jobs is not None else list(run_data.get("failed_jobs") or [])
    )

    if existing is None:
        existing = CIWorkflowRun(
            repository_id=repository_id,
            github_run_id=int(gh_run_id) if gh_run_id is not None else None,
            workflow_name=wf_name[:255],
            workflow_path=str(wf_path)[:512] if wf_path else None,
            head_branch=str(head_branch)[:255] if head_branch else None,
            head_sha=str(head_sha)[:64] if head_sha else None,
            status=status,
            conclusion=str(conclusion) if conclusion else None,
            failed_jobs_json=json.dumps(jobs_payload),
            html_url=run_data.get("html_url"),
            run_started_at=_parse_dt(run_data.get("run_started_at")),
            completed_at=_parse_dt(run_data.get("updated_at") or run_data.get("completed_at")),
        )
        db.add(existing)
    else:
        existing.status = status
        existing.conclusion = str(conclusion) if conclusion else existing.conclusion
        if jobs_payload:
            existing.failed_jobs_json = json.dumps(jobs_payload)
        existing.completed_at = (
            _parse_dt(run_data.get("updated_at") or run_data.get("completed_at"))
            or existing.completed_at
        )
    return existing


def sync_repository_cicd(
    db: Session,
    repo: Repository,
    ingestion: Ingestion,
    *,
    explicit_workflows: dict[str, str] | None = None,
    explicit_runs: list[dict[str, Any]] | None = None,
    client: GitHubClient | None = None,
) -> dict[str, Any]:
    """Sync workflow YAML definitions and Actions run history/failures."""
    workflows_error: str | None = None
    try:
        parsed_wfs = collect_workflows_from_repo(
            repo, commit_hash=ingestion.commit_hash, explicit_workflows=explicit_workflows
        )
    except WorkflowCollectionError as exc:
        parsed_wfs = []
        workflows_error = str(exc)
    db.execute(
        delete(CIWorkflowDefinition).where(
            CIWorkflowDefinition.repository_id == repo.id,
            CIWorkflowDefinition.ingestion_id == ingestion.id,
        )
    )
    for wf in parsed_wfs:
        db.add(
            CIWorkflowDefinition(
                repository_id=repo.id,
                ingestion_id=ingestion.id,
                path=wf["path"],
                name=wf["name"],
                triggers_json=json.dumps(wf["triggers"]),
                jobs_json=json.dumps(wf["jobs"]),
            )
        )

    runs_synced = 0
    if explicit_runs:
        for run in explicit_runs:
            upsert_ci_workflow_run(db, repo.id, run)
            runs_synced += 1
    elif repo.source_type == "github":
        full_name = extract_github_full_name(repo)
        if full_name:
            if client is None:
                token = get_installation_token_for_repository(db, repo)
                client = GitHubClient(token=token)
            try:
                runs = client.list_workflow_runs(full_name)
                for run in runs:
                    failed_jobs: list[dict[str, Any]] = []
                    if run.get("conclusion") == "failure" and run.get("id"):
                        jobs = client.list_workflow_run_jobs(full_name, int(run["id"]))
                        for j in jobs:
                            if j.get("conclusion") == "failure":
                                failed_steps = [
                                    s.get("name", "")
                                    for s in (j.get("steps") or [])
                                    if s.get("conclusion") == "failure"
                                ]
                                failed_jobs.append(
                                    {
                                        "job_name": j.get("name", "job"),
                                        "failed_steps": failed_steps,
                                    }
                                )
                    upsert_ci_workflow_run(db, repo.id, run, failed_jobs=failed_jobs)
                    runs_synced += 1
            except Exception:
                pass

    db.commit()
    return {
        "workflows_synced": len(parsed_wfs),
        "runs_synced": runs_synced,
        "workflows_error": workflows_error,
    }


def _changed_files_for_commit(repo: Repository, sha: str | None) -> list[str]:
    if not sha or repo.source_type != "local" or not Path(repo.source).is_dir():
        return []
    try:
        git_repo = GitRepo(repo.source, search_parent_directories=False)
        commit = git_repo.commit(sha)
        return sorted(str(p).replace("\\", "/") for p in commit.stats.files.keys())
    except Exception:
        return []


def analyze_cicd_intelligence(
    db: Session,
    repo: Repository,
    ingestion: Ingestion,
) -> dict[str, Any]:
    """Correlate failed runs with changed files, spot flaky suites, and recommend tests."""
    workflows = list(
        db.scalars(
            select(CIWorkflowDefinition).where(
                CIWorkflowDefinition.repository_id == repo.id,
                CIWorkflowDefinition.ingestion_id == ingestion.id,
            )
        )
    )
    workflows_error: str | None = None
    if not workflows:
        # Auto-discover from commit tree if not yet cached
        try:
            discovered_wfs = collect_workflows_from_repo(repo, commit_hash=ingestion.commit_hash)
        except WorkflowCollectionError as exc:
            discovered_wfs = []
            workflows_error = str(exc)
        for wf in discovered_wfs:
            row = CIWorkflowDefinition(
                repository_id=repo.id,
                ingestion_id=ingestion.id,
                path=wf["path"],
                name=wf["name"],
                triggers_json=json.dumps(wf["triggers"]),
                jobs_json=json.dumps(wf["jobs"]),
            )
            db.add(row)
            workflows.append(row)
        if workflows:
            db.commit()

    runs = list(
        db.scalars(
            select(CIWorkflowRun)
            .where(CIWorkflowRun.repository_id == repo.id)
            .order_by(CIWorkflowRun.created_at.desc())
            .limit(40)
        )
    )

    # 1. Correlate failures with recent commit file changes & indexed symbols
    file_symbols: dict[str, list[str]] = {}
    for sym, sf in db.execute(
        select(Symbol, SourceFile)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(SourceFile.ingestion_id == ingestion.id, Symbol.kind != "module")
    ).all():
        file_symbols.setdefault(sf.path, []).append(sym.qualified_name)

    failure_correlations: list[dict[str, Any]] = []
    changed_paths_union: list[str] = []
    for run in runs:
        if run.conclusion != "failure":
            continue
        changed_files = _changed_files_for_commit(repo, run.head_sha)
        changed_paths_union.extend(changed_files)
        failed_jobs = json.loads(run.failed_jobs_json or "[]")
        suspected_symbols: list[str] = []
        for path in changed_files[:6]:
            suspected_symbols.extend(file_symbols.get(path, [])[:4])
        failure_correlations.append(
            {
                "run_id": run.id,
                "workflow_name": run.workflow_name,
                "head_sha": run.head_sha,
                "head_branch": run.head_branch,
                "failed_jobs": failed_jobs,
                "changed_files": changed_files[:15],
                "suspected_symbols": suspected_symbols[:12],
                "reason": (
                    f"{len(changed_files)} changed file(s) at commit "
                    f"{(run.head_sha or '')[:7]} coincide with failed job(s)"
                    if changed_files
                    else "Failed workflow run recorded (diff unavailable for commit)"
                ),
            }
        )

    # 2. Detect potentially flaky workflows/tests (pass & fail on identical SHA, or >1 flip)
    by_wf_sha: dict[tuple[str, str], list[str]] = {}
    by_wf_seq: dict[str, list[str]] = {}
    for run in sorted(runs, key=lambda r: r.created_at or datetime.now(UTC)):
        conc = run.conclusion or ""
        if conc not in {"success", "failure"}:
            continue
        by_wf_seq.setdefault(run.workflow_name, []).append(conc)
        if run.head_sha:
            by_wf_sha.setdefault((run.workflow_name, run.head_sha), []).append(conc)

    flaky_candidates: list[dict[str, Any]] = []
    seen_flaky: set[str] = set()
    for (wf_name, sha), outcomes in by_wf_sha.items():
        if "success" in outcomes and "failure" in outcomes and wf_name not in seen_flaky:
            seen_flaky.add(wf_name)
            flaky_candidates.append(
                {
                    "workflow_name": wf_name,
                    "head_sha": sha,
                    "failure_count": outcomes.count("failure"),
                    "success_count": outcomes.count("success"),
                    "reason": (
                        f"Both passed and failed on identical commit {sha[:7]} "
                        "(nondeterministic / flaky candidate)"
                    ),
                }
            )
    for wf_name, seq in by_wf_seq.items():
        if wf_name in seen_flaky or len(seq) < 3:
            continue
        flips = sum(1 for a, b in zip(seq, seq[1:], strict=False) if a != b)
        if flips >= 2:
            seen_flaky.add(wf_name)
            flaky_candidates.append(
                {
                    "workflow_name": wf_name,
                    "head_sha": None,
                    "failure_count": seq.count("failure"),
                    "success_count": seq.count("success"),
                    "reason": f"Alternated status {flips} time(s) across last {len(seq)} runs",
                }
            )

    # 3. Targeted test recommendations grounded in changed paths + workflow commands
    if not changed_paths_union:
        changed_paths_union = _changed_files_for_commit(repo, ingestion.commit_hash)
    candidate_sym_ids = [
        sym.id
        for sym, sf in db.execute(
            select(Symbol, SourceFile)
            .join(SourceFile, Symbol.file_id == SourceFile.id)
            .where(
                SourceFile.ingestion_id == ingestion.id,
                SourceFile.path.in_(list(set(changed_paths_union))),
            )
        ).all()
    ]
    related_tests = tool_find_related_tests(
        db, ingestion, candidate_sym_ids[:15], list(set(changed_paths_union))
    )
    targeted_commands: list[str] = []
    test_paths = sorted({t["path"] for t in related_tests if t.get("path")})
    if test_paths:
        targeted_commands.append(f"pytest {' '.join(test_paths[:6])}")
    for wf in workflows:
        for job in json.loads(wf.jobs_json or "[]"):
            for cmd in job.get("test_commands", []):
                if cmd not in targeted_commands:
                    targeted_commands.append(cmd)

    return {
        "repository_id": repo.id,
        "commit_hash": ingestion.commit_hash or "",
        "workflows": [
            {
                "id": w.id,
                "path": w.path,
                "name": w.name,
                "triggers": json.loads(w.triggers_json or "[]"),
                "jobs": json.loads(w.jobs_json or "[]"),
            }
            for w in workflows
        ],
        "runs": [
            {
                "id": r.id,
                "github_run_id": r.github_run_id,
                "workflow_name": r.workflow_name,
                "workflow_path": r.workflow_path,
                "head_branch": r.head_branch,
                "head_sha": r.head_sha,
                "status": r.status,
                "conclusion": r.conclusion,
                "failed_jobs": json.loads(r.failed_jobs_json or "[]"),
                "created_at": r.created_at,
            }
            for r in runs
        ],
        "failure_correlations": failure_correlations,
        "flaky_candidates": flaky_candidates,
        "targeted_tests": related_tests,
        "targeted_commands": targeted_commands[:10],
        "workflows_error": workflows_error,
    }
