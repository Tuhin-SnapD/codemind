import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from codemind.db import Base, make_engine
from codemind.main import app


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    engine = make_engine(f"sqlite:///{(tmp_path / 'api-test.db').as_posix()}")
    Base.metadata.create_all(bind=engine)
    test_sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr("codemind.db.SessionLocal", test_sessions)
    monkeypatch.setattr("codemind.main.SessionLocal", test_sessions)
    monkeypatch.setattr("codemind.main.engine", engine)
    with TestClient(app) as client:
        yield client
    engine.dispose()
