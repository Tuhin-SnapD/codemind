"""Bounded multi-step investigation orchestrator and hard citation validator."""

import json
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from codemind.config import get_settings
from codemind.investigation.providers import (
    DeterministicInvestigationProvider,
    ProviderError,
    resolve_provider,
)
from codemind.investigation.tools import (
    classify_question_mode,
    tool_find_related_tests,
    tool_search_code,
    tool_traverse_graph,
)
from codemind.models import (
    Ingestion,
    Investigation,
    InvestigationCitation,
    Repository,
    SourceFile,
)


def validate_citation_span(
    files_by_path: dict[str, SourceFile],
    *,
    commit_hash: str,
    path: str,
    start_line: int,
    end_line: int,
    symbol_id: str | None = None,
    qualified_name: str | None = None,
) -> dict[str, Any] | None:
    """Strictly verify a cited path and 1-based line span against the indexed commit."""
    sf = files_by_path.get(path)
    if sf is None:
        return None
    lines = sf.content.splitlines()
    total = len(lines)
    if total == 0:
        return None
    if start_line < 1 or end_line < start_line or start_line > total:
        return None
    clamped_end = min(end_line, total)
    excerpt = "\n".join(lines[start_line - 1 : clamped_end])
    return {
        "commit_hash": commit_hash,
        "path": path,
        "symbol_id": symbol_id,
        "qualified_name": qualified_name,
        "start_line": start_line,
        "end_line": clamped_end,
        "excerpt": excerpt[:1600],
        "is_valid": True,
    }


