"""Durable background job queue, outbox reconciliation, and worker CLI."""

import json
import logging
import socket
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

import codemind.db as db_module
from codemind.codeintel.resolver import resolve_cross_file_relationships
from codemind.config import get_settings
from codemind.ingestion import ingest_repository
from codemind.models import BackgroundJob, IndexOutbox, Ingestion, Repository
from codemind.retrieval import index_ingestion

logger = logging.getLogger(__name__)
_ADAPTERS = ("neo4j", "opensearch", "qdrant")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def enqueue_job(
    db: Session,
    *,
    job_type: str,
    payload: dict | None = None,
    repository_id: str | None = None,
    ingestion_id: str | None = None,
    idempotency_key: str | None = None,
    max_attempts: int = 3,
) -> BackgroundJob:
    """Create a durable queued job, returning any existing job for the same idempotency key."""
    if idempotency_key:
        existing = db.scalar(
            select(BackgroundJob).where(BackgroundJob.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return existing
    job = BackgroundJob(
        job_type=job_type,
        idempotency_key=idempotency_key,
        repository_id=repository_id,
        ingestion_id=ingestion_id,
        payload_json=json.dumps(payload or {}, sort_keys=True),
        state="queued",
        attempts=0,
        max_attempts=max_attempts,
        run_after=_utcnow(),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def ensure_outbox_entries(db: Session, ingestion: Ingestion) -> list[IndexOutbox]:
    """Create idempotent outbox records for derived search/graph adapters."""
    entries: list[IndexOutbox] = []
    for adapter in _ADAPTERS:
        op_key = f"{ingestion.id}:{adapter}"
        entry = db.scalar(select(IndexOutbox).where(IndexOutbox.operation_key == op_key))
        if entry is None:
            entry = IndexOutbox(
                ingestion_id=ingestion.id,
                adapter=adapter,
                operation_key=op_key,
                state="pending",
                attempts=0,
            )
            db.add(entry)
        entries.append(entry)
    db.commit()
    return entries


def process_ingestion_outbox(db: Session, ingestion: Ingestion) -> dict[str, str]:
    """Run derived index writes and record per-adapter outbox states."""
    entries = ensure_outbox_entries(db, ingestion)
    states = index_ingestion(db, ingestion)
    now = _utcnow()
    for entry in entries:
        adapter_state = states.get(entry.adapter, "disabled")
        entry.attempts += 1
        if adapter_state == "ready":
            entry.state = "ready"
            entry.last_error = None
            entry.completed_at = now
        elif adapter_state in {"disabled", "waiting_for_ollama"}:
            entry.state = adapter_state
            entry.last_error = None
        else:
            entry.state = "retryable"
            entry.last_error = f"Adapter reported state: {adapter_state}"
            entry.next_retry_at = now + timedelta(seconds=30 * entry.attempts)
    db.commit()
    return states


def claim_next_job(db: Session, worker_id: str) -> BackgroundJob | None:
    """Atomically claim the next runnable job from the durable queue."""
    now = _utcnow()
    candidates = list(
        db.scalars(
            select(BackgroundJob)
            .where(
                BackgroundJob.state == "queued",
                BackgroundJob.run_after <= now,
                BackgroundJob.attempts < BackgroundJob.max_attempts,
            )
            .order_by(BackgroundJob.created_at)
            .limit(5)
        )
    )
    for candidate in candidates:
        updated = db.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id == candidate.id, BackgroundJob.state == "queued")
            .values(
                state="running",
                locked_by=worker_id,
                locked_at=now,
                attempts=candidate.attempts + 1,
            )
        )
        db.commit()
        if updated.rowcount == 1:
            return db.get(BackgroundJob, candidate.id)
    return None


def claim_job_by_id(db: Session, job_id: str, worker_id: str) -> BackgroundJob | None:
    now = _utcnow()
    job = db.get(BackgroundJob, job_id)
    if job is None or job.state != "queued":
        return None
    updated = db.execute(
        update(BackgroundJob)
        .where(BackgroundJob.id == job_id, BackgroundJob.state == "queued")
        .values(
            state="running",
            locked_by=worker_id,
            locked_at=now,
            attempts=job.attempts + 1,
        )
    )
    db.commit()
    if updated.rowcount == 1:
        return db.get(BackgroundJob, job_id)
    return None


def execute_job(db: Session, job: BackgroundJob) -> BackgroundJob:
    """Execute a claimed durable job and persist completion or retry state."""
    payload = json.loads(job.payload_json or "{}")
    try:
        result: dict = {}
        if job.job_type == "ingest_repository":
            ingestion_id = job.ingestion_id or payload.get("ingestion_id")
            ingestion = db.get(Ingestion, ingestion_id) if ingestion_id else None
            if ingestion is None:
                raise RuntimeError("Ingestion record no longer exists")
            if ingestion.state == "queued":
                indexed = ingest_repository(db, ingestion)
            else:
                indexed = ingestion
            outbox_states = {}
            if indexed.state == "succeeded":
                outbox_states = process_ingestion_outbox(db, indexed)
            else:
                raise RuntimeError(indexed.error or "Ingestion failed")
            job.ingestion_id = indexed.id
            result = {
                "ingestion_id": indexed.id,
                "commit_hash": indexed.commit_hash,
                "outbox": outbox_states,
            }
        elif job.job_type == "reindex_repository":
            repo_id = job.repository_id or payload.get("repository_id")
            ingestions = list(
                db.scalars(
                    select(Ingestion)
                    .where(Ingestion.repository_id == repo_id, Ingestion.state == "succeeded")
                    .order_by(Ingestion.completed_at.desc())
                )
            )
            details = []
            for item in ingestions:
                resolved = resolve_cross_file_relationships(db, item)
                db.commit()
                details.append(
                    {
                        "commit_hash": item.commit_hash,
                        "cross_file_resolved": resolved,
                        **process_ingestion_outbox(db, item),
                    }
                )
            result = {"indexed_commits": len(ingestions), "results": details}
        elif job.job_type == "github_webhook_sync":
            from codemind.github.sync import apply_webhook_payload
            from codemind.models import WebhookDelivery

            delivery_id = payload.get("delivery_id")
            delivery = db.get(WebhookDelivery, delivery_id) if delivery_id else None
            if delivery is None:
                raise RuntimeError("WebhookDelivery record no longer exists")
            result = apply_webhook_payload(db, delivery)
        elif job.job_type == "github_sync_installation":
            from codemind.github.sync import sync_installation_repositories
            from codemind.models import GitHubInstallation

            inst_row_id = payload.get("installation_row_id")
            inst = db.get(GitHubInstallation, inst_row_id) if inst_row_id else None
            if inst is None:
                raise RuntimeError("GitHubInstallation record no longer exists")
            result = sync_installation_repositories(db, inst)
        elif job.job_type == "github_sync_repository":
            from codemind.github.sync import sync_repository_metadata

            repo_id = job.repository_id or payload.get("repository_id")
            repo = db.get(Repository, repo_id) if repo_id else None
            if repo is None:
                raise RuntimeError("Repository record no longer exists")
            result = sync_repository_metadata(db, repo)
        elif job.job_type == "pr_analyze":
            from codemind.pr_intel.analyzer import analyze_pull_request_impact
            from codemind.pr_intel.checks import publish_pr_check_run

            repo_id = job.repository_id or payload.get("repository_id")
            repo = db.get(Repository, repo_id) if repo_id else None
            if repo is None:
                raise RuntimeError("Repository record no longer exists")
            analysis = analyze_pull_request_impact(
                db,
                repo,
                pr_number=payload.get("pr_number"),
                base_commit=payload.get("base_commit"),
                head_commit=payload.get("head_commit"),
            )
            check_run = None
            if payload.get("publish_check", True):
                check_run = publish_pr_check_run(db, repo, analysis)
            result = {
                "pr_analysis_id": analysis.id,
                "risk_score": analysis.risk_score,
                "risk_level": analysis.risk_level,
                "check_run_id": check_run.id if check_run else None,
            }
        else:
            raise RuntimeError(f"Unsupported job_type: {job.job_type}")

        job.state = "succeeded"
        job.error = None
        job.result_json = json.dumps(result, sort_keys=True)
        job.completed_at = _utcnow()
        db.commit()
    except Exception as exc:
        db.rollback()
        job = db.get(BackgroundJob, job.id)
        if job is not None:
            job.error = str(exc)[:500]
            if job.attempts < job.max_attempts:
                job.state = "queued"
                job.run_after = _utcnow() + timedelta(seconds=15 * job.attempts)
            else:
                job.state = "failed"
                job.completed_at = _utcnow()
            db.commit()
    return job


def process_job_by_id(job_id: str, worker_id: str = "inline-worker") -> BackgroundJob | None:
    """Claim and run a specific job using a fresh session."""
    with db_module.SessionLocal() as session:
        job = claim_job_by_id(session, job_id, worker_id)
        if job is None:
            return None
        return execute_job(session, job)


def run_worker_once(worker_id: str | None = None) -> BackgroundJob | None:
    """Claim and run at most one queued durable job."""
    resolved_worker = worker_id or f"worker-{socket.gethostname()}"
    with db_module.SessionLocal() as session:
        job = claim_next_job(session, resolved_worker)
        if job is None:
            return None
        return execute_job(session, job)


def run_worker_loop() -> None:
    """Blocking worker loop for dedicated background container execution."""
    settings = get_settings()
    worker_id = f"worker-{socket.gethostname()}"
    logger.info("Starting CodeMind worker loop (%s)", worker_id)
    while True:
        processed = run_worker_once(worker_id)
        if processed is None:
            time.sleep(settings.worker_poll_interval_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_worker_loop()
