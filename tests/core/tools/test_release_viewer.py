"""The viewer of a release is committed to main before the tag, or nothing is.

Runs scripts/packaging/release_viewer.py against a bare repository in place of the one on GitHub.
"""

from __future__ import annotations

import http.server
import importlib.util
import io
import json
import pathlib
import shutil
import subprocess
import sys
import tarfile
import threading

import pytest

_PACKAGING = pathlib.Path(__file__).parents[3] / "scripts" / "packaging"

pytestmark = pytest.mark.skipif(
    not (_PACKAGING / "release_viewer.py").is_file(), reason="no repo tree (sdist/wheel test env)"
)

BUNDLE = "src/ada/visit/rendering/resources/index.zip"
STAMP = f"{BUNDLE}.inputs"
APP = "src/frontend/src/App.tsx"


def _git(root: pathlib.Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", "-C", str(root), *identity, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _put(root: pathlib.Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(text.encode())


def _inputs(root: pathlib.Path, *args: str) -> int:
    script = root / "scripts/packaging/bundle_inputs.py"
    return subprocess.run([sys.executable, str(script), *args], capture_output=True).returncode


def _merge(root: pathlib.Path, rel: str, text: str) -> None:
    """Something lands on main."""
    _git(root, "pull", "-q", "--ff-only", "origin", "main")
    _put(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", f"change {rel}")
    _git(root, "push", "-q", "origin", "HEAD:refs/heads/main")


@pytest.fixture
def github(tmp_path):
    path = tmp_path / "github.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True)
    return path


@pytest.fixture
def others(tmp_path, github):
    """Somebody else's clone. main starts with an up-to-date bundle."""
    root = tmp_path / "others"
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    _git(root, "remote", "add", "origin", str(github))
    _put(root, "deploy/Dockerfile.viewer", "ARG ADACPP_BASE_IMAGE=example/base:1\nARG ADACPP_RENDER_REF=abc\n")
    _put(root, ".gitattributes", "*.zip -text\n")
    _put(root, APP, "export const A = 1;\n")
    _put(root, BUNDLE, "viewer 1")
    for name in ("bundle_inputs.py", "release_viewer.py"):
        _put(root, f"scripts/packaging/{name}", (_PACKAGING / name).read_text(encoding="utf-8"))
    _git(root, "add", "-A")
    assert _inputs(root, "write") == 0
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    _git(root, "push", "-q", "origin", "main")
    return root


def _build(tmp_path: pathlib.Path, github: pathlib.Path) -> pathlib.Path:
    """What the `viewer` job hands on: a build of main's tip and its stamp."""
    root = tmp_path / "build"
    subprocess.run(["git", "clone", "-q", str(github), str(root)], check=True)
    _put(root, BUNDLE, f"viewer of {(root / APP).read_text()}")
    assert _inputs(root, "write") == 0
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    for name in (BUNDLE, STAMP):
        shutil.copy(root / name, artifact)
    return artifact


def _checkout(tmp_path: pathlib.Path, github: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "tag-job"
    subprocess.run(["git", "clone", "-q", str(github), str(root)], check=True)
    return root


def _run(root: pathlib.Path, artifact: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    script = root / "scripts/packaging/release_viewer.py"
    return subprocess.run(
        [sys.executable, str(script), "commit", "--bundle", str(artifact), *args], capture_output=True, text=True
    )


def _main(github: pathlib.Path) -> str:
    return _git(github, "rev-parse", "main")


def test_an_up_to_date_viewer_is_left_alone(tmp_path, github, others):
    _merge(others, "README.md", "no viewer change\n")
    before = _main(github)
    root = _checkout(tmp_path, github)

    result = _run(root, tmp_path / "none", "--push")

    assert result.returncode == 0, result.stderr
    assert _main(github) == before == _git(root, "rev-parse", "HEAD")


def test_a_stale_viewer_is_committed_and_the_tag_holds_the_new_one(tmp_path, github, others):
    _merge(others, APP, "export const A = 2;\n")
    merge = _main(github)
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)

    result = _run(root, artifact, "--push")

    assert result.returncode == 0, result.stderr
    tip = _main(github)
    assert tip == _git(root, "rev-parse", "HEAD")
    assert _git(root, "rev-parse", "HEAD~1") == merge
    assert _git(root, "show", "--name-only", "--format=%an|%B", "HEAD").split("\n") == [
        "adapy-bundle-bot|chore: rebuild the viewer bundle",
        "",
        "",
        BUNDLE,
        STAMP,
    ]
    assert _git(root, "status", "--porcelain") == ""

    # What a download of the tag's sources holds.
    _git(github, "tag", "v1.0.1", tip)
    archive = subprocess.run(["git", "-C", str(github), "archive", "v1.0.1"], capture_output=True, check=True).stdout
    source = tmp_path / "source"
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(source, filter="data")
    assert (source / BUNDLE).read_text() == "viewer of export const A = 2;\n"
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    _git(source, "add", "-A")
    assert _inputs(source, "check", "--built") == 0

    # The run started again, after the tag failed for example.
    assert _run(root, artifact, "--push").returncode == 0
    assert _main(github) == tip


@pytest.mark.parametrize("artifact_is", ["missing", "without a stamp", "changed"])
def test_a_viewer_that_fails_its_check_is_not_committed(tmp_path, github, others, artifact_is):
    _merge(others, APP, "export const A = 2;\n")
    before = _main(github)
    artifact = _build(tmp_path, github)
    if artifact_is == "missing":
        shutil.rmtree(artifact)
    elif artifact_is == "without a stamp":
        (artifact / "index.zip.inputs").unlink()
    else:
        (artifact / "index.zip").write_text("another viewer")
    root = _checkout(tmp_path, github)

    result = _run(root, artifact, "--push")

    assert result.returncode != 0
    assert _main(github) == before == _git(root, "rev-parse", "HEAD")


def test_main_moved_without_a_viewer_change(tmp_path, github, others):
    _merge(others, APP, "export const A = 2;\n")
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)
    _merge(others, "README.md", "in between\n")
    between = _main(github)

    result = _run(root, artifact, "--push")

    assert result.returncode == 0, result.stderr
    assert _git(github, "rev-parse", "main~1") == between
    assert _inputs(root, "check", "--built") == 0


@pytest.mark.parametrize("built", [True, False])
def test_main_moved_with_a_viewer_change(tmp_path, github, others, built):
    if built:
        _merge(others, APP, "export const A = 2;\n")
        artifact = _build(tmp_path, github)
    else:  # it was up to date, so there is no artifact
        artifact = tmp_path / "none"
    root = _checkout(tmp_path, github)
    _merge(others, APP, "export const A = 3;\n")
    before = _main(github)

    result = _run(root, artifact, "--push")

    assert result.returncode != 0
    assert "Re-run all jobs" in result.stderr
    assert _main(github) == before


@pytest.mark.skipif(sys.platform == "win32", reason="a git hook in sh")
@pytest.mark.parametrize("change", ["README.md", APP])
def test_main_moves_at_the_moment_of_the_push(tmp_path, github, others, change):
    _merge(others, APP, "export const A = 2;\n")
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)
    _put(others, change, "just now\n")
    _git(others, "pull", "-q", "--ff-only", "origin", "main")
    _git(others, "add", "-A")
    _git(others, "commit", "-qm", "just now")
    now = _git(others, "rev-parse", "HEAD")
    # Runs after the fetch and before the push; once.
    hook = root / ".git/hooks/pre-push"
    hook.write_text(f'#!/bin/sh\nrm "$0"\nexec git -C "{others}" push -q origin HEAD:refs/heads/main\n')
    hook.chmod(0o755)

    result = _run(root, artifact, "--push")

    assert not hook.exists()
    if change == APP:
        assert result.returncode != 0
        assert _main(github) == now
    else:
        assert result.returncode == 0, result.stderr
        assert _git(github, "rev-parse", "main~1") == now


@pytest.mark.skipif(sys.platform == "win32", reason="a git hook in sh")
def test_a_refused_push_is_an_error(tmp_path, github, others):
    _merge(others, APP, "export const A = 2;\n")
    before = _main(github)
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)
    hook = github / "hooks/pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho no right to push >&2\nexit 1\n")
    hook.chmod(0o755)

    result = _run(root, artifact, "--push")

    assert result.returncode != 0
    assert "did not take the viewer bundle" in result.stderr
    assert _main(github) == before


