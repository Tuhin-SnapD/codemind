"""Commit-pinned PR diff-to-symbol impact, route tracing, test gaps, and risk engine."""

import difflib
import fnmatch
import json
import re
import subprocess
from collections import deque
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from codemind.codeintel.resolver import extract_route_traces
from codemind.models import (
    ArchitectureRule,
    GitHubPullRequest,
    Ingestion,
    PRAnalysis,
    Relationship,
    Repository,
    SourceFile,
    Symbol,
)

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_DIFF_FILE_RE = re.compile(r"^diff --git a/.+ b/(.+)$")
_TEST_FILE_RE = re.compile(r"(?:^|/)tests?/|test_[^/]+\.|[^/]+\.(?:test|spec)\.")


def _is_test_path(path: str) -> bool:
    return bool(_TEST_FILE_RE.search(path.replace("\\", "/").lower()))


def parse_unified_patch_hunks(patch_text: str) -> list[dict]:
    """Extract added/modified 1-based line ranges from a unified diff patch."""
    hunks: list[dict] = []
    for line in patch_text.splitlines():
        match = _HUNK_RE.match(line)
        if not match:
            continue
        start = int(match.group(1))
        count = int(match.group(2) if match.group(2) is not None else 1)
        if count == 0:
            hunks.append({"start_line": max(1, start), "end_line": max(1, start), "added": 0})
        else:
            hunks.append({"start_line": start, "end_line": start + count - 1, "added": count})
    return hunks


