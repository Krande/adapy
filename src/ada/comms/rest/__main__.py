"""Entrypoint: `python -m ada.comms.rest`.

Reads settings from env vars, creates the FastAPI app, and runs uvicorn
on the configured host/port.
"""

from __future__ import annotations

import ctypes
import os
import threading

import uvicorn

from . import local_shutdown
from .config import load_settings

#: How long a stop requested by the page waits for open connections (a
#: streaming response, a long poll) before uvicorn drops them.
LOCAL_SHUTDOWN_GRACE_S = 5.0

#: How long an idle keep-alive connection stays open. Longer than a browser keeps an idle connection
#: (Chromium: 300 s), so the browser is always the side that closes it. With uvicorn's default of 5 s the
#: server closed connections the browser was about to reuse: a GET that meets the closed socket is retried
#: by the browser, a POST is not and fails as "Failed to fetch" -- a bulk load's build requests, a few in
#: every hundred, at random. Behind a proxy that holds its own connections this is the proxy's business.
KEEP_ALIVE_S = 330


def give_freed_memory_back() -> None:
    """Has glibc return large freed blocks to the system, before any thread starts.

    By itself it raises its mmap threshold, to 32 MB, once a large block was freed. Smaller buffers
    then come from the heaps of the worker threads, which keep what is freed below anything still in
    use: a server that reads large documents grows to twice what it holds. Setting the thresholds
    switches that off. One set in the environment stays, and without mallopt nothing happens."""
    try:
        mallopt = ctypes.CDLL(None).mallopt
    except (AttributeError, OSError, TypeError):  # musl, macOS; Windows
        return
    for parameter, variable in ((-3, "MALLOC_MMAP_THRESHOLD_"), (-1, "MALLOC_TRIM_THRESHOLD_")):
        if variable not in os.environ:
            mallopt(parameter, 128 * 1024)


def run() -> None:
    give_freed_memory_back()
    settings = load_settings()
    # Importing as a string lets uvicorn reload-on-change in dev if needed
    # later; here it also keeps create_app from running twice.
    config = uvicorn.Config(
        "ada.comms.rest.app:app",
        host=settings.host,
        port=settings.port,
        log_level="info",
        timeout_keep_alive=KEEP_ALIVE_S,
    )
    # A Server object rather than ``uvicorn.run`` (which builds the same one),
    # so the local shutdown route has something to stop: ``should_exit`` is
    # what Ctrl+C sets, and the app's lifespan shutdown runs after it.
    server = uvicorn.Server(config)

    def stop() -> None:
        server.should_exit = True
        # An open connection would otherwise keep a stopped viewer alive.
        timer = threading.Timer(LOCAL_SHUTDOWN_GRACE_S, setattr, args=(server, "force_exit", True))
        timer.daemon = True
        timer.start()

    local_shutdown.set_shutdown_hook(stop)
    server.run()


if __name__ == "__main__":
    run()
