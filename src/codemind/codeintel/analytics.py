"""Commit-to-commit symbol/graph diff and codebase X-ray analytics."""

from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from codemind.models import Ingestion, Relationship, SourceFile, Symbol


def _load_snapshot_maps(db: Session, ingestion_id: str):
    files = list(
        db.scalars(select(SourceFile).where(SourceFile.ingestion_id == ingestion_id))
    )
    files_by_path = {f.path: f for f in files}

    symbol_rows = db.execute(
        select(Symbol, SourceFile.path)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(SourceFile.ingestion_id == ingestion_id)
        .order_by(SourceFile.path, Symbol.start_line)
    ).all()
    symbols_by_id: dict[str, tuple[Symbol, str]] = {
        sym.id: (sym, path) for sym, path in symbol_rows
    }
    symbols_by_key: dict[tuple[str, str], Symbol] = {
        (path, sym.stable_key): sym
        for sym, path in symbol_rows
        if sym.kind != "module"
    }

    edges = list(
        db.scalars(
            select(Relationship)
            .where(Relationship.ingestion_id == ingestion_id)
            .order_by(Relationship.start_line)
        )
    )
    caller_counts: Counter[str] = Counter()
    call_edges: dict[tuple[str, str, str, str], dict] = {}
    for edge in edges:
        if edge.kind == "CALLS" and edge.target_symbol_id:
            caller_counts[edge.target_symbol_id] += 1
            src = symbols_by_id.get(edge.source_symbol_id)
            tgt = symbols_by_id.get(edge.target_symbol_id)
            if src and tgt:
                src_sym, src_path = src
                tgt_sym, tgt_path = tgt
                edge_key = (src_path, src_sym.stable_key, tgt_path, tgt_sym.stable_key)
                call_edges.setdefault(
                    edge_key,
                    {
                        "source_name": src_sym.qualified_name,
                        "source_path": src_path,
                        "source_symbol_id": src_sym.id,
                        "target_name": tgt_sym.qualified_name,
                        "target_path": tgt_path,
                        "target_symbol_id": tgt_sym.id,
                        "confidence": edge.confidence,
                        "evidence": edge.evidence,
                        "start_line": edge.start_line,
                    },
                )

    return files_by_path, symbols_by_key, caller_counts, call_edges


def diff_ingestions(db: Session, base: Ingestion, target: Ingestion) -> dict:
    """Compute file, symbol, caller-count, and call-edge drift between two commits."""
    base_files, base_syms, base_callers, base_edges = _load_snapshot_maps(db, base.id)
    target_files, target_syms, target_callers, target_edges = _load_snapshot_maps(db, target.id)

    base_paths = set(base_files)
    target_paths = set(target_files)
    files_added = sorted(target_paths - base_paths)
    files_removed = sorted(base_paths - target_paths)
    files_modified = sorted(
        p
        for p in (base_paths & target_paths)
        if base_files[p].blob_hash != target_files[p].blob_hash
    )

    base_keys = set(base_syms)
    target_keys = set(target_syms)

    symbols_added = []
    for key in sorted(target_keys - base_keys):
        sym = target_syms[key]
        symbols_added.append(
            {
                "symbol_id": sym.id,
                "name": sym.qualified_name,
                "kind": sym.kind,
                "path": key[0],
                "start_line": sym.start_line,
                "end_line": sym.end_line,
                "target_callers": target_callers[sym.id],
            }
        )

    symbols_removed = []
    for key in sorted(base_keys - target_keys):
        sym = base_syms[key]
        symbols_removed.append(
            {
                "name": sym.qualified_name,
                "kind": sym.kind,
                "path": key[0],
                "start_line": sym.start_line,
                "end_line": sym.end_line,
                "base_callers": base_callers[sym.id],
            }
        )

    symbols_modified = []
    for key in sorted(base_keys & target_keys):
        b_sym = base_syms[key]
        t_sym = target_syms[key]
        b_cnt = base_callers[b_sym.id]
        t_cnt = target_callers[t_sym.id]
        if b_sym.source != t_sym.source or b_cnt != t_cnt:
            symbols_modified.append(
                {
                    "symbol_id": t_sym.id,
                    "name": t_sym.qualified_name,
                    "kind": t_sym.kind,
                    "path": key[0],
                    "start_line": t_sym.start_line,
                    "end_line": t_sym.end_line,
                    "source_changed": b_sym.source != t_sym.source,
                    "base_lines": b_sym.end_line - b_sym.start_line + 1,
                    "target_lines": t_sym.end_line - t_sym.start_line + 1,
                    "base_callers": b_cnt,
                    "target_callers": t_cnt,
                    "caller_delta": t_cnt - b_cnt,
                }
            )
    symbols_modified.sort(
        key=lambda item: (
            -abs(item["caller_delta"]),
            not item["source_changed"],
            item["path"],
            item["start_line"],
        )
    )

    edges_added = [target_edges[k] for k in sorted(set(target_edges) - set(base_edges))]
    edges_removed = [base_edges[k] for k in sorted(set(base_edges) - set(target_edges))]

    return {
        "base_commit": base.commit_hash,
        "target_commit": target.commit_hash,
        "summary": {
            "files_added": len(files_added),
            "files_removed": len(files_removed),
            "files_modified": len(files_modified),
            "symbols_added": len(symbols_added),
            "symbols_removed": len(symbols_removed),
            "symbols_modified": len(symbols_modified),
            "edges_added": len(edges_added),
            "edges_removed": len(edges_removed),
        },
        "files": {
            "added": files_added[:50],
            "removed": files_removed[:50],
            "modified": files_modified[:50],
        },
        "symbols": {
            "added": symbols_added[:80],
            "removed": symbols_removed[:80],
            "modified": symbols_modified[:80],
        },
        "edges": {
            "added": edges_added[:80],
            "removed": edges_removed[:80],
        },
    }


