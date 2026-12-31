"""Stamp the inputs of the committed viewer bundle, and fail when they have moved on.

``src/ada/visit/rendering/resources/index.zip`` is built by ``pixi run wbuild`` from ``src/frontend``
and committed, on main only (.github/workflows/tag-on-pr-merge.yaml), and not for a merge labelled
``release-skip``. So a stamp on main that doesn't match ``src/frontend`` is no fault by itself: frontend
changes were merged that nobody has released yet. ``index.zip.inputs`` is that stamp. It ties the bundle to
its sources, so that no release ships a stale viewer: a hash over everything the build reads, plus the
per-file list it was made from (so a failing check can say which inputs changed).

    python scripts/packaging/bundle_inputs.py write          # refresh the stamp (``pixi run wbuild`` does)
    python scripts/packaging/bundle_inputs.py check          # the rule of this checkout, see below
    python scripts/packaging/bundle_inputs.py check --built  # exit 1 when the stamp is out of date
    python scripts/packaging/bundle_inputs.py hash           # print the hash of the inputs as they are now

``check`` has two rules. A branch must leave the two files as they are where it left main: when every
branch committed its own build, each merge made the others conflict in them. A branch is a HEAD with
commits that ``origin/main`` doesn't have. Everywhere else -- on main, on a release tag, in a shallow
checkout without ``origin/main``, or when git can't tell -- the stamp must match, as with ``--built``.

Stdlib only, needs ``git``, and no build: the hash is over git blob ids of the files as they would be
committed, so it does not depend on the OS or on line endings. ``moved_since_built`` alone needs no git: the
package build (setup.py) and ``show()`` in a checkout ask it whether the viewer is older than its sources.

What counts as an input (see ``is_input``): the tracked files under ``src/frontend`` the default Vite
build can read -- sources, ``index.html``, ``public/``, the configs, ``package.json`` and the lock, the
committed plugin registry -- and the two pins in ``deploy/Dockerfile.viewer`` that decide the WebGPU
renderer inlined into the bundle (``ARG ADACPP_BASE_IMAGE`` and ``ARG ADACPP_RENDER_REF``, see
``fetch_adacpp_wasm.py``). Left out: tests, markdown, and what only the other builds (embed, serve,
desktop dev server) or the tooling around them read. When unsure, a file is an input: a needless
rebuild costs a minute, a missed input ships a stale bundle.

The stamp also records the sha256 of index.zip itself (``bundle-sha256``), so a bundle changed from outside
-- rebuilt from other sources, replaced by hand, the other side of a merge conflict -- fails ``check`` even
when the inputs match. index.zip is binary (``-text`` in git), so the working file is the committed bytes.

The package ``version`` in ``package.json`` and ``package-lock.json`` is ignored. The release bumps it
in the tagged commit and nothing bundles it, so counting it would make every release stale.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
FRONTEND = "src/frontend"
STAMP = "src/ada/visit/rendering/resources/index.zip.inputs"
BUNDLE = "src/ada/visit/rendering/resources/index.zip"
DOCKERFILE = "deploy/Dockerfile.viewer"
PINS = ("ADACPP_BASE_IMAGE", "ADACPP_RENDER_REF")
MAIN = "refs/remotes/origin/main"
HASH_LINE = "inputs-sha256"
BUNDLE_LINE = "bundle-sha256"

# Directories under src/frontend (prefix match on the path relative to it) that no default build reads.
_EXCLUDED_DIRS = (
    "src/__tests__/",  # the unit tests
    "docs/",
    "scripts/",  # gen-plugin-registry (its output is committed and counted), the seam check, diagnostics
    "embed/",  # the paradoc embed builds
    "embed-webgpu/",
    "public/models/",  # a .gitignore keeping a local drop folder
)
# Other builds' configs, and the tooling around the default build.
_EXCLUDED_FILES = (
    "vite.config.embed.ts",
    "vite.config.embed-webgpu.ts",
    "vite.config.serve.ts",
    "vite.config.desktop.ts",
    "vite.desktop-proxy.mjs",
    "tsconfig.embed.json",
    "tsconfig.embed-webgpu.json",
    ".gitignore",
)
_EXCLUDED_PATTERNS = ("*.test.*", "*.md")
# package.json fields (top level) and lock fields that change on a release without changing the bundle.
_VERSIONED = ("package.json", "package-lock.json")


def is_input(rel: str) -> bool:
    """Whether ``rel`` (a path relative to ``src/frontend``, forward slashes) feeds the default build."""
    if rel.startswith(_EXCLUDED_DIRS) or rel in _EXCLUDED_FILES:
        return False
    return not any(fnmatch.fnmatch(rel.rsplit("/", 1)[-1], p) for p in _EXCLUDED_PATTERNS)


def _git(root: pathlib.Path, *args: str, stdin: bytes | None = None) -> bytes:
    done = subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True)
    if done.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def _blob_ids(root: pathlib.Path, paths: list[str]) -> list[str]:
    """What ``git add`` would store for each path, from the working tree."""
    if not paths:
        return []
    out = _git(root, "hash-object", "--stdin-paths", stdin=("\n".join(paths) + "\n").encode())
    return out.decode().split()


def _strip_version(rel: str, data: bytes) -> str | None:
    """Blob-style id of a package manifest/lock without its own version, or None if it will not parse."""
    try:
        doc = json.loads(data)
    except ValueError:
        return None
    doc.pop("version", None)
    if isinstance(doc.get("packages"), dict) and isinstance(doc["packages"].get(""), dict):
        doc["packages"][""].pop("version", None)
    canon = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha1(canon, usedforsecurity=False).hexdigest()


def dockerfile_pins(root: pathlib.Path) -> dict[str, str]:
    text = (root / DOCKERFILE).read_text(encoding="utf-8")
    pins = {}
    for name in PINS:
        found = re.findall(rf"^ARG {name}=(\S+)$", text, re.MULTILINE)
        if len(found) != 1:
            raise SystemExit(f"expected exactly one 'ARG {name}=' in {DOCKERFILE}, found {found}")
        pins[name] = found[0]
    return pins


def _is_manifest(name: str) -> bool:
    return name.rsplit("/", 1)[-1] in _VERSIONED and name.count("/") == FRONTEND.count("/") + 1


def collect(root: pathlib.Path = REPO) -> dict[str, str]:
    """Every input, as {name: id}, where the name is a repo path or ``pin:<ARG>``."""
    tracked = _git(root, "ls-files", "-z", "--", FRONTEND).decode().split("\0")
    wanted = sorted(
        p
        for p in tracked
        if p and p.startswith(FRONTEND + "/") and is_input(p[len(FRONTEND) + 1 :]) and (root / p).is_file()
    )
    ids = dict(zip(wanted, _blob_ids(root, wanted)))
    for p in wanted:
        if _is_manifest(p):
            stripped = _strip_version(p, (root / p).read_bytes())
            if stripped is not None:
                ids[p] = stripped
    for name, value in dockerfile_pins(root).items():
        ids[f"pin:{name}"] = value
    return ids


def digest(inputs: dict[str, str]) -> str:
    lines = "".join(f"{name} {inputs[name]}\n" for name in sorted(inputs))
    return hashlib.sha256(lines.encode()).hexdigest()


def bundle_digest(root: pathlib.Path = REPO) -> str:
    """sha256 of index.zip's bytes ("" when it is missing). The zip is binary (`-text` in git), so the
    working file is the committed file byte for byte."""
    path = root / BUNDLE
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def render(inputs: dict[str, str], bundle: str) -> str:
    header = (
        "# The inputs src/ada/visit/rendering/resources/index.zip was built from, and its own hash. Do not edit.\n"
        "# `pixi run wbuild` rebuilds the bundle and rewrites this. Only main's release workflow commits the two.\n"
        "# Checked by `pixi run check-bundle-inputs` and by CI. See scripts/packaging/bundle_inputs.py.\n"
    )
    body = "".join(f"{name} {inputs[name]}\n" for name in sorted(inputs))
    return f"{header}{HASH_LINE} {digest(inputs)}\n{BUNDLE_LINE} {bundle}\n{body}"


def parse(text: str) -> tuple[str, str, dict[str, str]]:
    stamped = ""
    bundle = ""
    inputs: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, _, value = line.partition(" ")
        if key == HASH_LINE:
            stamped = value.strip()
        elif key == BUNDLE_LINE:
            bundle = value.strip()
        else:
            inputs[key] = value.strip()
    return stamped, bundle, inputs


def changes(stamped: dict[str, str], now: dict[str, str]) -> list[str]:
    out = []
    for name in sorted(set(stamped) | set(now)):
        if name not in stamped:
            out.append(f"  added    {name}")
        elif name not in now:
            out.append(f"  removed  {name}")
        elif stamped[name] != now[name]:
            out.append(f"  changed  {name}")
    return out


def _is_still(path: pathlib.Path, name: str, stamped: str) -> bool:
    if not path.is_file():
        return False
    data = path.read_bytes()
    if _is_manifest(name) and (stripped := _strip_version(name, data)) is not None:
        return stripped == stamped
    # As stored in git: a checkout on Windows may have turned the line endings into CRLF.
    return any(
        hashlib.sha1(b"blob %d\0" % len(d) + d, usedforsecurity=False).hexdigest() == stamped
        for d in (data, data.replace(b"\r\n", b"\n"))
    )


def moved_since_built(root: pathlib.Path = REPO) -> list[str]:
    """The inputs that changed or went away since the bundle in ``root`` was built; [] when it fits.

    Without git, so that it also works in an unpacked source archive, even one inside another repository.
    Two things ``check --built`` rejects are therefore no finding here. A file that was only added can't be
    told from an untracked one; it reaches the bundle only through a changed input that refers to it. And a
    bundle its stamp doesn't describe (built with another command, or replaced on purpose) has an unknown age.
    Raises OSError or ValueError when it can't compare.
    """
    if not (root / STAMP).is_file():
        return []
    _, bundle, stamped = parse((root / STAMP).read_text(encoding="utf-8"))
    if not bundle or bundle != bundle_digest(root):
        return []
    try:
        pins = {f"pin:{name}": value for name, value in dockerfile_pins(root).items()}
    except SystemExit as exc:
        raise ValueError(str(exc)) from None
    return [
        name
        for name, value in stamped.items()
        if (pins.get(name) != value if name.startswith("pin:") else not _is_still(root / name, name, value))
    ]


def write(root: pathlib.Path = REPO) -> int:
    if os.environ.get("ADA_PLUGINS_EXTRA"):
        print(
            "WARNING: ADA_PLUGINS_EXTRA is set, so the bundle just built may carry out-of-tree plugins "
            "that must not be committed (CI's provenance check rejects it).",
            file=sys.stderr,
        )
    path = root / STAMP
    inputs = collect(root)
    bundle = bundle_digest(root)
    if not bundle:
        print(f"{BUNDLE} does not exist; build it first (`pixi run wbuild`)", file=sys.stderr)
        return 1
    path.write_text(render(inputs, bundle), encoding="utf-8", newline="\n")
    print(f"wrote {STAMP} (inputs {digest(inputs)[:12]}, bundle {bundle[:12]})")
    return 0


def check(root: pathlib.Path = REPO) -> int:
    path = root / STAMP
    now = collect(root)
    if not path.is_file():
        print(f"the viewer bundle has no stamp ({STAMP}); {_FIX}", file=sys.stderr)
        return 1
    stamped_hash, stamped_bundle, stamped = parse(path.read_text(encoding="utf-8"))
    if stamped_hash == digest(now) and stamped == now:
        if stamped_bundle and stamped_bundle == bundle_digest(root):
            print(f"the viewer bundle is up to date (inputs {stamped_hash[:12]}, bundle {stamped_bundle[:12]})")
            return 0
        why = (
            "the stamp has no bundle-sha256 line"
            if not stamped_bundle
            else "index.zip's bytes differ from the stamped ones"
        )
        print(
            f"the viewer bundle changed without its stamp: index.zip is not the one built from these inputs ({why}) "
            f"-- {_FIX}",
            file=sys.stderr,
        )
        return 1
    moved = changes(stamped, now)
    print(f"the viewer bundle is stale: its inputs changed since it was built -- {_FIX}", file=sys.stderr)
    if moved:
        print("inputs that differ from the stamp:\n" + "\n".join(moved[:40]), file=sys.stderr)
        if len(moved) > 40:
            print(f"  ... and {len(moved) - 40} more", file=sys.stderr)
    else:
        print("(the stamp itself was edited by hand)", file=sys.stderr)
    return 1


def _ask_git(root: pathlib.Path, *args: str) -> str | None:
    """git's answer, or None when it has none."""
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    return done.stdout.decode(errors="replace").strip() if done.returncode == 0 else None


