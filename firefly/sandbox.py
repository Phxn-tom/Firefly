"""Fail-closed Docker sandbox runner for explicitly supplied commands."""

from __future__ import annotations

import shutil
import subprocess
from threading import Thread
from pathlib import Path
from typing import Sequence
from uuid import uuid4

from .errors import FireflyError


class SandboxUnavailable(FireflyError):
    pass


def docker_status() -> dict[str, str | bool]:
    binary = shutil.which("docker")
    if not binary:
        return {"available": False, "reason": "Docker CLI is not installed"}
    try:
        result = subprocess.run([binary, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return {"available": False, "reason": "Docker daemon check failed or timed out"}
    if result.returncode:
        return {"available": False, "reason": "Docker daemon is not running or inaccessible"}
    return {"available": True, "version": result.stdout.strip()}


def run_in_docker(image: str, command: Sequence[str], workspace: str | None = None, timeout: int = 60,
                 max_output_bytes: int = 1_048_576) -> dict[str, object]:
    """Run argv in a no-network, read-only, unprivileged container; never shell-evaluate argv."""
    status = docker_status()
    if not status["available"]:
        raise SandboxUnavailable(str(status["reason"]) + "; refusing to run unsandboxed")
    if not command:
        raise SandboxUnavailable("Provide a command to run inside the container")
    if timeout < 1 or timeout > 3600:
        raise SandboxUnavailable("timeout must be between 1 and 3600 seconds")
    argv = [shutil.which("docker") or "docker", "run", "--pull=never", "--rm",
            "--init", "--name", "firefly-sandbox-" + uuid4().hex,
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=64", "--memory=512m", "--cpus=1", "--user=65534:65534",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m"]
    if workspace is not None:
        root = str(Path(workspace).resolve())
        if not Path(root).is_dir():
            raise SandboxUnavailable(f"workspace directory does not exist: {root}")
        argv.extend(["--mount", f"type=bind,src={root},dst=/workspace,readonly", "--workdir", "/workspace"])
    else:
        argv.extend(["--workdir", "/"])
    argv.extend([image, *command])
    if max_output_bytes < 1024 or max_output_bytes > 16_777_216:
        raise SandboxUnavailable("max_output_bytes must be between 1024 and 16777216")
    try:
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise SandboxUnavailable(f"Could not start Docker: {exc}") from exc
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False}

    def drain(name: str, pipe) -> None:
        while True:
            chunk = pipe.read(65536)
            if not chunk:
                break
            remaining = max_output_bytes - len(buffers[name])
            if remaining > 0:
                buffers[name].extend(chunk[:remaining])
            if len(chunk) > remaining:
                truncated[name] = True

    readers = [Thread(target=drain, args=(name, getattr(process, name)), daemon=True)
               for name in ("stdout", "stderr")]
    for thread in readers:
        thread.start()
    timed_out = False
    try:
        return_code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        process.kill()
        return_code = process.wait()
        # Killing the Docker client alone can leave its container running. Ask
        # the daemon to stop/remove the named container before returning.
        name = argv[argv.index("--name") + 1]
        try:
            subprocess.run([argv[0], "kill", name], capture_output=True, timeout=5, check=False)
            subprocess.run([argv[0], "rm", "-f", name], capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            buffers["stderr"].extend(b"\nCould not confirm timed-out container cleanup")
    for thread in readers:
        thread.join()
    stdout = buffers["stdout"].decode("utf-8", errors="replace")
    stderr = buffers["stderr"].decode("utf-8", errors="replace")
    if timed_out:
        stderr += "\nSandbox timeout"
        return_code = 124
    return {"exit_code": return_code, "stdout": stdout, "stderr": stderr,
            "output_truncated": truncated, "sandbox": "docker-isolated", "network": "disabled",
            "workspace": "read-only" if workspace else "none mounted"}
