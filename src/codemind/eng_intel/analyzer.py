"""Engineering intelligence analyzer for churn, tech debt, CODEOWNERS, drift, and contracts."""

import fnmatch
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from git import Repo as GitRepo
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from codemind.codeintel.analytics import analyze_codebase_xray
from codemind.codeintel.resolver import extract_route_traces
from codemind.models import (
    ArchitectureRule,
    CodeOwnershipRule,
    EngineeringSnapshot,
    Ingestion,
    Relationship,
    Repository,
    SourceFile,
    Symbol,
)

_BUGFIX_RE = re.compile(
    r"\b(fix|fixes|fixed|bug|hotfix|revert|crash|error|regression|incident|patch)\b",
    re.IGNORECASE,
)
_SIGNATURE_RE = re.compile(r"^\s*(?:async\s+)?(?:def|function)\s+[A-Za-z0-9_]+\s*\(([^)]*)\)")
# GitLab-style CODEOWNERS section headers, e.g. "[Docs]", "^[Optional]" or "[Docs][2] @team".
_CODEOWNERS_SECTION_RE = re.compile(r"^\^?\[[^\]]*\]")


def parse_codeowners_text(
    content: str, *, source_path: str = ".github/CODEOWNERS"
) -> list[dict[str, Any]]:
    """Parse CODEOWNERS file rules preserving line order (last match wins)."""
    parsed: list[dict[str, Any]] = []
    for idx, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if _CODEOWNERS_SECTION_RE.match(line):
            # Section headers group rules; they are not path patterns.
            continue
        parts = line.split()
        if not parts:
            continue
        pattern = parts[0]
        owners = [tok for tok in parts[1:] if tok]
        if not owners:
            # A rule with no owners would clear ownership for every path it matches.
            continue
        parsed.append(
            {
                "pattern": pattern,
                "owners": owners,
                "source_path": source_path,
                "line_number": idx,
            }
        )
    return parsed


def match_codeowners(path: str, rules: list[CodeOwnershipRule]) -> list[str]:
    """Match a repository-relative path using GitHub last-match-wins CODEOWNERS semantics."""
    norm = path.replace("\\", "/").lstrip("/")
    matched_owners: list[str] = []
    for rule in rules:
        pat = rule.pattern.strip()
        if pat == "*":
            matched_owners = json.loads(rule.owners_json or "[]")
            continue
        anchored = pat.startswith("/")
        clean = pat.lstrip("/")
        if clean.endswith("/"):
            if norm.startswith(clean) or (not anchored and f"/{clean}" in f"/{norm}"):
                matched_owners = json.loads(rule.owners_json or "[]")
        elif anchored:
            if fnmatch.fnmatch(norm, clean):
                matched_owners = json.loads(rule.owners_json or "[]")
        else:
            if (
                fnmatch.fnmatch(norm, clean)
                or fnmatch.fnmatch(Path(norm).name, clean)
                or fnmatch.fnmatch(norm, f"*/{clean}")
            ):
                matched_owners = json.loads(rule.owners_json or "[]")
    return matched_owners


def sync_codeowners(
    db: Session,
    repo: Repository,
    *,
    commit_hash: str | None = None,
    explicit_content: str | None = None,
    source_path: str = ".github/CODEOWNERS",
) -> list[CodeOwnershipRule]:
    """Load CODEOWNERS from repository Git tree or explicit payload and persist rules."""
    content = explicit_content
    resolved_source = source_path
    if content is None and repo.source_type == "local" and Path(repo.source).is_dir():
        try:
            git_repo = GitRepo(repo.source, search_parent_directories=False)
            commit = git_repo.commit(commit_hash or "HEAD")
            for candidate in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
                try:
                    blob = commit.tree / candidate
                    content = blob.data_stream.read().decode("utf-8", errors="replace")
                    resolved_source = candidate
                    break
                except KeyError:
                    continue
        except Exception:
            content = None

    if content is None:
        return list(
            db.scalars(
                select(CodeOwnershipRule)
                .where(CodeOwnershipRule.repository_id == repo.id)
                .order_by(CodeOwnershipRule.line_number.asc())
            )
        )

    parsed = parse_codeowners_text(content, source_path=resolved_source)
    db.execute(delete(CodeOwnershipRule).where(CodeOwnershipRule.repository_id == repo.id))
    rows: list[CodeOwnershipRule] = []
    for item in parsed:
        row = CodeOwnershipRule(
            repository_id=repo.id,
            pattern=item["pattern"],
            owners_json=json.dumps(item["owners"]),
            source_path=item["source_path"],
            line_number=item["line_number"],
        )
        db.add(row)
        rows.append(row)
    db.commit()
    return rows


