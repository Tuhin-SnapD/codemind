from contextlib import asynccontextmanager
import logging
from pathlib import Path
import re

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session, aliased

from codemind.codeintel.analytics import analyze_codebase_xray, diff_ingestions
from codemind.codeintel.resolver import extract_route_traces, resolve_cross_file_relationships
from codemind.config import get_settings
from codemind.db import Base, SessionLocal, engine, get_db
from codemind.ingestion import IngestionError, ingest_repository
from codemind.models import Ingestion, Relationship, Repository, SourceFile, Symbol
from codemind.retrieval import (
    graph_edges_for_frontier,
    index_ingestion,
    search_opensearch,
    search_qdrant,
)
from codemind.schemas import (
    CallerRead,
    IngestionCreate,
    IngestionRead,
    InvestigationCreate,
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
    telemetry={"logs": False},
)

_WEB_DIR = Path(__file__).with_name("web")
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
logger = logging.getLogger(__name__)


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


@app.delete("/api/v1/repositories/{repository_id}", tags=["repositories"])
def delete_repository(repository_id: str, db: Session = Depends(get_db)):
    repository = db.get(Repository, repository_id)
    if repository is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    ingestion_ids = select(Ingestion.id).where(Ingestion.repository_id == repository_id)
    db.execute(delete(Relationship).where(Relationship.ingestion_id.in_(ingestion_ids)))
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
            indexed = ingest_repository(session, job)
            if indexed.state == "succeeded":
                index_ingestion(session, indexed)


@app.get("/api/v1/ingestions/{ingestion_id}", response_model=IngestionRead, tags=["ingestions"])
def get_ingestion(ingestion_id: str, db: Session = Depends(get_db)):
    job = db.get(Ingestion, ingestion_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Ingestion not found")
    return job


@app.post("/api/v1/repositories/{repository_id}/reindex", tags=["retrieval"])
def reindex_repository(repository_id: str, db: Session = Depends(get_db)):
    """Idempotently backfill configured derived indexes for successful commits."""
    if db.get(Repository, repository_id) is None:
        raise HTTPException(status_code=404, detail="Repository not found")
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
                **index_ingestion(db, item),
            }
        )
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
        statement = statement.order_by(
            Ingestion.completed_at.desc(), Ingestion.created_at.desc()
        )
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
def list_repository_ingestions(repository_id: str, db: Session = Depends(get_db)):
    if db.get(Repository, repository_id) is None:
        raise HTTPException(status_code=404, detail="Repository not found")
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
    db: Session = Depends(get_db),
):
    """Compare symbols, caller counts, and call edges between two indexed commits."""
    if db.get(Repository, repository_id) is None:
        raise HTTPException(status_code=404, detail="Repository not found")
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
            raise HTTPException(status_code=409, detail="Repository has no successful indexed commit")
        target_ing = _resolve_successful_ingestion(db, repository_id, target) if target else succeeded[0]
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
    db: Session = Depends(get_db),
):
    """Return language DNA, fan-in/fan-out hotspots, orphan radar, and unresolved density."""
    if db.get(Repository, repository_id) is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    ingestion = _resolve_successful_ingestion(db, repository_id, commit)
    return {"repository_id": repository_id, **analyze_codebase_xray(db, ingestion)}


@app.get("/api/v1/repositories/{repository_id}/traces", tags=["graph"])
def get_route_traces(
    repository_id: str,
    commit: str | None = Query(default=None, min_length=7, max_length=64),
    db: Session = Depends(get_db),
):
    """Return Route -> Handler -> Callees -> Tests traces for an indexed commit."""
    if db.get(Repository, repository_id) is None:
        raise HTTPException(status_code=404, detail="Repository not found")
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


