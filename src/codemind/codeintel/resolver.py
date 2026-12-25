"""Snapshot-wide cross-file import/call resolution and route-to-test tracing."""

import posixpath
import re
from collections import defaultdict, deque

from sqlalchemy import select
from sqlalchemy.orm import Session

from codemind.models import Ingestion, Relationship, SourceFile, Symbol

_PY_FROM_RE = re.compile(
    r"^\s*from\s+(\.*(?:\.[A-Za-z_][A-Za-z0-9_.]*|[A-Za-z_][A-Za-z0-9_.]*)?)\s+import\s+(.+)$",
    re.DOTALL,
)
_PY_IMPORT_RE = re.compile(r"^\s*import\s+(.+)$", re.DOTALL)
_JS_IMPORT_RE = re.compile(
    r"""^\s*import\s+(?:(?P<clause>[^;]+?)\s+from\s+)?['"](?P<spec>[^'"]+)['"]""",
    re.DOTALL,
)
_CALL_TARGET_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)\s*\(")
_PY_ROUTE_RE = re.compile(
    r"""@\s*[A-Za-z_][A-Za-z0-9_.]*\.(get|post|put|patch|delete|options|head|api_route|route)\(\s*(['"])([^'"]+)\2""",
    re.IGNORECASE,
)
_JS_ROUTE_RE = re.compile(
    r"""\b(?:app|router)\.(get|post|put|patch|delete)\(\s*(['"])([^'"]+)\2""",
    re.IGNORECASE,
)
_STRING_LITERAL_RE = re.compile(r"""(['"])(/[^'"\s]{2,})\1""")


def _module_candidates(path: str, package_dirs: set[str]) -> list[str]:
    """Return dotted Python module names that can refer to an indexed file path."""
    normalized = path.replace("\\", "/")
    if not normalized.endswith(".py"):
        return []
    stem = normalized[:-3]
    if stem.endswith("/__init__"):
        stem = stem[: -len("/__init__")]
    parts = stem.split("/")
    candidates = []
    for offset in range(len(parts)):
        candidates.append(".".join(parts[offset:]))
        prefix = "/".join(parts[: offset + 1])
        # Keep the existing src alias, but never strip other package directories.
        if prefix != "src" and prefix in package_dirs:
            break
    return candidates


def _resolve_py_relative(current_path: str, module_spec: str) -> str:
    dots = len(module_spec) - len(module_spec.lstrip("."))
    remainder = module_spec.lstrip(".")
    parts = current_path.replace("\\", "/").split("/")[:-1]
    if dots > 1:
        up = dots - 1
        parts = parts[:-up] if up <= len(parts) else []
    base = ".".join(parts)
    if base.startswith("src."):
        base = base[4:]
    elif base == "src":
        base = ""
    if base and remainder:
        return f"{base}.{remainder}"
    return remainder or base


def _split_import_items(clause: str) -> list[tuple[str, str]]:
    cleaned = re.sub(r"[()\n\r]", " ", clause)
    items: list[tuple[str, str]] = []
    for raw in cleaned.split(","):
        part = raw.strip()
        if not part or part == "*":
            continue
        if " as " in part:
            orig, alias = (segment.strip() for segment in part.split(" as ", 1))
            items.append((orig, alias))
        else:
            items.append((part, part.split(".")[-1]))
    return items


def _resolve_js_path(
    current_path: str, spec: str, files_by_path: dict[str, SourceFile]
) -> SourceFile | None:
    if not spec.startswith("."):
        return None
    base_dir = posixpath.dirname(current_path.replace("\\", "/"))
    joined = posixpath.normpath(posixpath.join(base_dir, spec))
    candidates = [
        joined,
        *(f"{joined}{ext}" for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")),
        *(f"{joined}/index{ext}" for ext in (".ts", ".tsx", ".js", ".jsx")),
    ]
    for candidate in candidates:
        if candidate in files_by_path:
            return files_by_path[candidate]
    return None


def resolve_cross_file_relationships(db: Session, ingestion: Ingestion) -> int:
    """Resolve cross-file IMPORTS and CALLS within one ingestion snapshot.

    Preserves existing same-file and parser-confirmed edges while linking
    unresolved cross-file references to target symbols in the same commit.
    """
    files = list(db.scalars(select(SourceFile).where(SourceFile.ingestion_id == ingestion.id)))
    if not files:
        return 0

    files_by_id = {f.id: f for f in files}
    files_by_path = {f.path.replace("\\", "/"): f for f in files}
    package_dirs = {
        posixpath.dirname(path) for path in files_by_path if path.endswith("/__init__.py")
    }
    # Prefer exact names, then the fewest stripped directories. Break ties by
    # normalized path so the result never depends on database row order.
    module_paths: dict[str, tuple[int, str]] = {}
    for path in files_by_path:
        for depth, mod in enumerate(_module_candidates(path, package_dirs)):
            rank = (depth, path)
            if mod not in module_paths or rank < module_paths[mod]:
                module_paths[mod] = rank
    module_to_file = {mod: files_by_path[path] for mod, (_, path) in module_paths.items()}

    symbols = list(
        db.scalars(
            select(Symbol)
            .join(SourceFile, Symbol.file_id == SourceFile.id)
            .where(SourceFile.ingestion_id == ingestion.id)
            .order_by(Symbol.start_line)
        )
    )
    symbols_by_id = {s.id: s for s in symbols}
    file_symbols: dict[str, dict[str, list[Symbol]]] = defaultdict(lambda: defaultdict(list))
    file_module_symbol: dict[str, Symbol] = {}
    go_dir_symbols: dict[str, dict[str, list[Symbol]]] = defaultdict(lambda: defaultdict(list))

    for symbol in symbols:
        source_file = files_by_id[symbol.file_id]
        if symbol.kind == "module":
            file_module_symbol[source_file.id] = symbol
            continue
        file_symbols[source_file.id][symbol.name].append(symbol)
        if symbol.qualified_name != symbol.name:
            file_symbols[source_file.id][symbol.qualified_name].append(symbol)
        if source_file.language == "go":
            directory = posixpath.dirname(source_file.path.replace("\\", "/"))
            go_dir_symbols[directory][symbol.name].append(symbol)

    edges = list(
        db.scalars(
            select(Relationship)
            .where(Relationship.ingestion_id == ingestion.id)
            .order_by(Relationship.start_line)
        )
    )

    # First pass: resolve IMPORTS and build per-file symbol & module alias tables.
    imported_symbols: dict[str, dict[str, Symbol]] = defaultdict(dict)
    imported_modules: dict[str, dict[str, SourceFile]] = defaultdict(dict)

    for edge in edges:
        if edge.kind != "IMPORTS":
            continue
        src_symbol = symbols_by_id.get(edge.source_symbol_id)
        if src_symbol is None:
            continue
        src_file = files_by_id[src_symbol.file_id]
        evidence = " ".join(edge.evidence.splitlines()).strip()

        if src_file.language == "python":
            from_match = _PY_FROM_RE.match(evidence)
            if from_match:
                raw_mod, clause = from_match.groups()
                mod_name = (
                    _resolve_py_relative(src_file.path, raw_mod)
                    if raw_mod.startswith(".")
                    else raw_mod
                )
                target_file = module_to_file.get(mod_name)
                if target_file is not None:
                    first_target: Symbol | None = None
                    for orig, alias in _split_import_items(clause):
                        candidates = file_symbols[target_file.id].get(orig, [])
                        if len(candidates) == 1:
                            imported_symbols[src_file.id][alias] = candidates[0]
                            if first_target is None:
                                first_target = candidates[0]
                        else:
                            sub_file = module_to_file.get(f"{mod_name}.{orig}")
                            if sub_file is not None:
                                imported_modules[src_file.id][alias] = sub_file
                                if first_target is None:
                                    first_target = file_module_symbol.get(sub_file.id)
                    if first_target is None:
                        first_target = file_module_symbol.get(target_file.id)
                    if first_target is not None and first_target.id != edge.source_symbol_id:
                        edge.target_symbol_id = first_target.id
                        edge.confidence = "cross_file_import"
                continue

            imp_match = _PY_IMPORT_RE.match(evidence)
            if imp_match:
                for orig, alias in _split_import_items(imp_match.group(1)):
                    target_file = module_to_file.get(orig)
                    if target_file is not None:
                        key = (
                            orig.split(".")[0]
                            if alias == orig.split(".")[-1] and "." in orig
                            else alias
                        )
                        imported_modules[src_file.id][key] = target_file
                        mod_sym = file_module_symbol.get(target_file.id)
                        if mod_sym is not None and edge.target_symbol_id is None:
                            edge.target_symbol_id = mod_sym.id
                            edge.confidence = "cross_file_import"

        elif src_file.language in {"javascript", "typescript", "tsx"}:
            js_match = _JS_IMPORT_RE.match(evidence)
            if js_match:
                target_file = _resolve_js_path(src_file.path, js_match.group("spec"), files_by_path)
                if target_file is not None:
                    clause = (js_match.group("clause") or "").strip()
                    first_target = None
                    named_match = re.search(r"\{([^}]+)\}", clause)
                    if named_match:
                        for orig, alias in _split_import_items(named_match.group(1)):
                            candidates = file_symbols[target_file.id].get(orig, [])
                            if len(candidates) == 1:
                                imported_symbols[src_file.id][alias] = candidates[0]
                                if first_target is None:
                                    first_target = candidates[0]
                    if first_target is None:
                        first_target = file_module_symbol.get(target_file.id)
                    if first_target is not None and first_target.id != edge.source_symbol_id:
                        edge.target_symbol_id = first_target.id
                        edge.confidence = "cross_file_import"

    # Second pass: resolve unresolved CALLS using file imports or Go same-package symbols.
    resolved_count = 0
    for edge in edges:
        if edge.kind != "CALLS" or edge.target_symbol_id is not None:
            continue
        src_symbol = symbols_by_id.get(edge.source_symbol_id)
        if src_symbol is None:
            continue
        src_file = files_by_id[src_symbol.file_id]
        match = _CALL_TARGET_RE.match(edge.evidence)
        if not match:
            continue
        callee = match.group(1)
        target: Symbol | None = None
        confidence = ""

        if "." in callee:
            owner, member = callee.split(".", 1)
            mod_file = imported_modules[src_file.id].get(owner)
            if mod_file is not None:
                candidates = file_symbols[mod_file.id].get(member, [])
                if len(candidates) == 1:
                    target = candidates[0]
                    confidence = "cross_file_import"
            elif owner in imported_symbols[src_file.id]:
                owner_sym = imported_symbols[src_file.id][owner]
                owner_file_syms = file_symbols[owner_sym.file_id].get(
                    f"{owner_sym.name}.{member}", []
                )
                if len(owner_file_syms) == 1:
                    target = owner_file_syms[0]
                    confidence = "cross_file_import"
            elif owner in {"self", "this"} and "." in src_symbol.qualified_name:
                cls_name = src_symbol.qualified_name.split(".")[0]
                candidates = file_symbols[src_file.id].get(f"{cls_name}.{member}", [])
                if len(candidates) == 1:
                    target = candidates[0]
                    confidence = "same_file_unique"
        else:
            if callee in imported_symbols[src_file.id]:
                target = imported_symbols[src_file.id][callee]
                confidence = "cross_file_import"
            elif src_file.language == "go":
                directory = posixpath.dirname(src_file.path.replace("\\", "/"))
                candidates = go_dir_symbols[directory].get(callee, [])
                if len(candidates) == 1 and candidates[0].id != src_symbol.id:
                    target = candidates[0]
                    confidence = "same_package_unique"

        if target is not None and target.id != edge.source_symbol_id:
            edge.target_symbol_id = target.id
            edge.confidence = confidence
            resolved_count += 1

    return resolved_count


def extract_route_traces(db: Session, ingestion: Ingestion) -> list[dict]:
    """Build Route -> Handler -> Callees -> Tests traces for an indexed commit."""
    rows = db.execute(
        select(Symbol, SourceFile)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(SourceFile.ingestion_id == ingestion.id)
        .order_by(SourceFile.path, Symbol.start_line)
    ).all()
    if not rows:
        return []

    symbols_by_id: dict[str, tuple[Symbol, SourceFile]] = {
        sym.id: (sym, sfile) for sym, sfile in rows
    }
    edges = list(
        db.scalars(
            select(Relationship)
            .where(
                Relationship.ingestion_id == ingestion.id,
                Relationship.kind == "CALLS",
                Relationship.target_symbol_id.is_not(None),
            )
            .order_by(Relationship.start_line)
        )
    )
    callees_by_src: dict[str, list[tuple[str, str]]] = defaultdict(list)
    callers_by_tgt: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for edge in edges:
        if edge.target_symbol_id:
            callees_by_src[edge.source_symbol_id].append((edge.target_symbol_id, edge.confidence))
            callers_by_tgt[edge.target_symbol_id].append((edge.source_symbol_id, edge.confidence))

    test_symbols: list[tuple[Symbol, SourceFile]] = []
    routes: list[tuple[str, str, Symbol, SourceFile]] = []
    for sym, sfile in rows:
        norm_path = sfile.path.replace("\\", "/").lower()
        if sym.kind in {"function", "method"} and (
            sym.name.startswith("test_")
            or "/tests/" in f"/{norm_path}"
            or norm_path.endswith(("_test.go", ".test.ts", ".test.js", ".spec.ts", ".spec.js"))
        ):
            test_symbols.append((sym, sfile))
            continue

        if sym.kind in {"function", "method"}:
            matches = list(_PY_ROUTE_RE.finditer(sym.source)) or list(
                _JS_ROUTE_RE.finditer(sym.source)
            )
            for match in matches:
                method = match.group(1).upper()
                route_path = match.group(3)
                routes.append((method, route_path, sym, sfile))

    traces: list[dict] = []
    for method, route_path, handler, handler_file in routes:
        # Walk downstream callees up to 2 hops from the route handler.
        downstream: list[dict] = []
        visited = {handler.id}
        queue = deque([(handler.id, 0)])
        while queue:
            cur_id, hop = queue.popleft()
            if hop >= 2:
                continue
            for tgt_id, conf in callees_by_src.get(cur_id, []):
                if tgt_id in visited or tgt_id not in symbols_by_id:
                    continue
                visited.add(tgt_id)
                tgt_sym, tgt_file = symbols_by_id[tgt_id]
                downstream.append(
                    {
                        "symbol_id": tgt_sym.id,
                        "name": tgt_sym.qualified_name,
                        "kind": tgt_sym.kind,
                        "path": tgt_file.path,
                        "start_line": tgt_sym.start_line,
                        "end_line": tgt_sym.end_line,
                        "hop": hop + 1,
                        "confidence": conf,
                    }
                )
                queue.append((tgt_id, hop + 1))

        # Match tests via call-graph reachability or literal route string references.
        matched_tests: dict[str, dict] = {}
        route_prefix = re.sub(r"\{[^}]+\}", "", route_path).rstrip("/")
        for test_sym, test_file in test_symbols:
            literals = [lit for _, lit in _STRING_LITERAL_RE.findall(test_sym.source)]
            if any(
                lit == route_path or (len(route_prefix) >= 8 and lit.startswith(route_prefix))
                for lit in literals
            ):
                matched_tests[test_sym.id] = {
                    "symbol_id": test_sym.id,
                    "name": test_sym.qualified_name,
                    "path": test_file.path,
                    "start_line": test_sym.start_line,
                    "end_line": test_sym.end_line,
                    "evidence_type": "route_path_match",
                }

        for target_id in visited:
            for caller_id, conf in callers_by_tgt.get(target_id, []):
                if caller_id not in symbols_by_id:
                    continue
                caller_sym, caller_file = symbols_by_id[caller_id]
                norm_caller_path = caller_file.path.replace("\\", "/").lower()
                is_test = caller_sym.name.startswith("test_") or "/tests/" in f"/{norm_caller_path}"
                if is_test and caller_id not in matched_tests:
                    matched_tests[caller_id] = {
                        "symbol_id": caller_id,
                        "name": caller_sym.qualified_name,
                        "path": caller_file.path,
                        "start_line": caller_sym.start_line,
                        "end_line": caller_sym.end_line,
                        "evidence_type": f"call_graph:{conf}",
                    }

        traces.append(
            {
                "method": method,
                "route": route_path,
                "handler": {
                    "symbol_id": handler.id,
                    "name": handler.qualified_name,
                    "path": handler_file.path,
                    "start_line": handler.start_line,
                    "end_line": handler.end_line,
                },
                "callees": downstream,
                "tests": list(matched_tests.values()),
            }
        )
    return traces
