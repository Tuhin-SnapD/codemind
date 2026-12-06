"""Multi-ecosystem dependency parsers, OSV advisory lookup, and call-graph reachability."""

import json
import re
import tomllib
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import httpx
from git import Repo as GitRepo
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from codemind.codeintel.resolver import extract_route_traces
from codemind.models import (
    DependencyManifestItem,
    DependencyVulnerability,
    Ingestion,
    Relationship,
    Repository,
    SourceFile,
    Symbol,
)

_PY_DEP_RE = re.compile(r"^([A-Za-z0-9._-]+)(?:\[[^\]]+\])?\s*(.*)$")
_PINNED_EQ_RE = re.compile(r"==\s*([A-Za-z0-9._+-]+)")
_MIN_VER_RE = re.compile(r">=\s*([A-Za-z0-9._+-]+)")
_GO_REQ_RE = re.compile(r"^\s*([^\s]+)\s+(v[^\s]+)")

_PY_IMPORT_ALIASES = {
    "pyyaml": ["yaml"],
    "pyjwt": ["jwt"],
    "gitpython": ["git"],
    "pydantic-settings": ["pydantic_settings"],
    "pillow": ["PIL"],
    "beautifulsoup4": ["bs4"],
    "scikit-learn": ["sklearn"],
    "python-dateutil": ["dateutil"],
    "python-multipart": ["multipart"],
}


def _extract_python_dep_spec(raw: str) -> tuple[str, str, str | None] | None:
    cleaned = raw.split(";", 1)[0].split("#", 1)[0].strip()
    if not cleaned or cleaned.startswith("-"):
        return None
    m = _PY_DEP_RE.match(cleaned)
    if not m:
        return None
    name = m.group(1).strip()
    spec = m.group(2).strip()
    resolved = None
    eq_m = _PINNED_EQ_RE.search(spec)
    if eq_m:
        resolved = eq_m.group(1)
    else:
        min_m = _MIN_VER_RE.search(spec)
        if min_m:
            resolved = min_m.group(1)
    return name, spec, resolved