@app.get("/api/v1/repositories/{repository_id}/search", tags=["retrieval"])
def search_code(
    repository_id: str,
    q: str = Query(min_length=2, max_length=512),
    commit: str | None = Query(default=None, min_length=7, max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Search indexed source and symbols, returning commit-pinned source evidence."""
    if db.get(Repository, repository_id) is None:
        raise HTTPException(status_code=404, detail="Repository not found")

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
    if not effective_commit:
        return {"query": q, "commit_hash": None, "channels": {}, "results": []}

    query_terms = list(dict.fromkeys(token.lower() for token in _TOKEN_RE.findall(q)))
    if not query_terms:
        return {"query": q, "commit_hash": effective_commit, "channels": {}, "results": []}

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
        return {"query": q, "results": []}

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
                index for index, line in enumerate(lines)
                if any(term in line.lower() for term in query_terms)
            ]
            if matching:
                start = max(0, matching[0] - 2)
                end = min(len(lines), matching[0] + 4)
                lexical.append((score, source_file, ingestion, start + 1, end, "\n".join(lines[start:end])))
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
        score = sum(3 * name.count(term) + symbol.source.lower().count(term) for term in query_terms)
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
        result = fused.setdefault(key, {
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
        })
        result["score"] += 1 / (60 + rank)
        result["channels"].append("symbol_name")

    channel_status = {
        "database_lexical": "available",
        "symbol_name": "available",
        "opensearch_bm25": "disabled",
        "qdrant_dense": "disabled",
    }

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

    try:
        open_hits = search_opensearch(repository_id, effective_commit, q, limit)
        channel_status["opensearch_bm25"] = "available" if open_hits else "ready_no_matches"
        merge_symbol_hits(open_hits, "opensearch_bm25")
    except RuntimeError:
        channel_status["opensearch_bm25"] = "unavailable"
        logger.info("OpenSearch retrieval is unavailable")

    settings = get_settings()
    if settings.qdrant_url and not settings.ollama_url:
        channel_status["qdrant_dense"] = "waiting_for_ollama"
    elif settings.qdrant_url and settings.ollama_url:
        try:
            vector_hits = search_qdrant(repository_id, effective_commit, q, limit)
            channel_status["qdrant_dense"] = "available" if vector_hits else "ready_no_matches"
            merge_symbol_hits(vector_hits, "qdrant_dense")
        except RuntimeError:
            channel_status["qdrant_dense"] = "unavailable"
            logger.info("Dense retrieval is unavailable")

    results = sorted(fused.values(), key=lambda item: (-item["score"], item["path"]))[:limit]
    return {
        "query": q,
        "commit_hash": effective_commit,
        "channels": channel_status,
        "results": results,
    }


@app.post("/api/v1/repositories/{repository_id}/investigations", tags=["investigations"])
def investigate_repository(
    repository_id: str,
    body: InvestigationCreate,
    db: Session = Depends(get_db),
):
    """Run a bounded, commit-pinned evidence investigation without model-generated claims."""
    repository = db.get(Repository, repository_id)
    if repository is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    ingestion_statement = select(Ingestion).where(
        Ingestion.repository_id == repository_id,
        Ingestion.state == "succeeded",
        Ingestion.commit_hash.is_not(None),
    )
    if body.commit:
        ingestion_statement = ingestion_statement.where(Ingestion.commit_hash.startswith(body.commit))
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
    hits = search_code(
        repository_id,
        q=body.question,
        commit=ingestion.commit_hash,
        limit=body.max_evidence,
        db=db,
    )["results"]
    question_lower = body.question.lower()
    if body.intent == "auto":
        if any(word in question_lower for word in ("caller", "calls", "calling", "used by", "who uses")):
            intent = "callers"
        elif any(word in question_lower for word in ("impact", "change", "modify", "break", "affect")):
            intent = "impact"
        elif any(word in question_lower for word in ("define", "definition", "where is", "what is")):
            intent = "definition"
        else:
            intent = "search"
    else:
        intent = body.intent

    citations = []
    limitations = [
        "This deterministic investigation does not generate or paraphrase a model answer.",
        "Relationship coverage is limited to the indexed parser and resolver evidence for this commit.",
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
        caller_rows = get_callers(repository_id, target["symbol_id"], limit=100, db=db)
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
            "No target symbol could be resolved from the question; returned ranked source evidence instead."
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
    "/api/v1/repositories/{repository_id}/symbols/{symbol_id}/graph",
    tags=["graph"],
)
def get_symbol_graph(
    repository_id: str,
    symbol_id: str,
    depth: int = Query(default=2, ge=1, le=3),
    max_nodes: int = Query(default=40, ge=2, le=100),
    db: Session = Depends(get_db),
):
    """Traverse indexed relationships around a symbol within its exact commit snapshot."""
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
                    "id", "source_symbol_id", "target_symbol_id", "kind", "confidence",
                    "path", "start_line", "end_line", "evidence",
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


@app.get("/api/v1/repositories/{repository_id}/file", tags=["files"])
def get_file_by_path(
    repository_id: str,
    path: str = Query(min_length=1, max_length=1024),
    commit: str | None = Query(default=None, min_length=7, max_length=64),
    db: Session = Depends(get_db),
):
    """Fetch full indexed file contents by path and optional commit prefix."""
    if db.get(Repository, repository_id) is None:
        raise HTTPException(status_code=404, detail="Repository not found")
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
