"""One door to the in-process backend-plugin registry (``ada.plugins``).

The API and the worker both need the plugins THIS process registered — via
``ADA_WORKER_PRELOAD`` or the ``ada.plugins`` entry-point group — for two
things: discovery at boot, and reading a plugin's advertised spec (the worker
puts it on its heartbeat; a queue-less viewer runs the plugin's jobs itself and
lists/gates them from the registry, since no worker ever advertises them).

Every access goes through here so the ``ada`` import stays defensive in ONE
place: the slim API image may not carry ``ada.plugins``, and an unavailable
registry means "nothing registered here", never a crash. The module is looked
up (not its functions) so a test that monkeypatches ``ada.plugins`` attributes
sees the patch.
"""

from __future__ import annotations

from types import ModuleType
from typing import Literal

from ada.config import logger


def local_plugin_registry() -> ModuleType | None:
    """The ``ada.plugins`` module when it is importable in this process, else
    ``None`` (the slim runtime without the registry)."""
    try:
        from ada import plugins
    except Exception:
        return None
    return plugins


def plugin_entry_point_group() -> str:
    """The entry-point group plugins register under (``ada.plugins.PLUGIN_ENTRY_POINT_GROUP``)."""
    registry = local_plugin_registry()
    return getattr(registry, "PLUGIN_ENTRY_POINT_GROUP", "ada.plugins")


def in_tree_worker_capability() -> str | None:
    """The pool name of adapy's own external-models plugin, or None when this build lacks it."""
    try:
        from ada.plugins.external_models import WORKER_CAPABILITY
    except Exception:  # noqa: BLE001 - a build without the plugin names no pool
        return None
    return WORKER_CAPABILITY


def discover_local_plugins(role: Literal["api", "worker", "local-runner"]) -> None:
    """Run the ``ada.plugins`` entry-point discovery, logging (not raising) on
    failure. Isolated per plugin inside ``discover_plugins`` itself; this wraps
    the registry being absent or discovery blowing up as a whole. ``role``
    prefixes the log line so the API's and the worker's boots stay tellable
    apart."""
    try:
        registry = local_plugin_registry()
        if registry is None:
            raise ImportError("ada.plugins is not importable in this process")
        registry.discover_plugins()
    except Exception:
        logger.exception("%s: ada.plugins discovery failed (non-fatal)", role)


def load_local_plugins(role: Literal["api", "local-runner"]) -> None:
    """``ADA_WORKER_PRELOAD`` then the ``ada.plugins`` entry points, each failure logged and
    skipped -- the API's way (a worker dies on a failed preload instead, on purpose).

    The API and the process a queue-less server runs a heavy job in
    (``ada.comms.rest.local_runner``) both call this, so the job sees every plugin the server
    advertised it for.
    """
    import importlib
    import os

    preload = os.environ.get("ADA_WORKER_PRELOAD", "").strip()
    for mod_name in (m.strip() for m in preload.split(",") if m.strip()):
        logger.info("%s: preloading %s", role, mod_name)
        try:
            importlib.import_module(mod_name)
        except Exception:  # noqa: BLE001 -- the API's choice: a missing plugin is a 501, not a dead server
            logger.exception("%s: preloading %s failed (non-fatal); its jobs will 501", role, mod_name)
    discover_local_plugins(role)


def locally_registered_specs() -> list[dict]:
    """Every backend-plugin spec this process registered itself; ``[]`` when the
    registry is unavailable or the listing fails (logged)."""
    registry = local_plugin_registry()
    if registry is None:
        return []
    try:
        return registry.plugin_backend_specs()
    except Exception:
        logger.exception("failed to list locally registered backend plugins (non-fatal)")
        return []


def locally_requested_capabilities() -> list[str]:
    """Capabilities a plugin in this process asked the worker to start serving after boot
    (``ada.plugins.request_worker_capabilities``); ``[]`` when the registry is unavailable or
    predates the request, so an older ``ada.plugins`` reads as "nothing asked"."""
    registry = local_plugin_registry()
    fn = getattr(registry, "requested_worker_capabilities", None) if registry is not None else None
    if fn is None:
        return []
    try:
        return list(fn())
    except Exception:
        logger.exception("failed to read requested worker capabilities (non-fatal)")
        return []


def locally_preferred_pools() -> list[str]:
    """Pools a plugin in this process asked the worker to fetch first
    (``ada.plugins.register_preferred_pools``); ``[]`` when there is no registry or it predates
    the hook. Called every fetch round, so a failure is logged at DEBUG, not as an exception."""
    registry = local_plugin_registry()
    fn = getattr(registry, "preferred_worker_pools", None) if registry is not None else None
    if fn is None:
        return []
    try:
        return list(fn())
    except Exception as exc:
        logger.debug("failed to read preferred worker pools (non-fatal): %s", exc)
        return []


def locally_registered_simulation_providers() -> list[dict]:
    """The simulation providers this process registered (``ada.plugins.register_simulation_provider``),
    each as the dict a worker advertises; ``[]`` when there is no registry, it predates the
    providers, or the listing fails (logged)."""
    registry = local_plugin_registry()
    fn = getattr(registry, "simulation_provider_specs", None) if registry is not None else None
    if fn is None:
        return []
    try:
        return list(fn())
    except Exception:
        logger.exception("failed to list locally registered simulation providers (non-fatal)")
        return []


def locally_registered_spec(plugin_id: str) -> dict | None:
    """The spec this process registered for ``plugin_id``, or ``None`` — both
    for "not registered" and for "no registry here", which read the same to a
    caller: no declaration seen."""
    registry = local_plugin_registry()
    if registry is None:
        return None
    try:
        return registry.plugin_backend_spec(plugin_id)
    except Exception:
        return None
