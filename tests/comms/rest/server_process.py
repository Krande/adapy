"""A real server process for a test: ``python server_process.py`` runs ``ada.comms.rest`` with its
heartbeat sped up and one route made slow (a blob whose name starts with ``slow``)."""

from __future__ import annotations

import asyncio
import os
import pathlib
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROUTE = "/api/scopes/{scope}/blobs/{key:path}"


class Server:
    def __init__(self, folder: pathlib.Path, *, database_url: str = "", port: int | None = None, **env: str) -> None:
        if port is None:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        keep = {k: v for k, v in os.environ.items() if not k.startswith(("ADA_VIEWER_", "DATABASE_URL"))}
        self._env = keep | {
            "ADA_VIEWER_STORAGE_KIND": "local",
            "ADA_VIEWER_LOCAL_PATH": str(folder),
            "ADA_VIEWER_HOST": "127.0.0.1",
            "ADA_VIEWER_PORT": str(port),
            "DATABASE_URL": database_url,
            **env,
        }
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, __file__], env=self._env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        deadline = time.monotonic() + 120
        while True:
            try:
                with urllib.request.urlopen(f"{self.base}/healthz", timeout=2):
                    return
            except (urllib.error.URLError, OSError):
                if self.proc.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError(f"the server did not start (exit code {self.proc.poll()})") from None
                time.sleep(0.1)

    def send(self, signum: int) -> None:
        self.proc.send_signal(signum)

    def stop(self, signum: int = signal.SIGINT) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(signum)
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.kill()

    def kill(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)


def _run() -> None:
    from ada.comms.rest import background_tasks, server_runs
    from ada.comms.rest.__main__ import run
    from ada.comms.rest.db import failures as db_failures
    from ada.comms.rest.routes import storage

    server_runs.BEAT_S, server_runs.EARLY_S, server_runs.SLOW_S = 0.4, 0.2, 0.2
    server_runs.GAP_S, server_runs.SILENT_S = 5.0, 2.0
    server_runs.SETTLE_S = 0.0
    background_tasks.ISSUE_BOT_EVERY_S = 0.3
    db_failures.ISSUE_RETRY_S = (0.5,)
    before = storage._read_scope

    async def slow(ctx, request, scope, key):
        if key.startswith("slow"):
            await asyncio.sleep(600)
        return await before(ctx, request, scope, key)

    storage._read_scope = slow
    run()


if __name__ == "__main__":
    _run()
