"""Options shared by ``ada build`` and the standalone ``ada-build`` entry point.

Kept in ``ada_cli`` so building the ``ada`` parser does not import ``ada``.
"""

from __future__ import annotations

import argparse


def add_provenance_args(p: argparse.ArgumentParser) -> None:
    """``--commit`` / ``--branch`` / ``--dirty``: what the sidecars record."""
    p.add_argument(
        "--commit",
        default=None,
        help="Commit the build is for (default: $ADA_BUILD_COMMIT, $GITHUB_SHA, " "$FORGEJO_SHA or $CI_COMMIT_SHA).",
    )
    p.add_argument(
        "--branch",
        default=None,
        help="Branch the build is for (default: $ADA_BUILD_BRANCH, $GITHUB_REF_NAME, "
        "$FORGEJO_REF_NAME or $CI_COMMIT_BRANCH).",
    )
    p.add_argument(
        "--dirty",
        action="store_true",
        help="Mark the build as made from a working tree with uncommitted changes " "(default: $ADA_BUILD_DIRTY).",
    )
