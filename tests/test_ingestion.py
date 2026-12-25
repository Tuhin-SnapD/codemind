import json
from types import SimpleNamespace

import pytest
from git import Repo as GitRepo
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, aliased

from codemind.db import Base
from codemind.ingestion import ingest_repository
from codemind.models import AuditEvent, Ingestion, Relationship, Repository, SourceFile, Symbol


def test_ingests_local_git_commit_with_python_symbols_and_evidence(tmp_path, monkeypatch):
    repositories_root = tmp_path / "repositories"
    source = repositories_root / "sample"
    source.mkdir(parents=True)
    (source / "service.py").write_text(
        """class PaymentService:
    def process(self, amount):
        return validate(amount)

def validate(value):
    return value > 0
""",
        encoding="utf-8",
    )
    git_repo = GitRepo.init(source)
    git_repo.config_writer().set_value("user", "name", "CodeMind Test").release()
    git_repo.config_writer().set_value("user", "email", "codemind@example.invalid").release()
    git_repo.index.add(["service.py"])
    git_repo.index.commit("fixture")

    monkeypatch.setattr(
        "codemind.ingestion.get_settings",
        lambda: SimpleNamespace(
            allowed_local_roots=[str(repositories_root)],
            max_repository_files=100,
            max_file_bytes=100_000,
            max_total_bytes=1_000_000,
        ),
    )
    database = create_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    Base.metadata.create_all(database)

    with Session(database, expire_on_commit=False) as session:
        repository = Repository(name="sample", source=str(source), source_type="local")
        session.add(repository)
        session.flush()
        job = Ingestion(repository_id=repository.id, requested_ref="HEAD", state="queued")
        session.add(job)
        session.commit()

        result = ingest_repository(session, job)

        assert result.state == "succeeded", result.error
        assert result.commit_hash == git_repo.head.commit.hexsha
        assert result.files_indexed == 1
        assert result.symbols_indexed == 4  # module, class, method, function
        symbols = session.scalars(
            select(Symbol).join(SourceFile).where(SourceFile.ingestion_id == result.id)
        ).all()
        assert any(symbol.qualified_name == "PaymentService.process" for symbol in symbols)
        call = session.scalar(select(Relationship).where(Relationship.kind == "CALLS"))
        assert call is not None
        assert call.confidence == "same_file_unique"
        assert call.start_line == 3

        duplicate_job = Ingestion(repository_id=repository.id, requested_ref="HEAD", state="queued")
        session.add(duplicate_job)
        session.commit()
        repeated = ingest_repository(session, duplicate_job)
        assert repeated.id == result.id
        assert (
            session.scalar(
                select(func.count())
                .select_from(Ingestion)
                .where(Ingestion.repository_id == repository.id)
            )
            == 1
        )


