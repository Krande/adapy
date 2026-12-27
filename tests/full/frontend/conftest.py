import json
import os
import pathlib
import subprocess
import sys

import pytest
from playwright.sync_api import sync_playwright

from ada.visit import local_runtime as lr

from ._browser_record import forget_pages, note_on
from ._live import ENV_SERVER_PYTHON, isolate_home, server_python


def _shard_durations() -> dict[str, float]:
    """Measured seconds per test (setup + call + teardown) from a CI run, in shard_durations.json,
    keyed by the node id below tests/full/frontend/. Regenerate it from a run's `--durations=0` when
    the tests change a lot; a stale table only makes the split less even, never drops a test."""
    path = pathlib.Path(__file__).with_name("shard_durations.json")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _shard_weight(item, table: dict[str, float]) -> float:
    """What a browser test costs: its measured time; a test not in the table (new, or renamed) weighs
    the table's median, so it is spread out rather than piled onto one shard."""
    key = item.nodeid.split("tests/full/frontend/")[-1]
    if key in table:
        return table[key]
    known = sorted(table.values())
    return known[len(known) // 2] if known else 1.0


def shard_items(items, index: int, count: int):
    """Split `items` into `count` shards of about equal cost (greedy, heaviest first onto the lightest
    shard); returns (kept, removed) for shard `index` (1-based). Deterministic, so every shard of one
    run sees the same split and together they cover every test exactly once."""
    table = _shard_durations()
    loads = [0.0] * count
    owner: dict[str, int] = {}
    for item in sorted(items, key=lambda i: (-_shard_weight(i, table), i.nodeid)):
        k = loads.index(min(loads))
        owner[item.nodeid] = k
        loads[k] += _shard_weight(item, table)
    kept = [i for i in items if owner[i.nodeid] == index - 1]
    removed = [i for i in items if owner[i.nodeid] != index - 1]
    return kept, removed


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """CI runs the browser tests as several parallel jobs (pr-tests.yml `browser`): `ADA_TEST_SHARD=i/N`
    keeps this job's share. trylast, so the split is of what `-m` has already selected. Unset: all."""
    spec = os.environ.get("ADA_TEST_SHARD")
    if not spec:
        return
    index, count = (int(x) for x in spec.split("/"))
    assert 1 <= index <= count, f"ADA_TEST_SHARD={spec!r}: expected i/N with 1 <= i <= N"
    kept, removed = shard_items(items, index, count)
    config.hook.pytest_deselected(items=removed)
    items[:] = kept


@pytest.fixture(scope="session", autouse=True)
def ensure_playwright_installed():
    """For every browser test in this directory, whichever file runs first."""
    if sys.platform != "linux":
        return  # the browser tests are deselected off Linux (tests/conftest.py)
    with sync_playwright() as playwright:
        try:
            # Try getting the executable path of Chromium
            _ = playwright.chromium.launch(headless=True)
        except Exception as e:
            print(f"Playwright browsers are missing [{e}]. Installing them now...")
            subprocess.run(["playwright", "install"], check=True)


@pytest.fixture(autouse=True)
def browser_record():
    """Each test's failure speaks of its own pages alone."""
    forget_pages()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """A failed browser test says whether its pages lost their 3D view's context (_browser_record.py)."""
    if call.when == "call" and call.excinfo and not call.excinfo.errisinstance(pytest.skip.Exception):
        note_on(call.excinfo.value)
    yield


@pytest.fixture
def local_viewer(tmp_path, monkeypatch):
    """A local viewer of this test's own: its own home, port and token, stopped afterwards."""
    python = server_python()
    if python is None:
        why = f"no Python with the local viewer's stack: set ${ENV_SERVER_PYTHON}"
        if os.environ.get("CI"):
            pytest.fail(why)
        pytest.skip(why)
    isolate_home(tmp_path, monkeypatch)
    monkeypatch.setenv(lr.ENV_RUNTIME, "local")
    for var in ("ADA_VIEWER_CONTROL", "ADA_VIEWER_STATIC_PATH"):
        monkeypatch.delenv(var, raising=False)

    d = lr._desktop()
    port = d.free_port()
    monkeypatch.setenv("ADA_DESKTOP_PORT", str(port))
    token = d.local_access_token()
    log_path = tmp_path / "local-viewer.log"
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(
            [python, "-m", "ada.comms.rest"],
            env=lr.server_environment(port, token),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    viewer = lr.LocalViewer(port, token)
    try:
        try:
            d.wait_healthy(viewer.base, proc, timeout=180, token=token, log_hint=f"see {log_path}")
        except d.DesktopError as e:
            pytest.fail(f"{e}\n{log_path.read_text(errors='replace')[-4000:]}")
        yield viewer
    finally:
        try:
            viewer.stop()
            proc.wait(timeout=30)
        except Exception:  # noqa: BLE001 - whatever went wrong, the server must not outlive the test
            proc.kill()
            proc.wait(timeout=10)
