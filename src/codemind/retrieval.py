"""Optional OpenSearch and Qdrant adapters with Ollama embeddings."""

import base64
import hashlib
import json
import logging
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import select
from sqlalchemy.orm import Session

from codemind.config import get_settings
from codemind.models import Ingestion, Relationship, SourceFile, Symbol

logger = logging.getLogger(__name__)
_OPENSEARCH_INDEX = "codemind-symbols-v1"


def _request_json(url: str, method: str = "GET", body: dict | None = None):
    settings = get_settings()
    data = json.dumps(body).encode() if body is not None else None
    request = Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=settings.retrieval_timeout_seconds) as response:
            payload = response.read()
            return json.loads(payload) if payload else {}
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise RuntimeError(f"Retrieval service returned HTTP {exc.code}") from exc
    except (TimeoutError, URLError, OSError) as exc:
        raise RuntimeError("Retrieval service is unavailable") from exc


def _opensearch_index() -> None:
    settings = get_settings()
    base = settings.opensearch_url.rstrip("/")
    if not base:
        raise RuntimeError("OpenSearch is not configured")
    if _request_json(f"{base}/{_OPENSEARCH_INDEX}") is not None:
        return
    _request_json(
        f"{base}/{_OPENSEARCH_INDEX}",
        "PUT",
        {
            "settings": {"number_of_shards": 1, "number_of_replicas": 0},
            "mappings": {
                "properties": {
                    "repository_id": {"type": "keyword"},
                    "ingestion_id": {"type": "keyword"},
                    "commit_hash": {"type": "keyword"},
                    "symbol_id": {"type": "keyword"},
                    "path": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                    "language": {"type": "keyword"},
                    "kind": {"type": "keyword"},
                    "name": {"type": "text"},
                    "qualified_name": {"type": "text"},
                    "source": {"type": "text"},
                }
            },
        },
    )


def _ollama_embeddings(texts: list[str]) -> list[list[float]]:
    settings = get_settings()
    if not settings.ollama_url:
        raise RuntimeError("Ollama embeddings are not configured")
    response = _request_json(
        f"{settings.ollama_url.rstrip('/')}/api/embed",
        "POST",
        {"model": settings.embedding_model, "input": texts, "truncate": True},
    )
    embeddings = response.get("embeddings", []) if response else []
    if len(embeddings) != len(texts) or not embeddings or not embeddings[0]:
        raise RuntimeError("Embedding provider returned an invalid response")
    dimensions = len(embeddings[0])
    if any(len(vector) != dimensions for vector in embeddings):
        raise RuntimeError("Embedding provider returned inconsistent vector dimensions")
    return embeddings


def _qdrant_collection(dimensions: int) -> str:
    settings = get_settings()
    base = settings.qdrant_url.rstrip("/")
    if not base:
        raise RuntimeError("Qdrant is not configured")
    model_tag = hashlib.sha1(settings.embedding_model.encode()).hexdigest()[:8]
    collection = f"codemind-{model_tag}-{dimensions}"
    existing = _request_json(f"{base}/collections/{collection}")
    if existing is None:
        _request_json(
            f"{base}/collections/{collection}",
            "PUT",
            {"vectors": {"size": dimensions, "distance": "Cosine"}},
        )
    return collection


def _neo4j_query(statement: str, parameters: dict) -> dict:
    settings = get_settings()
    if not settings.neo4j_url or not settings.neo4j_password:
        raise RuntimeError("Neo4j is not configured")
    credentials = base64.b64encode(
        f"{settings.neo4j_username}:{settings.neo4j_password}".encode()
    ).decode()
    request = Request(
        f"{settings.neo4j_url.rstrip('/')}/db/{settings.neo4j_database}/query/v2",
        data=json.dumps({"statement": statement, "parameters": parameters}).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Basic {credentials}"},
    )
    try:
        with urlopen(request, timeout=settings.retrieval_timeout_seconds) as response:
            payload = json.loads(response.read())
    except (HTTPError, TimeoutError, URLError, OSError) as exc:
        raise RuntimeError("Neo4j is unavailable") from exc
    if payload.get("errors"):
        raise RuntimeError("Neo4j rejected a graph index operation")
    return payload


