"""What this worker registers on the bus: identity, the capabilities it serves after
qualification, the conversion matrix / utilities / catalog specs it advertises, and the
``publish`` coroutine the job loop re-runs on every heartbeat.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from nats.errors import MaxPayloadError

from ada.config import logger

from ..converter import ConverterRegistry
from ..plugin_registry import (
    local_plugin_registry,
    locally_registered_simulation_providers,
    locally_registered_specs,
)
from ..qualification import CAPABILITY_REQUIREMENTS_KEY, evaluate
from ..queue import JobQueue, capability_token
from . import state
from .advertise import (
    _advertised_specs,
    _capture_worker_packages,
    _gate_advertised_engines,
    _template_heartbeat_specs,
)
from .pools import (
    BUS_HEARTBEAT_SECONDS,
    _declared_capabilities,
    _worker_id,
    licensed_pools,
)


@dataclass
class Registration:
    """Startup verdicts the job loop needs, plus ``publish`` (the registration heartbeat)."""

    worker_id: str
    image_tag: str
    capabilities: list[str]
    withheld: list[dict]
    source_exts: list[str]
    source_ext_set: set[str]
    ext_allow_set: set[str] | None
    conversions: list[dict]
    publish: Callable[[], Awaitable[bool]]
    #: Qualify capabilities a plugin asked for after boot and add the kept ones to
    #: ``capabilities`` (the same list ``publish`` advertises), returning them. See
    #: ``ada.plugins.request_worker_capabilities``.
    add_capabilities: Callable[[list[str]], list[str]]


def _connection_specs_for_heartbeat(capabilities: list[str]) -> list[dict]:
    """This worker's registered ``ConnectionSpec``s, in the heartbeat catalog shape Decision 10
    item 4 asks for -- ``all_registered()`` is a process-global registry, so this is exactly what
    a ``clash_check``/``clash_detail`` job running HERE could bind a joint against, told apart
    from the package that registered it by CAPABILITY alone (never by name -- Decision 1's
    convention, reused unchanged).

    A built-in (``ada.clash.builtin_specs.BUILTIN_SPEC_NAMES``) always answers ``capability:
    None``: it runs wherever core runs, no pool required, which is why ``register_builtin_specs``
    is called on EVERY worker here rather than only inside the ``clash_check`` job -- a spec that
    only appeared once a check had already run once would flicker on the panel's first load.
    Anything else answers this worker's own single declared (non-``base``) capability, which is
    the token a ``clash_detail`` job for it would have to be ROUTED to; a worker declaring more
    than one such capability, or none beyond ``base``, cannot be attributed unambiguously and is
    reported as ``None`` (registered here, but this worker cannot say which pool serves it) rather
    than guessed at.
    """
    try:
        from ada.api.connections.spec import all_registered, spec_to_form_schema
        from ada.clash.builtin_specs import BUILTIN_SPEC_NAMES, register_builtin_specs
    except Exception:
        logger.exception("worker: ada.clash unavailable for the connection_specs heartbeat (non-fatal)")
        return []

    try:
        # Tolerant of an already-registered name (see its own docstring) -- called on every
        # heartbeat tick, not once at import time, because a fresh worker process starts with an
        # empty registry and nothing else guarantees the built-ins are in it before this runs.
        register_builtin_specs()
    except Exception:
        logger.exception("worker: register_builtin_specs failed (non-fatal)")

    own = sorted({t for c in capabilities if (t := capability_token(c)) and t != "base"})
    own_capability = own[0] if len(own) == 1 else None

    from ada.api.connections.sample import default_inputs

    out: list[dict] = []
    for reg in all_registered():
        spec = reg.spec
        try:
            # The connection builder's starting inputs (every field the spec's own defaults leave
            # out filled in), so a studio that lists specs from here builds what `ada dev
            # connections` would.
            defaults = default_inputs(spec)
        except Exception:  # noqa: BLE001 - a spec whose defaults cannot be derived still lists
            defaults = spec.defaults or {}
        out.append(
            {
                "slug": spec.name,
                "name": spec.name,
                "tags": sorted(spec.tags),
                "priority": spec.priority,
                "roles": spec_to_form_schema(spec),
                "defaults": defaults,
                "module": getattr(reg.fn, "__module__", None),
                # The spec's own attribution wins where it has one, as for passes and checkers.
                "capability": (
                    None if spec.name in BUILTIN_SPEC_NAMES else (getattr(spec, "capability", None) or own_capability)
                ),
            }
        )
    return out


def _serves_default_pool(capabilities: list[str]) -> bool:
    """Whether this worker pulls from the default (``base``) pool -- where core's clash passes and
    checkers run (they advertise ``capability: None``, which the API routes to that pool).

    Only such a worker imports ``ada.clash.identify`` to register them. That import registers the
    convex-contact checker only where adacpp can run it, so it imports adacpp (and gmsh's native
    library with it); a worker scoped to a plugin's pool could not run those checks anyway, and
    should neither pay for that probe at startup nor die with it when the native library is broken.
    A plugin's own passes and checkers still list: they are in the registry whoever imports what.
    """
    return any(capability_token(c) == "base" for c in capabilities)


def _clash_passes_for_heartbeat(capabilities: list[str]) -> list[dict]:
    """This worker's registered clash PASSES, in the same catalog shape as the connection specs.

    A pass is a search a check can run -- core's own look at axes and at surface distances, and a
    plugin may contribute one that works on geometry (mesh interference, with a penetration depth
    and a contact patch). Without this advertisement the panel could only learn of a contributed
    pass by SEEING ONE IN A RESULT, which means it could never be ticked before the first run that
    used it: a checkbox that appears only after you have already managed to do the thing.

    Told apart from the package that registered it by CAPABILITY alone, exactly as a connection
    spec is. Core's passes answer ``capability: None`` -- they run wherever core runs. Anything
    else answers this worker's single declared (non-``base``) capability, which is the token a
    check wanting that pass has to be routed to; a worker declaring several, or none, cannot be
    attributed unambiguously and answers ``None`` rather than a guess.
    """
    try:
        from ada.clash.builtin_names import CORE_PASS_NAMES
        from ada.clash.passes import list_passes
    except Exception:
        logger.exception("worker: ada.clash unavailable for the clash_passes heartbeat (non-fatal)")
        return []

    if _serves_default_pool(capabilities):
        try:
            # Importing `identify` is what registers core's three passes -- they are registered at
            # import, not at check time, for the same reason `register_builtin_specs` is called here:
            # a pass that only appeared once a check had run would flicker on the panel's first load.
            import ada.clash.identify  # noqa: F401,PLC0415 - imported for its registration side effect
        except Exception:
            logger.exception("worker: core clash passes unavailable for the heartbeat (non-fatal)")

    own = sorted({t for c in capabilities if (t := capability_token(c)) and t != "base"})
    own_capability = own[0] if len(own) == 1 else None

    out: list[dict] = []
    for entry in list_passes():
        out.append(
            {
                "slug": entry["name"],
                "name": entry["name"],
                "label": entry["label"],
                "needs_backend": entry["needs_backend"],
                "priority": entry["priority"],
                # The registry's own attribution wins where it has one -- a plugin that named the
                # pool it needs knows better than this worker does. Otherwise: core's passes are
                # capability-free by definition, and anything else is this worker's, when this
                # worker can be named at all.
                "capability": entry["capability"] or (None if entry["name"] in CORE_PASS_NAMES else own_capability),
            }
        )
    return out


def _clash_checkers_for_heartbeat(capabilities: list[str]) -> list[dict]:
    """This worker's registered clash CHECKERS -- the engines a check can be routed to.

    Same attribution rule as the passes: core's checker answers ``capability: None``, a checker
    that named its pool keeps it, and anything else is this worker's single declared capability
    when there is exactly one. The API routes a check to that token, so a checker advertised with
    no capability and not core's would run on the default pool, which does not have its code --
    which is why the API refuses to route one rather than guess.
    """
    try:
        if _serves_default_pool(capabilities):
            import ada.clash.identify  # noqa: F401,PLC0415 - registers core's passes, which core's checker lists
        from ada.clash.builtin_names import CORE_CHECKERS
        from ada.clash.passes import list_checkers
    except Exception:
        logger.exception("worker: ada.clash unavailable for the clash_checkers heartbeat (non-fatal)")
        return []

    own = sorted({t for c in capabilities if (t := capability_token(c)) and t != "base"})
    own_capability = own[0] if len(own) == 1 else None

    out: list[dict] = []
    for entry in list_checkers():
        is_core = entry["name"] in CORE_CHECKERS
        out.append(
            {
                **entry,
                "slug": entry["name"],
                "capability": None if is_core else (entry["capability"] or own_capability),
            }
        )
    return out


def _asset_concept_readers_for_heartbeat(capabilities: list[str]) -> list[dict]:
    """Which providers' published nodes this worker can READ into objects (``ada.assets.concepts``).

    What the clash panel's "geometry from" choice is offered from: a check can only take its members
    from a provider some live worker can read, and a provider that publishes meshes only has no
    reader anywhere. Same catalog shape and the same attribution rule as the passes and checkers --
    this worker's single declared (non-``base``) capability, or ``None`` when it cannot be named --
    and availability is ASKED of each reader (a reader whose dependency is missing says so).

    Re-read on every heartbeat rather than once at boot: a reader is registered by whichever plugin
    owns the provider, and that can happen after the worker connected.

    ``readable_pools`` -- this worker's pool when it can read the provider, else nothing -- is
    declared a ``union_fields`` key, so the API sees EVERY pool that can read a provider rather than
    the first worker's verdict (``live_worker_specs`` keeps the first worker's scalars). That is
    what a check through a geometry provider is routed by (``routes/clash_check.py``).
    """
    try:
        from ada.assets.concepts import concept_providers
    except Exception:
        logger.exception("worker: ada.assets.concepts unavailable for the asset_concept_readers heartbeat (non-fatal)")
        return []

    tokens = {t for c in capabilities if (t := capability_token(c))}
    own = sorted(t for t in tokens if t != "base")
    own_capability = own[0] if len(own) == 1 else None
    # EVERY pool this worker serves, not the one it can be attributed to: a job routed to any of its
    # pools may land on it, and it can read the provider there. On a combined worker (one process
    # serving many pools -- a dev stack, a small deployment) the single-pool attribution answered
    # "default pool" only, and a check whose checker lives on a named pool was refused as needing
    # two pools when one worker carried both. `None` is the default pool, served via `base`.
    serves: list[str | None] = ([None] if "base" in tokens or not tokens else []) + own
    try:
        rows = concept_providers()
    except Exception:
        logger.exception("worker: listing concepts readers failed (non-fatal)")
        return []
    # The pools of this worker that need a licence or a desktop session to run anything. A job that
    # merely READS through a provider prefers a pool that does not (``routes/clash_check.py``).
    licensed = licensed_pools(capabilities)
    licensed_served = [p for p in serves if p is not None and p in licensed]
    out: list[dict] = []
    for row in rows:
        readable = bool(row.get("available", True))
        out.append(
            {
                **row,
                "slug": row["id"],
                "readable": readable,
                "capability": own_capability,
                "readable_pools": serves if readable else [],
                "licensed_pools": licensed_served if readable else [],
                "union_fields": ["readable_pools", "licensed_pools"],
            }
        )
    return out


def _asset_download_formats_for_heartbeat(capabilities: list[str]) -> list[dict]:
    """The download formats providers registered in this process (``ada.assets.download_formats``):
    what the viewer's "Download as..." offers beside STEP and IFC for a node of that provider.

    The catalog shape and pool attribution of :func:`_asset_concept_readers_for_heartbeat`, keyed
    by ``<provider>/<format>``: ``writable_pools`` (unioned across workers) is where a download in
    that format can be routed, and a format whose writer reports itself unavailable is advertised
    with none, so the API can say why instead of queueing a job nobody can run.
    """
    try:
        from ada.assets.download_formats import download_formats
    except Exception:
        logger.exception("worker: ada.assets.download_formats unavailable for the heartbeat (non-fatal)")
        return []
    tokens = {t for c in capabilities if (t := capability_token(c))}
    own = sorted(t for t in tokens if t != "base")
    own_capability = own[0] if len(own) == 1 else None
    serves: list[str | None] = ([None] if "base" in tokens or not tokens else []) + own
    try:
        rows = download_formats()
    except Exception:
        logger.exception("worker: listing download formats failed (non-fatal)")
        return []
    licensed = licensed_pools(capabilities)
    licensed_served = [p for p in serves if p is not None and p in licensed]
    out: list[dict] = []
    for row in rows:
        writable = bool(row.get("available", True))
        out.append(
            {
                **row,
                "capability": own_capability,
                "writable_pools": serves if writable else [],
                "licensed_pools": licensed_served if writable else [],
                "union_fields": ["writable_pools", "licensed_pools"],
            }
        )
    return out


def _simulation_providers_for_heartbeat(capabilities: list[str]) -> list[dict]:
    """The simulation providers registered in this process, in the heartbeat catalog shape:
    id, domain, engine and what the provider's ``describe()`` says (title, version, kinds,
    parameter schema).

    ``capability`` is the pool token a run for the provider is published to, and ``serving``
    whether this worker pulls from it. The two can differ: registering a provider only ASKS for
    its capability, and qualification or ``ADA_WORKER_DISABLED_CAPABILITIES`` may withhold it. A
    provider that is advertised and not served is listed by the API as offline rather than
    having its runs queue on a pool nobody pulls from.

    Re-read on every heartbeat, like the plugin specs: a provider can be registered after boot.
    """
    serving = {t for c in capabilities if (t := capability_token(c))}
    out: list[dict] = []
    for spec in locally_registered_simulation_providers():
        token = capability_token(spec.get("capability"))
        out.append({**spec, "capability": token, "serving": bool(token) and token in serving})
    return out


#: The capability prefix of a simulation provider's pool (``ada.simulation.interfaces``:
#: ``sim-<provider id>``); its handler is the provider registered in the process.
_SIMULATION_POOL_PREFIX = "sim-"


def _in_tree_plugin_pools() -> set[str]:
    """Pools adapy's own plugins serve (their ``worker_capability``), known without registering."""
    try:
        from ada.plugins.external_models import WORKER_CAPABILITY
    except Exception:  # noqa: BLE001 - a build without the plugin names no pool
        return set()
    return {capability_token(WORKER_CAPABILITY)}