def run_investigation_agent(
    db: Session,
    repo: Repository,
    ingestion: Ingestion,
    *,
    question: str,
    mode: str = "auto",
    max_evidence: int = 8,
    provider_preference: str = "auto",
    model: str | None = None,
    user_id: str | None = None,
    http_client: httpx.Client | None = None,
) -> Investigation:
    """Execute bounded multi-step evidence gathering, synthesis, citation check, and save."""
    settings = get_settings()
    max_steps = settings.investigation_max_steps
    resolved_mode = classify_question_mode(question, mode)
    commit_hash = ingestion.commit_hash or ""
    steps: list[dict[str, Any]] = []
    limitations: list[str] = []

    steps.append(
        {
            "step": 1,
            "tool": "classify_question",
            "detail": f"Mode resolved to `{resolved_mode}` on commit {commit_hash[:7]}",
        }
    )

    # Step 2: Commit-scoped hybrid symbol + lexical search
    search_hits = tool_search_code(db, repo.id, ingestion, question, limit=max_evidence)
    steps.append(
        {
            "step": 2,
            "tool": "search_code",
            "hits": len(search_hits),
            "detail": f"Retrieved {len(search_hits)} candidate symbol/source matches",
        }
    )

    # Step 3: Bounded graph traversal around top candidates
    focus_ids = [item["symbol_id"] for item in search_hits[:3] if item.get("symbol_id")]
    graph_summary = (
        tool_traverse_graph(db, ingestion, focus_ids)
        if max_steps >= 3
        else {"callers": [], "callees": [], "caller_count": 0, "callee_count": 0}
    )
    steps.append(
        {
            "step": 3,
            "tool": "traverse_graph",
            "callers": graph_summary["caller_count"],
            "callees": graph_summary["callee_count"],
            "detail": (
                f"Traversed {graph_summary['caller_count']} caller(s) and "
                f"{graph_summary['callee_count']} callee(s)"
            ),
        }
    )

    # Step 4: Test recommendations via routes, call graph, and naming
    candidate_paths = [item["path"] for item in search_hits]
    recommended_tests = (
        tool_find_related_tests(db, ingestion, focus_ids, candidate_paths)
        if max_steps >= 4
        else []
    )
    steps.append(
        {
            "step": 4,
            "tool": "find_related_tests",
            "tests": len(recommended_tests),
            "detail": f"Identified {len(recommended_tests)} related test(s)",
        }
    )

    # Merge & validate raw evidence pool against commit SourceFiles
    files_by_path = {
        sf.path: sf
        for sf in db.scalars(select(SourceFile).where(SourceFile.ingestion_id == ingestion.id))
    }

    evidence_pool: list[dict[str, Any]] = []
    seen_spans: set[tuple[str, int, int]] = set()
    for candidate in search_hits + graph_summary["callers"][:4] + graph_summary["callees"][:4]:
        span_key = (candidate["path"], int(candidate["start_line"]), int(candidate["end_line"]))
        if span_key in seen_spans:
            continue
        validated = validate_citation_span(
            files_by_path,
            commit_hash=commit_hash,
            path=candidate["path"],
            start_line=int(candidate["start_line"]),
            end_line=int(candidate["end_line"]),
            symbol_id=candidate.get("symbol_id"),
            qualified_name=candidate.get("qualified_name"),
        )
        if validated is not None:
            seen_spans.add(span_key)
            validated["reason"] = candidate.get("reason", "evidence")
            evidence_pool.append(validated)
        if len(evidence_pool) >= max_evidence:
            break

    steps.append(
        {
            "step": 5,
            "tool": "validate_evidence_pool",
            "valid_citations": len(evidence_pool),
            "detail": f"Validated {len(evidence_pool)} source span(s) at commit {commit_hash[:7]}",
        }
    )

    # Step 6: Provider synthesis (Ollama or deterministic fallback) + strict verification
    provider, resolution_note = resolve_provider(
        preferred=provider_preference,
        model=model,
        http_client=http_client,
    )
    if resolution_note:
        limitations.append(resolution_note)

    try:
        synth = provider.synthesize(
            question=question,
            mode=resolved_mode,
            commit_hash=commit_hash,
            evidence_pool=evidence_pool,
            graph_summary={
                "caller_count": graph_summary["caller_count"],
                "callee_count": graph_summary["callee_count"],
            },
            recommended_tests=recommended_tests,
        )
        provider_used = synth.provider_used
        model_used = synth.model_name
    except ProviderError as exc:
        limitations.append(
            f"Ollama synthesis failed ({exc}); fell back to deterministic synthesis."
        )
        synth = DeterministicInvestigationProvider().synthesize(
            question=question,
            mode=resolved_mode,
            commit_hash=commit_hash,
            evidence_pool=evidence_pool,
            graph_summary={
                "caller_count": graph_summary["caller_count"],
                "callee_count": graph_summary["callee_count"],
            },
            recommended_tests=recommended_tests,
        )
        provider_used = "ollama_fallback"
        model_used = model or settings.llm_model

    limitations.extend(synth.limitations)

    # Hard Citation Validation Gate:
    # Reject invalid citations & downgrade facts without verified evidence indices to hypotheses!
    validated_citations: list[dict[str, Any]] = list(evidence_pool)
    existing_keys = {
        (c["path"], c["start_line"], c["end_line"]) for c in validated_citations
    }
    rejected_count = 0
    for ref in synth.raw_citation_refs:
        try:
            path = str(ref.get("path") or "")
            sl = int(ref.get("start_line") or 0)
            el = int(ref.get("end_line") or 0)
        except (TypeError, ValueError):
            rejected_count += 1
            continue
        key = (path, sl, el)
        if key in existing_keys:
            continue
        checked = validate_citation_span(
            files_by_path,
            commit_hash=commit_hash,
            path=path,
            start_line=sl,
            end_line=el,
            symbol_id=ref.get("symbol_id"),
            qualified_name=ref.get("qualified_name"),
        )
        if checked is None:
            rejected_count += 1
        else:
            existing_keys.add(key)
            validated_citations.append(checked)

    if rejected_count:
        limitations.append(
            f"Citation validator rejected {rejected_count} unverified/out-of-range citation(s)."
        )

    verified_facts: list[dict[str, Any]] = []
    hypotheses = list(synth.hypotheses)
    for fact in synth.verified_facts:
        indices = [
            idx
            for idx in (fact.get("citation_indices") or [])
            if isinstance(idx, int) and 0 <= idx < len(validated_citations)
        ]
        claim = str(fact.get("claim") or "").strip()
        if not claim:
            continue
        if indices:
            verified_facts.append({"claim": claim, "citation_indices": indices})
        else:
            hypotheses.append(
                {
                    "statement": claim,
                    "confidence": "downgraded_unverified_claim",
                }
            )

    steps.append(
        {
            "step": 6,
            "tool": "citation_validator",
            "verified_facts": len(verified_facts),
            "hypotheses": len(hypotheses),
            "citations": len(validated_citations),
            "detail": (
                f"Verified {len(verified_facts)} fact(s), {len(synth.inferences)} inference(s), "
                f"{len(hypotheses)} hypothesis(es)"
            ),
        }
    )

    status = "completed" if validated_citations else "abstained"
    inv = Investigation(
        repository_id=repo.id,
        ingestion_id=ingestion.id,
        commit_hash=commit_hash,
        question=question,
        mode=resolved_mode,
        provider_used=provider_used,
        model_name=model_used,
        status=status,
        steps_json=json.dumps(steps),
        verified_facts_json=json.dumps(verified_facts),
        inferences_json=json.dumps(synth.inferences),
        hypotheses_json=json.dumps(hypotheses),
        recommended_tests_json=json.dumps(recommended_tests),
        limitations_json=json.dumps(limitations),
        summary=synth.summary or f"Investigation {status} on commit {commit_hash[:7]}.",
        created_by_user_id=user_id,
    )
    db.add(inv)
    db.flush()

    for cit in validated_citations:
        db.add(
            InvestigationCitation(
                investigation_id=inv.id,
                commit_hash=cit["commit_hash"],
                path=cit["path"],
                symbol_id=cit.get("symbol_id"),
                qualified_name=cit.get("qualified_name"),
                start_line=cit["start_line"],
                end_line=cit["end_line"],
                excerpt=cit["excerpt"],
                is_valid=True,
            )
        )

    db.commit()
    db.refresh(inv)
    return inv