def analyze_codebase_xray(db: Session, ingestion: Ingestion) -> dict:
    """Compute language DNA, fan-in/fan-out hotspots, orphan radar, and unresolved density."""
    files = list(
        db.scalars(
            select(SourceFile)
            .where(SourceFile.ingestion_id == ingestion.id)
            .order_by(SourceFile.path)
        )
    )
    files_by_id = {f.id: f for f in files}
    symbols = list(
        db.scalars(
            select(Symbol)
            .join(SourceFile, Symbol.file_id == SourceFile.id)
            .where(SourceFile.ingestion_id == ingestion.id)
            .order_by(SourceFile.path, Symbol.start_line)
        )
    )
    symbols_by_id = {s.id: s for s in symbols}
    edges = list(
        db.scalars(select(Relationship).where(Relationship.ingestion_id == ingestion.id))
    )

    fan_in: Counter[str] = Counter()
    fan_out: Counter[str] = Counter()
    file_resolved: Counter[str] = Counter()
    file_unresolved: Counter[str] = Counter()
    resolved_calls = 0
    unresolved_calls = 0
    imports_count = 0

    for edge in edges:
        if edge.kind == "IMPORTS":
            imports_count += 1
            continue
        if edge.kind != "CALLS":
            continue
        src_sym = symbols_by_id.get(edge.source_symbol_id)
        if edge.target_symbol_id is not None:
            resolved_calls += 1
            fan_out[edge.source_symbol_id] += 1
            fan_in[edge.target_symbol_id] += 1
            if src_sym:
                file_resolved[src_sym.file_id] += 1
        else:
            unresolved_calls += 1
            if src_sym:
                file_unresolved[src_sym.file_id] += 1

    lang_files: Counter[str] = Counter()
    lang_symbols: Counter[str] = Counter()
    file_symbol_counts: Counter[str] = Counter()
    for f in files:
        lang_files[f.language] += 1

    symbol_metrics = []
    orphans = []
    for sym in symbols:
        if sym.kind == "module":
            continue
        src_file = files_by_id[sym.file_id]
        lang_symbols[src_file.language] += 1
        file_symbol_counts[src_file.id] += 1
        line_count = max(1, sym.end_line - sym.start_line + 1)
        in_count = fan_in[sym.id]
        out_count = fan_out[sym.id]
        entry = {
            "symbol_id": sym.id,
            "name": sym.qualified_name,
            "kind": sym.kind,
            "language": sym.language,
            "path": src_file.path,
            "start_line": sym.start_line,
            "end_line": sym.end_line,
            "line_count": line_count,
            "fan_in": in_count,
            "fan_out": out_count,
        }
        symbol_metrics.append(entry)

        norm_path = src_file.path.replace("\\", "/").lower()
        is_test = sym.name.startswith("test_") or "/tests/" in f"/{norm_path}"
        is_dunder = sym.name.startswith("__") and sym.name.endswith("__")
        is_route = "@app." in sym.source or "@router." in sym.source
        if (
            in_count == 0
            and sym.kind in {"function", "method"}
            and not is_test
            and not is_dunder
            and not is_route
        ):
            orphans.append(entry)

    total_files = max(1, len(files))
    languages = [
        {
            "language": lang,
            "files": count,
            "symbols": lang_symbols[lang],
            "pct": round(100 * count / total_files, 1),
        }
        for lang, count in lang_files.most_common()
    ]

    hubs = sorted(
        (m for m in symbol_metrics if m["fan_in"] > 0),
        key=lambda m: (-m["fan_in"], -m["fan_out"], m["path"], m["start_line"]),
    )[:10]

    hotspots = sorted(
        symbol_metrics,
        key=lambda m: (
            -(m["fan_out"] * 8 + m["line_count"]),
            -m["fan_out"],
            m["path"],
            m["start_line"],
        ),
    )[:10]

    orphans_sorted = sorted(
        orphans,
        key=lambda m: (-m["line_count"], -m["fan_out"], m["path"], m["start_line"]),
    )

    unresolved_files = sorted(
        [
            {
                "file_id": f.id,
                "path": f.path,
                "language": f.language,
                "symbols": file_symbol_counts[f.id],
                "resolved_calls": file_resolved[f.id],
                "unresolved_calls": file_unresolved[f.id],
            }
            for f in files
            if file_unresolved[f.id] > 0
        ],
        key=lambda item: (-item["unresolved_calls"], item["path"]),
    )[:8]

    return {
        "commit_hash": ingestion.commit_hash,
        "overview": {
            "files": len(files),
            "symbols": len(symbol_metrics),
            "resolved_calls": resolved_calls,
            "unresolved_calls": unresolved_calls,
            "imports": imports_count,
            "orphan_count": len(orphans_sorted),
        },
        "languages": languages,
        "hubs": hubs,
        "hotspots": hotspots,
        "orphans": orphans_sorted[:20],
        "unresolved_files": unresolved_files,
    }