def mine_git_history_metrics(
    repo: Repository, *, commit_hash: str | None = None, max_commits: int = 100
) -> tuple[dict[str, dict[str, Any]], int, int]:
    """Mine real per-file change frequency and bug-fix commit history from Git."""
    per_file: dict[str, dict[str, Any]] = {}
    total_commits = 0
    total_bugfixes = 0

    if repo.source_type != "local" or not Path(repo.source).is_dir():
        return per_file, total_commits, total_bugfixes

    git_repo = GitRepo(repo.source, search_parent_directories=False)
    rev = commit_hash or "HEAD"
    try:
        commits = list(git_repo.iter_commits(rev, max_count=max_commits))
    except Exception:
        return per_file, total_commits, total_bugfixes

    for commit in commits:
        total_commits += 1
        msg = (commit.message or "").strip()
        is_bugfix = bool(_BUGFIX_RE.search(msg))
        if is_bugfix:
            total_bugfixes += 1
        author = (commit.author.name if commit.author else "") or "unknown"
        ts = datetime.fromtimestamp(commit.committed_date, tz=UTC).isoformat()
        try:
            changed_paths = list(commit.stats.files.keys())
        except Exception:
            changed_paths = []

        for raw_path in changed_paths:
            norm = raw_path.replace("\\", "/")
            entry = per_file.setdefault(
                norm,
                {
                    "path": norm,
                    "change_count": 0,
                    "bugfix_commits": 0,
                    "authors": set(),
                    "last_touched_at": ts,
                    "recent_bug_messages": [],
                },
            )
            entry["change_count"] += 1
            if is_bugfix:
                entry["bugfix_commits"] += 1
                if len(entry["recent_bug_messages"]) < 3:
                    entry["recent_bug_messages"].append(
                        f"{commit.hexsha[:7]}: {msg.splitlines()[0][:80]}"
                    )
            entry["authors"].add(author)

    for entry in per_file.values():
        entry["author_count"] = len(entry["authors"])
        entry["authors"] = sorted(entry["authors"])[:8]

    return per_file, total_commits, total_bugfixes


def _detect_architecture_drift(
    db: Session,
    repo: Repository,
    target_ingestion: Ingestion,
    base_ingestion: Ingestion | None,
) -> list[dict[str, Any]]:
    rules = list(
        db.scalars(
            select(ArchitectureRule).where(
                ArchitectureRule.repository_id == repo.id,
                ArchitectureRule.is_active.is_(True),
            )
        )
    )
    if not rules:
        return []

    def _eval_ingestion(ing: Ingestion) -> dict[tuple[str, str, str], dict[str, Any]]:
        files = {
            f.id: f
            for f in db.scalars(select(SourceFile).where(SourceFile.ingestion_id == ing.id))
        }
        syms = {
            s.id: s
            for s in db.scalars(
                select(Symbol)
                .join(SourceFile, Symbol.file_id == SourceFile.id)
                .where(SourceFile.ingestion_id == ing.id)
            )
        }
        edges = list(db.scalars(select(Relationship).where(Relationship.ingestion_id == ing.id)))
        found: dict[tuple[str, str, str], dict[str, Any]] = {}
        for rule in rules:
            for edge in edges:
                src_sym = syms.get(edge.source_symbol_id)
                if not src_sym or src_sym.file_id not in files:
                    continue
                src_file = files[src_sym.file_id]
                if not fnmatch.fnmatch(src_file.path, rule.source_pattern):
                    continue
                tgt_sym = syms.get(edge.target_symbol_id or "")
                tgt_file = files.get(tgt_sym.file_id) if tgt_sym else None
                tgt_cands = [edge.evidence or ""]
                if tgt_sym:
                    tgt_cands.append(tgt_sym.qualified_name)
                if tgt_file:
                    tgt_cands.append(tgt_file.path)
                if any(fnmatch.fnmatch(c, rule.forbidden_target_pattern) for c in tgt_cands):
                    tgt_label = (
                        tgt_file.path
                        if tgt_file
                        else (tgt_sym.qualified_name if tgt_sym else edge.evidence)
                    )
                    key = (rule.id, src_sym.qualified_name, tgt_label)
                    found[key] = {
                        "rule_id": rule.id,
                        "rule_name": rule.name,
                        "severity": rule.severity,
                        "source_path": src_file.path,
                        "source_symbol": src_sym.qualified_name,
                        "target": tgt_label,
                        "start_line": edge.start_line,
                        "end_line": edge.end_line,
                    }
        return found

    target_violations = _eval_ingestion(target_ingestion)
    base_keys = set(_eval_ingestion(base_ingestion).keys()) if base_ingestion else set()
    drift: list[dict[str, Any]] = []
    for key, item in target_violations.items():
        status = "preexisting" if key in base_keys else ("new" if base_ingestion else "active")
        drift.append({**item, "drift_status": status})
    return drift[:50]


