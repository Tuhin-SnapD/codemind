from collections.abc import Generator
from pathlib import Path
from threading import Lock

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session

from codemind.config import get_settings


class Base(DeclarativeBase):
    pass


def ensure_sqlite_directory(database_url: str) -> None:
    if database_url.startswith("sqlite:///") and ":memory:" not in database_url:
        db_path = database_url.removeprefix("sqlite:///")
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)


def make_engine(url: str | None = None) -> Engine:
    database_url = url or get_settings().database_url
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False, "timeout": 30} if is_sqlite else {}
    ensure_sqlite_directory(database_url)
    eng = create_engine(database_url, connect_args=connect_args, pool_pre_ping=True)
    if is_sqlite and ":memory:" not in database_url:

        @event.listens_for(eng, "connect")
        def _configure_sqlite_pragmas(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=15000")
            cursor.close()

    return eng


_engine: Engine | None = None
_engine_lock = Lock()


def get_engine() -> Engine:
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = make_engine()
        return _engine


def SessionLocal() -> Session:
    return Session(bind=get_engine(), autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session
