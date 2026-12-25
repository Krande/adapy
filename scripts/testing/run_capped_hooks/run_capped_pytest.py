"""pytest plugin loaded by ``run_capped.py``: tells it which test runs, and what the test left behind."""

import json
import os
import pathlib
import time

import pytest

_FOLDER = os.environ.get("ADA_RUN_CAPPED_EVENTS")


def _own_mb() -> float:
    """Anonymous memory of this process: its heap, without mapped files such as shared libraries."""
    for line in pathlib.Path("/proc/self/status").read_text().splitlines():
        if line.startswith("RssAnon:"):
            return int(line.split()[1]) / 1024
    return 0.0


def _write(**event) -> None:
    with open(os.path.join(_FOLDER, f"{os.getpid()}.jsonl"), "a") as f:
        f.write(json.dumps({"pid": os.getpid(), **event}) + "\n")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    if not _FOLDER:
        yield
        return
    before, started = _own_mb(), time.monotonic()
    _write(event="start", test=item.nodeid)
    yield
    after = _own_mb()
    _write(
        event="end",
        test=item.nodeid,
        mb=round(after, 1),
        grew_mb=round(after - before, 1),
        seconds=round(time.monotonic() - started, 2),
    )
