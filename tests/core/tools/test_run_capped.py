"""``scripts/testing/run_capped.py`` on small made-up tests that grow on purpose."""

import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "testing" / "run_capped.py"

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="memory is measured through /proc"),
    pytest.mark.skipif(not SCRIPT.is_file(), reason="needs the repository's scripts"),
]

GROW = "import time\nkept = []\nwhile True:\n    kept.append(b'x' * 10_000_000)\n    time.sleep(0.02)\n"

CONFTEST = """
import importlib.util, os
def pytest_configure(config):
    spec = importlib.util.spec_from_file_location("hook", os.environ["ADA_RUN_CAPPED_PYTEST_HOOK"])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config.pluginmanager.register(module)
"""

TESTS = f"""
import subprocess, sys
GROW = {GROW!r}
KEPT = []
def test_small():
    pass
def test_keeps_memory():
    KEPT.append(b"x" * 30_000_000)
def test_grows():
    exec(GROW)
def test_child_grows():
    subprocess.run([sys.executable, "-c", GROW], start_new_session=True)
def test_leaves_a_process():
    subprocess.run(["sh", "-c", "setsid sleep 300 >/dev/null 2>&1 &"])
"""


def _capped(tmp_path, *command, limit=200):
    report = tmp_path / "report.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ADA_RUN_CAPPED", "PYTEST_"))}
    options = ["--limit-mb", str(limit), "--interval", "0.05", "--report", str(report)]
    done = subprocess.run(
        [sys.executable, str(SCRIPT), *options, "--", *command],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done, json.loads(report.read_text())


def _pytest(tmp_path, select):
    # A root of its own: the temporary folder may lie in the checkout, whose settings would apply.
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "conftest.py").write_text(CONFTEST)
    (tmp_path / "test_made_up.py").write_text(TESTS)
    return _capped(tmp_path, sys.executable, "-m", "pytest", "-q", "test_made_up.py", "-k", select)


@pytest.mark.parametrize("test", ["test_grows", "test_child_grows"])
def test_a_test_over_the_limit_is_ended_and_named(tmp_path, test):
    bystander = subprocess.Popen(["sleep", "60"])
    try:
        done, report = _pytest(tmp_path, f"small or {test}")
        assert bystander.poll() is None, "a process outside the run was killed"
    finally:
        bystander.kill()
        bystander.wait()
    assert done.returncode == 137, done.stderr
    assert report["over_limit"] and report["peak"]["mb"] >= 200
    assert report["peak"]["running"] == [f"test_made_up.py::{test}"]
    assert f"Running: test_made_up.py::{test}" in done.stderr


def test_memory_kept_after_a_test_and_a_process_left_running_are_named(tmp_path):
    done, report = _pytest(tmp_path, "keeps or leaves")
    assert done.returncode == 0, done.stdout + done.stderr
    kept = {e["test"].split("::")[1]: e["grew_mb"] for e in report["finished"]}
    assert kept["test_keeps_memory"] > 25 > kept["test_leaves_a_process"]
    assert [p["command"].strip() for p in report["left_running"]] == ["sleep 300"]
    assert not pathlib.Path("/proc", str(report["left_running"][0]["pid"])).exists()


def test_the_command_keeps_its_exit_code(tmp_path):
    assert _capped(tmp_path, "sh", "-c", "exit 7")[0].returncode == 7


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_growing_node_test_is_named(tmp_path):
    (tmp_path / "made_up.test.mjs").write_text(
        'import test from "node:test";\n'
        'test("small", () => {});\n'
        'test("grows", async () => {\n'
        "    const kept = [];\n"
        "    for (;;) {\n"
        "        kept.push(Buffer.alloc(1e7, 1));\n"
        "        await new Promise((r) => setTimeout(r, 20));\n"
        "    }\n"
        "});\n"
    )
    done, report = _capped(tmp_path, "node", "--test", "made_up.test.mjs")
    assert done.returncode == 137, done.stderr
    assert [t.rpartition("/")[2] for t in report["peak"]["running"]] == ["made_up.test.mjs > grows"]
