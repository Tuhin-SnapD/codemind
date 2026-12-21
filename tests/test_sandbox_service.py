import base64
import io
import json
import runpy
import sys
import tarfile
from types import ModuleType

import pytest
from fastapi.testclient import TestClient


def load_sandbox_app(monkeypatch):
    # Only the sandbox image installs the Docker SDK. The stub has no
    # client factory, so a request that reached Docker would fail here.
    monkeypatch.setitem(sys.modules, "docker", ModuleType("docker"))
    return runpy.run_module("codemind.sandbox_service")["app"]


@pytest.mark.parametrize(
    ("token", "status_code", "status"),
    [(None, 503, "unconfigured"), ("", 503, "unconfigured"), ("configured", 200, "ready")],
)
def test_sandbox_health(monkeypatch, token, status_code, status):
    if token is None:
        monkeypatch.delenv("CODEMIND_SANDBOX_TOKEN", raising=False)
    else:
        monkeypatch.setenv("CODEMIND_SANDBOX_TOKEN", token)

    app = load_sandbox_app(monkeypatch)
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == status_code
    assert response.json() == {"status": status}


def command_header(command):
    return base64.urlsafe_b64encode(json.dumps(command).encode()).decode()


def archive_with_entry(name):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(name)
        info.size = len(b"content")
        archive.addfile(info, io.BytesIO(b"content"))
    return buffer.getvalue()


def test_execute_rejects_invalid_requests_before_contacting_docker(monkeypatch):
    monkeypatch.setenv("CODEMIND_SANDBOX_TOKEN", "configured")
    app = load_sandbox_app(monkeypatch)
    authorized = {
        "Authorization": "Bearer configured",
        "X-Codemind-Test-Command": command_header(["pytest", "-q"]),
        "X-Codemind-Timeout": "120",
    }
    cases = [
        (
            {**authorized, "Authorization": "Bearer wrong"},
            b"archive",
            401,
            "Unauthorized",
        ),
        (
            {"Authorization": "Bearer configured"},
            b"archive",
            422,
            "Invalid sandbox execution settings",
        ),
        (
            {**authorized, "X-Codemind-Test-Command": command_header(["bash"])},
            b"archive",
            422,
            "Unsupported sandbox execution settings",
        ),
        (authorized, b"", 413, "Sandbox archive size is invalid"),
        (
            authorized,
            archive_with_entry("../escape.py"),
            422,
            "Sandbox archive contains an unsafe path",
        ),
        (
            authorized,
            b"this is not a tar archive",
            422,
            "Sandbox input is not a valid tar archive",
        ),
    ]

    with TestClient(app) as client:
        for headers, content, status_code, detail in cases:
            response = client.post("/execute", content=content, headers=headers)
            assert response.status_code == status_code, response.text
            assert response.json() == {"detail": detail}
