"""Download formats a provider offers for its published nodes, beside core's own STEP and IFC.

WHAT THIS IS. "Download as..." writes a selection as STEP or IFC from ``ada`` objects -- the
formats core implements. A provider whose source is a format of its own can hand out the selection
in THAT format too: the raw data the node was published from, cut down to the selected element and
everything under it. Core cannot write that file and must not learn the format to try, so the
provider registers a WRITER here and core only routes the job and stores the file.

REGISTERED BY (PROVIDER ID, FORMAT ID). A format is offered only for nodes whose manifest names the
provider: a writer is handed the manifest the node was published under and reads its own source
through the storage facade, exactly as a concepts reader does (``ada.assets.concepts``). The
advertisement (label, file extension, media type) is what the viewer's menu shows; the format id is
what a download request names.

WHERE IT RUNS. A worker advertises the formats its process has (``download_formats()``) on its
heartbeat, and a download is routed to a pool that advertised it -- the same contract as the
concepts readers, so a format disappears from the menu when no worker that can write it is up.
"""

from __future__ import annotations

import pathlib
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from ada.config import logger

__all__ = [
    "AssetDownloadError",
    "AssetDownloadFormat",
    "AssetDownloadWriter",
    "RESERVED_FORMAT_IDS",
    "asset_download_format",
    "clear_asset_download_formats",
    "download_formats",
    "register_asset_download_format",
    "write_asset_download",
]

#: Core's own selection formats: a provider may not register a format under these ids, or a
#: request for core's file would be answered with the provider's.
RESERVED_FORMAT_IDS = frozenset({"step", "ifc"})

_FORMAT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_EXTENSION_RE = re.compile(r"^(\.[A-Za-z0-9_-]{1,16}){1,3}$")


class AssetDownloadError(ValueError):
    """A download format that cannot be registered or used, or a selection a writer cannot find.

    Raised by a writer for the SELECTION's own problem (an element that is not in the node, a node
    with no source to cut from): its message goes to the user as it is, without a traceback.
    """


@runtime_checkable
class AssetDownloadWriter(Protocol):
    """Writes a published node's selection in the provider's own format.

    ``manifest`` is the parsed :class:`ada.assets.manifest.AssetManifest` the node resolved to; its
    build options and artefacts say where the provider's source is. ``node`` is the published node
    the viewer loaded (a spine row id), ``element`` the selected row's name within it (None: the
    whole node) and ``path`` the row names from below the node down to ``element``. The file goes
    to ``out_path``. The return value, when not None, is a JSON-able report stored beside the file.
    """

    def write(
        self,
        manifest: Any,
        *,
        storage: Any,
        out_path: pathlib.Path,
        node: str | None,
        element: str | None,
        path: Sequence[str],
    ) -> Mapping[str, Any] | None: ...


@dataclass(frozen=True)
class AssetDownloadFormat:
    """One format a provider offers: what the menu shows and what the file is called."""

    provider: str
    id: str
    label: str
    #: The file name's ending, dot included (``".db"``, ``".src.db"``).
    extension: str
    media_type: str
    description: str | None = None

    @property
    def slug(self) -> str:
        return f"{self.provider}/{self.id}"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "provider": self.provider,
            "id": self.id,
            "label": self.label,
            "extension": self.extension,
            "media_type": self.media_type,
        }
        if self.description:
            out["description"] = self.description
        return out


@dataclass(frozen=True)
class _Entry:
    fmt: AssetDownloadFormat
    factory: Callable[[], AssetDownloadWriter]
    origin: str
    available: Callable[[], bool] | None


_LOCK = threading.RLock()
_FORMATS: dict[tuple[str, str], _Entry] = {}


def _origin_of(factory: Callable[[], Any]) -> str:
    module = getattr(factory, "__module__", "?")
    qualname = getattr(factory, "__qualname__", getattr(factory, "__name__", "?"))
    return f"{module}:{qualname}"


