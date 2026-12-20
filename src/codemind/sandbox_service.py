"""Internal Docker-backed sandbox manager; child containers have no network access."""

import base64
import hmac
import io
import json
import os
import tarfile

import docker
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="CodeMind Sandbox Runner", telemetry={"logs": False})
_MAX_ARCHIVE_BYTES = 80_000_000
_MAX_FILES = 20_000
_MAX_FILE_BYTES = 20_000_000
_MAX_TIMEOUT_SECONDS = 300


@app.get("/health")
def health():
    if not os.getenv("CODEMIND_SANDBOX_TOKEN"):
        return JSONResponse({"status": "unconfigured"}, status_code=503)
    return {"status": "ready"}


def _validate_archive(archive_bytes: bytes) -> None:
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as archive:
            entries = archive.getmembers()
    except (tarfile.TarError, OSError) as exc:
        raise HTTPException(
            status_code=422, detail="Sandbox input is not a valid tar archive"
        ) from exc
    if len(entries) > _MAX_FILES + 1:
        raise HTTPException(status_code=413, detail="Sandbox archive has too many files")
    total_size = 0
    for entry in entries:
        path = entry.name.replace("\\", "/")
        parts = path.split("/")
        if path.startswith("/") or any(part in {"", ".", ".."} for part in parts):
            raise HTTPException(status_code=422, detail="Sandbox archive contains an unsafe path")
        if not (entry.isfile() or entry.isdir()):
            raise HTTPException(
                status_code=422, detail="Sandbox archive may contain only regular files"
            )
        if entry.size > _MAX_FILE_BYTES:
            raise HTTPException(
                status_code=413, detail="Sandbox archive contains an oversized file"
            )
        total_size += entry.size
        if total_size > _MAX_ARCHIVE_BYTES:
            raise HTTPException(status_code=413, detail="Sandbox archive exceeds the size limit")


@app.post("/execute")
async def execute(
    request: Request,
    authorization: str = Header(default=""),
    x_codemind_test_command: str = Header(default=""),
    x_codemind_timeout: str = Header(default="120"),
):
    expected = os.getenv("CODEMIND_SANDBOX_TOKEN", "")
    supplied = authorization.removeprefix("Bearer ")
    if not expected or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        command_json = base64.urlsafe_b64decode(x_codemind_test_command.encode()).decode("utf-8")
        command = json.loads(command_json)
        timeout_seconds = int(x_codemind_timeout)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid sandbox execution settings") from exc
    if (
        not isinstance(command, list)
        or not command
        or len(command) > 16
        or command[0] not in {"python", "python3", "pytest"}
        or any(not isinstance(arg, str) or len(arg) > 512 or "\x00" in arg for arg in command)
        or timeout_seconds < 1
        or timeout_seconds > _MAX_TIMEOUT_SECONDS
    ):
        raise HTTPException(status_code=422, detail="Unsupported sandbox execution settings")
    content_length = int(request.headers.get("content-length", "0"))
    if content_length < 1 or content_length > _MAX_ARCHIVE_BYTES:
        raise HTTPException(status_code=413, detail="Sandbox archive size is invalid")
    archive_bytes = await request.body()
    if len(archive_bytes) != content_length:
        raise HTTPException(status_code=422, detail="Sandbox archive length did not match")
    _validate_archive(archive_bytes)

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
