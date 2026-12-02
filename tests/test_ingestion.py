from types import SimpleNamespace

from git import Repo as GitRepo
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from codemind.db import Base
from codemind.ingestion import ingest_repository
from codemind.models import Ingestion, Relationship, Repository, SourceFile, Symbol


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