def _pool_matches(token: str, pool: str) -> bool:
    """``token`` is ``pool`` or one of its shards (``<pool>-<value>``, see ``capability_option``)."""
    return bool(pool) and (token == pool or token.startswith(pool + "-"))


async def _fleet_plugin_pools(queue: JobQueue) -> set[str]:
    """Pools that live workers advertise as a plugin's ``worker_capability``. Best effort: a bus
    that cannot list workers (or a fleet's first worker) contributes nothing."""
    try:
        workers = await queue.list_workers()
    except Exception as exc:  # noqa: BLE001 - evidence only; never blocks a start
        logger.debug("worker: could not list workers for plugin pools (%s)", exc)
        return set()
    now = time.time()
    stale_after = getattr(queue, "WORKER_STALE_AFTER_S", 60.0)
    out: set[str] = set()
    for w in workers or []:
        hb = w.get("last_heartbeat") if isinstance(w, dict) else None
        if not (isinstance(hb, (int, float)) and (now - hb) <= stale_after):
            continue
        for spec in w.get("plugin_specs") or []:
            if isinstance(spec, dict) and (t := capability_token(spec.get("worker_capability"))):
                out.add(t)
    return out


def unregistered_plugin_capabilities(capabilities: list[str], fleet_plugin_pools: set[str] = frozenset()) -> list[dict]:
    """The capabilities among ``capabilities`` that are a plugin's pool while no plugin backend
    registered in this process serves them, as ``{"capability", "reason"}`` (the shape of a
    qualification-withheld entry).

    A capability names a pool, not a handler, so a pool is only taken for a plugin's on
    evidence: an in-tree plugin's ``worker_capability``, a simulation provider's ``sim-<id>``
    pool, or a pool a live worker advertises a plugin spec for (``fleet_plugin_pools``). Any
    other capability -- ``base``, the conversion pools, solver and licence pools -- is never
    reported. A pool is served when a plugin spec registered here names it (or the pool it is a
    shard of), or, for ``sim-*``, when a simulation provider registered here routes to it.

    Nothing is reported when this process has no plugin registry to ask: absence of evidence
    there is not evidence of a missing plugin.
    """
    if local_plugin_registry() is None:
        return []
    local_pools = {t for s in locally_registered_specs() if (t := capability_token(s.get("worker_capability")))}
    sim_pools = {t for s in locally_registered_simulation_providers() if (t := capability_token(s.get("capability")))}
    plugin_pools = (_in_tree_plugin_pools() | set(fleet_plugin_pools)) - {"base"}
    out: list[dict] = []
    for cap in capabilities:
        token = capability_token(cap)
        if not token or token == "base":
            continue
        if token.startswith(_SIMULATION_POOL_PREFIX):
            if token not in sim_pools:
                out.append({"capability": cap, "reason": "no simulation provider registered for this pool"})
            continue
        claimed = [p for p in plugin_pools if _pool_matches(token, p)]
        if claimed and not any(_pool_matches(token, p) for p in local_pools):
            out.append(
                {"capability": cap, "reason": f"no plugin backend registered for plugin pool {sorted(claimed)[0]!r}"}
            )
    return out


