"""Provider registry -- factory-registered, idempotent by id.

Deliberately the same shape as the existing external-model provider registry, so a provider
registers from its ``ada.plugins`` entry-point ``register()`` with ZERO core edits. Factories
rather than instances: registration happens at import time, in a worker that may never serve a
single asset request, and constructing a provider can mean opening a catalogue client.

Idempotent by id because registration runs from an entry point that can legitimately be imported
twice (the plugin loader and an explicit ``ADA_WORKER_PRELOAD``). Re-registering the SAME factory
is a no-op; re-registering a DIFFERENT one for a live id is an error, because silently keeping
either one makes which provider answered depend on import order.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

from ada.assets.provider import AssetTreeProvider, provider_capabilities
from ada.config import logger

__all__ = [
    "PROVIDER_LOAD_FAILED",
    "AssetProviderError",
    "asset_provider",
    "asset_providers",
    "clear_asset_providers",
    "register_asset_provider",
    "registered_provider_ids",
    "registered_provider_labels",
]


#: What :func:`asset_providers` reports for a provider whose factory raised. It still appears -- a
#: silently missing provider looks like one that was never installed -- but the exception is logged.
PROVIDER_LOAD_FAILED = "provider failed to load; see the server log"


class AssetProviderError(LookupError):
    """No such provider, or a conflicting registration."""


def _factory_origin(factory: Callable[[], Any]) -> str:
    """Where a factory came from, as ``module:qualname``.

    Conflicts are judged on this rather than on function IDENTITY, because identity is unusable
    here: a ``register()`` that builds its factory as a closure or lambda -- which is the normal
    shape, since the factory usually captures a client or a store -- produces a NEW function
    object on every call. Comparing by identity would turn the legitimate case this registry
    exists to tolerate (an entry point loaded twice, e.g. by discovery AND an explicit preload)
    into a hard error, while two genuinely different providers claiming one id still differ here.
    """
    module = getattr(factory, "__module__", "?")
    qualname = getattr(factory, "__qualname__", repr(factory))
    return f"{module}:{qualname}"


@dataclass(frozen=True)
class _Registration:
    id: str
    factory: Callable[[], AssetTreeProvider]
    label: str | None


_LOCK = threading.RLock()
_REGISTRY: dict[str, _Registration] = {}
_INSTANCES: dict[str, Any] = {}


def register_asset_provider(
    provider_id: str, factory: Callable[[], AssetTreeProvider], *, label: str | None = None
) -> None:
    if not provider_id or "/" in provider_id:
        raise AssetProviderError(
            f"invalid provider id {provider_id!r}: non-empty, and no '/' (it rides in a route path)"
        )
    with _LOCK:
        existing = _REGISTRY.get(provider_id)
        if existing is not None and _factory_origin(existing.factory) != _factory_origin(factory):
            raise AssetProviderError(
                f"provider id {provider_id!r} is already registered from "
                f"{_factory_origin(existing.factory)}, and {_factory_origin(factory)} is claiming it too. "
                f"Which one answered would depend on import order, so this is refused rather than "
                f"resolved silently."
            )
        _REGISTRY[provider_id] = _Registration(id=provider_id, factory=factory, label=label)


def asset_provider(provider_id: str) -> AssetTreeProvider:
    """Get (and memoise) the provider instance for an id."""
    with _LOCK:
        if provider_id in _INSTANCES:
            return _INSTANCES[provider_id]
        reg = _REGISTRY.get(provider_id)
        if reg is None:
            known = ", ".join(sorted(_REGISTRY)) or "<none registered>"
            raise AssetProviderError(f"no asset provider {provider_id!r}; registered: {known}")
        instance = reg.factory()
        _INSTANCES[provider_id] = instance
        return instance


def registered_provider_ids() -> tuple[str, ...]:
    with _LOCK:
        return tuple(sorted(_REGISTRY))


def registered_provider_labels() -> dict[str, str]:
    """Provider id -> the ``label`` it was registered with, for those registered WITH one.

    Unlike :func:`asset_providers` this falls back to nothing: a display name nobody gave stays
    absent, and the caller decides what to show instead. Instantiates nothing.
    """
    with _LOCK:
        return {pid: reg.label for pid, reg in _REGISTRY.items() if reg.label and reg.label.strip()}


def asset_providers() -> list[dict]:
    """The tab's provider filter: id, label, and what each one can actually do.

    Instantiates each provider, because capabilities are read off the object. A provider whose
    factory raises is reported with its error rather than omitted -- a silently missing provider
    looks identical to one that was never installed. Its ``error`` is the fixed
    :data:`PROVIDER_LOAD_FAILED`; the exception itself is logged, never returned.
    """
    out: list[dict] = []
    for provider_id in registered_provider_ids():
        with _LOCK:
            reg = _REGISTRY[provider_id]
        entry: dict[str, Any] = {"id": provider_id, "label": reg.label or provider_id}
        try:
            caps = provider_capabilities(asset_provider(provider_id))
        except Exception:  # noqa: BLE001 - a broken provider must be visible, not absent
            # The exception text stays in the server log: built from the provider's configuration,
            # it can carry hosts, paths or credentials, and this listing is served to scope readers.
            logger.warning("asset provider %r failed to load", provider_id, exc_info=True)
            entry["error"] = PROVIDER_LOAD_FAILED
            entry["delivery"] = []
            out.append(entry)
            continue
        entry["live"] = caps["tree"]
        # Which delivery kinds this provider can CLAIM is the provider's to declare, not something
        # core can infer: `mesh` vs `build` is a per-node claim, and a provider may serve both. An
        # undeclared provider reports [] rather than a guess -- the tab shows no filter instead of
        # a wrong one.
        entry["delivery"] = _declared_delivery(provider_id)
        entry["capabilities"] = sorted(k for k, v in caps.items() if v)
        out.append(entry)
    return out


_DELIVERY_KINDS = ("mesh", "build")


def _declared_delivery(provider_id: str) -> list[str]:
    declared = getattr(asset_provider(provider_id), "delivery_kinds", ())
    unknown = [k for k in declared if k not in _DELIVERY_KINDS]
    if unknown:
        raise AssetProviderError(
            f"provider {provider_id!r} declares delivery kind(s) {unknown} -- core knows only {list(_DELIVERY_KINDS)}"
        )
    return [k for k in _DELIVERY_KINDS if k in declared]


def clear_asset_providers() -> None:
    """Test hook. Registration is process-global, so a test that registers must clean up."""
    with _LOCK:
        _REGISTRY.clear()
        _INSTANCES.clear()