def _extract_signature_str(source: str) -> str:
    first_lines = source.splitlines()[:6]
    for line in first_lines:
        m = _SIGNATURE_RE.match(line)
        if m:
            return m.group(1).strip()
    return ""


def _detect_contract_changes(
    db: Session, base_ingestion: Ingestion | None, target_ingestion: Ingestion
) -> list[dict[str, Any]]:
    if base_ingestion is None or base_ingestion.id == target_ingestion.id:
        return []

    def _route_map(ing: Ingestion) -> dict[tuple[str, str], dict[str, Any]]:
        traces = extract_route_traces(db, ing)
        sym_ids = [t["handler"]["symbol_id"] for t in traces if t.get("handler")]
        sym_sources = {}
        if sym_ids:
            for s in db.scalars(select(Symbol).where(Symbol.id.in_(sym_ids))):
                sym_sources[s.id] = _extract_signature_str(s.source)
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for t in traces:
            h = t.get("handler") or {}
            sig = sym_sources.get(h.get("symbol_id", ""), "")
            out[(t["method"], t["route"])] = {
                "method": t["method"],
                "route": t["route"],
                "handler": h.get("name", ""),
                "path": h.get("path", ""),
                "start_line": h.get("start_line", 1),
                "signature": sig,
            }
        return out

    base_map = _route_map(base_ingestion)
    target_map = _route_map(target_ingestion)
    changes: list[dict[str, Any]] = []
    for key in sorted(set(base_map) | set(target_map)):
        in_base = key in base_map
        in_target = key in target_map
        if in_target and not in_base:
            t = target_map[key]
            changes.append({**t, "change_type": "added_endpoint", "breaking": False})
        elif in_base and not in_target:
            b = base_map[key]
            changes.append({**b, "change_type": "removed_endpoint", "breaking": True})
        else:
            b, t = base_map[key], target_map[key]
            if b["signature"] != t["signature"]:
                changes.append(
                    {
                        **t,
                        "previous_signature": b["signature"],
                        "change_type": "signature_changed",
                        "breaking": True,
                    }
                )
    return changes


