"""Commit the viewer bundle a release needs to main. Run by .github/workflows/tag-on-pr-merge.yaml.

    python scripts/packaging/release_viewer.py decide [--trial]             # does this push need a viewer?
    python scripts/packaging/release_viewer.py guard                        # no push from here with a stale one
    python scripts/packaging/release_viewer.py commit --bundle DIR          # a trial: commits here, pushes nothing
    python scripts/packaging/release_viewer.py commit --bundle DIR --push   # what the workflow does on main
    python scripts/packaging/release_viewer.py next-version                 # the version a release would get

``decide`` writes two outputs for the workflow: ``skip=true`` when no release follows the push, so main keeps
the viewer it has, and ``build=true`` when one has to be built. A push is skipped only when GitHub names
exactly one merged pull request that made it, and ``release-skip`` is that one's only release label. In every
other case, an error included, the viewer is brought up to date: a needless build costs minutes, a missing one
would give a release the viewer of older sources.

``guard`` is for the job that tags after a skipped push. The release tool reads the label again, later, and it
may have been changed by then. A pre-push hook in the checkout then refuses to push a stale viewer. The release
tool pushes the release commit first, then the tag, then makes the release, so none of them comes to be.

``commit`` takes ``index.zip`` and ``index.zip.inputs`` from ``DIR``, as another job built them; without them
there is nothing to commit, and the bundle in the checkout must be up to date.

With ``--push`` it starts from main's tip and ends with HEAD on main's tip, holding a bundle that fits its
sources, or it fails and has pushed nothing. Main can move while the viewer is built:

- the viewer's inputs are the same: the bundle still fits and is committed on the new tip;
- they changed: the bundle is the viewer of older sources. That is an error, and the workflow then makes no
  tag. "Re-run all jobs" builds the viewer of the new tip and releases the same merge. Building again here is
  no option: the build runs third-party code, and this runs with the key that can push to main.

A push that loses the race against another one is tried again from the new tip. ``next-version`` needs deputy.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request

REPO = pathlib.Path(__file__).resolve().parents[2]
BUNDLE = "src/ada/visit/rendering/resources/index.zip"
FILES = (BUNDLE, f"{BUNDLE}.inputs")
SUBJECT = "chore: rebuild the viewer bundle"
# The workflow does nothing on a push by this author.
AUTHOR = "adapy-bundle-bot"
ATTEMPTS = 5
SKIP_LABEL = "release-skip"
# GitHub may need a moment to link a new commit to its pull request. As often as deputy asks.
LOOKUP_ATTEMPTS = 3
LOOKUP_DELAY_S = 5.0


def _git(root: pathlib.Path, *args: str, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, env=env)
    if done.returncode != 0:
        raise SystemExit(f"::error::git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def _up_to_date(root: pathlib.Path) -> bool:
    """The strict check of the checkout's own script: after main moved, its rules count."""
    script = root / "scripts/packaging/bundle_inputs.py"
    return subprocess.run([sys.executable, str(script), "check", "--built", "--root", str(root)]).returncode == 0


def _put_in_place(root: pathlib.Path, bundle: pathlib.Path) -> bool:
    built = [bundle / pathlib.PurePosixPath(name).name for name in FILES]
    if not all(path.is_file() and not path.is_symlink() for path in built):
        return False
    for path, name in zip(built, FILES):
        shutil.copyfile(path, root / name)
    return True


def _commit(root: pathlib.Path) -> None:
    # In the environment, which wins over any configured identity.
    who = {f"GIT_{role}_NAME": AUTHOR for role in ("AUTHOR", "COMMITTER")}
    mail = {f"GIT_{role}_EMAIL": f"{AUTHOR}@users.noreply.github.com" for role in ("AUTHOR", "COMMITTER")}
    _git(root, "commit", "-q", "--no-verify", "-m", SUBJECT, "--", *FILES, env={**os.environ, **who, **mail})
    changed = _git(root, "diff", "--name-only", "HEAD~1", "HEAD").splitlines()
    if not changed or set(changed) - set(FILES):
        raise SystemExit(f"::error::the commit must hold the viewer bundle only, not {changed}")
    print(f"committed {_git(root, 'rev-parse', '--short', 'HEAD')}: {SUBJECT}")


def _changed(root: pathlib.Path) -> bool:
    return bool(_git(root, "status", "--porcelain", "--untracked-files=no"))


