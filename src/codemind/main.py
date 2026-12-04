from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from codemind.db import Base, SessionLocal, engine, get_db
from codemind.ingestion import IngestionError, ingest_repository
from codemind.models import Ingestion, Relationship, Repository, SourceFile, Symbol
from codemind.schemas import (
    CallerRead,
    IngestionCreate,
    IngestionRead,
    RelationshipRead,
    RepositoryCreate,
    RepositoryRead,
    SymbolRead,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="CodeMind API",
    version="0.1.0",
    description="Commit-aware repository ingestion and Python symbol intelligence.",
    lifespan=lifespan,
)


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


@app.post(
    "/api/v1/repositories", response_model=RepositoryRead, status_code=201, tags=["repositories"]
)
def create_repository(body: RepositoryCreate, db: Session = Depends(get_db)):
    if body.source_type == "github":
        from codemind.ingestion import _validate_source

        candidate = Repository(name=body.name, source=body.source, source_type=body.source_type)
        try:
            _validate_source(candidate)
        except (IngestionError, OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    repository = Repository(name=body.name, source=body.source, source_type=body.source_type)
    db.add(repository)
    db.commit()
    db.refresh(repository)
    return repository


@app.get("/api/v1/repositories", response_model=list[RepositoryRead], tags=["repositories"])
def list_repositories(db: Session = Depends(get_db)):
    return list(db.scalars(select(Repository).order_by(Repository.created_at.desc())))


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
    db: Session = Depends(get_db),
):
    repository = db.get(Repository, repository_id)
    if repository is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    job = Ingestion(repository_id=repository_id, requested_ref=body.ref, state="queued")
    db.add(job)
    db.commit()
    db.refresh(job)
    background_tasks.add_task(_run_ingestion, job.id)
    return job


def _run_ingestion(ingestion_id: str) -> None:
    with SessionLocal() as session:
        job = session.get(Ingestion, ingestion_id)
        if job is not None and job.state == "queued":
            ingest_repository(session, job)


@app.get("/api/v1/ingestions/{ingestion_id}", response_model=IngestionRead, tags=["ingestions"])
def get_ingestion(ingestion_id: str, db: Session = Depends(get_db)):
    job = db.get(Ingestion, ingestion_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Ingestion not found")
    return job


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
    db: Session = Depends(get_db),
):
    if db.get(Repository, repository_id) is None:
        raise HTTPException(status_code=404, detail="Repository not found")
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


@app.get("/api/v1/repositories/{repository_id}/symbols/{symbol_id}", tags=["symbols"])
def get_symbol(repository_id: str, symbol_id: str, db: Session = Depends(get_db)):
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
    "/api/v1/repositories/{repository_id}/symbols/{symbol_id}/callers",
    response_model=list[CallerRead],
    tags=["symbols"],
)
def get_callers(
    repository_id: str,
    symbol_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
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


@app.get("/api/v1/repositories/{repository_id}/files/{file_id}", tags=["files"])
def get_file(repository_id: str, file_id: str, db: Session = Depends(get_db)):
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
