"""Build provenance for the build.json sidecar.

adapy does not run ``git``. The caller says which commit and branch a build
is for — through ``--commit`` / ``--branch`` / ``--dirty`` on ``ada build``, or
through the environment variables CI systems already set — and that is all
the sidecar records. In particular no remote URL is ever recorded: a clone
URL can carry credentials (``https://user:token@host/...``) and the sidecar
is uploaded verbatim.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

# First non-empty variable wins. ``ADA_BUILD_*`` is the explicit override; the
# rest are what GitHub Actions, Forgejo/Gitea Actions and GitLab CI set.
COMMIT_ENV_VARS = ("ADA_BUILD_COMMIT", "GITHUB_SHA", "FORGEJO_SHA", "CI_COMMIT_SHA")
BRANCH_ENV_VARS = ("ADA_BUILD_BRANCH", "GITHUB_REF_NAME", "FORGEJO_REF_NAME", "CI_COMMIT_BRANCH")
DIRTY_ENV_VAR = "ADA_BUILD_DIRTY"

SCHEMA_VERSION = 2

# The only keys a sidecar's ``git`` block may carry. Older (schema 1) sidecars
# also had ``remote_url``; it is dropped on upload.
_ALLOWED_GIT_KEYS = ("commit", "parents", "branch", "author", "timestamp", "is_dirty")

_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_URL_RE = re.compile(r"://|^[^/\s]+@[^/\s]+:")


@dataclass
class BuildProvenance:
    commit: str
    branch: str
    is_dirty: bool
    timestamp: str  # ISO 8601, UTC time of the build

    def to_dict(self) -> dict:
        return {
            "commit": self.commit,
            "branch": self.branch,
            "is_dirty": self.is_dirty,
            "timestamp": self.timestamp,
        }


def _first_env(env: Mapping[str, str], names: tuple[str, ...]) -> str:
    for name in names:
        value = (env.get(name) or "").strip()
        if value:
            return value
    return ""


def _truthy(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _check_commit(commit: str) -> str:
    if commit and not _COMMIT_RE.match(commit):
        raise ValueError(f"commit must be a hex object id, got {commit!r}")
    return commit.lower()


def _check_branch(branch: str) -> str:
    if _URL_RE.search(branch) or any(c.isspace() for c in branch):
        raise ValueError(f"branch must be a plain branch name, got {branch!r}")
    return branch


def resolve(
    commit: str | None = None,
    branch: str | None = None,
    dirty: bool | None = None,
    env: Mapping[str, str] | None = None,
    now: _dt.datetime | None = None,
) -> BuildProvenance:
    """Provenance from explicit values, falling back to CI environment variables.

    Missing commit/branch resolve to ``""``; ``ada build upload`` refuses those.
    """
    env = os.environ if env is None else env
    commit = (commit or "").strip() or _first_env(env, COMMIT_ENV_VARS)
    branch = (branch or "").strip() or _first_env(env, BRANCH_ENV_VARS)
    if dirty is None:
        dirty = _truthy(env.get(DIRTY_ENV_VAR, ""))
    now = now or _dt.datetime.now(_dt.timezone.utc)
    return BuildProvenance(
        commit=_check_commit(commit),
        branch=_check_branch(branch),
        is_dirty=bool(dirty),
        timestamp=now.astimezone(_dt.timezone.utc).isoformat(timespec="seconds"),
    )


def sanitize_sidecar(meta: dict) -> dict:
    """A copy of ``meta`` safe to upload: the ``git`` block keeps only known keys.

    Reads both the current schema and older sidecars written while adapy still
    ran ``git`` itself (those carried ``remote_url``, which is dropped).
    """
    out = dict(meta)
    git = meta.get("git")
    if isinstance(git, dict):
        out["git"] = {k: git[k] for k in _ALLOWED_GIT_KEYS if k in git}
    return out


def branch_and_commit(meta: dict) -> tuple[str, str]:
    """``(branch, commit)`` from a sidecar of any schema version."""
    git = meta.get("git")
    if not isinstance(git, dict):
        return "", ""
    return str(git.get("branch") or ""), str(git.get("commit") or "")
