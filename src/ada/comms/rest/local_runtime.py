"""An own worker's runtime facts (``/api/config``'s ``localRuntime``): what THIS process is
actually running -- its python, the viewer bundle it serves and its installed plugin packages.

Reported only on an own worker (``ADA_VIEWER_WORKER_SCOPE=own``: the user's own machine, see
:data:`.config.WORKER_SCOPES`) and only to a local page (see ``routes/runtime_config.py``) --
never for a shared pool, which answers for many users at once and whose python path, bundle
folder and installed packages are not the page's business to show.

Pure and best-effort throughout: every lookup here is display-only (a log line, a Help ->
About row, a status-bar badge), so a failure reads as "nothing to report" rather than a
500 on the config endpoint every page load depends on.
"""

from __future__ import annotations

import functools
import json
import sys
from importlib.metadata import Distribution, distributions

from ada.comms.viewer_bundles import ViewerBundle, resolve_viewer_bundle

from .plugin_registry import plugin_entry_point_group


def _resolved_bundle_quiet() -> ViewerBundle | None:
    """:func:`~ada.comms.viewer_bundles.resolve_viewer_bundle`, swallowing the ``ValueError``
    it raises for an ``ADA_VIEWER_BUNDLE`` naming a bundle that isn't installed -- a report
    of what IS running must never itself fail to answer."""
    try:
        return resolve_viewer_bundle()
    except Exception:  # noqa: BLE001 -- see module docstring
        return None


def _editable(dist: Distribution) -> bool:
    """PEP 610: ``direct_url.json``'s ``dir_info.editable`` -- true for a ``pip install -e``
    / conda-develop link, false for a normal (wheel) install, and false when the distribution
    carries no ``direct_url.json`` at all (most installs don't)."""
    try:
        raw = dist.read_text("direct_url.json")
    except Exception:  # noqa: BLE001 -- metadata reading is best-effort
        return False
    if not raw:
        return False
    try:
        info = json.loads(raw)
    except ValueError:
        return False
    return bool((info.get("dir_info") or {}).get("editable"))


def _scan_installed_plugin_packages() -> list[dict]:
    """The real scan: every installed distribution, read from disk. Only
    :func:`installed_plugin_packages` (cached) calls this directly."""
    seen: dict[str, dict] = {}
    try:
        for dist in distributions():
            try:
                eps = dist.entry_points.select(group=plugin_entry_point_group())
            except Exception:  # noqa: BLE001 -- one bad distribution must not hide the rest
                continue
            if not eps:
                continue
            name = dist.metadata.get("Name") or dist.metadata.get("Summary") or "?"
            if name in seen:
                continue
            seen[name] = {"name": name, "version": dist.version, "editable": _editable(dist)}
    except Exception:  # noqa: BLE001 -- see module docstring
        return []
    return sorted(seen.values(), key=lambda row: row["name"].lower())


@functools.lru_cache(maxsize=1)
def installed_plugin_packages() -> list[dict]:
    """The distributions that register an ``ada.plugins`` entry point, one row per
    distribution (several plugins can ship from one package): ``{name, version, editable}``,
    sorted by name. ``[]`` when entry-point discovery is unavailable or fails -- this is
    display-only, never a reason to fail the request.

    Cached for the life of the process (``lru_cache(maxsize=1)``, no arguments to vary on):
    a server's installed distributions do not change while it runs, and this call was
    re-scanning every distribution on disk on EVERY ``/api/config`` request -- every page
    load, from the request-handling coroutine itself. Once warm this is a dict lookup, cheap
    enough to stay inline rather than a thread hop; the one real scan still runs inline on
    whichever request is first to ask (display-only, so a slow first answer is fine).
    Call ``installed_plugin_packages.cache_clear()`` to force a re-scan (tests only; a real
    server's installed set cannot change under it)."""
    return _scan_installed_plugin_packages()


def local_runtime_info(static_path: str = "") -> dict:
    """What an own worker's server reports about itself: the python running it, the viewer bundle
    folder it serves (``static_path``, the same folder ``/config.js`` and the static mount
    use -- falling back to the resolved bundle's own ``dist`` when a caller has none handy,
    e.g. a test), and its installed plugin packages. Called only for an own worker and a
    local page (see ``routes/runtime_config.py``)."""
    bundle = _resolved_bundle_quiet()
    folder = static_path or (str(bundle.dist) if bundle is not None and bundle.dist is not None else None)
    return {
        "python": {"executable": sys.executable, "prefix": sys.prefix},
        "bundle": {"name": bundle.name if bundle is not None else "builtin", "folder": folder},
        "plugins": installed_plugin_packages(),
    }
