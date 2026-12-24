"""Run a test command under a memory limit for its whole process tree (Linux).

    python scripts/testing/run_capped.py [--limit-mb 3072] [--report out.json] -- pytest tests/core -n 4
    python scripts/testing/run_capped.py -- npm --prefix src/frontend test

The memory of the command and of everything it starts is added up a few times a second: pytest-xdist
workers, forked converters, browsers, ``node --test`` files, and processes that moved to a session of
their own or lost their parent. Above the limit only this command's processes are killed, and the
report names the tests that were running and what each process held. The exit code is then 137.

Memory is the proportional set size (``Pss``): a page several processes share is counted once, so
forked children are not charged again for what they share with their parent.

At the end it prints the peak, the tests with the highest peak, the tests after which a pytest
process kept more memory than before, and the processes the command left running (they are killed).

Standard library only, so it runs in any environment.
"""

from __future__ import annotations

import argparse
import collections
import ctypes
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HOOKS = pathlib.Path(__file__).resolve().parent / "run_capped_hooks"
#: Directory the pytest plugin and the node hook write to: one event per line, one file per process.
EVENTS_ENV = "ADA_RUN_CAPPED_EVENTS"
#: The pytest plugin's file. tests/conftest.py loads it by path: the pixi test tasks set PYTHONPATH
#: themselves, so a plugin named in PYTEST_PLUGINS would not be found there.
PYTEST_HOOK_ENV = "ADA_RUN_CAPPED_PYTEST_HOOK"
EXIT_OVER_LIMIT = 137
PR_SET_CHILD_SUBREAPER = 36
MB = 1024 * 1024


def _parents() -> dict[int, int]:
    """``{pid: parent pid}`` of every live process."""
    out = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            stat = pathlib.Path("/proc", entry, "stat").read_text()
        except OSError:
            continue
        # The command name may hold spaces and brackets: the fields start after the last ")".
        state, ppid = stat.rpartition(")")[2].split()[:2]
        if state not in ("Z", "X"):
            out[int(entry)] = int(ppid)
    return out


def descendants(root: int) -> list[int]:
    children = collections.defaultdict(list)
    for pid, ppid in _parents().items():
        children[ppid].append(pid)
    found, todo = [], [root]
    while todo:
        new = children.get(todo.pop(), [])
        found += new
        todo += new
    return found


