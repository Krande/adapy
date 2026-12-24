"""Commit the viewer bundle a release needs to main. Run by .github/workflows/tag-on-pr-merge.yaml.

    python scripts/packaging/release_viewer.py commit --bundle DIR          # a trial: commits here, pushes nothing
    python scripts/packaging/release_viewer.py commit --bundle DIR --push   # what the workflow does on main
    python scripts/packaging/release_viewer.py next-version                 # the version a release would get

``DIR`` holds ``index.zip`` and ``index.zip.inputs`` as another job built them; without them there is nothing
to commit, and the bundle in the checkout must be up to date.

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
import os
import pathlib
import shutil
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
BUNDLE = "src/ada/visit/rendering/resources/index.zip"
FILES = (BUNDLE, f"{BUNDLE}.inputs")
SUBJECT = "chore: rebuild the viewer bundle"
# The workflow does nothing on a push by this author.
AUTHOR = "adapy-bundle-bot"
ATTEMPTS = 5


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
    com = sub.add_parser("commit", help="commit the bundle another job built, if main needs it")
    com.add_argument("--bundle", type=pathlib.Path, required=True, help="where that bundle and its stamp are")
    com.add_argument("--push", action="store_true", help="push it to main (default: a trial, nothing is pushed)")
    sub.add_parser("next-version", help="print the version a release would get; releases nothing")
    args = ap.parse_args(argv)
    if args.command == "next-version":
        return next_version(args.root)
    return commit(args.root, args.bundle, args.push)


if __name__ == "__main__":
    raise SystemExit(main())
