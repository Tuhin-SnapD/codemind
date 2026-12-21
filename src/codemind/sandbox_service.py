"""Internal Docker-backed sandbox manager; child containers have no network access."""

import json
import os

import docker
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

try:
    from codemind.sandbox_validation import (
        SandboxValidationError,
        parse_execution_settings,
        require_authorized,
        validate_archive,
        validate_archive_length,
        validate_content_length,
    )
except ModuleNotFoundError:  # Dockerfile.sandbox copies these modules flat into /app.
    from sandbox_validation import (  # type: ignore[no-redef]
        SandboxValidationError,
        parse_execution_settings,
        require_authorized,
        validate_archive,
        validate_archive_length,
        validate_content_length,
    )

app = FastAPI(title="CodeMind Sandbox Runner", telemetry={"logs": False})


@app.get("/health")
def health():
    if not os.getenv("CODEMIND_SANDBOX_TOKEN"):
        return JSONResponse({"status": "unconfigured"}, status_code=503)
    return {"status": "ready"}


@app.post("/execute")
async def execute(
    request: Request,
    authorization: str = Header(default=""),
    x_codemind_test_command: str = Header(default=""),
    x_codemind_timeout: str = Header(default="120"),
):
    try:
        require_authorized(authorization, os.getenv("CODEMIND_SANDBOX_TOKEN", ""))
        command, timeout_seconds = parse_execution_settings(
            x_codemind_test_command, x_codemind_timeout
        )
        content_length = int(request.headers.get("content-length", "0"))
        validate_content_length(content_length)
    except SandboxValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    archive_bytes = await request.body()
    try:
        validate_archive_length(archive_bytes, content_length)
        validate_archive(archive_bytes)
    except SandboxValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    client = None
    container = None
    try:
        client = docker.from_env(timeout=timeout_seconds + 45)
        container = client.containers.run(
            os.getenv("CODEMIND_SANDBOX_IMAGE", "codemind-sandbox:latest"),
            command=["sleep", str(timeout_seconds + 60)],
            detach=True,
            name=None,
            user="10001:10001",
            working_dir="/workspace",
            network_mode="none",
            read_only=True,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            mem_limit="1g",
            nano_cpus=1_000_000_000,
            pids_limit=128,
            tmpfs={
                "/workspace": "rw,nosuid,size=512m,uid=10001,gid=10001",
                "/tmp": "rw,nosuid,size=64m,uid=10001,gid=10001",
            },
            auto_remove=False,
        )
        if not container.put_archive("/workspace", archive_bytes):
            raise RuntimeError("Sandbox archive could not be mounted")
        exec_result = container.exec_run(
            ["python", "/app/sandbox_child.py"],
            workdir="/workspace",
            environment={
                "CODEMIND_TEST_COMMAND": json.dumps(command),
                "CODEMIND_TEST_TIMEOUT": str(timeout_seconds),
            },
            demux=True,
            stdout=True,
            stderr=True,
            user="10001:10001",
        )
        stdout_bytes, stderr_bytes = exec_result.output or (b"", b"")
        output = (stdout_bytes or b"").decode("utf-8", errors="replace").strip()
        try:
            result = json.loads(output.splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            result = {
                "status": "failed",
                "exit_code": exec_result.exit_code or 1,
                "stdout": "",
                "stderr": (stderr_bytes or b"").decode("utf-8", errors="replace")[-65536:],
                "error": "Sandbox returned an invalid result",
            }
        return JSONResponse(result)
    except docker.errors.DockerException as exc:
        raise HTTPException(status_code=503, detail="Sandbox runtime is unavailable") from exc
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except docker.errors.DockerException:
                pass
        if client is not None:
            client.close()
