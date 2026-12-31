"""The committed viewer bundle carries a stamp of its inputs, and ``check`` fails once they move."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

_REPO = pathlib.Path(__file__).parents[3]
_SCRIPT = _REPO / "scripts" / "packaging" / "bundle_inputs.py"

pytestmark = pytest.mark.skipif(not _SCRIPT.is_file(), reason="no repo tree (sdist/wheel test env)")

_DOCKERFILE = "ARG ADACPP_BASE_IMAGE=example/base:1\nARG ADACPP_RENDER_REF=abc123\nARG ADACPP_GIT_URL=https://x/y.git\n"


@pytest.fixture(scope="module")
def bi():
    spec = importlib.util.spec_from_file_location("bundle_inputs", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _put(root: pathlib.Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode())


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    _put(root, "deploy/Dockerfile.viewer", _DOCKERFILE)
    _put(root, "src/frontend/src/App.tsx", "export const A = 1;\n")
    _put(root, "src/frontend/src/index.html", "<html></html>\n")
    _put(root, "src/frontend/src/__tests__/App.test.ts", "test\n")
    _put(root, "src/frontend/src/util.test.ts", "test\n")
    _put(root, "src/frontend/frontend.md", "docs\n")
    _put(root, "src/frontend/vite.config.embed.ts", "embed\n")
    _put(root, "src/frontend/package.json", json.dumps({"name": "v", "version": "1.0.0", "dependencies": {"a": "^1"}}))
    _put(
        root,
        "src/frontend/package-lock.json",
        json.dumps(
            {
                "name": "v",
                "version": "1.0.0",
                "packages": {"": {"version": "1.0.0"}, "node_modules/a": {"version": "1.2.3"}},
            }
        ),
    )
    _put(root, "src/ada/visit/rendering/resources/index.zip", "zip")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    return root


def _stale(bi, root) -> bool:
    return bi.check(root) != 0


def test_a_fresh_stamp_passes(bi, repo):
    assert bi.write(repo) == 0
    assert bi.check(repo) == 0


def test_no_stamp_fails(bi, repo, capsys):
    assert bi.check(repo) == 1
    assert "no stamp" in capsys.readouterr().err


def test_hashing_is_deterministic(bi, repo):
    first = bi.digest(bi.collect(repo))
    assert first == bi.digest(bi.collect(repo))
    # the digest is over sorted names, so the order files were created in cannot matter
    ids = bi.collect(repo)
    assert bi.digest(dict(reversed(list(ids.items())))) == bi.digest(ids)


@pytest.mark.parametrize(
    "rel",
    [
        "src/frontend/src/__tests__/App.test.ts",
        "src/frontend/src/util.test.ts",
        "src/frontend/frontend.md",
        "src/frontend/vite.config.embed.ts",
    ],
)
def test_a_change_outside_the_build_does_not_make_it_stale(bi, repo, rel):
    bi.write(repo)
    _put(repo, rel, "changed\n")
    assert bi.check(repo) == 0


@pytest.mark.parametrize("rel", ["src/frontend/src/App.tsx", "src/frontend/src/index.html"])
def test_a_source_change_makes_it_stale_and_names_the_file(bi, repo, rel, capsys):
    bi.write(repo)
    _put(repo, rel, "changed\n")
    assert bi.check(repo) == 1
    err = capsys.readouterr().err
    assert "the viewer bundle is stale" in err
    assert "pixi run wbuild" in err
    assert f"changed  {rel}" in err


def test_a_new_input_makes_it_stale(bi, repo, capsys):
    bi.write(repo)
    _put(repo, "src/frontend/src/New.tsx", "x\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    assert bi.check(repo) == 1
    assert "added    src/frontend/src/New.tsx" in capsys.readouterr().err


def test_an_untracked_file_is_not_an_input(bi, repo):
    bi.write(repo)
    _put(repo, "src/frontend/src/Scratch.tsx", "x\n")
    assert bi.check(repo) == 0


def test_a_dockerfile_pin_change_makes_it_stale(bi, repo, capsys):
    bi.write(repo)
    _put(repo, "deploy/Dockerfile.viewer", _DOCKERFILE.replace("abc123", "def456"))
    assert bi.check(repo) == 1
    assert "pin:ADACPP_RENDER_REF" in capsys.readouterr().err


def test_other_dockerfile_changes_do_not(bi, repo):
    bi.write(repo)
    _put(repo, "deploy/Dockerfile.viewer", _DOCKERFILE + "RUN echo hello\n")
    assert bi.check(repo) == 0


def test_a_release_version_bump_does_not_make_it_stale(bi, repo):
    bi.write(repo)
    _put(repo, "src/frontend/package.json", json.dumps({"name": "v", "version": "2.0.0", "dependencies": {"a": "^1"}}))
    _put(
        repo,
        "src/frontend/package-lock.json",
        json.dumps(
            {
                "name": "v",
                "version": "2.0.0",
                "packages": {"": {"version": "2.0.0"}, "node_modules/a": {"version": "1.2.3"}},
            }
        ),
    )
    assert bi.check(repo) == 0


def test_a_dependency_change_does_make_it_stale(bi, repo):
    bi.write(repo)
    _put(repo, "src/frontend/package.json", json.dumps({"name": "v", "version": "1.0.0", "dependencies": {"a": "^2"}}))
    assert bi.check(repo) == 1
    bi.write(repo)
    _put(
        repo,
        "src/frontend/package-lock.json",
        json.dumps(
            {
                "name": "v",
                "version": "1.0.0",
                "packages": {"": {"version": "1.0.0"}, "node_modules/a": {"version": "1.2.4"}},
            }
        ),
    )
    assert bi.check(repo) == 1


def test_a_hand_edited_stamp_fails(bi, repo, capsys):
    bi.write(repo)
    stamp = repo / bi.STAMP
    stamp.write_text(stamp.read_text().replace(bi.HASH_LINE + " ", bi.HASH_LINE + " 0"), encoding="utf-8")
    assert bi.check(repo) == 1
    assert "edited by hand" in capsys.readouterr().err


def test_a_bundle_changed_from_outside_fails_with_its_own_message(bi, repo, capsys):
    bi.write(repo)
    assert bi.check(repo) == 0
    _put(repo, bi.BUNDLE, "a different zip")  # the inputs are untouched
    assert bi.check(repo) == 1
    err = capsys.readouterr().err
    assert "changed without its stamp" in err
    assert "the viewer bundle is stale" not in err
    assert "pixi run wbuild" in err


def test_a_stamp_without_the_bundle_line_fails(bi, repo, capsys):
    bi.write(repo)
    stamp = repo / bi.STAMP
    kept = [ln for ln in stamp.read_text().splitlines() if not ln.startswith(bi.BUNDLE_LINE)]
    stamp.write_text("\n".join(kept) + "\n")
    assert bi.check(repo) == 1
    assert "no bundle-sha256 line" in capsys.readouterr().err


def test_the_stamp_records_the_bundle_hash(bi, repo):
    import hashlib

    bi.write(repo)
    stamped = (repo / bi.STAMP).read_text()
    assert f"{bi.BUNDLE_LINE} {hashlib.sha256(b'zip').hexdigest()}" in stamped


def test_write_without_a_bundle_fails(bi, repo):
    (repo / bi.BUNDLE).unlink()
    assert bi.write(repo) == 1


def test_cli_exit_code(repo):
    def run(cmd):
        return subprocess.run([sys.executable, str(_SCRIPT), cmd, "--root", str(repo)], capture_output=True, text=True)

    assert run("check").returncode == 1
    assert run("write").returncode == 0
    assert run("check").returncode == 0


def test_the_hash_command_prints_the_hash_of_the_current_inputs(bi, repo, capsys):
    bi.write(repo)
    stamped, _, _ = bi.parse((repo / bi.STAMP).read_text())
    # It needs neither the bundle nor its stamp: CI looks for a cached bundle by it.
    (repo / bi.STAMP).unlink()
    (repo / bi.BUNDLE).unlink()
    capsys.readouterr()

    assert bi.main(["hash", "--root", str(repo)]) == 0
    assert capsys.readouterr().out == f"{stamped}\n"

    _put(repo, "src/frontend/src/App.tsx", "changed\n")
    bi.main(["hash", "--root", str(repo)])
    assert capsys.readouterr().out != f"{stamped}\n"


# --- `check` without --built: a branch leaves the bundle alone -----------------------------------------


def _git(root: pathlib.Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", "-C", str(root), *identity, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _commit(root: pathlib.Path, rel: str, text: str) -> None:
    _put(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", f"change {rel}")


def _check(root: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "check", *args, "--root", str(root)], capture_output=True, text=True
    )


APP = "src/frontend/src/App.tsx"


@pytest.fixture
def branch(bi, repo, tmp_path):
    """A clone on a branch that changed the frontend; main, with a fresh bundle, went on since."""
    bi.write(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "start")
    _git(repo, "branch", "-M", "main")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(repo), str(clone)], check=True)
    _put(repo, bi.BUNDLE, "main's next zip")
    bi.write(repo)
    _git(repo, "commit", "-qam", "chore: rebuild the viewer bundle")
    _git(clone, "fetch", "-q")
    _git(clone, "checkout", "-qb", "topic")
    _commit(clone, APP, "changed\n")
    return clone


def test_a_branch_that_leaves_the_bundle_alone_passes(branch):
    result = _check(branch)
    assert result.returncode == 0, result.stderr
    # The bundle is not the viewer of the branch's sources, which is for --built to say.
    assert _check(branch, "--built").returncode == 1


@pytest.mark.parametrize("how", ["committed", "stamp only", "deleted", "staged", "working tree"])
def test_a_branch_that_changes_the_bundle_fails_and_the_printed_command_repairs_it(bi, branch, how):
    if how == "stamp only":
        _commit(branch, bi.STAMP, "x\n")
    elif how == "deleted":
        _git(branch, "rm", "-q", bi.BUNDLE)
        _git(branch, "commit", "-qm", "delete")
    else:
        _put(branch, bi.BUNDLE, "the branch's zip")
        bi.write(branch)
        if how != "working tree":
            _git(branch, "add", "-A")
        if how == "committed":
            _git(branch, "commit", "-qm", "rebuild")

    result = _check(branch)

    assert result.returncode == 1
    command = result.stderr.strip().splitlines()[-1].strip()
    assert command.startswith("git checkout ")
    restore, _, commit = command.partition(" && ")
    assert bool(commit) == (how in ("committed", "stamp only", "deleted"))
    _git(branch, *restore.split()[1:])
    if commit:
        assert _check(branch).returncode == 1  # not before it is committed
        _git(branch, "commit", "-qm", "restore")
    assert _check(branch).returncode == 0


def test_a_change_that_was_staged_and_undone_in_the_working_tree_only_fails(bi, branch):
    before = (branch / bi.BUNDLE).read_text()
    _put(branch, bi.BUNDLE, "x")
    _git(branch, "add", "-A")
    _put(branch, bi.BUNDLE, before)
    assert _check(branch).returncode == 1


def test_a_branch_that_merged_main_has_mains_bundle(bi, branch):
    _git(branch, "merge", "-q", "--no-edit", "origin/main")
    assert (branch / bi.BUNDLE).read_text() == "main's next zip"
    assert _check(branch).returncode == 0


def test_a_branch_without_a_known_main_is_checked_strictly(branch):
    _git(branch, "update-ref", "-d", "refs/remotes/origin/main")
    assert _check(branch).returncode == 1


def test_a_branch_unrelated_to_main_is_checked_strictly(branch):
    _git(branch, "checkout", "-q", "--orphan", "other")
    _git(branch, "commit", "-qm", "a history of its own")
    result = _check(branch)
    assert result.returncode == 1
    assert "stale" in result.stderr


@pytest.mark.parametrize("main_is_known", [False, True])
@pytest.mark.parametrize("stale", [False, True])
def test_the_release_checks_a_tag_strictly(bi, repo, tmp_path, stale, main_is_known):
    """As release-on-new-tag.yaml: actions/checkout fetches the tag with depth 1 and detaches HEAD."""
    bi.write(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "start")
    _git(repo, "branch", "-M", "main")
    if stale:
        _commit(repo, APP, "changed\n")
    _commit(repo, "CHANGELOG.md", "1.0.1\n")
    _git(repo, "tag", "v1.0.1")
    _commit(repo, "README.md", "main goes on\n")
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    _git(checkout, "remote", "add", "origin", repo.as_uri())
    _git(checkout, "fetch", "-q", "--no-tags", "--depth=1", "origin", "+refs/tags/v1.0.1:refs/tags/v1.0.1")
    if main_is_known:
        _git(checkout, "fetch", "-q", "--no-tags", "--depth=1", "origin", "+refs/heads/main:refs/remotes/origin/main")
    _git(checkout, "checkout", "-q", "--force", "refs/tags/v1.0.1")

    result = _check(checkout)

    assert result.returncode == int(stale), result.stderr
    assert ("stale" in result.stderr) == stale


def test_a_release_tag_off_main_is_checked_strictly(branch):
    _git(branch, "tag", "v1.0.1")
    assert _check(branch).returncode == 1


def test_main_is_checked_strictly(bi, branch):
    _git(branch, "checkout", "-q", "--detach", "origin/main")
    assert _check(branch).returncode == 0
    _put(branch, APP, "changed\n")
    assert _check(branch).returncode == 1


def test_this_repos_input_set_excludes_tests_and_includes_the_registry(bi):
    names = bi.collect(_REPO) if (_REPO / ".git").exists() else None
    if names is None:
        pytest.skip("not a git checkout")
    assert "src/frontend/src/plugins/registry.generated.ts" in names
    assert "src/frontend/package.json" in names
    assert "pin:ADACPP_RENDER_REF" in names
    assert not any("/__tests__/" in n or ".test." in n for n in names)


# --- the comparison without git ----------------------------------------------------------------------

BUNDLE = "src/ada/visit/rendering/resources/index.zip"


def _change(repo: pathlib.Path, what: str) -> None:
    if what == "source":
        _put(repo, "src/frontend/src/App.tsx", "export const A = 2;\n")
    elif what == "removed":
        (repo / "src/frontend/src/index.html").unlink()
    elif what == "pin":
        _put(repo, "deploy/Dockerfile.viewer", _DOCKERFILE.replace("abc123", "def456"))
    elif what == "dependency":
        text = (repo / "src/frontend/package.json").read_text()
        _put(repo, "src/frontend/package.json", text.replace("^1", "^2"))
    elif what == "version":
        text = (repo / "src/frontend/package.json").read_text()
        _put(repo, "src/frontend/package.json", text.replace("1.0.0", "1.0.1"))
    elif what == "line endings":
        _put(repo, "src/frontend/src/App.tsx", "export const A = 1;\r\n")
    elif what == "test":
        _put(repo, "src/frontend/src/util.test.ts", "another test\n")


@pytest.mark.parametrize("git", ["with git", "without git", "inside another repository"])
@pytest.mark.parametrize(
    "what, moved",
    [
        ("nothing", []),
        ("source", ["src/frontend/src/App.tsx"]),
        ("removed", ["src/frontend/src/index.html"]),
        ("pin", ["pin:ADACPP_RENDER_REF"]),
        ("dependency", ["src/frontend/package.json"]),
        ("version", []),
        ("line endings", []),
        ("test", []),
    ],
)
def test_what_moved_since_the_build_is_found_without_git(bi, repo, what, moved, git):
    assert bi.write(repo) == 0
    if git != "with git":
        (repo / ".git").rename(repo.parent / "was.git")
    if git == "inside another repository":
        subprocess.run(["git", "init", "-q", str(repo.parent)], check=True)
    _change(repo, what)
    assert bi.moved_since_built(repo) == moved


@pytest.mark.parametrize("stamp", ["missing", "of another bundle"])
def test_a_bundle_without_its_own_stamp_is_not_called_old(bi, repo, stamp):
    assert bi.write(repo) == 0
    if stamp == "missing":
        (repo / bi.STAMP).unlink()
    else:
        _put(repo, BUNDLE, "built with another command")
    _change(repo, "source")
    assert bi.moved_since_built(repo) == []


def test_sources_without_the_pins_are_an_error_the_callers_can_catch(bi, repo):
    assert bi.write(repo) == 0
    _put(repo, "deploy/Dockerfile.viewer", "")
    with pytest.raises(ValueError, match="ADACPP_BASE_IMAGE"):
        bi.moved_since_built(repo)


def test_this_repos_bundle_gets_one_answer_from_both_comparisons(bi):
    if not (_REPO / ".git").exists() or not (_REPO / BUNDLE).is_file():
        pytest.skip("not a git checkout with a viewer")
    stamped = bi.parse((_REPO / bi.STAMP).read_text(encoding="utf-8"))
    if stamped[1] != bi.bundle_digest(_REPO):
        pytest.skip("the viewer in this checkout has no stamp of its own")
    now = bi.collect(_REPO)
    assert sorted(bi.moved_since_built(_REPO)) == sorted(k for k, v in stamped[2].items() if now.get(k) != v)
