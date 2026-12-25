import base64
import hashlib
import os
import re
import subprocess
import tempfile
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from git import Repo
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from codemind.codeintel import SUPPORTED_EXTENSIONS, parse_source
from codemind.codeintel.python import ParseResult
from codemind.codeintel.resolver import resolve_cross_file_relationships
from codemind.config import get_settings
from codemind.models import (
    Ingestion,
    Repository,
    SourceFile,
    Symbol,
)
from codemind.models import (
    Relationship as RelationshipRow,
)
from codemind.security import record_audit_event

IGNORED_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    "vendor",
    "dist",
    "build",
    ".tox",
}


class IngestionError(ValueError):
    pass


def _validate_source(repo: Repository) -> Path | str:
    if repo.source_type == "github":
        parsed = urlparse(repo.source)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or parsed.username
            or parsed.password
            or parsed.port
            or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?/?", parsed.path)
        ):
            raise IngestionError("Only credential-free public GitHub HTTPS URLs are supported")
        return repo.source.removesuffix("/")

    path = Path(repo.source).expanduser().resolve(strict=True)
    roots = [Path(root).expanduser().resolve() for root in get_settings().allowed_local_roots]
    if not roots or not any(path == root or root in path.parents for root in roots):
        raise IngestionError("Local repository path is outside CODEMIND_ALLOWED_LOCAL_ROOTS")
    try:
        local_repo = Repo(path, search_parent_directories=False)
    except Exception as exc:
        raise IngestionError("Local source must be a Git repository root") from exc
    if not local_repo.bare and Path(local_repo.working_tree_dir).resolve() != path:
        raise IngestionError("Local source must be a Git repository root")
    return path


def _walk_tree(tree):
    for entry in tree.traverse():
        if entry.type == "blob":
            path = entry.path.replace("\\", "/")
            if any(part in IGNORED_DIRS for part in Path(path).parts):
                continue
            language = SUPPORTED_EXTENSIONS.get(Path(path).suffix.lower())
            if language and entry.mode != 0o120000:
                yield path, language, entry


def _store_parse(
    db: Session, ingestion: Ingestion, path: str, language: str, raw: bytes
) -> int | None:
    settings = get_settings()
    if len(raw) > settings.max_file_bytes:
        return None
    if b"\x00" in raw:
        return None
    content = raw.decode("utf-8", errors="replace")
    parsed: ParseResult = parse_source(content, language)
    source_file = SourceFile(
        ingestion_id=ingestion.id,
        path=path,
        language=language,
        blob_hash=hashlib.sha256(raw).hexdigest(),
        content=content,
        parse_status="recovered_with_errors" if parsed.has_errors else "parsed",
    )
    db.add(source_file)
    db.flush()
    symbol_ids: dict[str, str] = {}
    for item in parsed.symbols:
        symbol = Symbol(
            file_id=source_file.id,
            stable_key=item.stable_key,
            name=item.name,
            qualified_name=item.qualified_name,
            kind=item.kind,
            language=language,
            start_line=item.start_line,
            end_line=item.end_line,
            source=item.source,
        )
        db.add(symbol)
        db.flush()
        symbol_ids[item.stable_key] = symbol.id
    for edge in parsed.relationships:
        db.add(
            RelationshipRow(
                ingestion_id=ingestion.id,
                source_symbol_id=symbol_ids[edge.source_key],
                target_symbol_id=symbol_ids.get(edge.target_name or ""),
                kind=edge.kind,
                confidence=edge.confidence,
                start_line=edge.start_line,
                end_line=edge.end_line,
                evidence=edge.evidence,
            )
        )
    return len(parsed.symbols)