def index_graph(db: Session, ingestion: Ingestion) -> str:
    """Project one immutable ingestion snapshot and its provenance into Neo4j."""
    settings = get_settings()
    if not settings.neo4j_url:
        return "disabled"
    symbols = db.execute(
        select(Symbol, SourceFile)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(SourceFile.ingestion_id == ingestion.id)
        .order_by(SourceFile.path, Symbol.start_line)
    ).all()
    relations = db.execute(
        select(Relationship).where(Relationship.ingestion_id == ingestion.id)
    ).scalars().all()
    _neo4j_query(
        "MERGE (r:CodeRepository {id: $repository_id}) "
        "MERGE (r)-[:HAS_SNAPSHOT]->(s:CodeSnapshot {id: $ingestion_id}) "
        "SET s.commit_hash = $commit_hash, s.created_at = $created_at",
        {
            "repository_id": ingestion.repository_id,
            "ingestion_id": ingestion.id,
            "commit_hash": ingestion.commit_hash,
            "created_at": (
                ingestion.completed_at.isoformat() if ingestion.completed_at else ""
            ),
        },
    )
    for offset in range(0, len(symbols), 500):
        batch = symbols[offset : offset + 500]
        rows = [{
            "id": symbol.id, "name": symbol.name, "qualified_name": symbol.qualified_name,
            "kind": symbol.kind, "language": symbol.language, "path": source.path,
            "start_line": symbol.start_line, "end_line": symbol.end_line,
        } for symbol, source in batch]
        _neo4j_query(
            "MATCH (s:CodeSnapshot {id: $ingestion_id}) UNWIND $symbols AS row "
            "MERGE (n:CodeSymbol {id: row.id}) SET n += row "
            "MERGE (s)-[:CONTAINS]->(n)",
            {"ingestion_id": ingestion.id, "symbols": rows},
        )
    for offset in range(0, len(relations), 500):
        rows = [{
            "id": relation.id, "source_id": relation.source_symbol_id,
            "target_id": relation.target_symbol_id, "kind": relation.kind,
            "confidence": relation.confidence, "start_line": relation.start_line,
            "end_line": relation.end_line, "evidence": relation.evidence,
        } for relation in relations[offset : offset + 500]]
        _neo4j_query(
            "UNWIND $relations AS row MATCH (source:CodeSymbol {id: row.source_id}) "
            "FOREACH (_ IN CASE WHEN row.target_id IS NOT NULL THEN [1] ELSE [] END | "
            "MERGE (target:CodeSymbol {id: row.target_id}) "
            "MERGE (source)-[edge:CODE_RELATIONSHIP {id: row.id}]->(target) SET edge += row) "
            "FOREACH (_ IN CASE WHEN row.target_id IS NULL THEN [1] ELSE [] END | "
            "MERGE (target:UnresolvedCodeReference {id: row.id}) SET target += row "
            "MERGE (source)-[:REFERENCES_UNRESOLVED {id: row.id}]->(target))",
            {"relations": rows},
        )
    return "ready"


def graph_edges_for_frontier(
    ingestion_id: str, frontier: set[str], limit: int
) -> list[dict]:
    """Read resolved and unresolved provenance edges touching a bounded frontier."""
    result = _neo4j_query(
        "CALL { "
        "MATCH (snapshot:CodeSnapshot {id: $ingestion_id})-[:CONTAINS]->(source:CodeSymbol) "
        "MATCH (snapshot)-[:CONTAINS]->(target:CodeSymbol) "
        "MATCH (source)-[edge:CODE_RELATIONSHIP]->(target) "
        "WHERE source.id IN $frontier OR target.id IN $frontier "
        "RETURN edge.id AS id, source.id AS source_symbol_id, target.id AS target_symbol_id, "
        "edge.kind AS kind, edge.confidence AS confidence, source.path AS path, "
        "edge.start_line AS start_line, edge.end_line AS end_line, edge.evidence AS evidence, "
        "source.qualified_name AS source_name, source.kind AS source_kind, "
        "source.language AS source_language, source.start_line AS source_start_line, "
        "source.end_line AS source_end_line, source.path AS source_path, "
        "target.qualified_name AS target_name, target.kind AS target_kind, "
        "target.language AS target_language, target.start_line AS target_start_line, "
        "target.end_line AS target_end_line, target.path AS target_path "
        "UNION ALL "
        "MATCH (snapshot:CodeSnapshot {id: $ingestion_id})-[:CONTAINS]->(source:CodeSymbol) "
        "MATCH (source)-[edge:REFERENCES_UNRESOLVED]->(target:UnresolvedCodeReference) "
        "WHERE source.id IN $frontier "
        "RETURN edge.id AS id, source.id AS source_symbol_id, null AS target_symbol_id, "
        "target.kind AS kind, target.confidence AS confidence, source.path AS path, "
        "target.start_line AS start_line, target.end_line AS end_line, "
        "target.evidence AS evidence, "
        "source.qualified_name AS source_name, source.kind AS source_kind, "
        "source.language AS source_language, source.start_line AS source_start_line, "
        "source.end_line AS source_end_line, source.path AS source_path, "
        "null AS target_name, null AS target_kind, null AS target_language, "
        "null AS target_start_line, null AS target_end_line, null AS target_path "
        "} RETURN * LIMIT $limit",
        {"ingestion_id": ingestion_id, "frontier": list(frontier), "limit": limit},
    )
    data = result.get("data", {})
    fields = data.get("fields", [])
    return [dict(zip(fields, values, strict=False)) for values in data.get("values", [])]