@pytest.mark.parametrize("stale", [True, False])
def test_a_trial_commits_here_and_pushes_nothing(tmp_path, github, others, stale):
    if stale:
        _merge(others, APP, "export const A = 2;\n")
    before = _main(github)
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)
    _git(root, "checkout", "-q", "--detach")

    result = _run(root, artifact)

    assert result.returncode == 0, result.stderr
    assert _main(github) == before == _git(root, "rev-parse", "HEAD~1")
    assert _inputs(root, "check", "--built") == 0


def test_nothing_is_pushed_from_another_branch_or_a_changed_checkout(tmp_path, github, others):
    root = _checkout(tmp_path, github)
    _put(root, APP, "work in progress\n")
    assert _run(root, tmp_path / "none", "--push").returncode != 0
    assert (root / APP).read_text() == "work in progress\n"
    _git(root, "stash", "-q")
    _git(root, "checkout", "-q", "-b", "topic")
    assert _run(root, tmp_path / "none", "--push").returncode != 0


# --- does a push need a viewer? ----------------------------------------------------------------------


class _Api(http.server.BaseHTTPRequestHandler):
    """GitHub's answers, from this machine: ``server.pulls`` by commit, or ``server.fault``."""

    def do_GET(self):
        self.server.asked.append((self.path, self.headers["Authorization"]))
        fault = self.server.fault
        if isinstance(fault, int):
            self.send_error(fault)
            return
        sha = self.path.split("/commits/")[1].split("/pulls")[0]
        body = fault if fault is not None else json.dumps(self.server.pulls.get(sha, []))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def api(tmp_path, monkeypatch):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Api)
    server.pulls, server.fault, server.asked = {}, None, []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("GITHUB_API_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/name")
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def _pull(sha: str, *labels: str, **other) -> dict:
    """A merged pull request as the API lists it."""
    return {
        "number": 7,
        "merged_at": "2020-01-01T00:00:00Z",
        "merge_commit_sha": sha,
        "labels": [{"name": label} for label in labels],
        **other,
    }