def _reuse_file(db: Session, ingestion: Ingestion, previous: SourceFile) -> int:
    source_file = SourceFile(
        ingestion_id=ingestion.id,
        path=previous.path,
        language=previous.language,
        blob_hash=previous.blob_hash,
        content=previous.content,
        parse_status=previous.parse_status,
    )
    db.add(source_file)
    db.flush()

    symbol_id_map: dict[str, str] = {}
    previous_symbols = db.scalars(select(Symbol).where(Symbol.file_id == previous.id)).all()
    for previous_symbol in previous_symbols:
        symbol = Symbol(
            file_id=source_file.id,
            stable_key=previous_symbol.stable_key,
            name=previous_symbol.name,
            qualified_name=previous_symbol.qualified_name,
            kind=previous_symbol.kind,
            language=previous_symbol.language,
            start_line=previous_symbol.start_line,
            end_line=previous_symbol.end_line,
            source=previous_symbol.source,
        )
        db.add(symbol)
        db.flush()
        symbol_id_map[previous_symbol.id] = symbol.id

    for previous_edge in db.scalars(
        select(RelationshipRow).where(
            RelationshipRow.ingestion_id == previous.ingestion_id,
            RelationshipRow.source_symbol_id.in_(symbol_id_map.keys()),
        )
    ):
        mapped_target = symbol_id_map.get(previous_edge.target_symbol_id or "")
        confidence = previous_edge.confidence
        if mapped_target is None and previous_edge.target_symbol_id is not None:
            confidence = "parser_confirmed" if previous_edge.kind == "IMPORTS" else "unresolved"
        db.add(
            RelationshipRow(
                ingestion_id=ingestion.id,
                source_symbol_id=symbol_id_map[previous_edge.source_symbol_id],
                target_symbol_id=mapped_target,
                kind=previous_edge.kind,
                confidence=confidence,
                start_line=previous_edge.start_line,
                end_line=previous_edge.end_line,
                evidence=previous_edge.evidence,
            )
        )
    return len(previous_symbols)


def _github_git_env(db: Session, repo: Repository) -> dict[str, str]:
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_LFS_SKIP_SMUDGE": "1",
    }
    if repo.source_type == "github" and repo.github_installation_id:
        from codemind.github.app_auth import get_installation_token_for_repository

        token = get_installation_token_for_repository(db, repo)
        if token:
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
            env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {basic}"
    return env


