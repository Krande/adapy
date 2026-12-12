"""Where this server keeps its metadata, decided once per app.

The procedural models, the equipment/system catalogs, the user preferences and the local job
limits all live in Postgres when the server has a database, and in hidden files in its own storage
when it has none. Whether the file stores may be used at all for the procedural models and the
catalogs also depends on how the server runs its jobs: a server with a queue but no database hands
the builds to workers, which read from Postgres and could never see a file-stored model, so there
those routes answer 503.

:class:`MetadataStores` makes both choices in one place. ``create_app`` builds it next to the job
transport (``local`` follows the transport's kind) and keeps it on ``RestContext.stores``; the
routes ask it for a store instead of each reading the pool and ``queue.enabled`` for itself.

The pool is read through a callable because the app opens it in its lifespan, after the context
is built.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .catalog_store import CatalogStore
    from .procedural_store import ProceduralStore
    from .storage import Storage


def _no_pool() -> Any:
    return None


@dataclass(frozen=True)
class MetadataStores:
    """The server's metadata stores. ``local``: jobs run in this process (no queue), so a store
    kept in storage files is one this server can also build from."""

    storage: Storage
    local: bool
    pool_of: Callable[[], Any] = _no_pool

    @property
    def pool(self) -> Any:
        """The database pool, or None when there is no database (yet, or at all)."""
        return self.pool_of()

    def procedural(self) -> ProceduralStore | None:
        """The procedural model store, or None where this server cannot keep one."""
        from .procedural_store import procedural_store

        return procedural_store(self.pool, self.storage, local=self.local)

    def catalog(self) -> CatalogStore | None:
        """The equipment/system catalog store, or None where this server cannot keep one."""
        from .catalog_store import catalog_store

        return catalog_store(self.pool, self.storage, local=self.local)


__all__ = ["MetadataStores"]