def memory(pid: int) -> int:
    """Bytes of real memory of ``pid``: ``Pss``, or 0 once it has gone."""
    try:
        for line in pathlib.Path("/proc", str(pid), "smaps_rollup").read_text().splitlines():
            if line.startswith("Pss:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return 0


def command_line(pid: int) -> str:
    try:
        return pathlib.Path("/proc", str(pid), "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return "?"


def kill_tree(root: int) -> None:
    """SIGKILL every descendant of ``root``. Repeated, since a process may fork while we look."""
    for _ in range(100):
        pids = descendants(root)
        if not pids:
            return
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        _reap()
        time.sleep(0.02)


def _reap(main: int | None = None) -> int | None:
    """Collect every child that has ended (orphans become ours too); ``main``'s exit code if it did."""
    code = None
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return code
        if pid == 0:
            return code
        if pid == main:
            code = os.waitstatus_to_exitcode(status)


class Events:
    """What the hooks in the test processes wrote: which test runs where, and what it left behind."""

    def __init__(self, folder: pathlib.Path):
        self.folder = folder
        self.running: dict[int, str] = {}
        self.finished: list[dict] = []
        self._offsets: dict[str, int] = {}

    def read(self) -> None:
        for path in self.folder.glob("*.jsonl"):
            with path.open("rb") as f:
                f.seek(self._offsets.get(path.name, 0))
                for line in f:
                    if not line.endswith(b"\n"):
                        break
                    self._offsets[path.name] = self._offsets.get(path.name, 0) + len(line)
                    self._take(json.loads(line))

    def _take(self, event: dict) -> None:
        if event["event"] == "start":
            self.running[event["pid"]] = event["test"]
        else:
            self.running.pop(event["pid"], None)
            self.finished.append(event)


def hook_environment(folder: str) -> dict[str, str]:
    env = dict(os.environ)
    env[EVENTS_ENV] = folder
    env[PYTEST_HOOK_ENV] = str(HOOKS / "run_capped_pytest.py")
    env["NODE_OPTIONS"] = f"{env.get('NODE_OPTIONS', '')} --import {(HOOKS / 'run_capped_node.mjs').as_uri()}".strip()
    return env


def run(command: list[str], limit: int, interval: float, report: str | None, top: int) -> int:
    ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    folder = tempfile.mkdtemp(prefix="run_capped_")
    me, started = os.getpid(), time.monotonic()
    events, per_test = Events(pathlib.Path(folder)), {}
    peak, peak_at, over, code = 0, {}, False, None

    # Held until the end: a Popen object that is dropped collects the exit status _reap() waits for.
    process = subprocess.Popen(command, env=hook_environment(folder), start_new_session=True)

    def stop(signum, _frame):
        kill_tree(me)
        shutil.rmtree(folder, ignore_errors=True)
        sys.exit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def snapshot(sizes: dict[int, int]) -> dict:
        largest = sorted(sizes, key=sizes.get, reverse=True)[:8]
        return {
            "seconds": round(time.monotonic() - started, 1),
            "mb": round(sum(sizes.values()) / MB),
            "processes": len(sizes),
            "running": sorted(set(events.running.values())),
            "largest": [
                {"pid": p, "mb": round(sizes[p] / MB), "test": events.running.get(p), "command": command_line(p)[:160]}
                for p in largest
            ],
        }

    while code is None:
        events.read()
        sizes = {pid: memory(pid) for pid in descendants(me)}
        total = sum(sizes.values())
        for test in set(events.running.values()):
            per_test[test] = max(per_test.get(test, 0), total)
        if total > peak:
            peak, peak_at = total, snapshot(sizes)
        if total > limit:
            over = True
            kill_tree(me)
            break
        code = _reap(process.pid)
        if code is None:
            time.sleep(interval)

    process.returncode = code if code is not None else -signal.SIGKILL
    events.read()
    left = (
        [] if over else [{"pid": p, "mb": round(memory(p) / MB), "command": command_line(p)} for p in descendants(me)]
    )
    kill_tree(me)
    _reap()
    shutil.rmtree(folder, ignore_errors=True)

    grown = [e for e in events.finished if e.get("grew_mb", 0) >= 1]
    grown.sort(key=lambda e: -e["grew_mb"])
    result = {
        "command": command,
        "over_limit": over,
        "limit_mb": round(limit / MB),
        "exit_code": code,
        "seconds": round(time.monotonic() - started, 1),
        "peak": peak_at,
        "peak_mb_by_test": {t: round(m / MB) for t, m in sorted(per_test.items(), key=lambda i: -i[1])},
        "finished": events.finished,
        "left_running": left,
    }
    if report:
        pathlib.Path(report).write_text(json.dumps(result, indent=1))
    _print(result, grown, top)
    if over:
        return EXIT_OVER_LIMIT
    return code if code >= 0 else 128 - code


def _print(result: dict, grown: list[dict], top: int) -> None:
    def say(text: str = "") -> None:
        print(text, file=sys.stderr)

    peak = result["peak"]
    say("\n======== memory of the run ========")
    if result["over_limit"]:
        say(f"ENDED: {peak['mb']} MB in use, the limit is {result['limit_mb']} MB.")
        say("Running: " + (", ".join(peak["running"]) or "no test (start, collection or end of the run)"))
    say(f"peak {peak.get('mb', 0)} MB in {peak.get('processes', 0)} processes after {peak.get('seconds', 0)} s, at:")
    for p in peak.get("largest", []):
        say(f"  {p['mb']:>6} MB  {p['pid']}  {p['test'] or p['command']}")
    if result["peak_mb_by_test"]:
        say("highest total while a test ran:")
        for test, mb in list(result["peak_mb_by_test"].items())[:top]:
            say(f"  {mb:>6} MB  {test}")
    if grown:
        say("memory a test process kept after a test:")
        for e in grown[:top]:
            say(f"  {e['grew_mb']:>+6.0f} MB  {e['test']}  (now {e['mb']:.0f} MB)")
    if result["left_running"]:
        say("left running by the command, now killed:")
        for p in result["left_running"]:
            say(f"  {p['mb']:>6} MB  {p['pid']}  {p['command'][:160]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit-mb", type=int, default=3072, help="limit for the whole process tree (default 3072)")
    parser.add_argument("--interval", type=float, default=0.2, help="seconds between two measurements")
    parser.add_argument("--report", help="write the measurements to this JSON file")
    parser.add_argument("--top", type=int, default=5, help="lines per list in the printed summary")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- and the command to run")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no command given")
    if sys.platform != "linux":
        print("run_capped: memory is only measured on Linux; running without a limit", file=sys.stderr)
        return subprocess.call(command)
    return run(command, args.limit_mb * MB, args.interval, args.report, args.top)


if __name__ == "__main__":
    sys.exit(main())