def parse_manifest_content(path: str, content: str) -> list[dict[str, Any]]:
    """Parse supported dependency manifests cleanly without executing repository code."""
    norm = path.replace("\\", "/")
    fname = Path(norm).name.lower()
    items: list[dict[str, Any]] = []

    if fname == "pyproject.toml":
        try:
            doc = tomllib.loads(content)
        except tomllib.TOMLDecodeError:
            return []
        project = doc.get("project") or {}
        deps = list(project.get("dependencies") or [])
        for group in (project.get("optional-dependencies") or {}).values():
            if isinstance(group, list):
                deps.extend(group)
        for raw in deps:
            if not isinstance(raw, str):
                continue
            parsed = _extract_python_dep_spec(raw)
            if parsed:
                pkg, spec, resolved = parsed
                items.append(
                    {
                        "ecosystem": "PyPI",
                        "package_name": pkg,
                        "version_spec": spec,
                        "resolved_version": resolved,
                        "manifest_path": norm,
                    }
                )

    elif fname.startswith("requirements") and fname.endswith(".txt"):
        for raw in content.splitlines():
            parsed = _extract_python_dep_spec(raw)
            if parsed:
                pkg, spec, resolved = parsed
                items.append(
                    {
                        "ecosystem": "PyPI",
                        "package_name": pkg,
                        "version_spec": spec,
                        "resolved_version": resolved,
                        "manifest_path": norm,
                    }
                )

    elif fname == "package.json":
        try:
            pkg_json = json.loads(content)
        except Exception:
            return []
        for section in ("dependencies", "devDependencies"):
            block = pkg_json.get(section) or {}
            if not isinstance(block, dict):
                continue
            for name, ver in block.items():
                ver_s = str(ver).strip()
                exact = (
                    ver_s.lstrip("^~")
                    if (ver_s and (ver_s[0].isdigit() or ver_s[:1] in "^~"))
                    else None
                )
                items.append(
                    {
                        "ecosystem": "npm",
                        "package_name": str(name),
                        "version_spec": ver_s,
                        "resolved_version": exact,
                        "manifest_path": norm,
                    }
                )

    elif fname == "package-lock.json":
        try:
            lock_json = json.loads(content)
        except Exception:
            return []
        packages = lock_json.get("packages") or {}
        if isinstance(packages, dict):
            for key, meta in packages.items():
                if not key or not key.startswith("node_modules/") or not isinstance(meta, dict):
                    continue
                name = key.split("node_modules/")[-1]
                ver = meta.get("version")
                if name and ver:
                    items.append(
                        {
                            "ecosystem": "npm",
                            "package_name": name,
                            "version_spec": f"=={ver}",
                            "resolved_version": str(ver),
                            "manifest_path": norm,
                        }
                    )

    elif fname == "go.mod":
        in_require = False
        for line in content.splitlines():
            stripped = line.split("//", 1)[0].strip()
            if not stripped:
                continue
            if stripped == "require (":
                in_require = True
                continue
            if stripped == ")" and in_require:
                in_require = False
                continue
            target = (
                stripped[8:].strip()
                if stripped.startswith("require ")
                else (stripped if in_require else "")
            )
            if target:
                m = _GO_REQ_RE.match(target)
                if m:
                    items.append(
                        {
                            "ecosystem": "Go",
                            "package_name": m.group(1),
                            "version_spec": m.group(2),
                            "resolved_version": m.group(2),
                            "manifest_path": norm,
                        }
                    )

    elif fname == "pom.xml":
        if "<!DOCTYPE" in content.upper() or "<!ENTITY" in content.upper():
            return []
        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError:
            return []
        for dep in root.iter():
            if dep.tag.endswith("dependency"):
                gid = ""
                aid = ""
                ver = ""
                for child in dep:
                    if child.tag.endswith("groupId") and child.text:
                        gid = child.text.strip()
                    elif child.tag.endswith("artifactId") and child.text:
                        aid = child.text.strip()
                    elif child.tag.endswith("version") and child.text:
                        ver = child.text.strip()
                if gid and aid:
                    items.append(
                        {
                            "ecosystem": "Maven",
                            "package_name": f"{gid}:{aid}",
                            "version_spec": ver,
                            "resolved_version": ver or None,
                            "manifest_path": norm,
                        }
                    )

    return items


