import pytest
from fastapi.testclient import TestClient

from codemind.db import Base, make_engine
from codemind.main import app


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    engine = make_engine(f"sqlite:///{(tmp_path / 'api-test.db').as_posix()}")
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr("codemind.db.get_engine", lambda: engine)
    monkeypatch.setattr("codemind.main.get_engine", lambda: engine)
    with TestClient(app) as client:
        yield client
    engine.dispose()