@dataclass
class BaseAdvertisement:
    """What a process can convert and run itself: the base half of a worker's heartbeat.

    The same answer for a worker and for a queue-less server, which runs these jobs in its own
    environment (``ada.comms.rest.local_runner``) and so advertises exactly what this computes --
    the env gates (``ADA_WORKER_BASE_CONVERSIONS``, ``ADA_WORKER_EXT_ALLOW``) included.
    """

    source_exts: list[str]
    source_ext_set: set[str]
    ext_allow_set: set[str] | None
    conversions: list[dict]
    utilities: list[dict]


def base_advertisement() -> BaseAdvertisement:
    """Evaluate this process's source extensions, conversion matrix and utilities, after
    ``ADA_WORKER_PRELOAD`` / plugin discovery populated the registries."""
    # An extra-capability pool builds FROM / runs an independent adapy and still
    # advertises the full base converter matrix, so it wins base conversion jobs (gxml->glb, ...)
    # it has no business running — and when that image is stale it produces outdated output (e.g.
    # non-manifold meshes). ADA_WORKER_BASE_CONVERSIONS=false makes this worker advertise ZERO base
    # conversions + base source-ext handling, leaving only its capability-routed utilities intact.
    # The clean, version-independent way to scope an extra pool (vs the ADA_WORKER_EXT_ALLOW
    # allowlist, which can only narrow to a positive set of source extensions, not to none).
    base_conversions_enabled = os.environ.get("ADA_WORKER_BASE_CONVERSIONS", "true").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    # Source extensions this worker can handle. Pulled from adapy's
    # stream-reader registry — whatever plug-ins ran before this point
    # (e.g. a capability worker's entrypoint that registered an extra
    # format before delegating to ``ada.comms.rest.worker``) has
    # already populated the registry, so we just read what's there.
    # API merges every online worker's list into /api/config so the
    # upload picker stays in sync without anyone having to repeat the
    # suffix list outside the plug-in that owns it.
    from ada.fem.results.artefacts import fea_artefact_extensions

    registered_exts = {e.lower() for e in fea_artefact_extensions()}
    if not base_conversions_enabled:
        # Pool scoped to its own capability only: don't claim any base source-ext
        # handling (FEA bake) — the ext allowlist below is then moot.
        registered_exts = set()
    # Optional per-pod allowlist. Capability (extension-specific) workers
    # build FROM the base image and so inherit its full stream-reader
    # registry — without this gate they'd race the base pool for
    # extensions they don't actually need to handle (e.g. ``.rmed``)
    # and, when running stale code, fail those jobs. The allowlist
    # is comma-separated source suffixes (``.odb,.sqlite``); leading
    # dots optional. Unset → handle everything in the registry, which
    # is the right default for the base worker.
    allow_env = os.environ.get("ADA_WORKER_EXT_ALLOW", "").strip()
    if allow_env:
        ext_allow_set: set[str] | None = {
            ("." + e.strip().lstrip(".")).lower() for e in allow_env.split(",") if e.strip()
        }
        registered_exts &= ext_allow_set
        logger.info(
            "worker: ADA_WORKER_EXT_ALLOW restricts handled exts to %s",
            sorted(ext_allow_set),
        )
    else:
        ext_allow_set = None
    source_exts = sorted(registered_exts)
    # Set form keeps the consume-loop capability check fast — every
    # job lookup needs to hit this; sorting is only for the wire
    # registration above.
    source_ext_set = registered_exts

    # Conversion matrix this worker advertises to the API. Take the
    # full registry (every ``@converter`` registration adapy + any
    # imported plug-in produced) and, if the per-pod allowlist is
    # set, drop entries whose source extension this pod isn't
    # licensed to handle — mirrors the capability gate in the
    # message loop so we don't promise something we'd NAK at
    # delivery time. The API merges every live worker's matrix into
    # ``/api/config["conversionMatrix"]`` for the SPA's /convert page.
    if not base_conversions_enabled:
        # Scoped pool: advertise no base conversions at all (utilities below still register).
        conversions: list[dict] = []
    else:
        full_matrix = ConverterRegistry.matrix()
        if ext_allow_set is not None:
            conversions = [m for m in full_matrix if m["from"] in ext_allow_set]
        else:
            conversions = full_matrix
    # Truthful capability advertisement: restrict the STEP→GLB engine enum to the engines THIS pool
    # can actually run (a slim/adacpp-less pod won't advertise adacpp-native, etc.). The API unions
    # these across pools for the list and routes engine-pinned jobs to a pool that advertises them.
    conversions = _gate_advertised_engines(conversions)

    # Utilities this worker advertises (every ``@utility`` registration adapy +
    # any preloaded plug-in produced). Importing the bundled utilities package
    # registers the built-ins (diff, ...); ADA_WORKER_PRELOAD can add more.
    # Published alongside conversions so the API can merge them into
    # ``/api/config`` for the SPA's Utilities panel.
    try:
        import ada.comms.rest.utilities  # noqa: F401  (registration side-effect)
    except Exception:
        logger.exception("worker: failed to import bundled utilities (non-fatal)")
    from ..utility import UtilityRegistry

    utilities = UtilityRegistry.specs()

    return BaseAdvertisement(
        source_exts=source_exts,
        source_ext_set=source_ext_set,
        ext_allow_set=ext_allow_set,
        conversions=conversions,
        utilities=utilities,
    )


