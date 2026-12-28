"""Temporary folders for work whose files must not outlive it.

A job removes its folders itself, also when it fails or is cancelled. A process that is killed can't: so the
folders of a job on a report's shared copies carry a name of their own with the process id, and the next
process that starts on the disk removes those whose process is gone."""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import tempfile

from ada.config import logger

from .scope import Scope

PREFIX = "ada-report-"
_NAME = re.compile(re.escape(PREFIX) + r"(\d+)-")


def prefix_for(scope: Scope, default: str) -> str:
    """The ``mkdtemp`` prefix for a job in ``scope``."""
    return f"{PREFIX}{os.getpid()}-" if scope.kind == "report" else default


def _runs(pid: int) -> bool:
    if pid == os.getpid():
        return False  # asked at a process's start, which has made no folder yet: it is an earlier one's
    if os.name == "nt":  # os.kill would end the process there; without a way to ask, the folder stays
        try:
            import psutil
        except ImportError:
            return True
        return psutil.pid_exists(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass  # somebody else's
    return True


def remove_leftovers() -> int:
    """Remove the folders of processes that are gone; how many. Called once when a process starts."""
    removed = 0
    try:
        for path in pathlib.Path(tempfile.gettempdir()).glob(f"{PREFIX}*"):
            named = _NAME.match(path.name)
            if named and path.is_dir() and not path.is_symlink() and not _runs(int(named[1])):
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
    except Exception as exc:  # noqa: BLE001 - tidying up must not keep a process from starting
        logger.warning("worker: old temporary folders could not be removed (%s)", type(exc).__name__)
    if removed:
        logger.info("worker: removed %d temporary folders of processes that are gone", removed)
    return removed
