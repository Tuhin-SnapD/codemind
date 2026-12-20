import json
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from uuid import uuid4

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session, aliased

from codemind.cicd_intel.workflows import analyze_cicd_intelligence, sync_repository_cicd
from codemind.codeintel.analytics import analyze_codebase_xray, diff_ingestions
from codemind.codeintel.resolver import extract_route_traces, resolve_cross_file_relationships
from codemind.config import get_settings
from codemind.db import Base, get_db, get_engine
from codemind.db import SessionLocal as SessionLocal  # noqa: F401 (used by tests)
from codemind.eng_intel.analyzer import analyze_engineering_intelligence, sync_codeowners
from codemind.github.sync import extract_github_full_name, sync_repository_metadata
from codemind.github.webhooks import (
    WebhookVerificationError,
    compute_webhook_signature,
    ingest_webhook_event,
)
from codemind.ingestion import IngestionError
from codemind.investigation.agent import run_investigation_agent
from codemind.models import (
    ArchitectureRule,
    AuditEvent,
    BackgroundJob,
    CodeOwnershipRule,
    DependencyManifestItem,
    DependencyVulnerability,
    EngineeringSnapshot,
    GitHubBranch,
    GitHubCheckRun,
    GitHubCommit,
    GitHubInstallation,
    GitHubIssue,
    GitHubPullRequest,
    GitHubRelease,
    IndexOutbox,
    Ingestion,
    Investigation,
    Organization,
    OrganizationMembership,
    PatchProposal,
    PatchRun,
    PRAnalysis,
    Relationship,
    Repository,
    RepositoryPermission,
    SourceFile,
    Symbol,
    WebhookDelivery,
)
from codemind.pr_intel.analyzer import analyze_pull_request_impact
from codemind.pr_intel.checks import publish_pr_check_run
from codemind.retrieval import (
    graph_edges_for_frontier,
    search_opensearch,
    search_qdrant,
)
from codemind.schemas import (
    AIInvestigationCreate,
    AIInvestigationRead,
    ArchitectureRuleCreate,
    ArchitectureRuleRead,
    AuditEventRead,
    BackgroundJobRead,
    CallerRead,
    CICDIntelligenceRead,
    CICDSyncRequest,
    CodeOwnershipRuleRead,
    CodeOwnersUpdate,
    DependencyItemRead,
    DependencyVulnerabilityRead,
    EngineeringAnalyzeRequest,
    EngineeringSnapshotRead,
    GitHubBranchRead,
    GitHubCheckRunRead,
    GitHubCommitRead,
    GitHubInstallationCreate,
    GitHubInstallationRead,
    GitHubIssueRead,
    GitHubOverviewRead,
    GitHubPullRequestRead,
    GitHubReleaseRead,
    IndexOutboxRead,
    IngestionCreate,
    IngestionRead,
    InvestigationCitationRead,
    InvestigationCreate,
    OrganizationCreate,
    OrganizationRead,
    PatchProposalCreate,
    PatchProposalRead,
    PatchRunCreate,
    PatchRunRead,
    PRAnalysisCreate,
    PRAnalysisRead,
    RelationshipRead,
    RepositoryCreate,
    RepositoryPermissionRead,
    RepositoryPermissionSet,
    RepositoryRead,
    SecurityOverviewRead,
    SecurityScanRequest,
    SymbolRead,
    UserRead,
    WebhookDeliveryRead,
    WebhookSimulatorRequest,
)
from codemind.security import (
    AuthContext,
    get_auth_context,
    record_audit_event,
    require_org_role,
    require_repository_role,
    visible_repositories_statement,
)
from codemind.security_intel.dependencies import scan_repository_security
from codemind.worker import enqueue_job, process_ingestion_outbox, process_job_by_id


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=get_engine())
    yield


app = FastAPI(
    title="CodeMind API",
    version="0.1.0",
    description="Commit-aware repository ingestion and Python symbol intelligence.",
    lifespan=lifespan,
    telemetry={"logs": False},
)

_WEB_DIR = Path(__file__).with_name("web")
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
logger = logging.getLogger(__name__)
app.mount("/static", StaticFiles(directory=str(_WEB_DIR)), name="static")


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home():
    return (_WEB_DIR / "index.html").read_text(encoding="utf-8")


@app.get("/api/v1/health/live", tags=["health"])
def live():
    return {"status": "alive"}


@app.get("/api/v1/health/ready", tags=["health"])
def ready(db: Session = Depends(get_db)):
    try:
        db.execute(select(1))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ready", "database": "connected"}


@app.get("/api/v1/me", tags=["platform"])
def get_me(auth: AuthContext = Depends(get_auth_context)):
    return {
        "user": UserRead.model_validate(auth.user).model_dump(),
        "organization_roles": auth.org_roles,
        "auth_mode": get_settings().auth_mode,
        "dev_bypass": auth.is_dev_bypass,
    }