async def build_registration(queue: JobQueue) -> Registration:
    """Evaluate what this worker advertises and serves. Run once at startup, after
    ``ADA_WORKER_PRELOAD`` / plugin discovery populated the registries."""
    image_tag = os.environ.get("ADA_IMAGE_TAG", "").strip()
    # Stash on the module-level slot so ``_audit_done`` can stamp it
    # onto every audit_log row without threading through callers.
    state._WORKER_IMAGE_TAG = image_tag or None
    worker_id = _worker_id()
    capabilities = _declared_capabilities()
    advert = base_advertisement()
    source_exts, source_ext_set, ext_allow_set = advert.source_exts, advert.source_ext_set, advert.ext_allow_set
    conversions, utilities = advert.conversions, advert.utilities
    started_at = time.time()

    if image_tag:
        try:
            await queue.set_meta("worker_image_tag", image_tag)
            logger.info("worker: published image tag %s", image_tag)
        except Exception:
            logger.exception("worker: failed to publish image tag (non-fatal)")

    # Catalogs this worker can compile / place / build, advertised (with full
    # catalog-shaped specs) so the viewer's cellbuilder dropdowns union the
    # code-defined defaults with the per-scope DB catalog and with anything a
    # capability worker's ADA_WORKER_PRELOAD registered (register_procedural_*),
    # show each entry's origin, and "sync" a code type into the DB catalog. The
    # API merges them per catalog via ``ada.comms.rest.catalog.merge_catalog_specs``.
    procedural_equipment_types = _advertised_specs(
        "procedural equipment types", "ada.topo_model.equipment", "list_equipment_types"
    )
    procedural_equipment_specs = _advertised_specs(
        "procedural equipment types", "ada.topo_model.equipment", "equipment_archetype_specs"
    )
    procedural_system_types = _advertised_specs("procedural system types", "ada.api.systems", "list_system_types")
    procedural_system_specs = _advertised_specs("procedural system types", "ada.api.systems", "system_type_specs")
    procedural_design_rulesets = _advertised_specs(
        "procedural design rulesets", "ada.topo_model", "design_ruleset_specs"
    )
    # Cell/opening types for the + Cell / + Opening pickers.
    procedural_cell_specs = _advertised_specs(
        "procedural cell/opening types", "ada.topo_model", "procedural_cell_type_specs"
    )
    procedural_opening_specs = _advertised_specs(
        "procedural cell/opening types", "ada.topo_model", "procedural_opening_type_specs"
    )
    # Structural blueprints, advertised PER ENGINE (each spec carries its ``engine``).
    procedural_blueprints = _advertised_specs("procedural blueprints", "ada.topo_model", "procedural_blueprint_specs")
    # Start-from templates for the viewer's "New model from template" dropdown. The heartbeat
    # carries each one's doc_ref, not its (possibly large) doc -- see _template_heartbeat_specs.
    procedural_templates_full = _advertised_specs("procedural templates", "ada.topo_model", "procedural_template_specs")
    procedural_templates = await _template_heartbeat_specs(queue, procedural_templates_full)
    # Per-engine capability flags (e.g. ``supports_grouping``) gating engine-specific UI.
    procedural_engines = _advertised_specs(
        "procedural engine capabilities", "ada.topo_model", "procedural_engine_specs"
    )
    # Detailing engines (a fabrication-detail stage after the structural build).
    procedural_detailing_engines = _advertised_specs("detailing engines", "ada.topo_model", "detailing_engine_specs")
    # Backend plugin specs (the viewer plugin system) for ``/api/plugins``: NOT read here. They are
    # re-read on every heartbeat (see `_publish_registration`), because a plugin may re-register its
    # spec mid-life -- a provider whose collections it rediscovers -- and a list frozen at boot would
    # keep advertising the old one until a restart.

    # --- capability qualification ------------------------------------------
    #
    # Advertise a capability only if this environment can be shown to satisfy
    # the requirements declared for it, instead of defending a correctness
    # property with an env var somebody has to remember. See
    # deploy/worker-trust.md §4.
    #
    # EVALUATED ONCE, HERE, and used for BOTH what is advertised and what is
    # subscribed to. Those two must not be able to disagree: an unfit worker
    # that still held a consumer would keep winning jobs with the evidence
    # removed, which is worse than not gating at all.
    #
    # Once at startup, deliberately: a requirement change takes effect when the
    # worker restarts. Re-deciding subscriptions mid-life would mean tearing
    # down consumers under load, and "take this pool out of service NOW" is a
    # different job with a different tool. This gate is for correctness drift,
    # which is a deploy-time property.
    import json as _json

    worker_packages = _capture_worker_packages()
    try:
        _raw_reqs = await queue.get_meta(CAPABILITY_REQUIREMENTS_KEY)
        requirements = _json.loads(_raw_reqs) if _raw_reqs else {}
    except Exception:
        # Being unable to READ the requirements is our plumbing failing, not
        # evidence of unfitness, so it must not take a fleet offline. Fail
        # open — loudly.
        logger.exception("worker: could not read capability requirements; advertising unqualified")
        requirements = {}

    _verdict = evaluate(capabilities, requirements, worker_packages)
    for _w in _verdict.withheld:
        # WARNING: a capability this worker was configured for is not being
        # served. Silence here is the support ticket this design exists to
        # prevent.
        logger.warning("worker: withholding capability %s — %s", _w["capability"], _w["reason"])
    # Copied, because it is EXTENDED in place by `_add_capabilities` below and `_publish_registration`
    # must see the extension: both close over this one list.
    capabilities = list(_verdict.kept)
    withheld = list(_verdict.withheld)

    # A plugin's pool with no plugin registered here to run its jobs: subscribed, this worker
    # would fetch that plugin's jobs (from a pool other workers serve properly) and fail them.
    # Dropped from what is advertised AND subscribed, and reported as withheld so the API shows
    # the reason. ERROR, not WARNING: the image or the preload is wrong, and nothing heals it.
    _unserved = unregistered_plugin_capabilities(capabilities, await _fleet_plugin_pools(queue))
    for _u in _unserved:
        logger.error(
            "worker: advertised capability %s has no registered plugin handler (%s); not serving it",
            _u["capability"],
            _u["reason"],
        )
    if _unserved:
        _drop = {capability_token(u["capability"]) for u in _unserved}
        capabilities = [c for c in capabilities if capability_token(c) not in _drop]
        withheld.extend(_unserved)

    # Only the packages some requirement actually names. The full manifest is
    # ~24 kB (197 entries, mostly repeated channel URLs) and this row is
    # rewritten on every heartbeat — a recurring cost with no reader. What the
    # row needs to carry is enough for an operator, and the admin panel, to
    # corroborate a withheld reason.
    _named = {
        str(n).lower()
        for e in (requirements or {}).values()
        if isinstance(e, dict)
        for n in list((e.get("requires") or {})) + list((e.get("build_match") or {}))
    }
    reported_packages = [p for p in worker_packages if str(p.get("name") or "").lower() in _named]

    # Connection specs (Decision 10 item 4): a third self-describing advertisement beside
    # `plugin_specs` and the detailing engines above, so a `clash_detail` job's capability
    # routing and the Clashes panel's "which generators exist" listing both come from the same
    # live union — no hardcoded joint-type provider anywhere in core.
    connection_specs = _connection_specs_for_heartbeat(capabilities)
    # Clash passes: which SEARCHES this worker can run, beside which generators it can detail
    # with. Same union, same attribution-by-capability, so the panel can offer a contributed pass
    # as a checkbox BEFORE the first run that uses it.
    clash_passes = _clash_passes_for_heartbeat(capabilities)
    # Clash checkers: the ENGINES a check can be routed to, each owning some of the passes above.
    clash_checkers = _clash_checkers_for_heartbeat(capabilities)

    # How often `_publish_registration` re-affirms the template docs (re-runs
    # _template_heartbeat_specs, which re-hashes and re-PUTs each one) rather than reusing the
    # list `build_registration` already stored them under. Neither KV bucket carries a
    # TTL/max_age (see JobQueue.connect), so a doc stored once stays readable for the
    # bucket's life with nothing to race -- this is not what keeps it there. It only guards
    # the rarer case of a doc going missing from UNDER a live advertisement (the registry
    # bucket recreated, a key removed by hand): a slow cadence catches that within an hour
    # without re-hashing a few dozen sizeable docs on every 15s tick, which is the per-heartbeat
    # cost this whole change exists to avoid.
    _TEMPLATE_DOC_REFRESH_EVERY_TICKS = max(1, round(3600.0 / BUS_HEARTBEAT_SECONDS))
    _template_heartbeat_tick = 0

    async def _publish_registration() -> bool:
        """Publish the registration; return whether it reached the bus.

        Still non-fatal on its own — one failed heartbeat is a blip, and the
        registry row it writes is decorative. The return value is what lets the
        caller tell a blip from a connection that is never coming back; see
        BUS_HEARTBEAT_FAILURE_LIMIT.
        """
        nonlocal procedural_templates, _template_heartbeat_tick
        _template_heartbeat_tick += 1
        if _template_heartbeat_tick % _TEMPLATE_DOC_REFRESH_EVERY_TICKS == 0:
            procedural_templates = await _template_heartbeat_specs(queue, procedural_templates_full)
        try:
            await queue.register_worker(
                worker_id,
                {
                    "image_tag": image_tag or None,
                    "capabilities": capabilities,
                    # What this worker declined to serve, and why. Read by the
                    # API so a withheld capability surfaces as unavailable WITH
                    # A REASON rather than simply absent — those two are
                    # indistinguishable to every consumer otherwise.
                    "withheld": withheld,
                    "packages": reported_packages,
                    "source_exts": source_exts,
                    "conversions": conversions,
                    "utilities": utilities,
                    "procedural_equipment_types": procedural_equipment_types,
                    "procedural_equipment_specs": procedural_equipment_specs,
                    "procedural_system_types": procedural_system_types,
                    "procedural_system_specs": procedural_system_specs,
                    "procedural_design_rulesets": procedural_design_rulesets,
                    "procedural_cell_specs": procedural_cell_specs,
                    "procedural_opening_specs": procedural_opening_specs,
                    "procedural_blueprint_specs": procedural_blueprints,
                    "procedural_template_specs": procedural_templates,
                    "procedural_engine_specs": procedural_engines,
                    "procedural_detailing_engine_specs": procedural_detailing_engines,
                    "plugin_specs": locally_registered_specs(),
                    "connection_specs": connection_specs,
                    "clash_passes": clash_passes,
                    "clash_checkers": clash_checkers,
                    "asset_concept_readers": _asset_concept_readers_for_heartbeat(capabilities),
                    "asset_download_formats": _asset_download_formats_for_heartbeat(capabilities),
                    "simulation_providers": _simulation_providers_for_heartbeat(capabilities),
                    "started_at": started_at,
                    "last_heartbeat": time.time(),
                },
            )
        except MaxPayloadError:
            # Already logged -- with the oversized row's actual byte count -- inside
            # JobQueue.register_worker; logging it again here would just repeat the number.
            return False
        except Exception:
            logger.exception("worker: register_worker failed (non-fatal)")
            return False
        return True

    def _add_capabilities(requested: list[str]) -> list[str]:
        """Qualify capabilities a plugin asked for after boot; add and return the kept ones.

        The SAME verdict the boot capabilities got -- the requirements and package manifest read
        above -- so a pool reached this way is held to the evidence a declared one is. The
        "once at startup" reasoning above is about TAKING pools away under load; adding one is a
        new consumer beside the others and tears nothing down.
        """
        if not requested:
            return []
        verdict = evaluate(requested, requirements, worker_packages)
        for w in verdict.withheld:
            logger.warning("worker: withholding requested capability %s — %s", w["capability"], w["reason"])
        withheld.extend(verdict.withheld)
        capabilities.extend(verdict.kept)
        return list(verdict.kept)

    return Registration(
        worker_id=worker_id,
        image_tag=image_tag,
        capabilities=capabilities,
        withheld=withheld,
        source_exts=source_exts,
        source_ext_set=source_ext_set,
        ext_allow_set=ext_allow_set,
        conversions=conversions,
        publish=_publish_registration,
        add_capabilities=_add_capabilities,
    )
