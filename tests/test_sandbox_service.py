import runpy
import sys
from types import ModuleType

import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize(
    ("token", "status_code", "status"),
    [(None, 503, "unconfigured"), ("", 503, "unconfigured"), ("configured", 200, "ready")],
)
def test_sandbox_health(monkeypatch, token, status_code, status):
    if token is None:
        monkeypatch.delenv("CODEMIND_SANDBOX_TOKEN", raising=False)
    else:
        monkeypatch.setenv("CODEMIND_SANDBOX_TOKEN", token)

    # Only the sandbox image installs the Docker SDK. Health must not contact the daemon.
    monkeypatch.setitem(sys.modules, "docker", ModuleType("docker"))
    app = runpy.run_module("codemind.sandbox_service")["app"]
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == status_code
    assert response.json() == {"status": status}