def test_failed_local_source_is_recorded_instead_of_left_queued(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from codemind.models import Ingestion, Repository

    monkeypatch.setattr(
        "codemind.ingestion.get_settings",
        lambda: SimpleNamespace(allowed_local_roots=[str(tmp_path)], max_file_bytes=1000),
    )
    database = create_engine(f"sqlite:///{(tmp_path / 'failed.db').as_posix()}")
    Base.metadata.create_all(database)
    with Session(database, expire_on_commit=False) as session:
        repository = Repository(
            name="missing", source=str(tmp_path / "missing"), source_type="local"
        )
        session.add(repository)
        session.flush()
        job = Ingestion(repository_id=repository.id, state="queued")
        session.add(job)
        session.commit()

        result = ingest_repository(session, job)

        assert result.state == "failed"
        assert result.error


def test_incremental_ingestion_reuses_unchanged_files_and_matches_full_build(tmp_path, monkeypatch):
    repositories_root = tmp_path / "repositories"
    source = repositories_root / "incremental"
    source.mkdir(parents=True)
    (source / "service.py").write_text(
        "def service():\n    return helper()\n\ndef helper():\n    return 1\n",
        encoding="utf-8",
    )
    (source / "stable.js").write_text("export function stable(){ return 1; }\n", encoding="utf-8")
    (source / "deleted.go").write_text("package sample\nfunc obsolete() {}\n", encoding="utf-8")

    git_repo = GitRepo.init(source)
    writer = git_repo.config_writer()
    writer.set_value("user", "name", "CodeMind Test")
    writer.set_value("user", "email", "codemind@example.invalid")
    writer.release()
    git_repo.index.add(["service.py", "stable.js", "deleted.go"])
    git_repo.index.commit("initial")

    monkeypatch.setattr(
        "codemind.ingestion.get_settings",
        lambda: SimpleNamespace(
            allowed_local_roots=[str(repositories_root)],
            max_repository_files=100,
            max_file_bytes=100_000,
            max_total_bytes=1_000_000,
        ),
    )
    database = create_engine(f"sqlite:///{(tmp_path / 'incremental.db').as_posix()}")
    Base.metadata.create_all(database)

    with Session(database, expire_on_commit=False) as session:
        repository = Repository(name="incremental", source=str(source), source_type="local")
        session.add(repository)
        session.flush()
        first = Ingestion(repository_id=repository.id, requested_ref="HEAD", state="queued")
        session.add(first)
        session.commit()
        first_result = ingest_repository(session, first)
        assert first_result.state == "succeeded", first_result.error
        assert first_result.files_changed == 3
        assert first_result.files_reused == 0

        (source / "service.py").write_text(
            "def service():\n    return helper() + 1\n\ndef helper():\n    return 2\n",
            encoding="utf-8",
        )
        (source / "deleted.go").unlink()
        (source / "new.ts").write_text("export const newer: number = 2;\n", encoding="utf-8")
        git_repo.index.add(["service.py", "new.ts"])
        git_repo.index.remove(["deleted.go"])
        git_repo.index.commit("update two files and delete one")

        second = Ingestion(repository_id=repository.id, requested_ref="HEAD", state="queued")
        session.add(second)
        session.commit()
        incremental = ingest_repository(session, second)
        assert incremental.state == "succeeded", incremental.error
        assert incremental.files_reused == 1
        assert incremental.files_changed == 2
        assert incremental.files_deleted == 1
        assert incremental.files_indexed == 3

        clean_repository = Repository(name="clean-build", source=str(source), source_type="local")
        session.add(clean_repository)
        session.flush()
        clean_job = Ingestion(
            repository_id=clean_repository.id, requested_ref="HEAD", state="queued"
        )
        session.add(clean_job)
        session.commit()
        clean = ingest_repository(session, clean_job)
        assert clean.state == "succeeded", clean.error
        assert clean.files_reused == 0

        def file_snapshot(ingestion_id):
            return {
                (file.path, file.language, file.blob_hash, file.content)
                for file in session.scalars(
                    select(SourceFile).where(SourceFile.ingestion_id == ingestion_id)
                )
            }

        def symbol_snapshot(ingestion_id):
            rows = session.execute(
                select(
                    SourceFile.path,
                    Symbol.stable_key,
                    Symbol.start_line,
                    Symbol.end_line,
                    Symbol.source,
                )
                .join(Symbol, Symbol.file_id == SourceFile.id)
                .where(SourceFile.ingestion_id == ingestion_id)
            )
            return set(rows)

        def relationship_snapshot(ingestion_id):
            target_symbol = aliased(Symbol)
            rows = session.execute(
                select(
                    SourceFile.path,
                    Symbol.stable_key,
                    Relationship.kind,
                    Relationship.confidence,
                    Relationship.start_line,
                    Relationship.end_line,
                    Relationship.evidence,
                    target_symbol.stable_key,
                )
                .join(Symbol, Relationship.source_symbol_id == Symbol.id)
                .join(SourceFile, Symbol.file_id == SourceFile.id)
                .outerjoin(target_symbol, Relationship.target_symbol_id == target_symbol.id)
                .where(Relationship.ingestion_id == ingestion_id)
            )
            return set(rows)

        assert file_snapshot(incremental.id) == file_snapshot(clean.id)
        assert symbol_snapshot(incremental.id) == symbol_snapshot(clean.id)
        assert relationship_snapshot(incremental.id) == relationship_snapshot(clean.id)


@pytest.fixture
def ingest_files(tmp_path, monkeypatch):
    source = tmp_path / "sample"
    git_repo = GitRepo.init(source)
    git_repo.config_writer().set_value("user", "name", "CodeMind Test").release()
    git_repo.config_writer().set_value("user", "email", "codemind@example.invalid").release()
    settings = SimpleNamespace(
        allowed_local_roots=[str(tmp_path)],
        max_repository_files=100,
        max_file_bytes=1024,
        max_total_bytes=2300,
    )
    monkeypatch.setattr("codemind.ingestion.get_settings", lambda: settings)
    database = create_engine("sqlite://")
    Base.metadata.create_all(database)
    with Session(database, expire_on_commit=False) as session:
        repository = Repository(name="sample", source=str(source), source_type="local")
        session.add(repository)
        session.flush()

        def ingest(files):
            for path, data in files.items():
                (source / path).write_bytes(data)
            git_repo.index.add(list(files))
            git_repo.index.commit("update files")
            job = Ingestion(repository_id=repository.id, requested_ref="HEAD", state="queued")
            session.add(job)
            return ingest_repository(session, job)

        yield ingest, session


def test_file_growing_past_limit_is_audited_and_removed(ingest_files):
    ingest, session = ingest_files
    first = ingest({"growing.py": b"#" * 1024, "stable.py": b"value = 1"})
    assert first.files_indexed == 2

    second = ingest({"growing.py": b"#" * 1200})
    assert second.state == "succeeded", second.error
    assert second.files_deleted == 1
    assert second.files_skipped == 1
    assert second.files_reused == 1
    assert [file.path for file in second.files] == ["stable.py"]
    event = session.scalars(select(AuditEvent).where(AuditEvent.resource_id == second.id)).one()
    assert event.commit_hash == second.commit_hash
    assert json.loads(event.metadata_json) == {"path": "growing.py", "size_bytes": 1200}


def test_oversized_files_count_in_full_toward_repository_limit(ingest_files):
    ingest, _ = ingest_files
    result = ingest({"a.py": b"#" * 1200, "b.py": b"#" * 1200})
    assert result.state == "failed"
    assert result.error == "Repository exceeds configured source byte limit"