def index_ingestion(db: Session, ingestion: Ingestion) -> dict[str, str]:
    """Populate configured derived indexes. Failures stay isolated from canonical ingestion."""
    settings = get_settings()
    rows = db.execute(
        select(Symbol, SourceFile)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(SourceFile.ingestion_id == ingestion.id)
        .order_by(SourceFile.path, Symbol.start_line)
    ).all()
    documents = [
        {
            "id": symbol.id,
            "repository_id": ingestion.repository_id,
            "ingestion_id": ingestion.id,
            "commit_hash": ingestion.commit_hash,
            "symbol_id": symbol.id,
            "path": source_file.path,
            "language": symbol.language,
            "kind": symbol.kind,
            "name": symbol.name,
            "qualified_name": symbol.qualified_name,
            "start_line": symbol.start_line,
            "end_line": symbol.end_line,
            "source": symbol.source,
        }
        for symbol, source_file in rows
    ]
    states = {"opensearch": "disabled", "qdrant": "disabled", "neo4j": "disabled"}

    if settings.neo4j_url:
        try:
            states["neo4j"] = index_graph(db, ingestion)
        except RuntimeError as exc:
            logger.warning("Neo4j indexing failed for ingestion %s: %s", ingestion.id, exc)
            states["neo4j"] = "unavailable"

    if settings.opensearch_url:
        try:
            _opensearch_index()
            base = settings.opensearch_url.rstrip("/")
            for offset in range(0, len(documents), 200):
                batch = documents[offset : offset + 200]
                body = "".join(
                    f'{json.dumps({"index": {"_id": doc["id"]}})}\n{json.dumps(doc)}\n'
                    for doc in batch
                ).encode()
                request = Request(
                    f"{base}/{_OPENSEARCH_INDEX}/_bulk?refresh=wait_for",
                    data=body,
                    method="POST",
                    headers={"Content-Type": "application/x-ndjson"},
                )
                with urlopen(request, timeout=settings.retrieval_timeout_seconds) as response:
                    result = json.loads(response.read())
                if result.get("errors"):
                    raise RuntimeError("OpenSearch reported one or more document indexing errors")
            states["opensearch"] = "ready"
        except (HTTPError, TimeoutError, URLError, OSError, RuntimeError, ValueError) as exc:
            states["opensearch"] = "error"
            logger.warning("OpenSearch indexing failed for ingestion %s: %s", ingestion.id, exc)

    if settings.qdrant_url and settings.ollama_url and documents:
        try:
            for offset in range(0, len(documents), 32):
                batch = documents[offset : offset + 32]
                texts = [
                    f"{doc['path']} {doc['language']} {doc['name']} "
                    f"{doc['qualified_name']}\n{doc['source']}"
                    for doc in batch
                ]
                vectors = _ollama_embeddings(texts)
                collection = _qdrant_collection(len(vectors[0]))
                points = [
                    {
                        "id": doc["id"],
                        "vector": vector,
                        "payload": {key: value for key, value in doc.items() if key != "id"},
                    }
                    for doc, vector in zip(batch, vectors, strict=True)
                ]
                _request_json(
                    f"{settings.qdrant_url.rstrip('/')}/collections/{collection}/points?wait=true",
                    "PUT",
                    {"points": points},
                )
            states["qdrant"] = "ready"
        except (HTTPError, TimeoutError, URLError, OSError, RuntimeError, ValueError) as exc:
            states["qdrant"] = "error"
            logger.warning("Qdrant indexing failed for ingestion %s: %s", ingestion.id, exc)
    elif settings.qdrant_url:
        states["qdrant"] = "waiting_for_ollama"

    return states


def search_opensearch(repository_id: str, commit_hash: str, query: str, limit: int) -> list[dict]:
    settings = get_settings()
    base = settings.opensearch_url.rstrip("/")
    if not base:
        return []
    response = _request_json(
        f"{base}/{_OPENSEARCH_INDEX}/_search",
        "POST",
        {
            "size": limit,
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"repository_id": repository_id}},
                        {"term": {"commit_hash": commit_hash}},
                    ],
                    "must": [
                        {
                            "multi_match": {
                                "query": query,
                                "fields": ["name^4", "qualified_name^3", "path^2", "source"],
                                "type": "best_fields",
                            }
                        }
                    ],
                }
            },
        },
    )
    hits = response.get("hits", {}).get("hits", []) if response else []
    return [hit.get("_source", {}) | {"_score": hit.get("_score", 0)} for hit in hits]


def search_qdrant(repository_id: str, commit_hash: str, query: str, limit: int) -> list[dict]:
    settings = get_settings()
    if not settings.qdrant_url or not settings.ollama_url:
        return []
    vector = _ollama_embeddings([query])[0]
    collection = _qdrant_collection(len(vector))
    response = _request_json(
        f"{settings.qdrant_url.rstrip('/')}/collections/{collection}/points/query",
        "POST",
        {
            "query": vector,
            "filter": {
                "must": [
                    {"key": "repository_id", "match": {"value": repository_id}},
                    {"key": "commit_hash", "match": {"value": commit_hash}},
                ]
            },
            "limit": limit,
            "with_payload": True,
        },
    )
    result = response.get("result", {}) if response else {}
    points = result.get("points", result if isinstance(result, list) else [])
    return [point.get("payload", {}) | {"_score": point.get("score", 0)} for point in points]
