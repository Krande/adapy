#!/usr/bin/env bash
# Build and test THIS checkout with the ada-py feedstock's recipe, in the way conda-forge does.
#
# WHAT DIFFERS FROM CONDA-FORGE'S BUILD. localise_feedstock_recipe.py changes the recipe first:
#   * the source is this checkout, under the version it declares, instead of a release tarball;
#   * `ada-cpp` is required at the range pixi.toml pins, so that a new ada-cpp release reaches this
#     build only with the pin, and a raised pin is not tested against an older ada-cpp. A warning
#     gives the line the feedstock's recipe needs when its own differs;
#   * the packaged tests run in parallel and without coverage, which only saves time.
#
# WHY THE SAME PATH AND NOT JUST THE SAME RECIPE. Running rattler-build on a bare runner with the
# feedstock's recipe checks what is packaged, but not where the packaged tests run -- and that
# difference hid a real failure. conda-forge builds inside quay.io/condaforge/linux-anvil-* with the
# feedstock mounted in the container, so the packaged tests run INSIDE the feedstock's
# git checkout. The bare-runner job put them outside any repo, so two gates that shelled out to
# `git grep` saw "not a git repository", skipped, and went green; on conda-forge the same `git grep`
# searched the feedstock repo, found nothing, and failed (conda-forge/ada-py-feedstock#221). Only
# running the feedstock's own build-locally.py reproduces the image, the mounts, the layout and the
# build scripts together.
#
# SOME TESTS ONLY, WITHOUT BUILDING. With FEEDSTOCK_TESTS set to test files, only those run: beside the
# files the recipe ships, with its requirements and its pytest options, against ada installed from this
# checkout (packaged_tests.py reads all of it from the recipe). That finds a test that reads a file the
# package doesn't ship. It does not check what the package contains, so it is not for a change of what is packaged.
# The tests lie inside the feedstock's git checkout here too.
#
# Usage: scripts/packaging/feedstock_build.sh [WORKDIR]      (needs docker, git, rsync and python3 on the host;
#                                                             with FEEDSTOCK_TESTS pixi instead of docker)
#   FEEDSTOCK_TESTS    test files to run without building the package, relative to the checkout, separated by blanks
#   FEEDSTOCK_CONFIG   .ci_support variant to build (default: linux_64_)
#   FEEDSTOCK_REF      feedstock branch, tag or commit to test against (default: main)
#   FEEDSTOCK_TEST_WORKERS  packaged tests run at a time, without coverage (default: 4; 0 runs them as the recipe says)
set -euo pipefail

REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
WORK="${1:-$(mktemp -d)}"
# Absolute from here on: the steps below run in different folders.
mkdir -p "$WORK"
WORK="$(CDPATH='' cd -- "$WORK" && pwd)"
CONFIG="${FEEDSTOCK_CONFIG:-linux_64_}"
REF="${FEEDSTOCK_REF:-main}"
# Named like the real feedstock: run_docker_build.sh takes FEEDSTOCK_NAME from the directory.
FEEDSTOCK="$WORK/ada-py-feedstock"

rm -rf "$FEEDSTOCK"
# init + fetch rather than `clone --branch`: the latter takes only branch and tag names, and a
# commit is what you want to reproduce a past feedstock failure.
git init -q "$FEEDSTOCK"
git -C "$FEEDSTOCK" fetch -q --depth 1 https://github.com/conda-forge/ada-py-feedstock.git "$REF"
git -C "$FEEDSTOCK" checkout -q FETCH_HEAD

# The source must live INSIDE the feedstock: build-locally.py mounts only the feedstock root into
# the container. Tracked plus untracked-but-not-ignored files, so a local run builds the working
# tree you are looking at, not the last commit; deleted-but-tracked files are skipped. The viewer
# bundle is a build product, so it is copied whatever git makes of it: without it the package builds
# just as well and has no viewer.
VIEWER=src/ada/visit/rendering/resources/index.zip
if [ ! -f "$REPO/$VIEWER" ]; then
    echo "$VIEWER is missing: build it with \`pixi run -e frontend wbuild\`" >&2
    exit 1
fi
SRC="$FEEDSTOCK/adapy-src"
mkdir -p "$SRC"
(cd "$REPO" && { git ls-files -z --cached --others --exclude-standard; printf '%s\0' "$VIEWER" "$VIEWER.inputs"; } |
    rsync -a --from0 --ignore-missing-args --files-from=- ./ "$SRC/")

localise() {
    python3 "$REPO/scripts/packaging/localise_feedstock_recipe.py" "$FEEDSTOCK/recipe/recipe.yaml" \
        --checkout "$1" --pyproject "$REPO/pyproject.toml" --pixi "$REPO/pixi.toml" \
        --test-workers "${FEEDSTOCK_TEST_WORKERS:-4}"
}

if [ -n "${FEEDSTOCK_TESTS:-}" ]; then
    localise "$SRC"
    read -r -a TESTS <<< "$FEEDSTOCK_TESTS"
    RUN="$FEEDSTOCK/build_artifacts/packaged-tests"
    pixi exec --spec python --spec pyyaml python "$REPO/scripts/packaging/packaged_tests.py" \
        "$FEEDSTOCK/recipe/recipe.yaml" --source "$SRC" --output "$RUN" "${TESTS[@]}"
    none="No test of these files runs in the package: the recipe leaves them out, or all are skipped or deselected."
    if [ ! -s "$RUN/pytest-arguments" ]; then
        echo "$none"
        exit 0
    fi
    in_env() { env -u PYTHONPATH pixi run --manifest-path "$RUN/pixi.toml" --environment "$@"; }
    pixi install --manifest-path "$RUN/pixi.toml" --all
    # Installed as a wheel into the environment, as the package is: nothing of the checkout is on the path.
    in_env build python -m pip wheel "$SRC" --no-deps --no-build-isolation --no-index -q -w "$RUN/wheel"
    in_env build python -m pip --python "$RUN/.pixi/envs/test/bin/python" install --no-deps --no-index "$RUN"/wheel/*.whl
    mapfile -d '' -t ARGUMENTS < "$RUN/pytest-arguments"
    cd "$RUN/test"
    status=0
    in_env test pytest "${ARGUMENTS[@]}" -rs || status=$?
    if [ "$status" = 5 ]; then
        echo "$none"
        status=0
    fi
    exit "$status"
fi

# Where the container sees the feedstock is the feedstock's own choice, and a re-render can move it, so
# it is read from the script that mounts it.
MOUNT="$(sed -nE 's/.*-v "\$\{?FEEDSTOCK_ROOT\}?":(\/[^:]+):.*/\1/p' "$FEEDSTOCK/.scripts/run_docker_build.sh" | head -n 1)"
if [ -z "$MOUNT" ]; then
    echo "No mount of FEEDSTOCK_ROOT found in the feedstock's .scripts/run_docker_build.sh" >&2
    exit 1
fi

localise "$MOUNT/adapy-src"
sed -n '1,25p' "$FEEDSTOCK/recipe/recipe.yaml"

cd "$FEEDSTOCK"
# CI set: run_docker_build.sh adds `docker run -it` without it, which fails with no terminal.
CI="${CI:-true}" python3 build-locally.py "$CONFIG"
