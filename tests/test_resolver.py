import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from codemind.codeintel.resolver import _module_candidates, resolve_cross_file_relationships
from codemind.db import Base
from codemind.ingestion import _store_parse
from codemind.models import Ingestion, Relationship, Repository, Symbol


def test_module_candidates_stop_at_first_package():
    packages = {"src", "src/pkg", "services/backend"}
    assert _module_candidates(r"src\pkg\__init__.py", packages) == ["src.pkg", "pkg"]
    assert _module_candidates("services/backend/pkg/a.py", packages) == [
        "services.backend.pkg.a",
        "backend.pkg.a",
    ]


@pytest.mark.parametrize(
    ("roots", "expected"),
    [
        (["src/"], "src/"),
        (["backend/"], "backend/"),
        (["app/"], "app/"),
        (["services/backend/"], "services/backend/"),
        (["backend/", ""], ""),
        (["", "backend/"], ""),
        (["backend/", "app/"], "app/"),
        (["app/", "backend/"], "app/"),
    ],
)
def test_python_imports_and_calls_across_source_roots(roots, expected):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        repo = Repository(name="sample", source="sample", source_type="local")
        ingestion = Ingestion(repository=repo)
        session.add(ingestion)
        session.flush()
        for root in roots:
            _store_parse(session, ingestion, f"{root}pkg/__init__.py", "python", b"")
            _store_parse(
                session, ingestion, f"{root}pkg/a.py", "python", b"def helper():\n    return 1\n"
            )
        _store_parse(
            session,
            ingestion,
            f"{roots[0]}pkg/b.py",
            "python",
            b"from pkg.a import helper\n\ndef caller():\n    return helper()\n",
        )

        resolve_cross_file_relationships(session, ingestion)

        edges = session.scalars(
            select(Relationship).where(Relationship.kind.in_(["IMPORTS", "CALLS"]))
        ).all()
        assert sorted(edge.kind for edge in edges) == ["CALLS", "IMPORTS"]
        for edge in edges:
            assert edge.target_symbol_id is not None
            target = session.get(Symbol, edge.target_symbol_id)
            assert target.name == "helper"
            assert target.file.path == f"{expected}pkg/a.py"