def collect_repository_manifests(
    repo: Repository,
    *,
    commit_hash: str | None = None,
    explicit_manifests: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Collect and parse dependency manifests from explicit overrides or local Git tree."""
    raw_manifests: dict[str, str] = {}
    if explicit_manifests:
        raw_manifests.update(explicit_manifests)
    elif repo.source_type == "local" and Path(repo.source).is_dir():
        try:
            git_repo = GitRepo(repo.source, search_parent_directories=False)
            commit = git_repo.commit(commit_hash or "HEAD")
            for blob in commit.tree.traverse():
                if getattr(blob, "type", "") != "blob":
                    continue
                bpath = str(blob.path).replace("\\", "/")
                bname = Path(bpath).name.lower()
                if bname in {
                    "pyproject.toml",
                    "package.json",
                    "package-lock.json",
                    "go.mod",
                    "pom.xml",
                } or (bname.startswith("requirements") and bname.endswith(".txt")):
                    raw_manifests[bpath] = blob.data_stream.read().decode("utf-8", errors="replace")
        except Exception:
            pass

    parsed: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for mpath, content in sorted(raw_manifests.items()):
        for item in parse_manifest_content(mpath, content):
            key = (item["ecosystem"], item["package_name"].lower(), item["manifest_path"])
            if key not in seen:
                seen.add(key)
                parsed.append(item)
    return parsed


def query_osv_batch(
    deps: list[dict[str, Any]], *, http_client: httpx.Client | None = None
) -> tuple[list[dict[str, Any]], str]:
    """Query OSV.dev batch API for packages with resolved versions."""
    queries = []
    indexed_deps = []
    for item in deps:
        if not item.get("resolved_version"):
            continue
        queries.append(
            {
                "version": item["resolved_version"],
                "package": {"name": item["package_name"], "ecosystem": item["ecosystem"]},
            }
        )
        indexed_deps.append(item)
    if not queries:
        return [], "skipped_no_pinned_versions"

    owns = http_client is None
    client = http_client or httpx.Client(timeout=4.0)
    try:
        resp = client.post("https://api.osv.dev/v1/querybatch", json={"queries": queries[:100]})
    except httpx.HTTPError:
        return [], "osv_unavailable"
    finally:
        if owns:
            client.close()

    if resp.status_code >= 400:
        return [], f"osv_http_{resp.status_code}"

    results = (resp.json() or {}).get("results") or []
    advisories: list[dict[str, Any]] = []
    for dep, res in zip(indexed_deps, results, strict=False):
        for vuln in res.get("vulns") or []:
            advisories.append(
                {
                    "advisory_id": vuln.get("id") or "OSV-UNKNOWN",
                    "ecosystem": dep["ecosystem"],
                    "package_name": dep["package_name"],
                    "installed_version": dep["resolved_version"],
                    "fixed_version": None,
                    "severity": "high"
                    if "CRITICAL" in str(vuln.get("database_specific") or "").upper()
                    else "medium",
                    "summary": str(vuln.get("summary") or f"Advisory {vuln.get('id')} via OSV.dev"),
                }
            )
    return advisories, "osv_ok"


def _candidate_import_tokens(package_name: str, ecosystem: str) -> set[str]:
    low = package_name.lower()
    tokens = {low, low.replace("-", "_")}
    if ecosystem == "PyPI" and low in _PY_IMPORT_ALIASES:
        tokens.update(_PY_IMPORT_ALIASES[low])
    if ecosystem == "npm" and "/" in low:
        tokens.add(low.split("/")[-1])
    if ecosystem == "Go" and "/" in low:
        tokens.add(low.split("/")[-1])
    if ecosystem == "Maven" and ":" in low:
        tokens.update(low.split(":"))
    return {t.lower() for t in tokens if t}


def trace_package_reachability(
    db: Session,
    ingestion: Ingestion,
    package_name: str,
    ecosystem: str,
    *,
    route_traces: list[dict[str, Any]] | None = None,
) -> tuple[bool, bool, str, list[dict[str, Any]]]:
    """Trace import and call-graph exposure for a dependency package."""
    tokens = _candidate_import_tokens(package_name, ecosystem)
    files = {
        f.id: f
        for f in db.scalars(select(SourceFile).where(SourceFile.ingestion_id == ingestion.id))
    }
    symbols = {
        s.id: s
        for s in db.scalars(
            select(Symbol)
            .join(SourceFile, Symbol.file_id == SourceFile.id)
            .where(SourceFile.ingestion_id == ingestion.id)
        )
    }
    edges = list(db.scalars(select(Relationship).where(Relationship.ingestion_id == ingestion.id)))

    importing_file_ids: set[str] = set()
    reach_paths: list[dict[str, Any]] = []
    seen_paths: set[tuple[str, int]] = set()
    for edge in edges:
        if edge.kind != "IMPORTS":
            continue
        ev_low = (edge.evidence or "").lower()
        if any(
            re.search(rf"\b{re.escape(tok)}\b", ev_low)
            for tok in tokens
        ):
            src_sym = symbols.get(edge.source_symbol_id)
            if src_sym and src_sym.file_id in files:
                sf = files[src_sym.file_id]
                importing_file_ids.add(sf.id)
                key = (sf.path, edge.start_line)
                if key not in seen_paths:
                    seen_paths.add(key)
                    reach_paths.append(
                        {
                            "kind": "import",
                            "path": sf.path,
                            "line": edge.start_line,
                            "evidence": edge.evidence[:180],
                        }
                    )

    if not importing_file_ids:
        return False, False, "declared_only", []

    # Check if functions/classes in importing files have CALLS edges or are invoked by callers
    calling_symbol_ids = {
        s.id
        for s in symbols.values()
        if s.file_id in importing_file_ids
        and any(e.source_symbol_id == s.id and e.kind == "CALLS" for e in edges)
    }
    is_called = bool(calling_symbol_ids)

    routes = route_traces if route_traces is not None else extract_route_traces(db, ingestion)
    route_hits = []
    importing_paths = {files[fid].path for fid in importing_file_ids if fid in files}
    for trace in routes:
        handler = trace.get("handler") or {}
        callee_paths = {c.get("path") for c in trace.get("callees", [])}
        if handler.get("path") in importing_paths or (callee_paths & importing_paths):
            route_hits.append(f"{trace['method']} {trace['route']}")
            reach_paths.append(
                {
                    "kind": "route",
                    "path": handler.get("path", ""),
                    "line": handler.get("start_line", 1),
                    "evidence": f"{trace['method']} {trace['route']} -> {handler.get('name', '')}",
                }
            )

    if route_hits:
        status = "reachable_route"
    elif is_called:
        status = "reachable_call"
    else:
        status = "imported_only"
    return True, is_called, status, reach_paths[:20]


def scan_repository_security(
    db: Session,
    repo: Repository,
    ingestion: Ingestion,
    *,
    query_osv: bool = True,
    explicit_manifests: dict[str, str] | None = None,
    explicit_advisories: list[dict[str, Any]] | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Parse manifests, evaluate OSV + explicit advisories, and compute graph reachability."""
    parsed_deps = collect_repository_manifests(
        repo, commit_hash=ingestion.commit_hash, explicit_manifests=explicit_manifests
    )

    db.execute(
        delete(DependencyManifestItem).where(
            DependencyManifestItem.repository_id == repo.id,
            DependencyManifestItem.ingestion_id == ingestion.id,
        )
    )
    dep_rows: list[DependencyManifestItem] = []
    for item in parsed_deps:
        row = DependencyManifestItem(
            repository_id=repo.id,
            ingestion_id=ingestion.id,
            ecosystem=item["ecosystem"],
            package_name=item["package_name"],
            version_spec=item["version_spec"],
            resolved_version=item["resolved_version"],
            manifest_path=item["manifest_path"],
        )
        db.add(row)
        dep_rows.append(row)

    advisories: list[dict[str, Any]] = []
    osv_status = "disabled"
    if query_osv and parsed_deps:
        osv_hits, osv_status = query_osv_batch(parsed_deps, http_client=http_client)
        advisories.extend(osv_hits)
    if explicit_advisories:
        advisories.extend(explicit_advisories)

    db.execute(
        delete(DependencyVulnerability).where(
            DependencyVulnerability.repository_id == repo.id,
            DependencyVulnerability.ingestion_id == ingestion.id,
        )
    )

    routes = extract_route_traces(db, ingestion)
    vuln_rows: list[DependencyVulnerability] = []
    for adv in advisories:
        pkg = str(adv["package_name"])
        eco = str(adv.get("ecosystem") or "PyPI")
        imported, called, status, paths = trace_package_reachability(
            db, ingestion, pkg, eco, route_traces=routes
        )
        vrow = DependencyVulnerability(
            repository_id=repo.id,
            ingestion_id=ingestion.id,
            advisory_id=str(adv.get("advisory_id") or "CUSTOM-001"),
            ecosystem=eco,
            package_name=pkg,
            installed_version=adv.get("installed_version"),
            fixed_version=adv.get("fixed_version"),
            severity=str(adv.get("severity") or "medium"),
            summary=str(adv.get("summary") or ""),
            is_imported=imported,
            is_called=called,
            reachability_status=status,
            reachability_paths_json=json.dumps(paths),
        )
        db.add(vrow)
        vuln_rows.append(vrow)

    db.commit()
    return {
        "repository_id": repo.id,
        "ingestion_id": ingestion.id,
        "commit_hash": ingestion.commit_hash,
        "osv_status": osv_status,
        "dependencies": dep_rows,
        "vulnerabilities": vuln_rows,
    }