def register_asset_download_format(
    provider_id: str,
    format_id: str,
    factory: Callable[[], AssetDownloadWriter],
    *,
    label: str,
    extension: str,
    media_type: str = "application/octet-stream",
    description: str | None = None,
    available: Callable[[], bool] | None = None,
) -> AssetDownloadFormat:
    """Offer ``format_id`` for the nodes ``provider_id`` publishes, written by ``factory()``.

    Idempotent for the same origin (``module:qualname``), the rule the other asset registries
    follow: an entry point loaded twice -- by discovery and by an explicit preload -- registers
    twice. A different origin claiming the same (provider, format) is refused.
    """
    if not isinstance(provider_id, str) or not provider_id.strip():
        raise AssetDownloadError("a provider id must be a non-empty string")
    if not isinstance(format_id, str) or not _FORMAT_ID_RE.match(format_id):
        raise AssetDownloadError(
            f"format id {format_id!r} must be 1-64 characters of lower-case letters, digits, '.', '_' or '-'"
        )
    if format_id in RESERVED_FORMAT_IDS:
        raise AssetDownloadError(
            f"format id {format_id!r} is one of core's own formats ({sorted(RESERVED_FORMAT_IDS)})"
        )
    if not isinstance(label, str) or not label.strip():
        raise AssetDownloadError("a download format needs a label for the menu")
    if not isinstance(extension, str) or not _EXTENSION_RE.match(extension):
        raise AssetDownloadError(f"extension {extension!r} must start with '.', e.g. '.db'")
    if not isinstance(media_type, str) or "/" not in media_type:
        raise AssetDownloadError(f"media type {media_type!r} is not a media type")
    fmt = AssetDownloadFormat(
        provider=provider_id,
        id=format_id,
        label=label.strip(),
        extension=extension,
        media_type=media_type,
        description=(description or "").strip() or None,
    )
    origin = _origin_of(factory)
    with _LOCK:
        existing = _FORMATS.get((provider_id, format_id))
        if existing is not None and existing.origin != origin:
            raise AssetDownloadError(
                f"provider {provider_id!r} already has download format {format_id!r} registered by "
                f"{existing.origin}; {origin} may not take it over"
            )
        _FORMATS[(provider_id, format_id)] = _Entry(fmt=fmt, factory=factory, origin=origin, available=available)
    return fmt


def _is_available(entry: _Entry) -> tuple[bool, str | None]:
    if entry.available is None:
        return True, None
    try:
        return bool(entry.available()), None
    except Exception as exc:  # noqa: BLE001 - a broken probe must be visible, not fatal
        return False, f"{type(exc).__name__}: {exc}"


def download_formats() -> list[dict[str, Any]]:
    """Every registered format, with whether it can be written in this process (asked, not
    assumed). What a worker advertises on its heartbeat."""
    with _LOCK:
        entries = sorted(_FORMATS.items())
    out: list[dict[str, Any]] = []
    for _, entry in entries:
        available, error = _is_available(entry)
        row = {**entry.fmt.to_dict(), "slug": entry.fmt.slug, "available": available}
        if error:
            row["error"] = error
        out.append(row)
    return out


def asset_download_format(provider_id: str, format_id: str) -> AssetDownloadFormat | None:
    """The registered format, or None."""
    with _LOCK:
        entry = _FORMATS.get((provider_id, format_id))
    return entry.fmt if entry is not None else None


def _writer(provider_id: str, format_id: str) -> tuple[AssetDownloadFormat, AssetDownloadWriter]:
    with _LOCK:
        entry = _FORMATS.get((provider_id, format_id))
        known = ", ".join(f"{p}/{f}" for p, f in sorted(_FORMATS)) or "none"
    if entry is None:
        raise AssetDownloadError(
            f"provider {provider_id!r} offers no download format {format_id!r} in this process (known: {known})"
        )
    available, error = _is_available(entry)
    if not available:
        raise AssetDownloadError(
            f"download format {format_id!r} of provider {provider_id!r} is registered and reports itself "
            f"unavailable here{f' ({error})' if error else ''}"
        )
    return entry.fmt, entry.factory()


def write_asset_download(
    manifest: Any,
    format_id: str,
    *,
    storage: Any,
    out_path: pathlib.Path,
    node: str | None = None,
    element: str | None = None,
    path: Sequence[str] = (),
) -> Mapping[str, Any] | None:
    """Write ``manifest``'s node (or the selection in it) as the provider's ``format_id`` to
    ``out_path``. The provider is the manifest's own: a format is never written by a provider
    other than the one that published the node."""
    provider = getattr(manifest, "provider", None)
    if not provider:
        raise AssetDownloadError("the manifest names no provider, so no download format can be written for it")
    _, writer = _writer(provider, format_id)
    report = writer.write(
        manifest,
        storage=storage,
        out_path=pathlib.Path(out_path),
        node=node or getattr(manifest, "node", None) or getattr(manifest, "subject", None),
        element=element or None,
        path=tuple(str(p) for p in (path or ())),
    )
    if not pathlib.Path(out_path).is_file():
        raise AssetDownloadError(f"provider {provider!r} wrote no {format_id!r} file")
    logger.debug(
        "assets: wrote %s/%s of %s/%s", provider, format_id, getattr(manifest, "collection", "?"), manifest.subject
    )
    return report


def clear_asset_download_formats() -> None:
    """Test hook. Registration is process-global, so a test that registers must clean up."""
    with _LOCK:
        _FORMATS.clear()