def _decide(root: pathlib.Path, monkeypatch, event: dict, *args: str) -> dict[str, str]:
    """The outputs of the step that decides."""
    spec = importlib.util.spec_from_file_location("release_viewer", _PACKAGING / "release_viewer.py")
    release_viewer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release_viewer)
    monkeypatch.setattr(release_viewer, "LOOKUP_DELAY_S", 0)
    files = root.parent / "event.json", root.parent / "output"
    files[0].write_text(json.dumps(event))
    files[1].unlink(missing_ok=True)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(files[0]))
    monkeypatch.setenv("GITHUB_OUTPUT", str(files[1]))
    assert release_viewer.main(["--root", str(root), "decide", *args]) == 0
    return dict(line.split("=") for line in files[1].read_text().splitlines())


SKIPPED = {"skip": "true", "build": "false"}
BUILT = {"skip": "false", "build": "true"}


@pytest.mark.parametrize(
    "labels, expected",
    [
        (["release-skip"], SKIPPED),
        (["dependencies", "release-skip"], SKIPPED),
        ([], BUILT),
        (["dependencies"], BUILT),
        (["release-auto"], BUILT),
        (["release-patch"], BUILT),
        (["release-minor"], BUILT),
        (["release-major"], BUILT),
        (["release-other"], BUILT),
        (["Release-Skip"], BUILT),
        (["release-skip", "release-patch"], BUILT),
        (["release-skip", "release-auto"], BUILT),
    ],
)
def test_only_release_skip_leaves_main_with_the_viewer_it_has(
    tmp_path, github, others, api, monkeypatch, labels, expected
):
    _merge(others, APP, "export const A = 2;\n")
    sha = _main(github)
    api.pulls[sha] = [_pull(sha, *labels)]
    assert _decide(_checkout(tmp_path, github), monkeypatch, {"after": sha}) == expected
    assert api.asked == [(f"/repos/owner/name/commits/{sha}/pulls?per_page=100", "Bearer t0ken")]


@pytest.mark.parametrize("case", ["none", "open", "of another commit", "two", "one of two"])
def test_the_pull_request_must_be_the_one_that_was_merged(tmp_path, github, others, api, monkeypatch, case):
    _merge(others, APP, "export const A = 2;\n")
    sha = _main(github)
    skip = _pull(sha, "release-skip")
    api.pulls[sha] = {
        "none": [],
        "open": [{**skip, "merged_at": None}],
        "of another commit": [{**skip, "merge_commit_sha": "0" * 40}],
        "two": [skip, {**skip, "number": 8}],
        # An open one that holds the commit too is no second one.
        "one of two": [{**skip, "merged_at": None, "number": 8}, skip],
    }[case]
    expected = SKIPPED if case == "one of two" else BUILT
    assert _decide(_checkout(tmp_path, github), monkeypatch, {"after": sha}) == expected
    # GitHub may link the two a moment later.
    assert len(api.asked) == (1 if case in ("two", "one of two") else 3)


