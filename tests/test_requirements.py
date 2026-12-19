import tomllib
from pathlib import Path

from packaging.requirements import Requirement


def test_requirements_match_runtime_dependencies():
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    lines = (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
    requirements = {
        Requirement(line) for line in lines if line.strip() and not line.lstrip().startswith("#")
    }

    assert requirements == {Requirement(dep) for dep in project["project"]["dependencies"]}
