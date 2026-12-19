import os
import subprocess
import sys


def test_first_session_uses_settings_at_first_use(tmp_path):
    # conftest imports the app, so exercise the first import in a fresh interpreter.
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
from pathlib import Path

from codemind import db

assert not Path("initial").exists()
os.environ["CODEMIND_DATABASE_URL"] = "sqlite:///selected/db.sqlite"
with db.SessionLocal() as first, db.SessionLocal() as second:
    engine = first.get_bind()
    assert engine is second.get_bind() is db.get_engine()
    assert engine.url.database == "selected/db.sqlite"
    assert Path("selected").is_dir()
    assert not Path("initial").exists()
""",
        ],
        cwd=tmp_path,
        env={**os.environ, "CODEMIND_DATABASE_URL": "sqlite:///initial/db.sqlite"},
        check=True,
    )