@pytest.mark.parametrize(
    "fault",
    [403, 404, 500, "", "<html>", "null", "{}", '{"message": "no"}', "[1]", '[{"merged_at": 1}]', "gone", "label"],
)
def test_without_a_clear_answer_main_gets_its_viewer(tmp_path, github, others, api, monkeypatch, capsys, fault):
    _merge(others, APP, "export const A = 2;\n")
    sha = _main(github)
    api.fault = fault
    if fault == "gone":
        monkeypatch.setenv("GITHUB_API_URL", "http://127.0.0.1:1")
    elif fault == "label":
        api.fault = json.dumps([_pull(sha, labels=None)])
    assert _decide(_checkout(tmp_path, github), monkeypatch, {"after": sha}) == BUILT
    if fault in (403, "gone", "label"):
        assert "::warning::" in capsys.readouterr().out


def test_an_up_to_date_viewer_is_not_built_again(tmp_path, github, others, api, monkeypatch):
    _merge(others, "README.md", "no viewer change\n")
    sha = _main(github)
    root = _checkout(tmp_path, github)
    for label, skip in (("release-patch", "false"), ("release-skip", "true")):
        api.pulls[sha] = [_pull(sha, label)]
        assert _decide(root, monkeypatch, {"after": sha}) == {"skip": skip, "build": "false"}


def test_a_manual_start_and_a_trial_ask_nobody(tmp_path, github, others, api, monkeypatch):
    root = _checkout(tmp_path, github)
    # A trial builds even an up-to-date viewer, whatever its event says.
    assert _decide(root, monkeypatch, {"after": "1" * 40, "pull_request": {}}, "--trial") == BUILT
    assert _decide(root, monkeypatch, {"inputs": {"dry_run": False}}) == {"skip": "false", "build": "false"}
    _merge(others, APP, "export const A = 2;\n")
    _git(root, "pull", "-q")
    assert _decide(root, monkeypatch, {"inputs": {"dry_run": False}}) == BUILT
    assert api.asked == []


def test_the_next_release_brings_the_viewer_of_everything_skipped_before(tmp_path, github, others, api, monkeypatch):
    """The two jobs of three merges, as the workflow runs them."""
    commits = []
    for number, label in enumerate(("release-skip", "release-skip", "release-patch"), start=2):
        _merge(others, "README.md" if label == "release-patch" else APP, f"export const A = {number};\n")
        sha = _main(github)
        api.pulls[sha] = [_pull(sha, label)]
        run = tmp_path / f"run{number}"
        run.mkdir()
        root = _checkout(run, github)
        outputs = _decide(root, monkeypatch, {"after": sha})
        artifact = _build(run, github) if outputs["build"] == "true" else run / "none"
        if outputs["skip"] != "true":
            result = _run(root, artifact, "--push")
            assert result.returncode == 0, result.stderr
        commits.append(_git(github, "rev-list", "--count", "--author=adapy-bundle-bot", "main"))

    assert commits == ["0", "0", "1"]
    assert _inputs(root, "check", "--built") == 0
    assert _git(root, "rev-parse", "HEAD") == _main(github)
    assert (root / BUNDLE).read_text() == "viewer of export const A = 3;\n"


@pytest.mark.skipif(sys.platform == "win32", reason="a git hook in sh")
@pytest.mark.parametrize("stale", [True, False])
def test_a_release_after_a_skipped_push_goes_out_only_with_its_viewer(tmp_path, github, others, stale):
    """The label was changed after the viewer job read it, so deputy makes a release."""
    if stale:
        _merge(others, APP, "export const A = 2;\n")
    before = _main(github)
    root = _checkout(tmp_path, github)
    script = root / "scripts/packaging/release_viewer.py"
    subprocess.run([sys.executable, str(script), "guard"], check=True)

    # What semantic-release does: a commit, a tag, and two pushes by url.
    _put(root, "pyproject.toml", 'version = "1.0.1"\n')
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "1.0.1")
    _git(root, "tag", "v1.0.1")
    pushes = [
        subprocess.run(["git", "-C", str(root), "push", str(github), *what], capture_output=True, text=True)
        for what in (["main"], ["tag", "v1.0.1"])
    ]

    if stale:
        assert all(push.returncode != 0 and "Re-run all jobs" in push.stderr for push in pushes)
        assert _main(github) == before and _git(github, "tag") == ""
    else:
        assert all(push.returncode == 0 for push in pushes), pushes
        assert _main(github) == _git(github, "rev-parse", "v1.0.1") != before
