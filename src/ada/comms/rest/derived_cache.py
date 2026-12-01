"""Is a stored derived product (``_derived/<source>.<target>``) still the product of its source?

The viewer converts most files in the browser and uploads the result to the derived key the
server worker writes too, so whoever opens the file next loads that copy instead of converting
it again. Reusing it is only right while the source is the one it was made from. The derived key
has no revision in it, so the revision is read from the two objects themselves: a derived copy
written before its source was last written is stale (the source was replaced, or rewritten, since
the conversion).

``GET /scopes/{scope}/derived`` answers with :func:`derived_cache_state`; ``PUT`` of a browser's
copy names the source ETag it converted and is refused (409) when the source has changed since
(:func:`source_changed_since`), so a conversion of the old source cannot land over a new one.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .scope import Scope
from .storage import Storage


def _when(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def derived_cache_state(storage: Storage, scope: Scope, source: str, derived_key: str) -> dict:
    """What the viewer needs to decide between a stored derived copy and a fresh conversion.

    ``valid`` is true when the derived object exists and was written no earlier than its source
    (when either time is unknown, existence decides, as the worker's own convert short-circuit
    does). ``source_etag`` is the source revision the caller should hand back with its upload.
    """
    src = await storage.head(scope, source)
    out: dict = {
        "key": derived_key,
        "source": source,
        "source_exists": src is not None,
        "source_etag": (src or {}).get("e_tag"),
        "source_last_modified": (src or {}).get("last_modified"),
        "exists": False,
        "valid": False,
        "size": None,
        "last_modified": None,
        "reason": None,
    }
    if src is None:
        out["reason"] = "source not found"
        return out
    der = await storage.head(scope, derived_key)
    if der is None:
        out["reason"] = "not stored"
        return out
    out.update(exists=True, size=der.get("size"), last_modified=der.get("last_modified"))
    src_when = _when(src.get("last_modified"))
    der_when = _when(der.get("last_modified"))
    if src_when is not None and der_when is not None and der_when < src_when:
        out["reason"] = "older than its source"
        return out
    out["valid"] = True
    return out


async def source_changed_since(storage: Storage, scope: Scope, source: str, etag: str | None) -> bool:
    """True when ``etag`` (the source revision a conversion read) is no longer the source's."""
    if not etag:
        return False
    head = await storage.head(scope, source)
    current = (head or {}).get("e_tag")
    return bool(current) and current != etag
