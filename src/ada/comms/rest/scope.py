"""Storage scopes for the multi-tenant REST viewer.

Four tiers, each mapped to a stable prefix in the bucket:

* ``shared``                — visible to every authenticated user.
* ``projects/<project_id>`` — visible to members of the project (DB-managed).
* ``users/<user_sub>``      — visible only to the owning user.
* ``corpus/<slug>``         — admin-curated regression corpus. Admin-only
                              on every axis (list, read, write, audit).
* ``report``                — copies of models a reporter shared with the
                              admins. ``can_access`` answers from the
                              database; no URL names it except through an
                              opening (:mod:`.routes.report_scope`).
* ``report_incoming``       — uploads on their way into such a copy. Nobody
                              reads it.
* ``waiting_uploads``       — large uploads on their way to their key
                              (:mod:`.waiting_uploads`). Nobody opens it.
* ``providers``             — the provider store: provider data kept once,
                              whatever scope a job ran from. Admin-only
                              directly; other scopes read it through grants.

Derived blobs inherit their source's scope: a user-scoped IFC produces
a user-scoped GLB at ``users/<sub>/_derived/foo.ifc.glb``. The Storage
layer takes a :class:`Scope` per call and builds the on-bucket prefix;
this module only owns the scope→prefix mapping and authorization
checks. URL parsing lives in :mod:`app.py`; DB queries live in
:mod:`db.py`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Optional

from .auth import User

ScopeKind = Literal["shared", "project", "user", "corpus", "providers", "report", "report_incoming", "waiting_uploads"]

_UUID = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
#: The ids of the kinds whose bytes no listing may reach: exactly these, so that none can climb out.
_STRICT_IDS = {"report": re.compile(f"{_UUID}/{_UUID}"), "report_incoming": re.compile(_UUID)}

#: Kinds that name exactly one scope and carry no id.
_SINGLETON_KINDS = ("shared", "providers", "waiting_uploads")


@dataclass(frozen=True)
class Scope:
    kind: ScopeKind
    # project_id (uuid string) for ``project``, user_sub for ``user``,
    # slug for ``corpus``, None for ``shared``. Stored as a plain
    # string so it round-trips cleanly through URL paths regardless of
    # source.
    id: Optional[str] = None

    def __post_init__(self) -> None:
        if self.kind in _SINGLETON_KINDS:
            if self.id is not None:
                raise ValueError(f"{self.kind} scope has no id")
        else:
            if not self.id:
                raise ValueError(f"{self.kind} scope requires an id")
            strict = _STRICT_IDS.get(self.kind)
            if strict is not None and not strict.fullmatch(self.id):
                raise ValueError(f"not a {self.kind} scope id")

    def prefix(self) -> str:
        """Bucket-relative prefix this scope occupies. No leading slash."""
        if self.kind == "shared":
            return "shared"
        if self.kind == "project":
            return f"projects/{self.id}"
        if self.kind == "user":
            return f"users/{self.id}"
        if self.kind == "corpus":
            return f"corpus/{self.id}"
        if self.kind == "providers":
            return "providers"
        if self.kind == "waiting_uploads":
            return "waiting_uploads"
        if self.kind == "report":
            return f"report_copies/{self.id}"
        if self.kind == "report_incoming":
            return f"report_copies_incoming/{self.id}"
        raise AssertionError(f"unknown scope kind {self.kind!r}")

    def wire(self) -> str:
        """This scope as the API PATH SEGMENT that parses back to it.

        The inverse of the REST layer's scope parser, and distinct from
        :meth:`prefix` -- which is the storage key. Both are strings that name a
        scope and they are NOT interchangeable: ``prefix()`` for a project is
        ``projects/<uuid>``, and a ``/`` in a path segment makes the URL match a
        different route (or none), which surfaces as a 405 rather than as anything
        that mentions scopes.

        This exists because that mistake was made: the source-node REST recorder
        built its URL from ``prefix()``, so every write it ever attempted hit a
        405 and was reported as "the API refused the request". A method whose name
        says which string it is, is the fix -- the previous state of affairs
        offered only ``prefix()``, which looks plausible in a URL.

        A ``user`` scope has no wire form a third party can use: the parser
        accepts only ``user:me``, deliberately, and returning that here would make
        a caller acting for someone else write into its OWN scope. Silently
        correct-looking data in the wrong place is worse than an error, so this
        refuses.
        """
        if self.kind == "waiting_uploads":
            raise ValueError("waiting uploads have no wire form: only the end of an upload reads one")
        if self.kind in _SINGLETON_KINDS:
            return self.kind
        if self.kind in ("project", "corpus"):
            return f"{self.kind}:{self.id}"
        if self.kind == "user":
            raise ValueError(
                "a user scope has no wire form that names it to another caller: the API accepts "
                "only 'user:me', which would resolve to whoever is calling"
            )
        if self.kind in ("report", "report_incoming"):
            raise ValueError("a report's copies have no wire form: they are read through an opening")
        raise AssertionError(f"unknown scope kind {self.kind!r}")

    @classmethod
    def from_prefix(cls, prefix: str) -> "Scope":
        """The scope a stored prefix names -- the inverse of :meth:`prefix`, for the tables that
        record scopes that way (``attr_collections.scope``, ``asset_export_runs.scope``). Raises
        ValueError for anything :meth:`prefix` could not have produced. Whether the scope exists
        (a project row) is not checked here. The copies of a report are refused: nothing records them that
        way, and nothing that walks recorded scopes may reach them."""
        if prefix == "shared":
            return cls.shared()
        if prefix == "providers":
            return cls.providers()
        kind, sep, ident = prefix.partition("/")
        kinds = {"projects": "project", "users": "user", "corpus": "corpus"}
        if not sep or kind not in kinds or not ident or ident != ident.strip() or "/" in ident:
            raise ValueError(f"not a scope prefix: {prefix!r} (shared, projects/<id>, users/<sub> or corpus/<slug>)")
        return cls(kind=kinds[kind], id=ident)  # type: ignore[arg-type]

    @classmethod
    def shared(cls) -> "Scope":
        return cls(kind="shared")

    @classmethod
    def providers(cls) -> "Scope":
        """The provider store: the ONE place provider data (published assets, attribute index,
        change feed) lives, whichever scope a job was started from. Nobody reads it directly
        except an admin; a scope reads it through a grant (``db/provider_grants.py``)."""
        return cls(kind="providers")

    @classmethod
    def waiting_uploads(cls) -> "Scope":
        return cls(kind="waiting_uploads")

    @classmethod
    def project(cls, project_id: str) -> "Scope":
        return cls(kind="project", id=project_id)

    @classmethod
    def user(cls, user_sub: str) -> "Scope":
        return cls(kind="user", id=user_sub)

    @classmethod
    def corpus(cls, slug: str) -> "Scope":
        return cls(kind="corpus", id=slug)

    @classmethod
    def report(cls, instance: str, report_id: str) -> "Scope":
        """The copies shared with one report. ``instance``: the database's own id, so that two servers on
        one bucket keep apart (:mod:`.report_share`)."""
        return cls(kind="report", id=f"{instance}/{report_id}")

    @classmethod
    def report_incoming(cls, instance: str) -> "Scope":
        return cls(kind="report_incoming", id=instance)


async def can_access(user: User, scope: Scope, db_pool=None) -> bool:
    """Authorization check.

    * ``shared`` — any authenticated user.
    * ``user`` — only the owning user (sub matches scope.id).
    * ``project`` — members listed in ``project_members``. Requires a
      DB pool; without one (no-DB deployments) project scopes are
      categorically inaccessible.
    * ``corpus`` — admin only (regardless of which slug). Corpora are
      curated proprietary regression assets; non-admins shouldn't
      see they exist, let alone list / download files. The admin
      panel + audit dispatcher are the only legitimate readers.
    * ``report`` — the report's reporter and the admins, while it is shared.
      Asked of the database each time; without one, nobody.

    Admins are *not* automatically granted cross-tenant access for
    shared / user / project scopes — admin status is for the admin
    panel, not for casually browsing other users' files. Cross-tenant
    access is an explicit admin endpoint (phase 3) that audits.
    """
    if scope.kind == "shared":
        return True
    if scope.kind == "user":
        return scope.id == user.sub
    if scope.kind == "project":
        if db_pool is None:
            return False
        # Imported here to keep scope.py free of asyncpg in the hot path
        # — this lets non-DB deployments load scope.py without pulling
        # in the DB layer.
        from . import db as db_module

        return await db_module.is_project_member(db_pool, scope.id or "", user.sub)
    if scope.kind in ("corpus", "providers"):
        # The provider store is read DIRECTLY by admins only. Everyone else reads the datasets
        # granted to a scope they can open, through that scope (see db/provider_grants.py).
        return bool(getattr(user, "is_admin", False))
    if scope.kind == "report":
        if db_pool is None:
            return False
        from . import db as db_module

        instance, _, report_id = (scope.id or "").partition("/")
        if instance != await db_module.report_share_instance(db_pool):
            return False
        return await db_module.report_share_readable(db_pool, report_id, user.sub, bool(user.is_admin))
    return False
