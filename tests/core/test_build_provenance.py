"""``ada build`` provenance: no ``git`` is run, and no credential-bearing URL reaches build.json."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import sys

import pytest

from ada.build import _provenance
from ada.build.cli import cmd_run

_SRC_ADA = pathlib.Path(__file__).parents[2] / "src" / "ada"

# Ways a module could run git: a "git" argv element, a shell string starting with git, the
# GitPython package, or git-specific environment plumbing.
_GIT_INVOCATION = [
    re.compile(r"""[\[(]\s*(["'])git\1\s*,"""),
    re.compile(r"""(?:run|call|check_call|check_output|Popen|system|popen)\(\s*f?["']git\s"""),
    re.compile(r"^\s*(?:import git\b|from git import)", re.MULTILINE),
    re.compile(r"GIT_SSH_COMMAND|GIT_DIR\b|which\(\s*[\"']git[\"']"),
]

_CRED_URL = "https://ci-user:s3cr3t-t0ken@git.example.com/org/repo.git"
_CI_ENV_NAMES = (
    "ADA_BUILD_COMMIT",
    "ADA_BUILD_BRANCH",
    "ADA_BUILD_DIRTY",
    "GITHUB_SHA",
    "GITHUB_REF_NAME",
    "FORGEJO_SHA",
    "FORGEJO_REF_NAME",
    "CI_COMMIT_SHA",
    "CI_COMMIT_BRANCH",
)


@pytest.mark.skipif(not _SRC_ADA.is_dir(), reason="no source tree (sdist/wheel test env)")
def test_no_module_under_src_ada_runs_git():
    offenders = []
    for path in sorted(_SRC_ADA.rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern in _GIT_INVOCATION:
            for m in pattern.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                offenders.append(f"{path.relative_to(_SRC_ADA.parent)}:{line}: {m.group(0).strip()}")
    assert not offenders, "git must not be run from adapy:\n" + "\n".join(offenders)


def test_the_grep_catches_the_forms_it_is_meant_to():
    samples = [
        'subprocess.check_output(["git", "rev-parse", "HEAD"])',
        "subprocess.run(['git', *args])",
        'os.system("git status")',
        "import git",
        'env["GIT_SSH_COMMAND"] = "ssh"',
    ]
    for s in samples:
        assert any(p.search(s) for p in _GIT_INVOCATION), s
    # Reading the ``git`` block of a sidecar is not running git.
    assert not any(p.search('meta.get("git") or meta["git"]') for p in _GIT_INVOCATION)


@pytest.fixture
def clean_ci_env(monkeypatch):
    for name in _CI_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_resolve_prefers_explicit_values_over_the_environment():
    env = {"GITHUB_SHA": "a" * 40, "GITHUB_REF_NAME": "main"}
    p = _provenance.resolve(commit="B" * 40, branch="feat/x", dirty=True, env=env)
    assert (p.commit, p.branch, p.is_dirty) == ("b" * 40, "feat/x", True)


@pytest.mark.parametrize(
    "env, expected",
    [
        ({"GITHUB_SHA": "a" * 40, "GITHUB_REF_NAME": "main"}, ("a" * 40, "main")),
        ({"FORGEJO_SHA": "c" * 40, "FORGEJO_REF_NAME": "dev"}, ("c" * 40, "dev")),
        ({"CI_COMMIT_SHA": "d" * 40, "CI_COMMIT_BRANCH": "rel/1"}, ("d" * 40, "rel/1")),
        (
            {"ADA_BUILD_COMMIT": "e" * 7, "ADA_BUILD_BRANCH": "x", "GITHUB_SHA": "a" * 40, "GITHUB_REF_NAME": "main"},
            ("e" * 7, "x"),
        ),
        ({}, ("", "")),
    ],
)
def test_resolve_reads_ci_environment(env, expected):
    p = _provenance.resolve(env=env)
    assert (p.commit, p.branch) == expected
    assert p.is_dirty is False


def test_dirty_from_environment_and_timestamp_is_utc_build_time():
    now = dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc)
    p = _provenance.resolve(env={"ADA_BUILD_DIRTY": "true"}, now=now)
    assert p.is_dirty is True
    assert p.timestamp == "2026-01-02T03:04:05+00:00"


@pytest.mark.parametrize("commit", ["not-a-sha", _CRED_URL, "abc", "a" * 65])
def test_a_commit_that_is_not_an_object_id_is_refused(commit):
    with pytest.raises(ValueError):
        _provenance.resolve(commit=commit, env={})


@pytest.mark.parametrize("branch", [_CRED_URL, "git@host:org/repo.git", "ssh://host/repo", "a b"])
def test_a_branch_that_looks_like_a_url_is_refused(branch):
    with pytest.raises(ValueError):
        _provenance.resolve(commit="a" * 40, branch=branch, env={})


def test_provenance_records_no_remote_url():
    keys = set(_provenance.resolve(commit="a" * 40, branch="main", env={}).to_dict())
    assert keys == {"commit", "branch", "is_dirty", "timestamp"}


def test_sanitize_drops_the_remote_url_of_an_older_sidecar_and_keeps_the_rest():
    old = {
        "schema_version": 1,
        "project_id": "demo",
        "entrypoint": "main",
        "artefact": "model.glb",
        "git": {
            "commit": "a" * 40,
            "parents": ["b" * 40],
            "branch": "main",
            "author": "dev@example.com",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "remote_url": _CRED_URL,
            "is_dirty": False,
        },
    }
    clean = _provenance.sanitize_sidecar(old)
    assert "s3cr3t" not in json.dumps(clean)
    assert clean["git"] == {k: v for k, v in old["git"].items() if k != "remote_url"}
    assert clean["artefact"] == "model.glb" and clean["schema_version"] == 1
    assert old["git"]["remote_url"] == _CRED_URL  # the input is not mutated
    assert _provenance.branch_and_commit(old) == ("main", "a" * 40)
    assert _provenance.branch_and_commit({"artefact": "x"}) == ("", "")


def _project(tmp_path: pathlib.Path) -> pathlib.Path:
    (tmp_path / "make.py").write_text("import pathlib\npathlib.Path('out.json').write_text('{}')\n")
    cfg = tmp_path / "ada_config.toml"
    cfg.write_text(
        '[project]\nid = "demo"\n\n' '[[entrypoint]]\nname = "main"\nscript = "make.py"\nartefacts = ["out.json"]\n'
    )
    return cfg


def _args(cfg: pathlib.Path, tmp_path: pathlib.Path, **kw) -> argparse.Namespace:
    base = dict(config=str(cfg), entrypoint=None, output_dir=str(tmp_path / ".ada-build"))
    base.update(kw)
    return argparse.Namespace(**base)


def test_run_writes_caller_provenance_and_no_url_even_with_credential_urls_in_the_env(tmp_path, clean_ci_env):
    # Variables CI systems set that hold clone URLs, some with credentials (GitLab's
    # CI_REPOSITORY_URL carries a job token). None of them may reach build.json.
    for name in ("CI_REPOSITORY_URL", "GITHUB_SERVER_URL", "FORGEJO_SERVER_URL", "GIT_URL", "REPO_URL"):
        clean_ci_env.setenv(name, _CRED_URL)
    clean_ci_env.setenv("GITHUB_SHA", "f" * 40)
    clean_ci_env.setenv("GITHUB_REF_NAME", "feat/x")
    cfg = _project(tmp_path)

    assert cmd_run(_args(cfg, tmp_path)) == 0

    # the artefact is declared outside the output dir, so it is staged there with its sidecar
    sidecar = tmp_path / ".ada-build" / "main" / "out.json.build.json"
    text = sidecar.read_text()
    assert "s3cr3t" not in text and "://" not in text and "@" not in text
    meta = json.loads(text)
    assert meta["schema_version"] == _provenance.SCHEMA_VERSION
    assert meta["git"]["commit"] == "f" * 40
    assert meta["git"]["branch"] == "feat/x"
    assert meta["git"]["is_dirty"] is False
    assert "remote_url" not in meta["git"]


def test_run_takes_cli_options_over_env(tmp_path, clean_ci_env):
    clean_ci_env.setenv("GITHUB_SHA", "f" * 40)
    cfg = _project(tmp_path)
    assert cmd_run(_args(cfg, tmp_path, commit="1" * 40, branch="main", dirty=True)) == 0
    git = json.loads((tmp_path / ".ada-build" / "main" / "out.json.build.json").read_text())["git"]
    assert (git["commit"], git["branch"], git["is_dirty"]) == ("1" * 40, "main", True)


def test_run_refuses_a_url_as_branch(tmp_path, clean_ci_env, capsys):
    cfg = _project(tmp_path)
    assert cmd_run(_args(cfg, tmp_path, commit="1" * 40, branch=_CRED_URL)) == 2
    assert not list(tmp_path.rglob("*.build.json"))


def test_ada_build_parser_has_the_provenance_options():
    from ada_cli.main import _build_parser

    args = _build_parser().parse_args(["build", "run", "--commit", "abc1234", "--branch", "main", "--dirty"])
    assert (args.commit, args.branch, args.dirty) == ("abc1234", "main", True)


def test_ada_cli_parser_does_not_import_ada():
    import os
    import subprocess

    code = "import sys; from ada_cli.main import _build_parser; _build_parser(); print('ada' in sys.modules)"
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)},
    ).stdout
    assert out.strip() == "False"