def _pulls_of(sha: str) -> list[dict]:
    """The pull requests GitHub links to a commit. deputy finds the one to release the same way."""
    api, repo = os.environ["GITHUB_API_URL"].rstrip("/"), os.environ["GITHUB_REPOSITORY"]
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    request = urllib.request.Request(f"{api}/repos/{repo}/commits/{sha}/pulls?per_page=100", headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def _merged_by(sha: str) -> list[dict]:
    """The merged pull requests whose merge made ``sha``."""
    for attempt in range(LOOKUP_ATTEMPTS):
        if attempt:
            time.sleep(LOOKUP_DELAY_S)
        found = [pr for pr in _pulls_of(sha) if pr.get("merged_at") and pr.get("merge_commit_sha") == sha]
        if found:
            return found
    return []


def no_release_follows(event: dict) -> bool:
    """Whether the merge that made this push surely releases nothing."""
    sha = event.get("after")
    if not sha:
        print("not a push: main gets the viewer of its sources")
        return False
    found = _merged_by(sha)
    if len(found) != 1:
        print(f"{len(found)} merged pull requests made {sha[:12]}: main gets the viewer of its sources")
        return False
    names = [label["name"] for label in found[0]["labels"]]
    release = [name for name in names if name.lower().startswith("release-")]
    skip = release == [SKIP_LABEL]
    then = "no release follows, main keeps the viewer it has" if skip else "main gets the viewer of its sources"
    print(
        f"{sha[:12]} is the merge of #{found[0].get('number')}, labelled {release or 'without a release label'}: {then}"
    )
    return skip


def decide(root: pathlib.Path, trial: bool) -> int:
    skip = False
    if not trial:  # a trial always builds
        try:
            event = json.loads(pathlib.Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
            skip = no_release_follows(event)
        # Whatever is wrong with the answer, a viewer too many does no harm and a missing one does.
        except Exception as exc:  # noqa: BLE001
            print(f"::warning::can't tell whether a release follows ({exc!r}): main gets the viewer of its sources")
    build = trial or (not skip and not _up_to_date(root))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        for name, value in (("skip", skip), ("build", build)):
            print(f"{name}={str(value).lower()}")
            output.write(f"{name}={str(value).lower()}\n")
    return 0


def guard(root: pathlib.Path) -> int:
    hook = root / _git(root, "rev-parse", "--git-path", "hooks/pre-push")
    hook.parent.mkdir(parents=True, exist_ok=True)
    check = [sys.executable, str(root / "scripts/packaging/bundle_inputs.py"), "check", "--built"]
    message = (
        "::error::This run built no viewer, because the merge was labelled release-skip, but a release is being "
        "made now and main's viewer is out of date. Nothing was pushed, tagged or released. 'Re-run all jobs' "
        "reads the label again and builds the viewer."
    )
    hook.write_text(
        f"#!/bin/sh\n{shlex.join(pathlib.PurePath(part).as_posix() for part in check)} && exit 0\n"
        f"echo {shlex.quote(message)} >&2\nexit 1\n",
        encoding="utf-8",
        newline="\n",
    )
    hook.chmod(0o755)
    print("a push from this checkout is refused while the viewer is out of date")
    return 0


def commit(root: pathlib.Path, bundle: pathlib.Path, push: bool) -> int:
    if _changed(root):
        raise SystemExit("::error::the checkout has changes that are not committed")
    if not push:
        # The bundle that was built is committed even when the present one is up to date: a trial of it all.
        if _put_in_place(root, bundle):
            if not _up_to_date(root):
                raise SystemExit("::error::the bundle that was built is not the viewer of this checkout")
            if _changed(root):
                _commit(root)
        elif not _up_to_date(root):
            raise SystemExit("::error::the viewer bundle is out of date and none was built")
        print("trial: nothing was pushed")
        return 0

    if _git(root, "rev-parse", "--abbrev-ref", "HEAD") != "main":
        raise SystemExit("::error::--push needs a checkout of main")
    for _ in range(ATTEMPTS):
        _git(root, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        _git(root, "reset", "-q", "--hard", "refs/remotes/origin/main")
        tip = _git(root, "rev-parse", "HEAD")
        if _up_to_date(root):
            print(f"main ({tip[:12]}) has the viewer of its sources; nothing to commit")
            return 0
        if not _put_in_place(root, bundle) or not _up_to_date(root):
            _git(root, "reset", "-q", "--hard", tip)
            raise SystemExit(
                "::error::main moved on while the viewer was built, and its frontend changed: the bundle of this run "
                f"is not the viewer of {tip[:12]}. Nothing was committed, tagged or released. Use 'Re-run all jobs'; "
                "if a later run has made a release since, that one holds this merge too and there is nothing to do."
            )
        _commit(root)
        pushed = subprocess.run(
            ["git", "-C", str(root), "push", "-q", "origin", "HEAD:refs/heads/main"], capture_output=True, text=True
        )
        if pushed.returncode == 0:
            return 0
        _git(root, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        if _git(root, "rev-parse", "refs/remotes/origin/main") == tip:
            raise SystemExit(f"::error::main did not take the viewer bundle: {pushed.stderr.strip()}")
        print("main moved on before the push; trying again from its new tip")
    raise SystemExit(f"::error::main moved on {ATTEMPTS} times before the push. Use 'Re-run all jobs'.")


def next_version(root: pathlib.Path) -> int:
    """What semantic-release would release now with deputy.toml, for release-auto and for release-patch."""
    from deputy.config import load_config, write_release_config
    from deputy.version import planned_version

    config = write_release_config(load_config(str(root / "deputy.toml")).get("release", {}))
    for label, flag in (("release-auto", None), ("release-patch", "--patch")):
        print(f"{label}: {planned_version(config, flag) or 'no release'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", type=pathlib.Path, default=REPO, help="the checkout (default: this one)")
    sub = ap.add_subparsers(dest="command", required=True)
    dec = sub.add_parser("decide", help="write to $GITHUB_OUTPUT whether this push needs a viewer")
    dec.add_argument("--trial", action="store_true", help="build in any case, and ask nobody")
    sub.add_parser("guard", help="refuse every push from this checkout while the viewer is out of date")
    com = sub.add_parser("commit", help="commit the bundle another job built, if main needs it")
    com.add_argument("--bundle", type=pathlib.Path, required=True, help="where that bundle and its stamp are")
    com.add_argument("--push", action="store_true", help="push it to main (default: a trial, nothing is pushed)")
    sub.add_parser("next-version", help="print the version a release would get; releases nothing")
    args = ap.parse_args(argv)
    if args.command == "next-version":
        return next_version(args.root)
    if args.command == "decide":
        return decide(args.root, args.trial)
    if args.command == "guard":
        return guard(args.root)
    return commit(args.root, args.bundle, args.push)


if __name__ == "__main__":
    raise SystemExit(main())