def _git_diff_modified_files(
    repo_path: str, base_commit: str, head_commit: str
) -> list[dict]:
    """Run read-only git diff between two commits in a local repository."""
    if not base_commit or not head_commit or base_commit == head_commit:
        return []
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}|HEAD(?:~\d+)?", base_commit):
        return []
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}|HEAD(?:~\d+)?", head_commit):
        return []

    proc = subprocess.run(
        ["git", "-C", repo_path, "diff", "--unified=0", "--no-color", base_commit, head_commit],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if proc.returncode != 0:
        return []

    files: list[dict] = []
    current_path: str | None = None
    current_hunks: list[dict] = []
    for line in proc.stdout.splitlines():
        f_match = _DIFF_FILE_RE.match(line)
        if f_match:
            if current_path is not None:
                files.append({"path": current_path, "hunks": current_hunks})
            current_path = f_match.group(1).strip()
            current_hunks = []
            continue
        if current_path is not None and line.startswith("@@ "):
            current_hunks.extend(parse_unified_patch_hunks(line))
    if current_path is not None:
        files.append({"path": current_path, "hunks": current_hunks})
    return [f for f in files if f["hunks"] or f["path"]]


def _snapshot_diff_modified_files(
    db: Session, base_ingestion: Ingestion, head_ingestion: Ingestion
) -> list[dict]:
    """Compare stored SourceFile snapshots when two ingestions are indexed."""
    base_files = {
        row.path: row.content
        for row in db.scalars(
            select(SourceFile).where(SourceFile.ingestion_id == base_ingestion.id)
        )
    }
    head_files = {
        row.path: row.content
        for row in db.scalars(
            select(SourceFile).where(SourceFile.ingestion_id == head_ingestion.id)
        )
    }
    modified: list[dict] = []
    for path in sorted(set(base_files) | set(head_files)):
        old_text = base_files.get(path, "")
        new_text = head_files.get(path, "")
        if old_text == new_text:
            continue
        old_lines = old_text.splitlines()
        new_lines = new_text.splitlines()
        matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
        hunks: list[dict] = []
        for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            start = j1 + 1
            end = max(start, j2)
            if not new_lines:
                start, end = 1, 1
            hunks.append({"start_line": start, "end_line": end, "added": max(0, j2 - j1)})
        modified.append({"path": path, "hunks": hunks})
    return modified


def _resolve_ingestion_for_commit(
    db: Session, repository_id: str, commit_prefix: str | None
) -> Ingestion | None:
    if commit_prefix:
        ing = db.scalar(
            select(Ingestion)
            .where(
                Ingestion.repository_id == repository_id,
                Ingestion.state == "succeeded",
                Ingestion.commit_hash.startswith(commit_prefix),
            )
            .order_by(Ingestion.completed_at.desc())
        )
        if ing is not None:
            return ing
    return db.scalar(
        select(Ingestion)
        .where(
            Ingestion.repository_id == repository_id,
            Ingestion.state == "succeeded",
        )
        .order_by(Ingestion.completed_at.desc())
    )


def analyze_pull_request_impact(
    db: Session,
    repo: Repository,
    *,
    pr_number: int | None = None,
    base_commit: str | None = None,
    head_commit: str | None = None,
    patch_files: list[dict] | None = None,
) -> PRAnalysis:
    """Analyze diff hunks against indexed symbols, graph callers, routes, tests, and rules."""
    pr_row: GitHubPullRequest | None = None
    if pr_number is not None:
        pr_row = db.scalar(
            select(GitHubPullRequest).where(
                GitHubPullRequest.repository_id == repo.id,
                GitHubPullRequest.number == pr_number,
            )
        )
        if pr_row is None:
            raise ValueError(f"Pull request #{pr_number} not found for repository")
        base_commit = base_commit or pr_row.base_sha or pr_row.base_ref
        head_commit = head_commit or pr_row.head_sha or pr_row.head_ref

    head_ingestion = _resolve_ingestion_for_commit(db, repo.id, head_commit)
    if head_ingestion is None or not head_ingestion.commit_hash:
        raise ValueError("Repository has no successful indexed commit to analyze")

    base_ingestion = (
        _resolve_ingestion_for_commit(db, repo.id, base_commit) if base_commit else None
    )
    resolved_head = head_commit or head_ingestion.commit_hash
    resolved_base = (
        base_commit
        or (base_ingestion.commit_hash if base_ingestion else "")
        or head_ingestion.commit_hash
    )

    # 1. Compute modified files & line hunks
    modified_files: list[dict] = []
    if patch_files:
        for item in patch_files:
            path = str(item.get("filename") or item.get("path") or "")
            if not path:
                continue
            if item.get("hunks"):
                hunks = list(item["hunks"])
            elif item.get("patch"):
                hunks = parse_unified_patch_hunks(str(item["patch"]))
            else:
                hunks = [{"start_line": 1, "end_line": 1, "added": 0}]
            modified_files.append({"path": path, "hunks": hunks})
    elif (
        base_ingestion is not None
        and base_ingestion.id != head_ingestion.id
    ):
        modified_files = _snapshot_diff_modified_files(db, base_ingestion, head_ingestion)
    elif repo.source_type == "local" and Path(repo.source).is_dir():
        modified_files = _git_diff_modified_files(repo.source, resolved_base, resolved_head)

    # Load full snapshot symbols, files, and resolved relationships for head_ingestion
    file_rows = list(
        db.scalars(select(SourceFile).where(SourceFile.ingestion_id == head_ingestion.id))
    )
    files_by_id = {f.id: f for f in file_rows}
    files_by_path = {f.path: f for f in file_rows}

    symbol_rows = list(
        db.scalars(
            select(Symbol)
            .join(SourceFile, Symbol.file_id == SourceFile.id)
            .where(SourceFile.ingestion_id == head_ingestion.id)
        )
    )
    symbols_by_id = {s.id: s for s in symbol_rows}
    symbols_by_path: dict[str, list[Symbol]] = {}
    for sym in symbol_rows:
        sf = files_by_id.get(sym.file_id)
        if sf is not None:
            symbols_by_path.setdefault(sf.path, []).append(sym)

    rel_rows = list(
        db.scalars(
            select(Relationship).where(Relationship.ingestion_id == head_ingestion.id)
        )
    )
    incoming_calls: dict[str, list[Relationship]] = {}
    outgoing_edges: dict[str, list[Relationship]] = {}
    for edge in rel_rows:
        if edge.target_symbol_id:
            incoming_calls.setdefault(edge.target_symbol_id, []).append(edge)
        outgoing_edges.setdefault(edge.source_symbol_id, []).append(edge)

    # 2. Map modified hunks -> overlapping non-module symbols (fallback to module if needed)
    impacted_symbols_map: dict[str, dict] = {}
    for mod in modified_files:
        path = mod["path"]
        candidates = symbols_by_path.get(path, [])
        non_module = [s for s in candidates if s.kind != "module"]
        for hunk in mod.get("hunks", []):
            hs, he = int(hunk["start_line"]), int(hunk["end_line"])
            matched = [
                s for s in non_module if s.start_line <= he and s.end_line >= hs
            ]
            if not matched:
                matched = [s for s in candidates if s.start_line <= he and s.end_line >= hs]
            for sym in matched:
                if sym.id not in impacted_symbols_map:
                    impacted_symbols_map[sym.id] = {
                        "symbol_id": sym.id,
                        "name": sym.name,
                        "qualified_name": sym.qualified_name,
                        "kind": sym.kind,
                        "path": path,
                        "start_line": sym.start_line,
                        "end_line": sym.end_line,
                        "direct_callers": len(incoming_calls.get(sym.id, [])),
                        "direct_callees": len(
                            [e for e in outgoing_edges.get(sym.id, []) if e.target_symbol_id]
                        ),
                        "is_test": _is_test_path(path),
                    }

    # 3. Bounded 2-hop upstream caller & downstream callee traversal
    upstream_callers: dict[str, dict] = {}
    frontier = deque((sid, 0) for sid in impacted_symbols_map)
    visited = set(impacted_symbols_map)
    while frontier:
        cur_id, depth = frontier.popleft()
        if depth >= 2:
            continue
        for edge in incoming_calls.get(cur_id, []):
            caller_id = edge.source_symbol_id
            caller_sym = symbols_by_id.get(caller_id)
            if caller_sym is None:
                continue
            caller_file = files_by_id.get(caller_sym.file_id)
            if caller_id not in impacted_symbols_map and caller_id not in upstream_callers:
                upstream_callers[caller_id] = {
                    "symbol_id": caller_id,
                    "name": caller_sym.name,
                    "qualified_name": caller_sym.qualified_name,
                    "kind": caller_sym.kind,
                    "path": caller_file.path if caller_file else "",
                    "start_line": caller_sym.start_line,
                    "end_line": caller_sym.end_line,
                    "hop": depth + 1,
                    "is_test": _is_test_path(caller_file.path if caller_file else ""),
                }
            if caller_id not in visited:
                visited.add(caller_id)
                frontier.append((caller_id, depth + 1))

    all_affected_ids = set(impacted_symbols_map) | set(upstream_callers)

    # 4. Affected HTTP routes via existing route tracer
    route_traces = extract_route_traces(db, head_ingestion)
    impacted_routes: list[dict] = []
    for trace in route_traces:
        handler_obj = trace.get("handler") or {}
        handler_id = handler_obj.get("symbol_id")
        callee_ids = {item["symbol_id"] for item in trace.get("callees", [])}
        if handler_id in all_affected_ids or (callee_ids & set(impacted_symbols_map)):
            impacted_routes.append(
                {
                    "method": trace["method"],
                    "route": trace["route"],
                    "handler": handler_obj.get("name", ""),
                    "handler_id": handler_id,
                    "path": handler_obj.get("path", ""),
                    "start_line": handler_obj.get("start_line", 1),
                    "end_line": handler_obj.get("end_line", 1),
                    "tests": trace.get("tests", []),
                }
            )

    # 5. Recommended tests & coverage gap detection
    recommended_tests_map: dict[str, dict] = {}
    for caller in upstream_callers.values():
        if caller["is_test"] and caller["path"]:
            recommended_tests_map[caller["symbol_id"]] = {
                "symbol_id": caller["symbol_id"],
                "name": caller["qualified_name"],
                "path": caller["path"],
                "start_line": caller["start_line"],
                "end_line": caller["end_line"],
                "reason": f"Calls impacted symbol within {caller['hop']} hop(s)",
            }
    for route in impacted_routes:
        for test_ref in route.get("tests", []):
            key = f"route-test:{test_ref.get('symbol_id', test_ref.get('path'))}"
            if key not in recommended_tests_map:
                recommended_tests_map[key] = {
                    "symbol_id": test_ref.get("symbol_id"),
                    "name": test_ref.get("qualified_name") or test_ref.get("name"),
                    "path": test_ref.get("path"),
                    "start_line": test_ref.get("start_line", 1),
                    "end_line": test_ref.get("end_line", 1),
                    "reason": f"Covers affected route {route['method']} {route['route']}",
                }
    for mod in modified_files:
        path = mod["path"]
        if _is_test_path(path):
            recommended_tests_map[f"modified-test:{path}"] = {
                "symbol_id": None,
                "name": Path(path).name,
                "path": path,
                "start_line": 1,
                "end_line": 1,
                "reason": "Test file itself was modified in PR",
            }
        else:
            stem = Path(path).stem
            for cand_path in files_by_path:
                if _is_test_path(cand_path) and stem in Path(cand_path).stem:
                    recommended_tests_map.setdefault(
                        f"filename-test:{cand_path}",
                        {
                            "symbol_id": None,
                            "name": Path(cand_path).name,
                            "path": cand_path,
                            "start_line": 1,
                            "end_line": 1,
                            "reason": f"Matching test suite for {path}",
                        },
                    )

    covered_paths = {t["path"] for t in recommended_tests_map.values() if t.get("path")}
    coverage_gaps: list[dict] = []
    for sym in impacted_symbols_map.values():
        if sym["is_test"] or sym["kind"] == "module":
            continue
        # Check if any test symbol reaches this symbol directly/indirectly or matches module test
        has_test_caller = any(
            c["is_test"]
            and any(
                e.target_symbol_id == sym["symbol_id"]
                for e in outgoing_edges.get(c["symbol_id"], [])
            )
            for c in upstream_callers.values()
        )
        stem = Path(sym["path"]).stem
        has_matching_test_file = any(stem in Path(tp).stem for tp in covered_paths)
        if not has_test_caller and not has_matching_test_file:
            coverage_gaps.append(
                {
                    "symbol_id": sym["symbol_id"],
                    "qualified_name": sym["qualified_name"],
                    "path": sym["path"],
                    "start_line": sym["start_line"],
                    "end_line": sym["end_line"],
                    "reason": (
                        "No indexed test caller or matching test file "
                        "reaches this changed symbol"
                    ),
                }
            )

    # 6. Architecture rule violation detection
    rules = list(
        db.scalars(
            select(ArchitectureRule).where(
                ArchitectureRule.repository_id == repo.id,
                ArchitectureRule.is_active.is_(True),
            )
        )
    )
    violations: list[dict] = []
    modified_path_set = {m["path"] for m in modified_files}
    seen_violations: set[tuple[str, str, str, int]] = set()
    for rule in rules:
        for edge in rel_rows:
            src_sym = symbols_by_id.get(edge.source_symbol_id)
            if src_sym is None:
                continue
            src_file = files_by_id.get(src_sym.file_id)
            if src_file is None:
                continue
            # Check violations on modified files (or whole snapshot if no modified files diff)
            if modified_path_set and src_file.path not in modified_path_set:
                tgt_sym = symbols_by_id.get(edge.target_symbol_id or "")
                tgt_file = files_by_id.get(tgt_sym.file_id) if tgt_sym else None
                if not (tgt_file and tgt_file.path in modified_path_set):
                    continue
            if not fnmatch.fnmatch(src_file.path, rule.source_pattern):
                continue
            tgt_sym = symbols_by_id.get(edge.target_symbol_id or "")
            tgt_file = files_by_id.get(tgt_sym.file_id) if tgt_sym else None
            tgt_candidates = [edge.evidence or ""]
            if tgt_sym is not None:
                tgt_candidates.append(tgt_sym.qualified_name)
            if tgt_file is not None:
                tgt_candidates.append(tgt_file.path)
            if any(
                fnmatch.fnmatch(cand, rule.forbidden_target_pattern) for cand in tgt_candidates
            ):
                tgt_label = (
                    tgt_file.path
                    if tgt_file
                    else (tgt_sym.qualified_name if tgt_sym else edge.evidence)
                )
                sig = (
                    rule.id,
                    src_file.path,
                    tgt_file.path if tgt_file else edge.evidence,
                    edge.start_line,
                )
                if sig in seen_violations:
                    continue
                seen_violations.add(sig)
                default_desc = (
                    f"{rule.source_pattern} must not depend on "
                    f"{rule.forbidden_target_pattern}"
                )
                violations.append(
                    {
                        "rule_id": rule.id,
                        "rule_name": rule.name,
                        "severity": rule.severity,
                        "source_path": src_file.path,
                        "source_symbol": src_sym.qualified_name,
                        "target": tgt_label,
                        "start_line": edge.start_line,
                        "end_line": edge.end_line,
                        "description": rule.description or default_desc,
                    }
                )

    # 7. Explainable deterministic change-risk breakdown (0-100)
    non_test_callers = [c for c in upstream_callers.values() if not c["is_test"]]
    pts_files = min(15, len(modified_files) * 3)
    pts_callers = min(25, len(non_test_callers) * 3)
    pts_routes = min(20, len(impacted_routes) * 5)
    pts_gaps = min(20, len(coverage_gaps) * 5)
    pts_arch = min(20, sum(10 if v["severity"] == "failure" else 5 for v in violations))
    risk_score = min(100, pts_files + pts_callers + pts_routes + pts_gaps + pts_arch)
    if risk_score >= 75:
        risk_level = "critical"
    elif risk_score >= 50:
        risk_level = "high"
    elif risk_score >= 25:
        risk_level = "medium"
    else:
        risk_level = "low"

    risk_breakdown = [
        {
            "factor": "modified_files_breadth",
            "raw_value": len(modified_files),
            "points": pts_files,
            "max_points": 15,
            "explanation": f"{len(modified_files)} modified file(s) in diff",
        },
        {
            "factor": "blast_radius_callers",
            "raw_value": len(non_test_callers),
            "points": pts_callers,
            "max_points": 25,
            "explanation": f"{len(non_test_callers)} production caller(s) within 2 graph hops",
        },
        {
            "factor": "affected_entrypoints",
            "raw_value": len(impacted_routes),
            "points": pts_routes,
            "max_points": 20,
            "explanation": f"{len(impacted_routes)} HTTP entrypoint route(s) transitively touched",
        },
        {
            "factor": "untested_changes",
            "raw_value": len(coverage_gaps),
            "points": pts_gaps,
            "max_points": 20,
            "explanation": f"{len(coverage_gaps)} modified symbol(s) without indexed test coverage",
        },
        {
            "factor": "architecture_violations",
            "raw_value": len(violations),
            "points": pts_arch,
            "max_points": 20,
            "explanation": f"{len(violations)} active architecture boundary violation(s)",
        },
    ]

    impacted_list = sorted(
        list(impacted_symbols_map.values()),
        key=lambda item: (-item["direct_callers"], item["path"], item["start_line"]),
    )
    recommended_list = list(recommended_tests_map.values())[:25]

    summary_lines = [
        f"### CodeMind PR Intelligence (`{resolved_base[:7]}..{resolved_head[:7]}`)",
        f"- **Risk Score:** **{risk_score}/100 ({risk_level.upper()})**",
        (
            f"- **Modified Files:** {len(modified_files)} | "
            f"**Impacted Symbols:** {len(impacted_list)} | "
            f"**Upstream Callers:** {len(non_test_callers)}"
        ),
        (
            f"- **Affected Routes:** {len(impacted_routes)} | "
            f"**Coverage Gaps:** {len(coverage_gaps)} | "
            f"**Architecture Violations:** {len(violations)}"
        ),
    ]

    analysis = PRAnalysis(
        repository_id=repo.id,
        pull_request_id=pr_row.id if pr_row else None,
        pr_number=pr_row.number if pr_row else pr_number,
        base_commit=resolved_base,
        head_commit=head_ingestion.commit_hash,
        base_ingestion_id=base_ingestion.id if base_ingestion else None,
        head_ingestion_id=head_ingestion.id,
        risk_score=risk_score,
        risk_level=risk_level,
        risk_breakdown_json=json.dumps(risk_breakdown),
        modified_files_json=json.dumps(modified_files),
        impacted_symbols_json=json.dumps(impacted_list),
        impacted_routes_json=json.dumps(impacted_routes),
        recommended_tests_json=json.dumps(recommended_list),
        coverage_gaps_json=json.dumps(coverage_gaps),
        architecture_violations_json=json.dumps(violations),
        summary_markdown="\n".join(summary_lines),
    )
    db.add(analysis)
    db.commit()
    db.refresh(analysis)
    return analysis