def ingest_repository(db: Session, ingestion: Ingestion) -> Ingestion:
    repo = db.get(Repository, ingestion.repository_id)
    if repo is None:
        raise IngestionError("Repository does not exist")
    ingestion.state = "running"
    ingestion.error = None
    db.commit()

    try:
        source = _validate_source(repo)
        workspace_context = (
            nullcontext(str(source))
            if isinstance(source, Path)
            else tempfile.TemporaryDirectory(prefix="codemind-ingest-")
        )
        with workspace_context as workspace:
            if isinstance(source, Path):
                git_repo = Repo(str(source), search_parent_directories=False)
            else:
                requested_ref = ingestion.requested_ref or "HEAD"
                if requested_ref != "HEAD" and not re.fullmatch(
                    r"(?:[A-Za-z0-9._/-]+|[0-9a-fA-F]{7,40})", requested_ref
                ):
                    raise IngestionError("Ref must be a branch name or hexadecimal commit hash")
                if requested_ref.startswith("-") or ".." in requested_ref or "//" in requested_ref:
                    raise IngestionError("Invalid Git ref")
                is_commit = bool(re.fullmatch(r"[0-9a-fA-F]{7,40}", requested_ref))
                clone_args = ["git", "clone", "--depth=1", "--no-tags"]
                if not is_commit and requested_ref != "HEAD":
                    clone_args.extend(["--single-branch", "--branch", requested_ref])
                clone_args.extend(["--", source, workspace])
                git_env = _github_git_env(db, repo)
                subprocess.run(
                    clone_args,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=get_settings().github_timeout_seconds,
                    env=git_env,
                )
                git_repo = Repo(workspace, search_parent_directories=False)
                if is_commit:
                    subprocess.run(
                        [
                            "git",
                            "-C",
                            workspace,
                            "fetch",
                            "--depth=1",
                            "--no-tags",
                            "origin",
                            requested_ref,
                        ],
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=get_settings().github_timeout_seconds,
                        env=git_env,
                    )
            requested_ref = ingestion.requested_ref or "HEAD"
            if requested_ref != "HEAD" and not re.fullmatch(
                r"(?:[A-Za-z0-9._/-]+|[0-9a-fA-F]{7,40})", requested_ref
            ):
                raise IngestionError("Ref must be a branch name or hexadecimal commit hash")
            if requested_ref.startswith("-") or ".." in requested_ref or "//" in requested_ref:
                raise IngestionError("Invalid Git ref")
            commit = git_repo.commit(requested_ref)
            commit_hash = commit.hexsha
            existing = db.scalar(
                select(Ingestion).where(
                    Ingestion.repository_id == repo.id,
                    Ingestion.commit_hash == commit_hash,
                    Ingestion.state == "succeeded",
                )
            )
            if existing:
                db.delete(ingestion)
                db.commit()
                return existing

            parent_ingestion = None
            for parent in commit.parents:
                parent_ingestion = db.scalar(
                    select(Ingestion).where(
                        Ingestion.repository_id == repo.id,
                        Ingestion.commit_hash == parent.hexsha,
                        Ingestion.state == "succeeded",
                    )
                )
                if parent_ingestion is not None:
                    break
            previous_files = {}
            if parent_ingestion is not None:
                previous_files = {
                    source_file.path: source_file
                    for source_file in db.scalars(
                        select(SourceFile).where(SourceFile.ingestion_id == parent_ingestion.id)
                    )
                }

            settings = get_settings()
            file_count = 0
            total_bytes = 0
            current_paths: set[str] = set()
            for path, language, blob in _walk_tree(commit.tree):
                file_count += 1
                if file_count > settings.max_repository_files:
                    raise IngestionError("Repository exceeds configured source file limit")
                total_bytes += blob.size
                if total_bytes > settings.max_total_bytes:
                    raise IngestionError("Repository exceeds configured source byte limit")
                if blob.size > settings.max_file_bytes:
                    ingestion.files_skipped += 1
                    record_audit_event(
                        db,
                        action="ingestion.file_too_large",
                        resource_type="ingestion",
                        resource_id=ingestion.id,
                        organization_id=repo.organization_id,
                        repository_id=repo.id,
                        commit_hash=commit_hash,
                        outcome="skipped",
                        metadata={"path": path, "size_bytes": blob.size},
                    )
                    continue

                current_paths.add(path)
                raw = blob.data_stream.read(blob.size)
                previous_file = previous_files.get(path)
                blob_hash = hashlib.sha256(raw).hexdigest()
                if previous_file and previous_file.blob_hash == blob_hash:
                    symbol_count = _reuse_file(db, ingestion, previous_file)
                    ingestion.files_reused += 1
                else:
                    symbol_count = _store_parse(db, ingestion, path, language, raw)
                    if symbol_count is not None:
                        ingestion.files_changed += 1
                if symbol_count is not None:
                    ingestion.symbols_indexed += symbol_count
                    ingestion.files_indexed += 1
            db.flush()
            resolve_cross_file_relationships(db, ingestion)
            ingestion.files_deleted = len(set(previous_files) - current_paths)
            ingestion.commit_hash = commit_hash
            ingestion.state = "succeeded"
            ingestion.completed_at = datetime.now(UTC)
            db.commit()
    except Exception as exc:
        db.rollback()
        ingestion = db.get(Ingestion, ingestion.id)
        ingestion.state = "failed"
        if isinstance(exc, IngestionError):
            safe_error = str(exc)
        elif isinstance(exc, subprocess.TimeoutExpired):
            safe_error = "GitHub clone exceeded the configured timeout"
        elif isinstance(exc, IntegrityError):
            diagnostic = getattr(exc.orig, "diag", None)
            sqlstate = getattr(diagnostic, "sqlstate", "unknown")
            constraint = getattr(diagnostic, "constraint_name", None) or "constraint"
            safe_error = f"Database integrity failure ({sqlstate}, {constraint})"
        else:
            safe_error = f"Ingestion failed ({type(exc).__name__}); inspect service logs"
        ingestion.error = safe_error[:500]
        ingestion.completed_at = datetime.now(UTC)
        db.commit()
    return ingestion