@app.get("/api/v1/organizations", response_model=list[OrganizationRead], tags=["platform"])
def list_organizations(
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    org_ids = list(auth.org_roles.keys())
    if not org_ids:
        return []
    return list(
        db.scalars(
            select(Organization).where(Organization.id.in_(org_ids)).order_by(Organization.name)
        )
    )


@app.post(
    "/api/v1/organizations", response_model=OrganizationRead, status_code=201, tags=["platform"]
)
def create_organization(
    body: OrganizationCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    if db.scalar(select(Organization).where(Organization.slug == body.slug)) is not None:
        raise HTTPException(status_code=409, detail="Organization slug already exists")
    org = Organization(slug=body.slug, name=body.name)
    db.add(org)
    db.flush()
    db.add(OrganizationMembership(organization_id=org.id, user_id=auth.user.id, role="admin"))
    record_audit_event(
        db,
        action="organization.create",
        resource_type="organization",
        resource_id=org.id,
        auth=auth,
        organization_id=org.id,
        metadata={"slug": org.slug},
    )
    db.commit()
    db.refresh(org)
    return org


@app.post(
    "/api/v1/repositories", response_model=RepositoryRead, status_code=201, tags=["repositories"]
)
def create_repository(
    body: RepositoryCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    org_id = body.organization_id
    if org_id is not None:
        require_org_role(db, auth, org_id, min_role="contributor")
    elif auth.org_roles:
        org_id = next(iter(auth.org_roles.keys()))

    if body.source_type == "github":
        from codemind.ingestion import _validate_source

        candidate = Repository(name=body.name, source=body.source, source_type=body.source_type)
        try:
            _validate_source(candidate)
        except (IngestionError, OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    visibility = body.visibility or ("public" if body.source_type == "github" else "local")
    repository = Repository(
        organization_id=org_id,
        name=body.name,
        source=body.source,
        source_type=body.source_type,
        default_branch=body.default_branch,
        visibility=visibility,
    )
    db.add(repository)
    db.flush()
    db.add(
        RepositoryPermission(
            repository_id=repository.id,
            principal_type="user",
            principal_id=auth.user.id,
            role="admin",
        )
    )
    record_audit_event(
        db,
        action="repository.create",
        resource_type="repository",
        resource_id=repository.id,
        auth=auth,
        organization_id=org_id,
        repository_id=repository.id,
        metadata={"name": repository.name, "source_type": repository.source_type},
    )
    db.commit()
    db.refresh(repository)
    return repository


@app.get("/api/v1/repositories", response_model=list[RepositoryRead], tags=["repositories"])
def list_repositories(
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    return list(db.scalars(visible_repositories_statement(auth)))


@app.get(
    "/api/v1/repositories/{repository_id}/permissions",
    response_model=list[RepositoryPermissionRead],
    tags=["platform"],
)
def list_repository_permissions(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    require_repository_role(db, auth, repository_id, min_role="viewer")
    return list(
        db.scalars(
            select(RepositoryPermission).where(RepositoryPermission.repository_id == repository_id)
        )
    )


@app.put(
    "/api/v1/repositories/{repository_id}/permissions",
    response_model=RepositoryPermissionRead,
    tags=["platform"],
)
def set_repository_permission(
    repository_id: str,
    body: RepositoryPermissionSet,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    repo = require_repository_role(db, auth, repository_id, min_role="admin")
    existing = db.scalar(
        select(RepositoryPermission).where(
            RepositoryPermission.repository_id == repository_id,
            RepositoryPermission.principal_type == body.principal_type,
            RepositoryPermission.principal_id == body.principal_id,
        )
    )
    if existing is None:
        existing = RepositoryPermission(
            repository_id=repository_id,
            principal_type=body.principal_type,
            principal_id=body.principal_id,
            role=body.role,
        )
        db.add(existing)
    else:
        existing.role = body.role
    record_audit_event(
        db,
        action="repository.permission.set",
        resource_type="repository_permission",
        resource_id=repository_id,
        auth=auth,
        organization_id=repo.organization_id,
        repository_id=repository_id,
        metadata=body.model_dump(),
    )
    db.commit()
    db.refresh(existing)
    return existing


@app.delete("/api/v1/repositories/{repository_id}", tags=["repositories"])
def delete_repository(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    repository = require_repository_role(db, auth, repository_id, min_role="admin")
    org_id = repository.organization_id
    ingestion_ids = select(Ingestion.id).where(Ingestion.repository_id == repository_id)
    db.execute(delete(Relationship).where(Relationship.ingestion_id.in_(ingestion_ids)))
    record_audit_event(
        db,
        action="repository.delete",
        resource_type="repository",
        resource_id=repository_id,
        auth=auth,
        organization_id=org_id,
        repository_id=repository_id,
        metadata={"name": repository.name},
    )
    db.delete(repository)
    db.commit()
    return {"deleted": True, "id": repository_id}


@app.post(
    "/api/v1/repositories/{repository_id}/ingestions",
    response_model=IngestionRead,
    status_code=202,
    tags=["ingestions"],
)
def start_ingestion(
    repository_id: str,
    body: IngestionCreate,
    background_tasks: BackgroundTasks,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    repository = require_repository_role(db, auth, repository_id, min_role="contributor")
    if idempotency_key:
        existing_job = db.scalar(
            select(BackgroundJob).where(
                BackgroundJob.idempotency_key == f"ingest:{repository_id}:{idempotency_key}"
            )
        )
        if existing_job and existing_job.ingestion_id:
            existing_ing = db.get(Ingestion, existing_job.ingestion_id)
            if existing_ing is not None:
                return existing_ing

    job = Ingestion(repository_id=repository_id, requested_ref=body.ref, state="queued")
    db.add(job)
    db.commit()
    db.refresh(job)

    scoped_key = f"ingest:{repository_id}:{idempotency_key}" if idempotency_key else None
    durable = enqueue_job(
        db,
        job_type="ingest_repository",
        payload={"repository_id": repository_id, "ingestion_id": job.id, "ref": body.ref},
        repository_id=repository_id,
        ingestion_id=job.id,
        idempotency_key=scoped_key,
    )
    record_audit_event(
        db,
        action="ingestion.enqueue",
        resource_type="ingestion",
        resource_id=job.id,
        auth=auth,
        organization_id=repository.organization_id,
        repository_id=repository_id,
        metadata={"ref": body.ref, "job_id": durable.id},
    )
    db.commit()
    if get_settings().worker_inline_fallback:
        background_tasks.add_task(process_job_by_id, durable.id)
    return job


@app.get("/api/v1/ingestions/{ingestion_id}", response_model=IngestionRead, tags=["ingestions"])
def get_ingestion(
    ingestion_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    job = db.get(Ingestion, ingestion_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Ingestion not found")
    require_repository_role(db, auth, job.repository_id, min_role="viewer")
    return job


@app.get("/api/v1/jobs", response_model=list[BackgroundJobRead], tags=["platform"])
def list_jobs(
    repository_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    visible_ids = [r.id for r in db.scalars(visible_repositories_statement(auth))]
    statement = select(BackgroundJob).order_by(BackgroundJob.created_at.desc()).limit(limit)
    if repository_id:
        require_repository_role(db, auth, repository_id, min_role="viewer")
        statement = statement.where(BackgroundJob.repository_id == repository_id)
    else:
        statement = statement.where(
            or_(
                BackgroundJob.repository_id.in_(visible_ids) if visible_ids else False,
                BackgroundJob.repository_id.is_(None),
            )
        )
    return list(db.scalars(statement))


@app.post("/api/v1/jobs/{job_id}/retry", response_model=BackgroundJobRead, tags=["platform"])
def retry_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    job = db.get(BackgroundJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.repository_id:
        require_repository_role(db, auth, job.repository_id, min_role="contributor")
    job.state = "queued"
    job.error = None
    job.attempts = 0
    job.locked_by = None
    job.locked_at = None
    job.completed_at = None
    record_audit_event(
        db,
        action="job.retry",
        resource_type="background_job",
        resource_id=job.id,
        auth=auth,
        repository_id=job.repository_id,
    )
    db.commit()
    db.refresh(job)
    if get_settings().worker_inline_fallback:
        background_tasks.add_task(process_job_by_id, job.id)
    return job


@app.get("/api/v1/outbox", response_model=list[IndexOutboxRead], tags=["platform"])
def list_outbox(
    repository_id: str | None = Query(default=None),
    limit: int = Query(default=60, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    visible_ids = [r.id for r in db.scalars(visible_repositories_statement(auth))]
    if repository_id:
        require_repository_role(db, auth, repository_id, min_role="viewer")
        target_repo_ids = [repository_id]
    else:
        target_repo_ids = visible_ids
    if not target_repo_ids:
        return []
    return list(
        db.scalars(
            select(IndexOutbox)
            .join(Ingestion, IndexOutbox.ingestion_id == Ingestion.id)
            .where(Ingestion.repository_id.in_(target_repo_ids))
            .order_by(IndexOutbox.created_at.desc())
            .limit(limit)
        )
    )


@app.get("/api/v1/audit-events", response_model=list[AuditEventRead], tags=["platform"])
def list_audit_events(
    repository_id: str | None = Query(default=None),
    limit: int = Query(default=60, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    visible_ids = [r.id for r in db.scalars(visible_repositories_statement(auth))]
    org_ids = list(auth.org_roles.keys())
    statement = select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(limit)
    if repository_id:
        require_repository_role(db, auth, repository_id, min_role="viewer")
        statement = statement.where(AuditEvent.repository_id == repository_id)
    else:
        filters = [AuditEvent.actor_id == auth.user.issuer_subject]
        if visible_ids:
            filters.append(AuditEvent.repository_id.in_(visible_ids))
        if org_ids:
            filters.append(AuditEvent.organization_id.in_(org_ids))
        statement = statement.where(or_(*filters))
    return list(db.scalars(statement))


@app.post("/api/v1/repositories/{repository_id}/reindex", tags=["retrieval"])
def reindex_repository(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Idempotently backfill configured derived indexes for successful commits."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    ingestions = list(
        db.scalars(
            select(Ingestion)
            .where(Ingestion.repository_id == repository_id, Ingestion.state == "succeeded")
            .order_by(Ingestion.completed_at.desc())
        )
    )
    results = []
    for item in ingestions:
        resolved = resolve_cross_file_relationships(db, item)
        db.commit()
        results.append(
            {
                "commit_hash": item.commit_hash,
                "cross_file_resolved": resolved,
                **process_ingestion_outbox(db, item),
            }
        )
    record_audit_event(
        db,
        action="repository.reindex",
        resource_type="repository",
        resource_id=repository_id,
        auth=auth,
        organization_id=repo.organization_id,
        repository_id=repository_id,
        metadata={"indexed_commits": len(ingestions)},
    )
    db.commit()
    return {"indexed_commits": len(ingestions), "results": results}


def _resolve_successful_ingestion(
    db: Session, repository_id: str, commit: str | None = None
) -> Ingestion:
    statement = select(Ingestion).where(
        Ingestion.repository_id == repository_id,
        Ingestion.state == "succeeded",
        Ingestion.commit_hash.is_not(None),
    )
    if commit:
        statement = statement.where(Ingestion.commit_hash.startswith(commit))
    else:
        statement = statement.order_by(Ingestion.completed_at.desc(), Ingestion.created_at.desc())
    ingestions = list(db.scalars(statement.limit(2)))
    if not ingestions:
        raise HTTPException(status_code=409, detail="Repository has no successful indexed commit")
    if commit and len(ingestions) > 1:
        raise HTTPException(status_code=422, detail="Commit prefix is ambiguous")
    return ingestions[0]


@app.get(
    "/api/v1/repositories/{repository_id}/ingestions",
    response_model=list[IngestionRead],
    tags=["ingestions"],
)
def list_repository_ingestions(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    require_repository_role(db, auth, repository_id, min_role="viewer")
    return list(
        db.scalars(
            select(Ingestion)
            .where(Ingestion.repository_id == repository_id)
            .order_by(Ingestion.completed_at.desc(), Ingestion.created_at.desc())
        )
    )


@app.get("/api/v1/repositories/{repository_id}/diff", tags=["graph"])
def get_commit_diff(
    repository_id: str,
    base: str | None = Query(default=None, min_length=7, max_length=64),
    target: str | None = Query(default=None, min_length=7, max_length=64),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Compare symbols, caller counts, and call edges between two indexed commits."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    if base and target:
        base_ing = _resolve_successful_ingestion(db, repository_id, base)
        target_ing = _resolve_successful_ingestion(db, repository_id, target)
    else:
        succeeded = list(
            db.scalars(
                select(Ingestion)
                .where(
                    Ingestion.repository_id == repository_id,
                    Ingestion.state == "succeeded",
                    Ingestion.commit_hash.is_not(None),
                )
                .order_by(Ingestion.completed_at.desc(), Ingestion.created_at.desc())
                .limit(2)
            )
        )
        if not succeeded:
            raise HTTPException(
                status_code=409, detail="Repository has no successful indexed commit"
            )
        target_ing = (
            _resolve_successful_ingestion(db, repository_id, target) if target else succeeded[0]
        )
        if base:
            base_ing = _resolve_successful_ingestion(db, repository_id, base)
        elif len(succeeded) < 2:
            raise HTTPException(
                status_code=409, detail="Index at least two commits to compare changes"
            )
        else:
            base_ing = succeeded[1]
    return {"repository_id": repository_id, **diff_ingestions(db, base_ing, target_ing)}


@app.get("/api/v1/repositories/{repository_id}/xray", tags=["graph"])
def get_codebase_xray(
    repository_id: str,
    commit: str | None = Query(default=None, min_length=7, max_length=64),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Return language DNA, fan-in/fan-out hotspots, orphan radar, and unresolved density."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    ingestion = _resolve_successful_ingestion(db, repository_id, commit)
    return {"repository_id": repository_id, **analyze_codebase_xray(db, ingestion)}


@app.get("/api/v1/repositories/{repository_id}/traces", tags=["graph"])
def get_route_traces(
    repository_id: str,
    commit: str | None = Query(default=None, min_length=7, max_length=64),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Return Route -> Handler -> Callees -> Tests traces for an indexed commit."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    ingestion = _resolve_successful_ingestion(db, repository_id, commit)
    traces = extract_route_traces(db, ingestion)
    return {
        "repository_id": repository_id,
        "commit_hash": ingestion.commit_hash,
        "routes": traces,
    }


@app.get(
    "/api/v1/repositories/{repository_id}/symbols",
    response_model=list[SymbolRead],
    tags=["symbols"],
)
def search_symbols(
    repository_id: str,
    q: str | None = Query(default=None, max_length=512),
    kind: str | None = Query(default=None, max_length=32),
    commit: str | None = Query(default=None, min_length=7, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    require_repository_role(db, auth, repository_id, min_role="viewer")
    statement = (
        select(Symbol, SourceFile, Ingestion)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .join(Ingestion, SourceFile.ingestion_id == Ingestion.id)
        .where(Ingestion.repository_id == repository_id, Ingestion.state == "succeeded")
    )
    if q:
        statement = statement.where(Symbol.qualified_name.ilike(f"%{q}%"))
    if kind:
        statement = statement.where(Symbol.kind == kind)
    if commit:
        statement = statement.where(Ingestion.commit_hash.startswith(commit))
    rows = db.execute(statement.order_by(SourceFile.path, Symbol.start_line).limit(limit)).all()
    return [
        SymbolRead(
            repository_id=repository_id,
            id=symbol.id,
            name=symbol.name,
            qualified_name=symbol.qualified_name,
            kind=symbol.kind,
            language=symbol.language,
            path=source_file.path,
            commit_hash=ingestion.commit_hash,
            start_line=symbol.start_line,
            end_line=symbol.end_line,
            source=symbol.source,
        )
        for symbol, source_file, ingestion in rows
    ]


@app.get("/api/v1/repositories/{repository_id}/search", tags=["retrieval"])
def search_code(
    repository_id: str,
    q: str = Query(min_length=2, max_length=512),
    commit: str | None = Query(default=None, min_length=7, max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Search indexed source and symbols, returning commit-pinned source evidence."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    return _search_code_internal(repository_id, q=q, commit=commit, limit=limit, db=db)


def _search_code_internal(
    repository_id: str,
    *,
    q: str,
    commit: str | None,
    limit: int,
    db: Session,
) -> dict:

    if commit:
        revisions = list(
            db.scalars(
                select(Ingestion)
                .where(
                    Ingestion.repository_id == repository_id,
                    Ingestion.state == "succeeded",
                    Ingestion.commit_hash.startswith(commit),
                )
                .limit(2)
            )
        )
        if not revisions:
            raise HTTPException(status_code=404, detail="No indexed commit matches this prefix")
        if len(revisions) > 1:
            raise HTTPException(status_code=422, detail="Commit prefix is ambiguous")
        effective_commit = revisions[0].commit_hash
    else:
        latest_revision = db.scalar(
            select(Ingestion)
            .where(Ingestion.repository_id == repository_id, Ingestion.state == "succeeded")
            .order_by(Ingestion.completed_at.desc())
            .limit(1)
        )
        effective_commit = latest_revision.commit_hash if latest_revision else None
    settings = get_settings()
    channel_status = {
        "database_lexical": "available",
        "symbol_name": "available",
        "opensearch_bm25": "not_queried" if settings.opensearch_url else "disabled",
        "qdrant_dense": "not_queried" if settings.qdrant_url else "disabled",
    }
    if settings.qdrant_url and not settings.ollama_url:
        channel_status["qdrant_dense"] = "waiting_for_ollama"

    empty_result = {
        "repository_id": repository_id,
        "query": q,
        "commit_hash": effective_commit,
        "channels": channel_status,
        "results": [],
    }
    query_terms = list(dict.fromkeys(token.lower() for token in _TOKEN_RE.findall(q)))
    if not effective_commit or not query_terms:
        return empty_result

    base = (
        select(SourceFile, Ingestion)
        .join(Ingestion, SourceFile.ingestion_id == Ingestion.id)
        .where(
            Ingestion.repository_id == repository_id,
            Ingestion.state == "succeeded",
            Ingestion.commit_hash == effective_commit,
        )
    )
    file_rows = db.execute(base).all()
    if not file_rows:
        return empty_result

    # Build separate lexical-file and symbol-name rankings, then fuse their ranks.
    # This keeps search useful on SQLite and Postgres without external services.
    lexical = []
    for source_file, ingestion in file_rows:
        content = source_file.content.lower()
        path = source_file.path.lower()
        score = sum(content.count(term) + 2 * path.count(term) for term in query_terms)
        if score:
            lines = source_file.content.splitlines()
            matching = [
                index
                for index, line in enumerate(lines)
                if any(term in line.lower() for term in query_terms)
            ]
            if matching:
                start = max(0, matching[0] - 2)
                end = min(len(lines), matching[0] + 4)
                excerpt = "\n".join(lines[start:end])
                lexical.append((score, source_file, ingestion, start + 1, end, excerpt))
    lexical.sort(key=lambda item: (-item[0], item[1].path))

    symbol_statement = (
        select(Symbol, SourceFile, Ingestion)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .join(Ingestion, SourceFile.ingestion_id == Ingestion.id)
        .where(
            Ingestion.repository_id == repository_id,
            Ingestion.state == "succeeded",
            Ingestion.commit_hash == effective_commit,
        )
    )
    symbol_rows = db.execute(symbol_statement).all()
    symbols = []
    for symbol, source_file, ingestion in symbol_rows:
        name = f"{symbol.name} {symbol.qualified_name}".lower()
        score = sum(
            3 * name.count(term) + symbol.source.lower().count(term) for term in query_terms
        )
        if score:
            symbols.append((score, symbol, source_file, ingestion))
    symbols.sort(key=lambda item: (-item[0], item[2].path, item[1].start_line))

    fused: dict[tuple[str, str], dict] = {}
    for rank, (_, source_file, ingestion, start, end, excerpt) in enumerate(lexical[:200], 1):
        key = (source_file.id, "file")
        fused[key] = {
            "score": 1 / (60 + rank),
            "kind": "file",
            "path": source_file.path,
            "commit_hash": ingestion.commit_hash,
            "start_line": start,
            "end_line": end,
            "source": excerpt,
            "channels": ["database_lexical"],
        }
    for rank, (_, symbol, source_file, ingestion) in enumerate(symbols[:200], 1):
        key = (symbol.id, "symbol")
        result = fused.setdefault(
            key,
            {
                "score": 0,
                "kind": "symbol",
                "symbol_id": symbol.id,
                "name": symbol.qualified_name,
                "symbol_name": symbol.name,
                "symbol_kind": symbol.kind,
                "path": source_file.path,
                "commit_hash": ingestion.commit_hash,
                "start_line": symbol.start_line,
                "end_line": symbol.end_line,
                "source": symbol.source,
                "channels": [],
            },
        )
        result["score"] += 1 / (60 + rank)
        result["channels"].append("symbol_name")

    def merge_symbol_hits(documents, channel):
        for rank, document in enumerate(documents, 1):
            symbol_id = document.get("symbol_id") or document.get("id")
            required = ("path", "commit_hash", "start_line", "end_line", "source")
            if not symbol_id or any(document.get(field) is None for field in required):
                continue
            result = fused.setdefault(
                (symbol_id, "symbol"),
                {
                    "score": 0,
                    "kind": "symbol",
                    "symbol_id": symbol_id,
                    "name": document.get("qualified_name") or document.get("name") or "symbol",
                    "symbol_name": document.get("name"),
                    "path": document["path"],
                    "commit_hash": document["commit_hash"],
                    "start_line": document["start_line"],
                    "end_line": document["end_line"],
                    "source": document["source"],
                    "channels": [],
                },
            )
            result["score"] += 1 / (60 + rank)
            if channel not in result["channels"]:
                result["channels"].append(channel)

    if settings.opensearch_url:
        try:
            open_hits = search_opensearch(repository_id, effective_commit, q, limit)
            channel_status["opensearch_bm25"] = "available" if open_hits else "ready_no_matches"
            merge_symbol_hits(open_hits, "opensearch_bm25")
        except RuntimeError:
            channel_status["opensearch_bm25"] = "unavailable"
            logger.info("OpenSearch retrieval is unavailable")

    if settings.qdrant_url and settings.ollama_url:
        try:
            vector_hits = search_qdrant(repository_id, effective_commit, q, limit)
            channel_status["qdrant_dense"] = "available" if vector_hits else "ready_no_matches"
            merge_symbol_hits(vector_hits, "qdrant_dense")
        except RuntimeError:
            channel_status["qdrant_dense"] = "unavailable"
            logger.info("Dense retrieval is unavailable")

    results = sorted(fused.values(), key=lambda item: (-item["score"], item["path"]))[:limit]
    return {
        "repository_id": repository_id,
        "query": q,
        "commit_hash": effective_commit,
        "channels": channel_status,
        "results": results,
    }


@app.post("/api/v1/repositories/{repository_id}/investigations", tags=["investigations"])
def investigate_repository(
    repository_id: str,
    body: InvestigationCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Run a bounded, commit-pinned evidence investigation without model-generated claims."""
    repository = require_repository_role(db, auth, repository_id, min_role="viewer")

    ingestion_statement = select(Ingestion).where(
        Ingestion.repository_id == repository_id,
        Ingestion.state == "succeeded",
        Ingestion.commit_hash.is_not(None),
    )
    if body.commit:
        ingestion_statement = ingestion_statement.where(
            Ingestion.commit_hash.startswith(body.commit)
        )
    else:
        ingestion_statement = ingestion_statement.order_by(
            Ingestion.completed_at.desc(), Ingestion.created_at.desc()
        )
    ingestions = list(db.scalars(ingestion_statement.limit(2)))
    if not ingestions:
        raise HTTPException(status_code=409, detail="Repository has no successful indexed commit")
    if body.commit and len(ingestions) > 1:
        raise HTTPException(status_code=422, detail="Commit prefix is ambiguous")

    ingestion = ingestions[0]
    hits = _search_code_internal(
        repository_id,
        q=body.question,
        commit=ingestion.commit_hash,
        limit=body.max_evidence,
        db=db,
    )["results"]
    question_lower = body.question.lower()
    if body.intent == "auto":
        caller_terms = ("caller", "calls", "calling", "used by", "who uses")
        if any(word in question_lower for word in caller_terms):
            intent = "callers"
        elif any(
            word in question_lower for word in ("impact", "change", "modify", "break", "affect")
        ):
            intent = "impact"
        elif any(
            word in question_lower for word in ("define", "definition", "where is", "what is")
        ):
            intent = "definition"
        else:
            intent = "search"
    else:
        intent = body.intent

    citations = []
    limitations = [
        "This deterministic investigation does not generate or paraphrase a model answer.",
        "Relationship coverage is limited to the indexed parser and resolver evidence "
        "for this commit.",
    ]
    query_terms = [token.lower() for token in _TOKEN_RE.findall(body.question)]
    symbol_hits = [hit for hit in hits if hit.get("symbol_id")]

    def symbol_match_score(hit):
        symbol_name = hit.get("symbol_name", "").lower()
        qualified_name = hit.get("name", "").lower()
        searchable_name = f"{symbol_name} {qualified_name}"
        exact = sum(term in {symbol_name, qualified_name} for term in query_terms)
        overlap = sum(term in searchable_name for term in query_terms)
        is_non_module = hit.get("symbol_kind") != "module"
        return exact, overlap, is_non_module, hit.get("score", 0)

    target = None
    for term in reversed(query_terms):
        if len(term) < 3:
            continue
        exact_symbol = db.execute(
            select(Symbol, SourceFile)
            .join(SourceFile, Symbol.file_id == SourceFile.id)
            .where(
                SourceFile.ingestion_id == ingestion.id,
                or_(
                    func.lower(Symbol.name) == term,
                    func.lower(Symbol.qualified_name) == term,
                ),
            )
            .order_by(Symbol.start_line)
            .limit(1)
        ).first()
        if exact_symbol:
            symbol, source_file = exact_symbol
            target = {
                "kind": "symbol",
                "symbol_id": symbol.id,
                "name": symbol.qualified_name,
                "symbol_name": symbol.name,
                "symbol_kind": symbol.kind,
                "path": source_file.path,
                "commit_hash": ingestion.commit_hash,
                "start_line": symbol.start_line,
                "end_line": symbol.end_line,
                "source": symbol.source,
                "score": 1.0,
            }
            break

    matched_symbols = [hit for hit in symbol_hits if symbol_match_score(hit)[:2] != (0, 0)]
    if target is None and matched_symbols:
        target = max(matched_symbols, key=symbol_match_score)
    if target is None and intent == "definition" and symbol_hits:
        target = symbol_hits[0]
    if target and not any(hit.get("symbol_id") == target["symbol_id"] for hit in hits):
        hits.insert(0, target)
    if intent in {"callers", "impact"} and target:
        caller_rows = _get_callers_internal(repository_id, target["symbol_id"], limit=100, db=db)
        for caller in caller_rows[: body.max_evidence]:
            if caller.commit_hash != ingestion.commit_hash:
                continue
            citations.append(
                {
                    "title": caller.qualified_name,
                    "path": caller.path,
                    "commit_hash": caller.commit_hash,
                    "start_line": caller.call_start_line,
                    "end_line": caller.call_end_line,
                    "source": caller.evidence,
                    "confidence": caller.confidence,
                    "kind": "CALLS",
                }
            )
        if intent == "impact":
            answer = (
                f"Found {len(citations)} indexed direct caller(s) of {target['name']} in "
                f"commit {ingestion.commit_hash[:12]}. These are potential first-hop impact "
                "candidates, not a complete change-impact analysis."
            )
            limitations.append("Dynamic dispatch and cross-file unresolved calls may be missing.")
        else:
            answer = (
                f"Found {len(citations)} indexed direct caller(s) of {target['name']} in "
                f"commit {ingestion.commit_hash[:12]}."
            )
    elif intent in {"callers", "impact"}:
        limitations.append(
            "No target symbol could be resolved from the question; returned ranked "
            "source evidence instead."
        )
        for hit in hits:
            if not hit.get("path") or hit.get("commit_hash") != ingestion.commit_hash:
                continue
            citations.append(
                {
                    "title": hit.get("name") or hit["path"],
                    "path": hit["path"],
                    "commit_hash": hit["commit_hash"],
                    "start_line": hit["start_line"],
                    "end_line": hit["end_line"],
                    "source": hit["source"],
                    "confidence": "retrieval_match",
                    "kind": hit["kind"],
                }
            )
        answer = (
            f"I couldn't resolve a target symbol for this {intent} question in commit "
            f"{ingestion.commit_hash[:12]}."
        )
    else:
        for hit in hits:
            if not hit.get("path") or not hit.get("commit_hash") or not hit.get("start_line"):
                continue
            citations.append(
                {
                    "title": hit.get("name") or hit["path"],
                    "path": hit["path"],
                    "commit_hash": hit["commit_hash"],
                    "start_line": hit["start_line"],
                    "end_line": hit["end_line"],
                    "source": hit["source"],
                    "confidence": "retrieval_match",
                    "kind": hit["kind"],
                }
            )
        if not citations:
            answer = (
                f"I couldn't find supporting indexed source for this question in commit "
                f"{ingestion.commit_hash[:12]}."
            )
        elif intent == "definition" and target:
            answer = (
                f"The strongest indexed definition match is {target['name']} at "
                f"{target['path']}:{target['start_line']}–{target['end_line']} in "
                f"commit {ingestion.commit_hash[:12]}."
            )
        else:
            answer = (
                f"Found {len(citations)} relevant indexed source match(es) in commit "
                f"{ingestion.commit_hash[:12]}. Review the cited source spans below."
            )

    record_audit_event(
        db,
        action="investigation.run",
        resource_type="investigation",
        resource_id=ingestion.id,
        auth=auth,
        organization_id=repository.organization_id,
        repository_id=repository_id,
        commit_hash=ingestion.commit_hash,
        metadata={"intent": intent, "findings_count": len(citations)},
    )
    db.commit()
    return {
        "repository_id": repository_id,
        "question": body.question,
        "intent": intent,
        "commit_hash": ingestion.commit_hash,
        "answer": answer,
        "findings": citations,
        "limitations": limitations,
    }


@app.get("/api/v1/repositories/{repository_id}/symbols/{symbol_id}", tags=["symbols"])
def get_symbol(
    repository_id: str,
    symbol_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    require_repository_role(db, auth, repository_id, min_role="viewer")
    row = db.execute(
        select(Symbol, SourceFile, Ingestion)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .join(Ingestion, SourceFile.ingestion_id == Ingestion.id)
        .where(Symbol.id == symbol_id, Ingestion.repository_id == repository_id)
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Symbol not found")
    symbol, source_file, ingestion = row
    relationships = db.scalars(
        select(Relationship).where(Relationship.source_symbol_id == symbol.id)
    ).all()
    return {
        **SymbolRead(
            repository_id=repository_id,
            id=symbol.id,
            name=symbol.name,
            qualified_name=symbol.qualified_name,
            kind=symbol.kind,
            language=symbol.language,
            path=source_file.path,
            commit_hash=ingestion.commit_hash,
            start_line=symbol.start_line,
            end_line=symbol.end_line,
            source=symbol.source,
        ).model_dump(),
        "relationships": [
            RelationshipRead.model_validate(edge).model_dump() for edge in relationships
        ],
    }


@app.get(
    "/api/v1/repositories/{repository_id}/symbols/{symbol_id}/graph",
    tags=["graph"],
)
def get_symbol_graph(
    repository_id: str,
    symbol_id: str,
    depth: int = Query(default=2, ge=1, le=3),
    max_nodes: int = Query(default=40, ge=2, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Traverse indexed relationships around a symbol within its exact commit snapshot."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    root = db.execute(
        select(Symbol, SourceFile, Ingestion)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .join(Ingestion, SourceFile.ingestion_id == Ingestion.id)
        .where(
            Symbol.id == symbol_id,
            Ingestion.repository_id == repository_id,
            Ingestion.state == "succeeded",
        )
    ).first()
    if root is None:
        raise HTTPException(status_code=404, detail="Symbol not found")

    root_symbol, root_file, ingestion = root
    settings = get_settings()
    if settings.neo4j_url:
        graph = _traverse_neo4j_graph(
            db, ingestion, root_symbol, root_file, depth=depth, max_nodes=max_nodes
        )
        if graph is not None:
            return graph

    nodes = {
        root_symbol.id: {
            "id": root_symbol.id,
            "name": root_symbol.qualified_name,
            "kind": root_symbol.kind,
            "path": root_file.path,
            "language": root_symbol.language,
            "start_line": root_symbol.start_line,
            "end_line": root_symbol.end_line,
            "source": root_symbol.source,
        }
    }
    edges = {}
    visited = {root_symbol.id}
    frontier = {root_symbol.id}
    truncated = False

    for _ in range(depth):
        if not frontier:
            break
        remaining_edges = 2000 - len(edges)
        if remaining_edges <= 0:
            truncated = True
            break
        source_alias = aliased(Symbol)
        source_file_alias = aliased(SourceFile)
        target_alias = aliased(Symbol)
        target_file_alias = aliased(SourceFile)
        rows = db.execute(
            select(
                Relationship,
                source_alias,
                source_file_alias,
                target_alias,
                target_file_alias,
            )
            .join(source_alias, Relationship.source_symbol_id == source_alias.id)
            .join(source_file_alias, source_alias.file_id == source_file_alias.id)
            .outerjoin(target_alias, Relationship.target_symbol_id == target_alias.id)
            .outerjoin(target_file_alias, target_alias.file_id == target_file_alias.id)
            .where(
                Relationship.ingestion_id == ingestion.id,
                or_(
                    Relationship.source_symbol_id.in_(frontier),
                    Relationship.target_symbol_id.in_(frontier),
                ),
            )
            .limit(remaining_edges + 1)
        ).all()
        if len(rows) > remaining_edges:
            truncated = True
            rows = rows[:remaining_edges]

        next_frontier = set()
        for edge, source, source_file, target, target_file in rows:
            edge_key = edge.id
            if edge_key not in edges:
                edges[edge_key] = {
                    "id": edge.id,
                    "source_symbol_id": source.id,
                    "target_symbol_id": target.id if target else None,
                    "kind": edge.kind,
                    "confidence": edge.confidence,
                    "path": source_file.path,
                    "start_line": edge.start_line,
                    "end_line": edge.end_line,
                    "evidence": edge.evidence,
                }

            for linked, linked_file in ((source, source_file), (target, target_file)):
                if linked is None:
                    continue
                if linked.id not in nodes and len(nodes) >= max_nodes:
                    truncated = True
                    continue
                nodes.setdefault(
                    linked.id,
                    {
                        "id": linked.id,
                        "name": linked.qualified_name,
                        "kind": linked.kind,
                        "path": linked_file.path,
                        "language": linked.language,
                        "start_line": linked.start_line,
                        "end_line": linked.end_line,
                        "source": linked.source,
                    },
                )
                if linked.id not in visited:
                    next_frontier.add(linked.id)

        visited.update(frontier)
        frontier = next_frontier - visited

    return {
        "repository_id": repository_id,
        "commit_hash": ingestion.commit_hash,
        "root_symbol_id": root_symbol.id,
        "depth": depth,
        "truncated": truncated or len(edges) >= 2000,
        "nodes": list(nodes.values()),
        "edges": list(edges.values()),
        "graph_backend": "postgresql",
    }


def _traverse_neo4j_graph(
    db: Session,
    ingestion: Ingestion,
    root_symbol: Symbol,
    root_file: SourceFile,
    *,
    depth: int,
    max_nodes: int,
) -> dict | None:
    nodes = {root_symbol.id}
    edges = {}
    visited = set()
    frontier = {root_symbol.id}
    truncated = False

    for _ in range(depth):
        if not frontier:
            break
        remaining_edges = 2000 - len(edges)
        if remaining_edges <= 0:
            truncated = True
            break
        try:
            rows = graph_edges_for_frontier(ingestion.id, frontier, remaining_edges + 1)
        except RuntimeError as exc:
            logger.warning("Neo4j graph read failed for ingestion %s: %s", ingestion.id, exc)
            return None
        if len(rows) > remaining_edges:
            truncated = True
            rows = rows[:remaining_edges]

        next_frontier = set()
        for row in rows:
            edges[row["id"]] = {
                key: row[key]
                for key in (
                    "id",
                    "source_symbol_id",
                    "target_symbol_id",
                    "kind",
                    "confidence",
                    "path",
                    "start_line",
                    "end_line",
                    "evidence",
                )
            }
            for symbol_id in (row["source_symbol_id"], row["target_symbol_id"]):
                if symbol_id is None:
                    continue
                if symbol_id not in nodes and len(nodes) >= max_nodes:
                    truncated = True
                    continue
                nodes.add(symbol_id)
                if symbol_id not in visited:
                    next_frontier.add(symbol_id)
        visited.update(frontier)
        frontier = next_frontier - visited

    symbol_rows = db.execute(
        select(Symbol, SourceFile)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(Symbol.id.in_(nodes), SourceFile.ingestion_id == ingestion.id)
    ).all()
    node_values = [
        {
            "id": symbol.id,
            "name": symbol.qualified_name,
            "kind": symbol.kind,
            "path": source_file.path,
            "language": symbol.language,
            "start_line": symbol.start_line,
            "end_line": symbol.end_line,
            "source": symbol.source,
        }
        for symbol, source_file in symbol_rows
    ]
    return {
        "repository_id": ingestion.repository_id,
        "commit_hash": ingestion.commit_hash,
        "root_symbol_id": root_symbol.id,
        "depth": depth,
        "truncated": truncated or len(edges) >= 2000,
        "nodes": node_values,
        "edges": list(edges.values()),
        "graph_backend": "neo4j",
    }


@app.get(
    "/api/v1/repositories/{repository_id}/symbols/{symbol_id}/callers",
    response_model=list[CallerRead],
    tags=["symbols"],
)
def get_callers(
    repository_id: str,
    symbol_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    require_repository_role(db, auth, repository_id, min_role="viewer")
    return _get_callers_internal(repository_id, symbol_id, limit=limit, db=db)


def _get_callers_internal(
    repository_id: str,
    symbol_id: str,
    *,
    limit: int,
    db: Session,
) -> list[CallerRead]:
    target_exists = db.scalar(
        select(Symbol.id)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .join(Ingestion, SourceFile.ingestion_id == Ingestion.id)
        .where(
            Symbol.id == symbol_id,
            Ingestion.repository_id == repository_id,
            Ingestion.state == "succeeded",
        )
    )
    if target_exists is None:
        raise HTTPException(status_code=404, detail="Symbol not found")

    rows = db.execute(
        select(Relationship, Symbol, SourceFile, Ingestion)
        .join(Symbol, Relationship.source_symbol_id == Symbol.id)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .join(Ingestion, SourceFile.ingestion_id == Ingestion.id)
        .where(
            Relationship.kind == "CALLS",
            Relationship.target_symbol_id == symbol_id,
            Relationship.ingestion_id == Ingestion.id,
            Ingestion.repository_id == repository_id,
            Ingestion.state == "succeeded",
        )
        .order_by(SourceFile.path, Relationship.start_line)
        .limit(limit)
    ).all()
    return [
        CallerRead(
            caller_symbol_id=caller.id,
            name=caller.name,
            qualified_name=caller.qualified_name,
            kind=caller.kind,
            path=source_file.path,
            commit_hash=ingestion.commit_hash,
            symbol_start_line=caller.start_line,
            symbol_end_line=caller.end_line,
            call_start_line=edge.start_line,
            call_end_line=edge.end_line,
            confidence=edge.confidence,
            evidence=edge.evidence,
        )
        for edge, caller, source_file, ingestion in rows
    ]


@app.get("/api/v1/repositories/{repository_id}/file", tags=["files"])
def get_file_by_path(
    repository_id: str,
    path: str = Query(min_length=1, max_length=1024),
    commit: str | None = Query(default=None, min_length=7, max_length=64),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Fetch full indexed file contents by path and optional commit prefix."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    ingestion = _resolve_successful_ingestion(db, repository_id, commit)
    source_file = db.scalar(
        select(SourceFile).where(
            SourceFile.ingestion_id == ingestion.id,
            SourceFile.path == path,
        )
    )
    if source_file is None:
        raise HTTPException(status_code=404, detail="File not found in indexed commit")
    return {
        "file_id": source_file.id,
        "path": source_file.path,
        "language": source_file.language,
        "commit_hash": ingestion.commit_hash,
        "blob_hash": source_file.blob_hash,
        "content": source_file.content,
    }


@app.get("/api/v1/repositories/{repository_id}/files/{file_id}", tags=["files"])
def get_file(
    repository_id: str,
    file_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    require_repository_role(db, auth, repository_id, min_role="viewer")
    row = db.execute(
        select(SourceFile, Ingestion)
        .join(Ingestion, SourceFile.ingestion_id == Ingestion.id)
        .where(SourceFile.id == file_id, Ingestion.repository_id == repository_id)
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    source_file, ingestion = row
    return {
        "path": source_file.path,
        "language": source_file.language,
        "commit_hash": ingestion.commit_hash,
        "blob_hash": source_file.blob_hash,
        "content": source_file.content,
    }


def _run_webhook_job_inline(job_id: str) -> None:
    completed = process_job_by_id(job_id)
    if completed and completed.result_json:
        try:
            res = json.loads(completed.result_json)
            child_job_id = res.get("triggered_ingestion_job_id")
            if child_job_id:
                process_job_by_id(child_job_id)
        except Exception:
            pass


@app.post(
    "/api/v1/github/installations",
    response_model=GitHubInstallationRead,
    status_code=201,
    tags=["github"],
)
def register_github_installation(
    body: GitHubInstallationCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Register or update a GitHub App installation for an organization."""
    org_id = body.organization_id or next(iter(auth.org_roles.keys()), None)
    if org_id:
        require_org_role(db, auth, org_id, min_role="admin")

    existing = db.scalar(
        select(GitHubInstallation).where(GitHubInstallation.installation_id == body.installation_id)
    )
    if existing is not None:
        existing.organization_id = org_id or existing.organization_id
        existing.account_login = body.account_login
        existing.account_type = body.account_type
        existing.target_type = body.account_type
        existing.repository_selection = body.repository_selection
        if body.permissions:
            existing.permissions_json = json.dumps(body.permissions)
        existing.status = "active"
        db.flush()
        record_audit_event(
            db,
            auth=auth,
            action="github.installation.update",
            resource_type="github_installation",
            resource_id=existing.id,
            organization_id=existing.organization_id,
            metadata={"installation_id": existing.installation_id},
        )
        db.commit()
        db.refresh(existing)
        return existing

    inst = GitHubInstallation(
        organization_id=org_id,
        installation_id=body.installation_id,
        account_login=body.account_login,
        account_type=body.account_type,
        target_type=body.account_type,
        repository_selection=body.repository_selection,
        permissions_json=json.dumps(body.permissions),
        status="active",
    )
    db.add(inst)
    db.flush()
    record_audit_event(
        db,
        auth=auth,
        action="github.installation.register",
        resource_type="github_installation",
        resource_id=inst.id,
        organization_id=org_id,
        metadata={"installation_id": inst.installation_id, "account": inst.account_login},
    )
    db.commit()
    db.refresh(inst)
    return inst


@app.get(
    "/api/v1/github/installations",
    response_model=list[GitHubInstallationRead],
    tags=["github"],
)
def list_github_installations(
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """List registered GitHub App installations."""
    statement = select(GitHubInstallation).order_by(GitHubInstallation.created_at.desc())
    if not auth.is_dev_bypass:
        allowed_orgs = list(auth.org_roles.keys())
        statement = statement.where(
            or_(
                GitHubInstallation.organization_id.in_(allowed_orgs),
                GitHubInstallation.organization_id.is_(None),
            )
        )
    return list(db.scalars(statement))


@app.post(
    "/api/v1/github/installations/{installation_row_id}/sync",
    response_model=BackgroundJobRead,
    status_code=202,
    tags=["github"],
)
def sync_github_installation(
    installation_row_id: str,
    background_tasks: BackgroundTasks,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Enqueue a repository discovery sync for a GitHub App installation."""
    inst = db.get(GitHubInstallation, installation_row_id)
    if inst is None:
        raise HTTPException(status_code=404, detail="GitHub installation not found")
    if inst.organization_id:
        require_org_role(db, auth, inst.organization_id, min_role="admin")

    job = enqueue_job(
        db,
        job_type="github_sync_installation",
        payload={"installation_row_id": inst.id, "installation_id": inst.installation_id},
    )
    record_audit_event(
        db,
        auth=auth,
        action="github.installation.sync",
        resource_type="github_installation",
        resource_id=inst.id,
        organization_id=inst.organization_id,
        metadata={"job_id": job.id},
    )
    db.commit()
    if get_settings().worker_inline_fallback:
        background_tasks.add_task(process_job_by_id, job.id)
    return job


@app.post("/api/v1/github/webhooks", status_code=202, tags=["github"])
async def receive_github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_github_event: str = Header(default="", alias="X-GitHub-Event"),
    x_github_delivery: str = Header(default="", alias="X-GitHub-Delivery"),
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
    db: Session = Depends(get_db),
):
    """Verify HMAC-SHA256 signature, enforce replay protection, and queue GitHub webhooks."""
    raw_body = await request.body()
    try:
        delivery, duplicate = ingest_webhook_event(
            db,
            event_name=x_github_event,
            delivery_id=x_github_delivery,
            raw_body=raw_body,
            signature_header=x_hub_signature_256,
            simulated=False,
        )
    except WebhookVerificationError as exc:
        detail = exc.message if hasattr(exc, "message") else str(exc)
        raise HTTPException(status_code=exc.status_code, detail=detail) from exc

    if not duplicate and delivery.job_id and get_settings().worker_inline_fallback:
        background_tasks.add_task(_run_webhook_job_inline, delivery.job_id)

    return {
        "delivery_id": delivery.delivery_id,
        "event_name": delivery.event_name,
        "duplicate": duplicate,
        "status": delivery.status,
        "job_id": delivery.job_id,
    }


@app.post("/api/v1/github/simulator/webhook", status_code=202, tags=["github"])
def simulate_github_webhook(
    body: WebhookSimulatorRequest,
    background_tasks: BackgroundTasks,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Simulate a signed GitHub webhook event through the canonical delivery & sync pipeline."""
    settings = get_settings()
    if not settings.github_allow_simulator:
        raise HTTPException(status_code=403, detail="GitHub webhook simulator is disabled")

    payload = dict(body.payload)
    if body.action and "action" not in payload:
        payload["action"] = body.action

    repo = None
    if body.repository_id:
        repo = require_repository_role(db, auth, body.repository_id, min_role="contributor")
        full_name = extract_github_full_name(repo) or f"local/{repo.name}"
        payload.setdefault(
            "repository",
            {
                "id": repo.github_repo_id,
                "name": repo.name,
                "full_name": full_name,
                "default_branch": repo.default_branch or "main",
            },
        )
    else:
        default_org_id = next(iter(auth.org_roles.keys()), None)
        if default_org_id:
            require_org_role(db, auth, default_org_id, min_role="contributor")

    raw_body = json.dumps(payload).encode("utf-8")
    delivery_id = body.delivery_id or f"sim-{uuid4()}"
    signature = (
        compute_webhook_signature(settings.github_webhook_secret, raw_body)
        if settings.github_webhook_secret.strip()
        else None
    )

    try:
        delivery, duplicate = ingest_webhook_event(
            db,
            event_name=body.event_name,
            delivery_id=delivery_id,
            raw_body=raw_body,
            signature_header=signature,
            simulated=True,
        )
    except WebhookVerificationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    record_audit_event(
        db,
        auth=auth,
        action="github.webhook.simulate",
        resource_type="webhook_delivery",
        resource_id=delivery.id,
        repository_id=repo.id if repo else None,
        metadata={"event_name": body.event_name, "delivery_id": delivery_id},
    )
    db.commit()

    if not duplicate and delivery.job_id and settings.worker_inline_fallback:
        background_tasks.add_task(_run_webhook_job_inline, delivery.job_id)

    return {
        "delivery_id": delivery.delivery_id,
        "event_name": delivery.event_name,
        "duplicate": duplicate,
        "status": delivery.status,
        "job_id": delivery.job_id,
    }


@app.get(
    "/api/v1/github/webhooks",
    response_model=list[WebhookDeliveryRead],
    tags=["github"],
)
def list_webhook_deliveries(
    limit: int = Query(default=30, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """List recent GitHub webhook deliveries for operational inspection."""
    _ = auth
    return list(
        db.scalars(
            select(WebhookDelivery).order_by(WebhookDelivery.received_at.desc()).limit(limit)
        )
    )


@app.post("/api/v1/repositories/{repository_id}/github/sync", tags=["github"])
def sync_repository_github_state(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Sync branches, commits, PRs, issues, and releases for a repository."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    try:
        summary = sync_repository_metadata(db, repo)
    except Exception as exc:
        record_audit_event(
            db,
            auth=auth,
            action="github.repository.sync",
            resource_type="repository",
            resource_id=repo.id,
            repository_id=repo.id,
            outcome="failed",
            metadata={"error": str(exc)[:300]},
        )
        db.commit()
        raise HTTPException(status_code=502, detail=f"GitHub sync failed: {exc}") from exc

    record_audit_event(
        db,
        auth=auth,
        action="github.repository.sync",
        resource_type="repository",
        resource_id=repo.id,
        repository_id=repo.id,
        metadata=summary,
    )
    db.commit()
    return summary


@app.get(
    "/api/v1/repositories/{repository_id}/github/overview",
    response_model=GitHubOverviewRead,
    tags=["github"],
)
def get_repository_github_overview(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Return synced branches, commits, pull requests, issues, and releases."""
    repo = require_repository_role(db, auth, repository_id, min_role="viewer")
    branches = list(
        db.scalars(
            select(GitHubBranch)
            .where(GitHubBranch.repository_id == repository_id)
            .order_by(GitHubBranch.is_default.desc(), GitHubBranch.name.asc())
        )
    )
    commits = list(
        db.scalars(
            select(GitHubCommit)
            .where(GitHubCommit.repository_id == repository_id)
            .order_by(GitHubCommit.committed_at.desc(), GitHubCommit.synced_at.desc())
            .limit(25)
        )
    )
    prs = list(
        db.scalars(
            select(GitHubPullRequest)
            .where(GitHubPullRequest.repository_id == repository_id)
            .order_by(GitHubPullRequest.updated_at.desc(), GitHubPullRequest.number.desc())
        )
    )
    issues = list(
        db.scalars(
            select(GitHubIssue)
            .where(GitHubIssue.repository_id == repository_id)
            .order_by(GitHubIssue.updated_at.desc(), GitHubIssue.number.desc())
        )
    )
    releases = list(
        db.scalars(
            select(GitHubRelease)
            .where(GitHubRelease.repository_id == repository_id)
            .order_by(GitHubRelease.published_at.desc(), GitHubRelease.synced_at.desc())
        )
    )
    return GitHubOverviewRead(
        repository_id=repo.id,
        github_full_name=extract_github_full_name(repo),
        github_installation_id=repo.github_installation_id,
        default_branch=repo.default_branch,
        branches=[GitHubBranchRead.model_validate(item) for item in branches],
        commits=[GitHubCommitRead.model_validate(item) for item in commits],
        pull_requests=[GitHubPullRequestRead.model_validate(item) for item in prs],
        issues=[GitHubIssueRead.model_validate(item) for item in issues],
        releases=[GitHubReleaseRead.model_validate(item) for item in releases],
    )


def _serialize_pr_analysis(row: PRAnalysis) -> PRAnalysisRead:
    return PRAnalysisRead(
        id=row.id,
        repository_id=row.repository_id,
        pull_request_id=row.pull_request_id,
        pr_number=row.pr_number,
        base_commit=row.base_commit,
        head_commit=row.head_commit,
        base_ingestion_id=row.base_ingestion_id,
        head_ingestion_id=row.head_ingestion_id,
        risk_score=row.risk_score,
        risk_level=row.risk_level,
        risk_breakdown=json.loads(row.risk_breakdown_json or "[]"),
        modified_files=json.loads(row.modified_files_json or "[]"),
        impacted_symbols=json.loads(row.impacted_symbols_json or "[]"),
        impacted_routes=json.loads(row.impacted_routes_json or "[]"),
        recommended_tests=json.loads(row.recommended_tests_json or "[]"),
        coverage_gaps=json.loads(row.coverage_gaps_json or "[]"),
        architecture_violations=json.loads(row.architecture_violations_json or "[]"),
        summary_markdown=row.summary_markdown,
        created_at=row.created_at,
    )


def _serialize_check_run(row: GitHubCheckRun) -> GitHubCheckRunRead:
    return GitHubCheckRunRead(
        id=row.id,
        repository_id=row.repository_id,
        pr_analysis_id=row.pr_analysis_id,
        github_check_run_id=row.github_check_run_id,
        name=row.name,
        head_sha=row.head_sha,
        status=row.status,
        conclusion=row.conclusion,
        title=row.title,
        summary=row.summary,
        annotations=json.loads(row.annotations_json or "[]"),
        details_url=row.details_url,
        published_to_github=row.published_to_github,
        created_at=row.created_at,
        completed_at=row.completed_at,
    )


@app.post(
    "/api/v1/repositories/{repository_id}/architecture-rules",
    response_model=ArchitectureRuleRead,
    status_code=201,
    tags=["pr-intel"],
)
def create_architecture_rule(
    repository_id: str,
    body: ArchitectureRuleCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Define a repository-scoped architecture boundary rule for PR evaluation."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    rule = ArchitectureRule(
        repository_id=repo.id,
        name=body.name.strip(),
        source_pattern=body.source_pattern.strip(),
        forbidden_target_pattern=body.forbidden_target_pattern.strip(),
        severity=body.severity,
        description=body.description.strip(),
    )
    db.add(rule)
    db.flush()
    record_audit_event(
        db,
        auth=auth,
        action="architecture_rule.create",
        resource_type="architecture_rule",
        resource_id=rule.id,
        repository_id=repo.id,
        metadata={"name": rule.name, "severity": rule.severity},
    )
    db.commit()
    db.refresh(rule)
    return rule


@app.get(
    "/api/v1/repositories/{repository_id}/architecture-rules",
    response_model=list[ArchitectureRuleRead],
    tags=["pr-intel"],
)
def list_architecture_rules(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """List architecture boundary rules configured for a repository."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    return list(
        db.scalars(
            select(ArchitectureRule)
            .where(ArchitectureRule.repository_id == repository_id)
            .order_by(ArchitectureRule.created_at.desc())
        )
    )


@app.delete(
    "/api/v1/repositories/{repository_id}/architecture-rules/{rule_id}",
    status_code=204,
    tags=["pr-intel"],
)
def delete_architecture_rule(
    repository_id: str,
    rule_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Delete an architecture rule (contributor/admin)."""
    require_repository_role(db, auth, repository_id, min_role="contributor")
    rule = db.get(ArchitectureRule, rule_id)
    if rule is None or rule.repository_id != repository_id:
        raise HTTPException(status_code=404, detail="Architecture rule not found")
    db.delete(rule)
    record_audit_event(
        db,
        auth=auth,
        action="architecture_rule.delete",
        resource_type="architecture_rule",
        resource_id=rule_id,
        repository_id=repository_id,
    )
    db.commit()
    return None


@app.post(
    "/api/v1/repositories/{repository_id}/pr-analyses",
    response_model=PRAnalysisRead,
    status_code=201,
    tags=["pr-intel"],
)
def run_pr_intelligence_analysis(
    repository_id: str,
    body: PRAnalysisCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Run commit-pinned PR diff-to-symbol impact, risk scoring, and optional check run."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    try:
        analysis = analyze_pull_request_impact(
            db,
            repo,
            pr_number=body.pr_number,
            base_commit=body.base_commit,
            head_commit=body.head_commit,
            patch_files=body.patch_files,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if body.publish_check:
        publish_pr_check_run(db, repo, analysis)

    record_audit_event(
        db,
        auth=auth,
        action="pr_analysis.run",
        resource_type="pr_analysis",
        resource_id=analysis.id,
        repository_id=repo.id,
        commit_hash=analysis.head_commit,
        metadata={"pr_number": analysis.pr_number, "risk_score": analysis.risk_score},
    )
    db.commit()
    return _serialize_pr_analysis(analysis)


@app.get(
    "/api/v1/repositories/{repository_id}/pr-analyses",
    response_model=list[PRAnalysisRead],
    tags=["pr-intel"],
)
def list_pr_analyses(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """List commit-pinned PR impact analyses for a repository."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    rows = list(
        db.scalars(
            select(PRAnalysis)
            .where(PRAnalysis.repository_id == repository_id)
            .order_by(PRAnalysis.created_at.desc())
            .limit(30)
        )
    )
    return [_serialize_pr_analysis(item) for item in rows]


@app.get(
    "/api/v1/repositories/{repository_id}/pr-analyses/{analysis_id}",
    response_model=PRAnalysisRead,
    tags=["pr-intel"],
)
def get_pr_analysis(
    repository_id: str,
    analysis_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Fetch full evidence-backed PR analysis by ID."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    row = db.get(PRAnalysis, analysis_id)
    if row is None or row.repository_id != repository_id:
        raise HTTPException(status_code=404, detail="PR analysis not found")
    return _serialize_pr_analysis(row)


@app.post(
    "/api/v1/repositories/{repository_id}/pr-analyses/{analysis_id}/publish-check",
    response_model=GitHubCheckRunRead,
    status_code=201,
    tags=["pr-intel"],
)
def publish_analysis_check_run(
    repository_id: str,
    analysis_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Publish or republish a GitHub Check Run with inline annotations for an analysis."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    analysis = db.get(PRAnalysis, analysis_id)
    if analysis is None or analysis.repository_id != repository_id:
        raise HTTPException(status_code=404, detail="PR analysis not found")
    check_run = publish_pr_check_run(db, repo, analysis)
    record_audit_event(
        db,
        auth=auth,
        action="github.check_run.publish",
        resource_type="github_check_run",
        resource_id=check_run.id,
        repository_id=repo.id,
        commit_hash=check_run.head_sha,
        metadata={
            "conclusion": check_run.conclusion,
            "published_to_github": check_run.published_to_github,
        },
    )
    db.commit()
    return _serialize_check_run(check_run)


@app.get(
    "/api/v1/repositories/{repository_id}/check-runs",
    response_model=list[GitHubCheckRunRead],
    tags=["pr-intel"],
)
def list_repository_check_runs(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """List PR Check Runs and inline annotations for a repository."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    rows = list(
        db.scalars(
            select(GitHubCheckRun)
            .where(GitHubCheckRun.repository_id == repository_id)
            .order_by(GitHubCheckRun.created_at.desc())
            .limit(30)
        )
    )
    return [_serialize_check_run(item) for item in rows]


@app.post(
    "/api/v1/repositories/{repository_id}/check-runs/{check_run_id}/rerun",
    response_model=GitHubCheckRunRead,
    status_code=201,
    tags=["pr-intel"],
)
def rerun_repository_check_run(
    repository_id: str,
    check_run_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Re-run PR analysis and emit a fresh Check Run from an existing check run."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    prior = db.get(GitHubCheckRun, check_run_id)
    if prior is None or prior.repository_id != repository_id:
        raise HTTPException(status_code=404, detail="Check run not found")
    prior_analysis = db.get(PRAnalysis, prior.pr_analysis_id) if prior.pr_analysis_id else None
    try:
        analysis = analyze_pull_request_impact(
            db,
            repo,
            pr_number=prior_analysis.pr_number if prior_analysis else None,
            base_commit=prior_analysis.base_commit if prior_analysis else None,
            head_commit=prior.head_sha,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    new_check = publish_pr_check_run(db, repo, analysis)
    record_audit_event(
        db,
        auth=auth,
        action="github.check_run.rerun",
        resource_type="github_check_run",
        resource_id=new_check.id,
        repository_id=repo.id,
        commit_hash=new_check.head_sha,
        metadata={"previous_check_id": check_run_id, "conclusion": new_check.conclusion},
    )
    db.commit()
    return _serialize_check_run(new_check)


def _serialize_ai_investigation(inv: Investigation) -> AIInvestigationRead:
    return AIInvestigationRead(
        id=inv.id,
        repository_id=inv.repository_id,
        ingestion_id=inv.ingestion_id,
        commit_hash=inv.commit_hash,
        question=inv.question,
        mode=inv.mode,
        provider_used=inv.provider_used,
        model_name=inv.model_name,
        status=inv.status,
        summary=inv.summary,
        steps=json.loads(inv.steps_json or "[]"),
        verified_facts=json.loads(inv.verified_facts_json or "[]"),
        inferences=json.loads(inv.inferences_json or "[]"),
        hypotheses=json.loads(inv.hypotheses_json or "[]"),
        recommended_tests=json.loads(inv.recommended_tests_json or "[]"),
        limitations=json.loads(inv.limitations_json or "[]"),
        citations=[InvestigationCitationRead.model_validate(c) for c in inv.citations],
        created_at=inv.created_at,
    )


@app.post(
    "/api/v1/repositories/{repository_id}/ai-investigations",
    response_model=AIInvestigationRead,
    status_code=201,
    tags=["investigations"],
)
def run_ai_investigation(
    repository_id: str,
    body: AIInvestigationCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Run bounded multi-step evidence investigation with citation validation."""
    repo = require_repository_role(db, auth, repository_id, min_role="viewer")
    ingestion = _resolve_successful_ingestion(db, repository_id, body.commit)
    inv = run_investigation_agent(
        db,
        repo,
        ingestion,
        question=body.question,
        mode=body.mode,
        max_evidence=body.max_evidence,
        provider_preference=body.provider,
        model=body.model,
        user_id=auth.user.id,
    )
    record_audit_event(
        db,
        auth=auth,
        action="ai_investigation.run",
        resource_type="investigation",
        resource_id=inv.id,
        repository_id=repo.id,
        commit_hash=inv.commit_hash,
        metadata={"mode": inv.mode, "provider_used": inv.provider_used, "status": inv.status},
    )
    db.commit()
    return _serialize_ai_investigation(inv)


@app.get(
    "/api/v1/repositories/{repository_id}/ai-investigations",
    response_model=list[AIInvestigationRead],
    tags=["investigations"],
)
def list_ai_investigations(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """List persisted commit-pinned AI investigations for a repository."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    rows = list(
        db.scalars(
            select(Investigation)
            .where(Investigation.repository_id == repository_id)
            .order_by(Investigation.created_at.desc())
            .limit(20)
        )
    )
    return [_serialize_ai_investigation(item) for item in rows]


@app.get(
    "/api/v1/repositories/{repository_id}/ai-investigations/{investigation_id}",
    response_model=AIInvestigationRead,
    tags=["investigations"],
)
def get_ai_investigation(
    repository_id: str,
    investigation_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Fetch full persisted investigation, reasoning trace, and verified citations."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    inv = db.get(Investigation, investigation_id)
    if inv is None or inv.repository_id != repository_id:
        raise HTTPException(status_code=404, detail="Investigation not found")
    return _serialize_ai_investigation(inv)


def _serialize_engineering_snapshot(row: EngineeringSnapshot) -> EngineeringSnapshotRead:
    return EngineeringSnapshotRead(
        id=row.id,
        repository_id=row.repository_id,
        ingestion_id=row.ingestion_id,
        commit_hash=row.commit_hash,
        hotspots=json.loads(row.hotspots_json or "[]"),
        tech_debt=json.loads(row.tech_debt_json or "[]"),
        ownership_gaps=json.loads(row.ownership_gaps_json or "[]"),
        architecture_drift=json.loads(row.architecture_drift_json or "[]"),
        contract_changes=json.loads(row.contract_changes_json or "[]"),
        summary=json.loads(row.summary_json or "{}"),
        created_at=row.created_at,
    )


@app.post(
    "/api/v1/repositories/{repository_id}/engineering/analyze",
    response_model=EngineeringSnapshotRead,
    status_code=201,
    tags=["engineering"],
)
def run_engineering_analysis(
    repository_id: str,
    body: EngineeringAnalyzeRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Compute Git churn hotspots, bug history, CODEOWNERS gaps, tech debt, and contract diffs."""
    repo = require_repository_role(db, auth, repository_id, min_role="viewer")
    target_ing = _resolve_successful_ingestion(db, repository_id, body.target_commit)
    base_ing = (
        _resolve_successful_ingestion(db, repository_id, body.base_commit)
        if body.base_commit
        else None
    )
    snap = analyze_engineering_intelligence(
        db,
        repo,
        target_ing,
        base_ingestion=base_ing,
        max_commits=body.max_commits,
    )
    record_audit_event(
        db,
        auth=auth,
        action="engineering.analyze",
        resource_type="engineering_snapshot",
        resource_id=snap.id,
        repository_id=repo.id,
        commit_hash=snap.commit_hash,
    )
    db.commit()
    return _serialize_engineering_snapshot(snap)


@app.get(
    "/api/v1/repositories/{repository_id}/engineering/latest",
    response_model=EngineeringSnapshotRead,
    tags=["engineering"],
)
def get_latest_engineering_snapshot(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Return latest engineering snapshot or compute one for the current commit."""
    repo = require_repository_role(db, auth, repository_id, min_role="viewer")
    snap = db.scalar(
        select(EngineeringSnapshot)
        .where(EngineeringSnapshot.repository_id == repository_id)
        .order_by(EngineeringSnapshot.created_at.desc())
    )
    if snap is None:
        target_ing = _resolve_successful_ingestion(db, repository_id)
        snap = analyze_engineering_intelligence(db, repo, target_ing)
    return _serialize_engineering_snapshot(snap)


@app.get(
    "/api/v1/repositories/{repository_id}/engineering/codeowners",
    response_model=list[CodeOwnershipRuleRead],
    tags=["engineering"],
)
def list_codeowners_rules(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """List parsed CODEOWNERS rules for a repository."""
    require_repository_role(db, auth, repository_id, min_role="viewer")
    rules = list(
        db.scalars(
            select(CodeOwnershipRule)
            .where(CodeOwnershipRule.repository_id == repository_id)
            .order_by(CodeOwnershipRule.line_number.asc())
        )
    )
    return [
        CodeOwnershipRuleRead(
            id=r.id,
            repository_id=r.repository_id,
            pattern=r.pattern,
            owners=json.loads(r.owners_json or "[]"),
            source_path=r.source_path,
            line_number=r.line_number,
        )
        for r in rules
    ]


def _patch_proposal_read(proposal: PatchProposal) -> PatchProposalRead:
    return PatchProposalRead(
        id=proposal.id,
        repository_id=proposal.repository_id,
        ingestion_id=proposal.ingestion_id,
        base_commit=proposal.base_commit,
        title=proposal.title,
        description=proposal.description,
        patch_text=proposal.patch_text,
        status=proposal.status,
        created_by_user_id=proposal.created_by_user_id,
        created_at=proposal.created_at,
    )


def _patch_run_read(run: PatchRun) -> PatchRunRead:
    return PatchRunRead(
        id=run.id,
        proposal_id=run.proposal_id,
        background_job_id=run.background_job_id,
        test_command=json.loads(run.test_command_json),
        status=run.status,
        stdout=run.stdout,
        stderr=run.stderr,
        exit_code=run.exit_code,
        error=run.error,
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_at=run.created_at,
    )


def _validate_patch_scope(patch_text: str, indexed_paths: set[str]) -> None:
    blocks = re.split(r"(?=^diff --git )", patch_text, flags=re.MULTILINE)
    changed_paths = set()
    for block in blocks:
        header = re.search(r"^diff --git a/([^\s]+) b/([^\s]+)$", block, re.MULTILINE)
        if not header:
            continue
        old_path, new_path = header.groups()
        if old_path != new_path:
            raise HTTPException(
                status_code=422, detail="Renames are not supported in patch proposals"
            )
        path = PurePosixPath(new_path)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in new_path
            or not path.parts
            or path.parts[0] == ".git"
        ):
            raise HTTPException(status_code=422, detail="Patch contains an unsafe file path")
        is_new_file = bool(re.search(r"^new file mode ", block, re.MULTILINE))
        if new_path not in indexed_paths and not is_new_file:
            raise HTTPException(
                status_code=422,
                detail=f"Patch path is not present in the selected commit: {new_path}",
            )
        changed_paths.add(new_path)
    if not changed_paths or len(changed_paths) > 20:
        raise HTTPException(
            status_code=422, detail="Patch must change between one and twenty files"
        )


@app.post(
    "/api/v1/repositories/{repository_id}/patch-proposals",
    response_model=PatchProposalRead,
    status_code=201,
    tags=["patches"],
)
def create_patch_proposal(
    repository_id: str,
    body: PatchProposalCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Save a reviewable unified diff without modifying the repository."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    ingestion = _resolve_successful_ingestion(db, repository_id, body.base_commit)
    indexed_paths = set(
        db.scalars(select(SourceFile.path).where(SourceFile.ingestion_id == ingestion.id))
    )
    _validate_patch_scope(body.patch_text, indexed_paths)
    proposal = PatchProposal(
        repository_id=repo.id,
        ingestion_id=ingestion.id,
        base_commit=ingestion.commit_hash,
        title=body.title,
        description=body.description,
        patch_text=body.patch_text,
        status="draft",
        created_by_user_id=auth.user.id,
    )
    db.add(proposal)
    db.flush()
    record_audit_event(
        db,
        auth=auth,
        action="patch.proposal.create",
        resource_type="patch_proposal",
        resource_id=proposal.id,
        repository_id=repo.id,
        commit_hash=ingestion.commit_hash,
        metadata={"changed_files": len(re.findall(r"^diff --git ", body.patch_text, re.MULTILINE))},
    )
    db.commit()
    db.refresh(proposal)
    return _patch_proposal_read(proposal)


@app.get(
    "/api/v1/repositories/{repository_id}/patch-proposals",
    response_model=list[PatchProposalRead],
    tags=["patches"],
)
def list_patch_proposals(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    require_repository_role(db, auth, repository_id, min_role="viewer")
    proposals = db.scalars(
        select(PatchProposal)
        .where(PatchProposal.repository_id == repository_id)
        .order_by(PatchProposal.created_at.desc())
        .limit(100)
    ).all()
    return [_patch_proposal_read(item) for item in proposals]


@app.post(
    "/api/v1/patch-proposals/{proposal_id}/runs",
    response_model=PatchRunRead,
    status_code=202,
    tags=["patches"],
)
def run_patch_proposal(
    proposal_id: str,
    body: PatchRunCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    proposal = db.get(PatchProposal, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Patch proposal not found")
    require_repository_role(db, auth, proposal.repository_id, min_role="contributor")
    settings = get_settings()
    if not settings.sandbox_url or not settings.sandbox_token:
        raise HTTPException(status_code=503, detail="Isolated patch runner is not configured")
    command = body.test_command
    if (
        command[0] not in {"python", "python3", "pytest"}
        or any(not argument or len(argument) > 512 or "\x00" in argument for argument in command)
        or sum(map(len, command)) > 4096
    ):
        raise HTTPException(
            status_code=422,
            detail="Use a Python or pytest argument list without shell operators",
        )
    run = PatchRun(proposal_id=proposal.id, test_command_json=json.dumps(command), status="queued")
    db.add(run)
    db.commit()
    job = enqueue_job(
        db,
        job_type="run_patch",
        payload={"patch_run_id": run.id},
        repository_id=proposal.repository_id,
        ingestion_id=proposal.ingestion_id,
        idempotency_key=f"patch-run:{run.id}",
    )
    run.background_job_id = job.id
    record_audit_event(
        db,
        auth=auth,
        action="patch.run.start",
        resource_type="patch_run",
        resource_id=run.id,
        repository_id=proposal.repository_id,
        commit_hash=proposal.base_commit,
        metadata={"proposal_id": proposal.id, "job_id": job.id},
    )
    db.commit()
    db.refresh(run)
    return _patch_run_read(run)


@app.get(
    "/api/v1/patch-proposals/{proposal_id}",
    response_model=PatchProposalRead,
    tags=["patches"],
)
def get_patch_proposal(
    proposal_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    proposal = db.get(PatchProposal, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Patch proposal not found")
    require_repository_role(db, auth, proposal.repository_id, min_role="viewer")
    return _patch_proposal_read(proposal)


@app.get("/api/v1/patch-runs/{run_id}", response_model=PatchRunRead, tags=["patches"])
def get_patch_run(
    run_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    run = db.get(PatchRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Patch run not found")
    proposal = db.get(PatchProposal, run.proposal_id)
    require_repository_role(db, auth, proposal.repository_id, min_role="viewer")
    return _patch_run_read(run)


def _build_security_overview(
    repository_id: str,
    commit_hash: str,
    osv_status: str,
    deps: list[DependencyManifestItem],
    vulns: list[DependencyVulnerability],
) -> SecurityOverviewRead:
    vuln_reads = [
        DependencyVulnerabilityRead(
            id=v.id,
            advisory_id=v.advisory_id,
            ecosystem=v.ecosystem,
            package_name=v.package_name,
            installed_version=v.installed_version,
            fixed_version=v.fixed_version,
            severity=v.severity,
            summary=v.summary,
            is_imported=v.is_imported,
            is_called=v.is_called,
            reachability_status=v.reachability_status,
            reachability_paths=json.loads(v.reachability_paths_json or "[]"),
            created_at=v.created_at,
        )
        for v in vulns
    ]
    reachable_count = sum(
        1 for v in vulns if v.reachability_status in {"reachable_route", "reachable_call"}
    )
    return SecurityOverviewRead(
        repository_id=repository_id,
        commit_hash=commit_hash,
        osv_status=osv_status,
        dependencies=[DependencyItemRead.model_validate(d) for d in deps],
        vulnerabilities=vuln_reads,
        summary={
            "manifests": len({d.manifest_path for d in deps}),
            "dependencies": len(deps),
            "vulnerabilities": len(vulns),
            "reachable_exposure": reachable_count,
        },
    )


@app.post(
    "/api/v1/repositories/{repository_id}/security/scan",
    response_model=SecurityOverviewRead,
    status_code=201,
    tags=["security"],
)
def scan_repository_dependencies(
    repository_id: str,
    body: SecurityScanRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Scan dependency manifests, check advisories, and trace graph reachability."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    ingestion = _resolve_successful_ingestion(db, repository_id, body.commit)
    result = scan_repository_security(
        db,
        repo,
        ingestion,
        query_osv=body.query_osv,
        explicit_manifests=body.explicit_manifests,
        explicit_advisories=body.explicit_advisories,
    )
    record_audit_event(
        db,
        auth=auth,
        action="security.dependencies.scan",
        resource_type="ingestion",
        resource_id=ingestion.id,
        repository_id=repo.id,
        commit_hash=ingestion.commit_hash,
        metadata={
            "dependencies": len(result["dependencies"]),
            "vulnerabilities": len(result["vulnerabilities"]),
            "osv_status": result["osv_status"],
        },
    )
    db.commit()
    return _build_security_overview(
        repo.id,
        ingestion.commit_hash or "",
        result["osv_status"],
        result["dependencies"],
        result["vulnerabilities"],
    )


@app.get(
    "/api/v1/repositories/{repository_id}/security/overview",
    response_model=SecurityOverviewRead,
    tags=["security"],
)
def get_repository_security_overview(
    repository_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Fetch dependency inventory and vulnerability reachability for latest indexed commit."""
    repo = require_repository_role(db, auth, repository_id, min_role="viewer")
    ingestion = _resolve_successful_ingestion(db, repository_id)
    deps = list(
        db.scalars(
            select(DependencyManifestItem).where(
                DependencyManifestItem.repository_id == repository_id,
                DependencyManifestItem.ingestion_id == ingestion.id,
            )
        )
    )
    vulns = list(
        db.scalars(
            select(DependencyVulnerability).where(
                DependencyVulnerability.repository_id == repository_id,
                DependencyVulnerability.ingestion_id == ingestion.id,
            )
        )
    )
    osv_status = "cached"
    if not deps:
        res = scan_repository_security(db, repo, ingestion, query_osv=False)
        deps = res["dependencies"]
        vulns = res["vulnerabilities"]
        osv_status = res["osv_status"]
    return _build_security_overview(
        repository_id, ingestion.commit_hash or "", osv_status, deps, vulns
    )


@app.post("/api/v1/repositories/{repository_id}/cicd/sync", tags=["cicd"])
def sync_repository_cicd_state(
    repository_id: str,
    body: CICDSyncRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Parse `.github/workflows/*.yml` and sync CI workflow runs and failures."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    ingestion = _resolve_successful_ingestion(db, repository_id, body.commit)
    summary = sync_repository_cicd(
        db,
        repo,
        ingestion,
        explicit_workflows=body.explicit_workflows,
        explicit_runs=body.explicit_runs,
    )
    record_audit_event(
        db,
        auth=auth,
        action="cicd.sync",
        resource_type="repository",
        resource_id=repo.id,
        repository_id=repo.id,
        commit_hash=ingestion.commit_hash,
        metadata=summary,
    )
    db.commit()
    return summary


@app.get(
    "/api/v1/repositories/{repository_id}/cicd/intelligence",
    response_model=CICDIntelligenceRead,
    tags=["cicd"],
)
def get_repository_cicd_intelligence(
    repository_id: str,
    commit: str | None = Query(default=None, min_length=4, max_length=64),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Correlate workflow failures with commits, spot flaky tests, and recommend test runs."""
    repo = require_repository_role(db, auth, repository_id, min_role="viewer")
    ingestion = _resolve_successful_ingestion(db, repository_id, commit)
    return analyze_cicd_intelligence(db, repo, ingestion)


@app.post(
    "/api/v1/repositories/{repository_id}/engineering/codeowners",
    response_model=list[CodeOwnershipRuleRead],
    tags=["engineering"],
)
def update_codeowners_rules(
    repository_id: str,
    body: CodeOwnersUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Sync CODEOWNERS from repository Git tree or apply explicit CODEOWNERS text."""
    repo = require_repository_role(db, auth, repository_id, min_role="contributor")
    rules = sync_codeowners(
        db,
        repo,
        explicit_content=body.content,
        source_path=body.source_path,
    )
    record_audit_event(
        db,
        auth=auth,
        action="engineering.codeowners.sync",
        resource_type="repository",
        resource_id=repo.id,
        repository_id=repo.id,
        metadata={"rules": len(rules)},
    )
    db.commit()
    return [
        CodeOwnershipRuleRead(
            id=r.id,
            repository_id=r.repository_id,
            pattern=r.pattern,
            owners=json.loads(r.owners_json or "[]"),
            source_path=r.source_path,
            line_number=r.line_number,
        )
        for r in rules
    ]
