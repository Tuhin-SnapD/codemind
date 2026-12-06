"""GitHub Check Runs builder and publisher with inline evidence annotations."""

import json
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from codemind.config import get_settings
from codemind.github.app_auth import get_installation_token_for_repository
from codemind.github.client import GitHubClient
from codemind.github.sync import extract_github_full_name
from codemind.models import GitHubCheckRun, PRAnalysis, Repository


def build_check_run_annotations(analysis: PRAnalysis) -> list[dict]:
    """Generate GitHub-compatible inline check annotations capped at 50."""
    annotations: list[dict] = []
    violations = json.loads(analysis.architecture_violations_json or "[]")
    gaps = json.loads(analysis.coverage_gaps_json or "[]")
    symbols = json.loads(analysis.impacted_symbols_json or "[]")
    evidence_ref = (
        f"/api/v1/repositories/{analysis.repository_id}/pr-analyses/{analysis.id}"
    )

    for v in violations:
        level = "failure" if v.get("severity") == "failure" else "warning"
        annotations.append(
            {
                "path": v["source_path"],
                "start_line": max(1, int(v.get("start_line") or 1)),
                "end_line": max(1, int(v.get("end_line") or v.get("start_line") or 1)),
                "annotation_level": level,
                "title": f"Architecture Violation: {v.get('rule_name', 'Rule')}",
                "message": (
                    f"{v.get('description', '')} Target: {v.get('target', '')}. "
                    f"Evidence: {evidence_ref}"
                ),
            }
        )

    for g in gaps:
        annotations.append(
            {
                "path": g["path"],
                "start_line": max(1, int(g.get("start_line") or 1)),
                "end_line": max(1, int(g.get("end_line") or g.get("start_line") or 1)),
                "annotation_level": "warning",
                "title": f"Missing Test Coverage: {g.get('qualified_name', '')}",
                "message": (
                    f"{g.get('reason', 'Uncovered modified symbol')}. "
                    f"Evidence: {evidence_ref}"
                ),
            }
        )

    for s in symbols:
        if s.get("direct_callers", 0) >= 3:
            annotations.append(
                {
                    "path": s["path"],
                    "start_line": max(1, int(s.get("start_line") or 1)),
                    "end_line": max(1, int(s.get("end_line") or s.get("start_line") or 1)),
                    "annotation_level": "notice",
                    "title": f"High Fan-In Hub Modified ({s['direct_callers']} callers)",
                    "message": (
                        f"{s['qualified_name']} has {s['direct_callers']} "
                        f"direct indexed caller(s). Evidence: {evidence_ref}"
                    ),
                }
            )

    return annotations[:50]


def publish_pr_check_run(
    db: Session,
    repo: Repository,
    analysis: PRAnalysis,
    *,
    client: GitHubClient | None = None,
) -> GitHubCheckRun:
    """Persist and optionally publish a commit-pinned GitHub Check Run."""
    violations = json.loads(analysis.architecture_violations_json or "[]")
    gaps = json.loads(analysis.coverage_gaps_json or "[]")
    has_failure_violation = any(v.get("severity") == "failure" for v in violations)

    if has_failure_violation or analysis.risk_score >= 75:
        conclusion = "action_required"
    elif analysis.risk_score >= 50 or gaps:
        conclusion = "neutral"
    else:
        conclusion = "success"

    title = (
        f"Risk {analysis.risk_score}/100 ({analysis.risk_level}) · "
        f"{len(gaps)} coverage gap(s) · {len(violations)} violation(s)"
    )
    annotations = build_check_run_annotations(analysis)
    evidence_url = (
        f"/api/v1/repositories/{repo.id}/pr-analyses/{analysis.id}"
    )

    payload = {
        "name": "CodeMind PR Intelligence",
        "head_sha": analysis.head_commit,
        "status": "completed",
        "conclusion": conclusion,
        "completed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "output": {
            "title": title,
            "summary": f"{analysis.summary_markdown}\n\nEvidence API: `{evidence_url}`",
            "annotations": annotations,
        },
        "actions": [
            {
                "label": "Re-run PR Analysis",
                "description": "Re-evaluate PR impact against latest commit index",
                "identifier": "rerun_analysis",
            }
        ],
    }

    gh_check_id: int | None = None
    published = False
    full_name = extract_github_full_name(repo)
    settings = get_settings()
    if client is None and repo.source_type == "github" and full_name and settings.github_app_id:
        token = get_installation_token_for_repository(db, repo)
        if token:
            client = GitHubClient(token=token)

    if client is not None and full_name:
        created = client.create_check_run(full_name, payload)
        gh_check_id = created.get("id")
        published = gh_check_id is not None

    check_row = GitHubCheckRun(
        repository_id=repo.id,
        pr_analysis_id=analysis.id,
        github_check_run_id=gh_check_id,
        name="CodeMind PR Intelligence",
        head_sha=analysis.head_commit,
        status="completed",
        conclusion=conclusion,
        title=title,
        summary=payload["output"]["summary"],
        annotations_json=json.dumps(annotations),
        details_url=evidence_url,
        published_to_github=published,
        completed_at=datetime.now(UTC),
    )
    db.add(check_row)
    db.commit()
    db.refresh(check_row)
    return check_row