def analyze_engineering_intelligence(
    db: Session,
    repo: Repository,
    target_ingestion: Ingestion,
    *,
    base_ingestion: Ingestion | None = None,
    max_commits: int = 100,
) -> EngineeringSnapshot:
    """Compute hotspots, bug-fix history, CODEOWNERS gaps, tech debt, drift, and contracts."""
    commit_hash = target_ingestion.commit_hash or ""
    xray = analyze_codebase_xray(db, target_ingestion)

    rules = list(
        db.scalars(
            select(CodeOwnershipRule)
            .where(CodeOwnershipRule.repository_id == repo.id)
            .order_by(CodeOwnershipRule.line_number.asc())
        )
    )
    if not rules:
        rules = sync_codeowners(db, repo, commit_hash=commit_hash)

    churn_map, total_commits, total_bugfixes = mine_git_history_metrics(
        repo, commit_hash=commit_hash, max_commits=max_commits
    )

    files = list(
        db.scalars(select(SourceFile).where(SourceFile.ingestion_id == target_ingestion.id))
    )
    symbol_counts_by_file: dict[str, int] = {}
    for s in db.scalars(
        select(Symbol)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(SourceFile.ingestion_id == target_ingestion.id, Symbol.kind != "module")
    ):
        symbol_counts_by_file[s.file_id] = symbol_counts_by_file.get(s.file_id, 0) + 1

    unres_by_path = {
        item["path"]: item["unresolved_calls"] for item in xray.get("unresolved_files", [])
    }

    hotspots: list[dict[str, Any]] = []
    ownership_gaps: list[dict[str, Any]] = []
    for sf in files:
        norm = sf.path.replace("\\", "/")
        churn = churn_map.get(norm, {})
        owners = match_codeowners(norm, rules)
        if not owners:
            ownership_gaps.append(
                {
                    "path": sf.path,
                    "language": sf.language,
                    "symbols": symbol_counts_by_file.get(sf.id, 0),
                    "reason": "No matching CODEOWNERS rule",
                }
            )
        change_count = int(churn.get("change_count", 0))
        bugfix_count = int(churn.get("bugfix_commits", 0))
        sym_count = symbol_counts_by_file.get(sf.id, 0)
        hotspots.append(
            {
                "path": sf.path,
                "language": sf.language,
                "change_count": change_count,
                "bugfix_commits": bugfix_count,
                "author_count": int(churn.get("author_count", 0)),
                "authors": churn.get("authors", []),
                "symbol_count": sym_count,
                "unresolved_calls": int(unres_by_path.get(sf.path, 0)),
                "owners": owners,
                "recent_bug_messages": churn.get("recent_bug_messages", []),
            }
        )

    hotspots.sort(
        key=lambda item: (
            -item["bugfix_commits"],
            -item["change_count"],
            -item["symbol_count"],
            item["path"],
        )
    )

    tech_debt: list[dict[str, Any]] = []
    for comp in xray.get("hotspots", [])[:12]:
        lines_n = int(comp.get("line_count", 0))
        calls_n = int(comp.get("fan_out", 0))
        sym_name = comp.get("name", comp.get("path", ""))
        if lines_n >= 60 or calls_n >= 8:
            tech_debt.append(
                {
                    "category": "high_complexity_symbol",
                    "severity": "high" if lines_n >= 120 else "medium",
                    "title": f"{sym_name} ({lines_n} lines, {calls_n} calls)",
                    "path": comp["path"],
                    "symbol_id": comp["symbol_id"],
                    "start_line": comp["start_line"],
                    "end_line": comp["end_line"],
                }
            )
    for h in hotspots[:12]:
        if h["bugfix_commits"] >= 2 or (h["change_count"] >= 4 and h["unresolved_calls"] >= 5):
            tech_debt.append(
                {
                    "category": "bug_churn_hotspot",
                    "severity": "high" if h["bugfix_commits"] >= 3 else "medium",
                    "title": (
                        f"{h['path']} ({h['change_count']} changes, "
                        f"{h['bugfix_commits']} bugfix commit(s))"
                    ),
                    "path": h["path"],
                    "symbol_id": None,
                    "start_line": 1,
                    "end_line": 1,
                }
            )
    for orph in xray.get("orphans", [])[:8]:
        orph_name = orph.get("name") or orph.get("path", "")
        tech_debt.append(
            {
                "category": "orphan_symbol",
                "severity": "low",
                "title": f"Zero indexed callers: {orph_name}",
                "path": orph["path"],
                "symbol_id": orph["symbol_id"],
                "start_line": orph["start_line"],
                "end_line": orph["end_line"],
            }
        )

    drift = _detect_architecture_drift(db, repo, target_ingestion, base_ingestion)
    contracts = _detect_contract_changes(db, base_ingestion, target_ingestion)

    summary = {
        "files_analyzed": len(files),
        "commits_scanned": total_commits,
        "bugfix_commits_scanned": total_bugfixes,
        "codeowners_rules": len(rules),
        "ownership_gaps": len(ownership_gaps),
        "tech_debt_items": len(tech_debt),
        "architecture_drift_items": len(drift),
        "contract_changes": len(contracts),
    }

    snapshot = EngineeringSnapshot(
        repository_id=repo.id,
        ingestion_id=target_ingestion.id,
        commit_hash=commit_hash,
        hotspots_json=json.dumps(hotspots[:30]),
        tech_debt_json=json.dumps(tech_debt[:30]),
        ownership_gaps_json=json.dumps(ownership_gaps[:50]),
        architecture_drift_json=json.dumps(drift),
        contract_changes_json=json.dumps(contracts),
        summary_json=json.dumps(summary),
    )
    db.add(snapshot)
    db.commit()
    db.refresh(snapshot)
    return snapshot
