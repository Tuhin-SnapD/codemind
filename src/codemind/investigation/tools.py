"""Bounded read-only retrieval, graph, trace, and source span tools for investigations."""

import re
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from codemind.codeintel.resolver import extract_route_traces
from codemind.models import Ingestion, Relationship, SourceFile, Symbol
from codemind.retrieval import graph_edges_for_frontier, search_opensearch, search_qdrant

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./:-]*")
_STOP_WORDS = frozenset(
    {
        "what",
        "where",
        "when",
        "which",
        "who",
        "why",
        "how",
        "does",
        "the",
        "and",
        "for",
        "from",
        "with",
        "this",
        "that",
        "into",
        "calls",
        "caller",
        "callers",
        "affect",
        "impact",
        "bug",
        "issue",
        "architecture",
        "tests",
        "test",
        "should",
        "run",
        "explain",
    }
)


def classify_question_mode(question: str, requested_mode: str = "auto") -> str:
    """Determine bounded investigation mode from explicit option or keywords."""
    if requested_mode != "auto":
        return requested_mode
    q = question.lower()
    if any(w in q for w in ("bug", "error", "fail", "crash", "exception", "broken", "why")):
        return "bug"
    if any(w in q for w in ("test", "coverage", "pytest", "unit")):
        return "tests"
    if any(w in q for w in ("architecture", "layer", "module", "design", "route", "flow")):
        return "architecture"
    if any(w in q for w in ("impact", "change", "modify", "break", "blast")):
        return "impact"
    if any(w in q for w in ("caller", "who uses", "used by", "call site")):
        return "callers"
    if any(w in q for w in ("define", "definition", "where is", "what is")):
        return "definition"
    return "search"