def left_main_at(root: pathlib.Path = REPO) -> str | None:
    """The merge base with main when HEAD is on a branch; None everywhere else, or when git can't tell."""
    if not _ask_git(root, "rev-list", "--max-count=1", f"{MAIN}..HEAD"):
        return None
    if _ask_git(root, "tag", "--points-at", "HEAD", "--list", "v[0-9]*") != "":
        return None
    # None in a shallow checkout that holds both commits but not what connects them.
    return _ask_git(root, "merge-base", MAIN, "HEAD") or None


def check_branch(base: str, root: pathlib.Path = REPO) -> int | None:
    """Fail when the branch, the index or the working tree changes the bundle or its stamp against ``base``."""
    diff = ("diff", "--name-only", "--no-renames")
    committed = _ask_git(root, *diff, base, "HEAD", "--", BUNDLE, STAMP)
    staged = _ask_git(root, *diff, "--cached", base, "--", BUNDLE, STAMP)
    unstaged = _ask_git(root, *diff, base, "--", BUNDLE, STAMP)
    if committed is None or staged is None or unstaged is None:
        return None
    changed = sorted({*committed.splitlines(), *staged.splitlines(), *unstaged.splitlines()})
    if not changed:
        print(f"this branch leaves the viewer bundle as it is on main (at {base[:12]})")
        return 0
    commit = ' && git commit -m "chore: leave the viewer bundle to main"' if committed else ""
    print(
        "the viewer bundle is changed on this branch; only main's release workflow commits it. Changed:\n"
        + "".join(f"  {name}\n" for name in changed)
        + f"take main's version back with:\n  git checkout {base[:12]} -- {BUNDLE} {STAMP}{commit}",
        file=sys.stderr,
    )
    return 1


def check_here(root: pathlib.Path = REPO) -> int:
    """``check`` without ``--built``: the rule of a branch on a branch, the strict one everywhere else."""
    base = left_main_at(root)
    result = check_branch(base, root) if base else None
    return check(root) if result is None else result


def print_hash(root: pathlib.Path = REPO) -> int:
    print(digest(collect(root)))
    return 0


_FIX = "run `pixi run wbuild` (don't commit the result: main's release workflow does)"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=("write", "check", "hash"))
    ap.add_argument("--root", type=pathlib.Path, default=REPO, help="the repository (default: this one)")
    ap.add_argument("--built", action="store_true", help="check: the stamp must match, on a branch too")
    args = ap.parse_args(argv)
    checker = check if args.built else check_here
    return {"write": write, "check": checker, "hash": print_hash}[args.command](args.root)


if __name__ == "__main__":
    raise SystemExit(main())