def tool_search_code(
    db: Session,
    repo_id: str,
    ingestion: Ingestion,
    question: str,
    *,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Bounded commit-scoped symbol + lexical + optional OpenSearch/Qdrant hybrid search."""
    raw_tokens = [t.lower() for t in _TOKEN_RE.findall(question)]
    terms = [t for t in raw_tokens if len(t) >= 2 and t not in _STOP_WORDS] or raw_tokens[:6]
    if not terms:
        return []

    rows = db.execute(
        select(Symbol, SourceFile)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(SourceFile.ingestion_id == ingestion.id)
    ).all()

    scored: dict[str, tuple[float, dict[str, Any]]] = {}
    for sym, sf in rows:
        name_blob = f"{sym.name} {sym.qualified_name} {sf.path}".lower()
        src_low = sym.source.lower()
        score = sum(
            (4.0 if sym.name.lower() == term else 0.0)
            + 2.5 * name_blob.count(term)
            + 0.6 * src_low.count(term)
            for term in terms
        )
        if sym.kind == "module":
            score *= 0.45
        if score > 0:
            scored[sym.id] = (
                score,
                {
                    "symbol_id": sym.id,
                    "name": sym.name,
                    "qualified_name": sym.qualified_name,
                    "kind": sym.kind,
                    "path": sf.path,
                    "start_line": sym.start_line,
                    "end_line": sym.end_line,
                    "excerpt": sym.source[:1200],
                    "reason": "symbol/lexical match",
                },
            )

    # Fuse optional OpenSearch + Qdrant channels via reciprocal rank fusion
    query_str = " ".join(terms[:8])
    os_hits = search_opensearch(repo_id, ingestion.commit_hash or "", query_str, limit)
    qd_hits = search_qdrant(repo_id, ingestion.commit_hash or "", query_str, limit)
    for channel_name, channel_hits in (("opensearch", os_hits), ("qdrant", qd_hits)):
        for rank, item in enumerate(channel_hits, start=1):
            sid = item.get("symbol_id")
            if not sid:
                continue
            rrf = 3.0 / (60 + rank)
            if sid in scored:
                prev_score, rec = scored[sid]
                scored[sid] = (prev_score + rrf, rec)
            else:
                scored[sid] = (
                    rrf,
                    {
                        "symbol_id": sid,
                        "name": item.get("name", ""),
                        "qualified_name": item.get("qualified_name", ""),
                        "kind": item.get("kind", "symbol"),
                        "path": item.get("path", ""),
                        "start_line": int(item.get("start_line") or 1),
                        "end_line": int(item.get("end_line") or 1),
                        "excerpt": str(item.get("source") or "")[:1200],
                        "reason": f"{channel_name} retrieval match",
                    },
                )

    ranked = sorted(scored.values(), key=lambda x: (-x[0], x[1]["path"], x[1]["start_line"]))
    return [item[1] for item in ranked[:limit]]


def tool_traverse_graph(
    db: Session,
    ingestion: Ingestion,
    focus_symbol_ids: list[str],
    *,
    max_edges: int = 40,
) -> dict[str, Any]:
    """Bounded 2-hop upstream caller & downstream callee graph inspection."""
    if not focus_symbol_ids:
        return {"callers": [], "callees": [], "caller_count": 0, "callee_count": 0}

    frontier = set(focus_symbol_ids[:4])
    visited = set(frontier)
    edges: list[dict[str, Any]] = []
    try:
        edges = graph_edges_for_frontier(ingestion.id, frontier, max_edges)
    except Exception:
        from sqlalchemy import or_

        sql_edges = db.scalars(
            select(Relationship)
            .where(
                Relationship.ingestion_id == ingestion.id,
                or_(
                    Relationship.source_symbol_id.in_(frontier),
                    Relationship.target_symbol_id.in_(frontier),
                ),
            )
            .limit(max_edges)
        ).all()
        edges = [
            {
                "source_symbol_id": edge.source_symbol_id,
                "target_symbol_id": edge.target_symbol_id,
                "kind": edge.kind,
                "confidence": edge.confidence,
                "start_line": edge.start_line,
                "end_line": edge.end_line,
            }
            for edge in sql_edges
        ]

    symbol_ids_needed = set(frontier)
    for edge in edges[:max_edges]:
        if edge.get("source_symbol_id"):
            symbol_ids_needed.add(edge["source_symbol_id"])
        if edge.get("target_symbol_id"):
            symbol_ids_needed.add(edge["target_symbol_id"])

    rows = db.execute(
        select(Symbol, SourceFile)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(SourceFile.ingestion_id == ingestion.id, Symbol.id.in_(symbol_ids_needed))
    ).all()
    sym_map = {sym.id: (sym, sf) for sym, sf in rows}

    callers: list[dict[str, Any]] = []
    callees: list[dict[str, Any]] = []
    for edge in edges[:max_edges]:
        src_id = edge.get("source_symbol_id")
        tgt_id = edge.get("target_symbol_id")
        if tgt_id in visited and src_id in sym_map and src_id not in frontier:
            sym, sf = sym_map[src_id]
            callers.append(
                {
                    "symbol_id": sym.id,
                    "qualified_name": sym.qualified_name,
                    "path": sf.path,
                    "start_line": int(edge.get("start_line") or sym.start_line),
                    "end_line": int(edge.get("end_line") or sym.end_line),
                    "confidence": edge.get("confidence", "resolved"),
                    "excerpt": sym.source[:800],
                    "reason": f"calls focus symbol ({edge.get('kind', 'CALLS')})",
                }
            )
        elif src_id in visited and tgt_id in sym_map and tgt_id not in frontier:
            sym, sf = sym_map[tgt_id]
            callees.append(
                {
                    "symbol_id": sym.id,
                    "qualified_name": sym.qualified_name,
                    "path": sf.path,
                    "start_line": sym.start_line,
                    "end_line": sym.end_line,
                    "confidence": edge.get("confidence", "resolved"),
                    "excerpt": sym.source[:800],
                    "reason": f"called by focus symbol ({edge.get('kind', 'CALLS')})",
                }
            )

    return {
        "callers": callers[:12],
        "callees": callees[:12],
        "caller_count": len(callers),
        "callee_count": len(callees),
    }


def tool_find_related_tests(
    db: Session,
    ingestion: Ingestion,
    candidate_symbol_ids: list[str],
    candidate_paths: list[str],
) -> list[dict[str, Any]]:
    """Find related tests via route traces, call graph edges, and test naming."""
    tests_map: dict[str, dict[str, Any]] = {}
    id_set = set(candidate_symbol_ids)
    for trace in extract_route_traces(db, ingestion):
        handler = trace.get("handler") or {}
        callee_ids = {c["symbol_id"] for c in trace.get("callees", [])}
        if handler.get("symbol_id") in id_set or (callee_ids & id_set):
            for t in trace.get("tests", []):
                tests_map.setdefault(
                    t["symbol_id"],
                    {
                        "symbol_id": t["symbol_id"],
                        "name": t["name"],
                        "path": t["path"],
                        "start_line": t["start_line"],
                        "end_line": t["end_line"],
                        "reason": f"covers route {trace['method']} {trace['route']}",
                    },
                )

    if id_set:
        incoming = db.scalars(
            select(Relationship).where(
                Relationship.ingestion_id == ingestion.id,
                Relationship.target_symbol_id.in_(id_set),
            )
        ).all()
        caller_ids = {e.source_symbol_id for e in incoming}
        if caller_ids:
            caller_rows = db.execute(
                select(Symbol, SourceFile)
                .join(SourceFile, Symbol.file_id == SourceFile.id)
                .where(Symbol.id.in_(caller_ids))
            ).all()
            for sym, sf in caller_rows:
                norm = sf.path.replace("\\", "/").lower()
                if sym.name.startswith("test_") or "/tests/" in f"/{norm}":
                    tests_map.setdefault(
                        sym.id,
                        {
                            "symbol_id": sym.id,
                            "name": sym.qualified_name,
                            "path": sf.path,
                            "start_line": sym.start_line,
                            "end_line": sym.end_line,
                            "reason": "directly calls matched symbol",
                        },
                    )

    stems = {Path(p).stem for p in candidate_paths if p}
    if stems:
        test_files = db.scalars(
            select(SourceFile).where(SourceFile.ingestion_id == ingestion.id)
        ).all()
        for sf in test_files:
            norm = sf.path.replace("\\", "/").lower()
            if ("test_" in norm or ".test." in norm or "/tests/" in f"/{norm}") and any(
                stem in Path(sf.path).stem for stem in stems
            ):
                tests_map.setdefault(
                    f"file:{sf.path}",
                    {
                        "symbol_id": None,
                        "name": Path(sf.path).name,
                        "path": sf.path,
                        "start_line": 1,
                        "end_line": 1,
                        "reason": "matching test module filename",
                    },
                )

    return list(tests_map.values())[:15]
