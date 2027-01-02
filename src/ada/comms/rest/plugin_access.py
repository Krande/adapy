"""Scope-gated plugins: a plugin an admin turns on per scope, or per user.

A plugin OPTS IN. Its frontend registration says ``access: "scope"`` (or ``access: {gate: "<id>"}``
when several registrations share one switch), and what it runs on the server says which gate it
belongs to:

* a simulation provider: an ``access_gate`` attribute on the provider object, advertised on its spec
  (``ada.simulation.registry.simulation_provider_specs``);
* a backend plugin: ``access_gate=...`` on ``register_plugin_backend``.

A plugin that declares nothing is never looked up and behaves as before. A gated one is OFF
everywhere until an admin turns it on (``/api/admin/plugin-access``, Admin > Plugins).

The effective rule, for a user working in a scope (:func:`effective_enabled`):

1. the user's own row decides when there is one: on, or an explicit off that wins over an "on" for
   the scope;
2. else the scope's row;
3. else off.

So a plugin is on where it is on for the scope OR for the user, unless that user was explicitly
turned off. It applies to admins too: an admin turns it on for their own scope, or for themselves,
to try it.

Where the gate is enforced on the server: starting a simulation run (``routes/simulations.py`` and
the connections' batch start), and a plugin's job (``routes/plugin_jobs.py``). The refusal is a 403
whose detail is ``{"code": "plugin_access_off", "plugin": <gate>, "scope": <prefix>, "message"}``.
Seeing a gated provider's runs is under the same gate (:class:`RunAccess`): the scope's run list
leaves them out, reading one is the 403, and so is every request that names one of its files or what
was made from one (``routes/run_access.py``). That is decided
from the stored run record and the gates declared in code, so it holds while no worker of the
provider is online -- and so does starting a run being refused (409) for want of one.

A provider declares its gate to the API in code (``ada.simulation.declare_access_gate``, made at
import by the plugin's ``ada.plugins`` entry point), beside what its workers advertise: so the gate
is listed in Admin > Plugins, and can be granted or revoked, while none of its workers is online.

An API that does not import the plugin (a slim image) declares nothing in code. For it, what workers
advertised is REMEMBERED (migration 063, :class:`GateAdvertisementRecorder`): the API writes
``{provider id: gate}`` (and ``{plugin slug: gate}``) to Postgres when a worker advertises it, and
:func:`gates_for` falls back to that once the worker is gone. Precedence, per provider id:

1. the admin bindings setting (:data:`BINDINGS_SETTING`) and
2. the gates declared in code -- both OR-ed with the spec or run record at hand, as before;
3. a remembered advertisement, ONLY when none of the above names a gate for the id.

So an explicit binding (or a declaration) always beats a remembered row, and a stale row can never
add a second gate to a run that carries its own. The remembered rows are read with the switches; a
store that cannot be read refuses (503 ``plugin_access_unavailable``) rather than letting a legacy
run through ungated.

Which server-side thing belongs to which gate is OR-ed across sources, like the plugin-job admin
gate (``routes/plugins.PLUGIN_JOB_ADMIN_SETTING``): the declaration a worker advertises, and an
admin-only setting (:data:`BINDINGS_SETTING`) no worker can influence. A worker on an older build
that advertises nothing therefore cannot open a gate the deployment set. Switches that cannot be
read refuse a gated start (503 ``plugin_access_unavailable``); they never resolve to "allowed".

Without a database there is nowhere to keep the switches and no admin to flip them: the gate is
not enforced there (``enforced: false`` on the read route), as projects and the admin panel are
not offered there either.
"""

from __future__ import annotations

import json
import re
import time
from typing import Callable, Iterable, Mapping

from fastapi import HTTPException

from ada.config import logger

from . import db as db_module
from .scope import Scope

#: A gate id: the plugin id the frontend registers, or the id several registrations share.
GATE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")

#: The refusal's code, in the 403's detail.
ACCESS_OFF_CODE = "plugin_access_off"
#: The code of a 503 when the switches could not be read: never resolved to "allowed".
ACCESS_UNAVAILABLE_CODE = "plugin_access_unavailable"

#: Admin-only setting: what belongs to which gate, beside what workers declare. JSON:
#: ``{"simulation_providers": {"<provider id>": "<gate>"}, "plugin_jobs": {"<plugin id>": "<gate>"}}``.
BINDINGS_SETTING = "admin.plugin_access.bindings"
BINDING_KINDS = ("simulation_providers", "plugin_jobs")


def gate_id(value) -> str | None:
    """``value`` as a gate id, or None when it is not one."""
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    return v if GATE_ID_PATTERN.match(v) else None


def gate_of_spec(spec: Mapping | None) -> str | None:
    """The gate a provider or plugin spec declares (``access_gate``), or None."""
    return gate_id((spec or {}).get("access_gate"))


class BindingsError(ValueError):
    """The bindings setting is not what it must be."""


def parse_bindings(raw: str | None) -> dict[str, dict[str, str]]:
    """The bindings setting as ``{kind: {id: gate}}``. Empty for an unset or blank value; raises
    :class:`BindingsError` for anything else that is not the documented shape."""
    out: dict[str, dict[str, str]] = {k: {} for k in BINDING_KINDS}
    if raw is None or not raw.strip():
        return out
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise BindingsError(f"not JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise BindingsError("must be a JSON object")
    for kind, mapping in parsed.items():
        if kind not in BINDING_KINDS:
            raise BindingsError(f"unknown key {kind!r} (known: {', '.join(BINDING_KINDS)})")
        if not isinstance(mapping, dict):
            raise BindingsError(f"{kind!r} must map ids to gate ids")
        for ident, gate in mapping.items():
            g = gate_id(gate)
            if not isinstance(ident, str) or not ident.strip() or g is None:
                raise BindingsError(f"{kind}: {ident!r} -> {gate!r} is not an id and a gate id")
            out[kind][ident.strip()] = g
    return out


def normalise_bindings(raw: str) -> str:
    """The setting as it is stored: checked, and written back canonically."""
    parsed = parse_bindings(raw)
    return json.dumps({k: v for k, v in parsed.items() if v}, sort_keys=True)


async def read_bindings(pool) -> dict[str, dict[str, str]]:
    """The bindings this deployment set; none when they could not be read or parsed.

    Unreadable bindings leave the declarations alone in force (logged), rather than refusing every
    simulation and plugin job of the deployment: the bindings only ever ADD a gate, the value is
    checked when it is written (``routes/admin_settings.py``), and a database that cannot be read
    refuses the gated starts anyway, when their switches are read (:func:`rows_for`, 503)."""
    empty = {k: {} for k in BINDING_KINDS}
    if pool is None:
        return empty
    try:
        return parse_bindings(await db_module.get_setting(pool, BINDINGS_SETTING))
    except Exception:
        logger.exception("plugin access: could not read %s; only what is declared is gated", BINDINGS_SETTING)
        return empty


def gates_for(
    spec: Mapping | None,
    ident: str,
    kind: str,
    bindings: Mapping[str, Mapping[str, str]],
    advertised: Mapping[str, Mapping[str, str]] | None = None,
) -> set[str]:
    """Every gate a simulation provider (``kind`` ``simulation_providers``) or a plugin job
    (``plugin_jobs``) belongs to, by any source. Usually one; several when the sources disagree, and
    then every one of them must be on.

    ``advertised`` is what workers advertised before (:func:`read_advertised_gates`): the LAST
    resort, used only when neither the spec, the bindings nor a declaration in code names a gate
    (see the module for why)."""
    out = set()
    declared = gate_of_spec(spec)
    if declared:
        out.add(declared)
    bound = (bindings.get(kind) or {}).get(ident)
    if bound:
        out.add(bound)
    if kind == "simulation_providers":
        # Declared in code where the API imports the plugin: holds with no worker online, and for a
        # run stored before its provider declared a gate.
        in_code = gate_id(declared_provider_gates().get(ident))
        if in_code:
            out.add(in_code)
    if not out and advertised:
        remembered = gate_id((advertised.get(kind) or {}).get(ident))
        if remembered:
            out.add(remembered)
    return out


# --- advertised gates, remembered (migration 063) ------------------------------------------------


async def read_advertised_gates(pool) -> dict[str, dict[str, str]]:
    """``{kind: {id: gate}}`` of what workers advertised before; empty without a database. Raises
    when the store cannot be read: the caller refuses (:func:`advertised_gates_or_503`)."""
    out: dict[str, dict[str, str]] = {k: {} for k in BINDING_KINDS}
    if pool is None:
        return out
    for row in await db_module.list_advertised_gates(pool):
        gate = gate_id(row.get("gate"))
        if gate and row.get("kind") in out and row.get("ident"):
            out[row["kind"]][str(row["ident"])] = gate
    return out


async def advertised_gates_or_503(pool) -> dict[str, dict[str, str]]:
    """:func:`read_advertised_gates`, refusing with 503 ``plugin_access_unavailable`` when the store
    cannot be read: a legacy run that only the store gates must not be served ungated meanwhile."""
    try:
        return await read_advertised_gates(pool)
    except Exception as exc:
        logger.exception("plugin access: could not read the advertised gates")
        raise HTTPException(
            status_code=503,
            detail={
                "code": ACCESS_UNAVAILABLE_CODE,
                "message": f"could not read which plugin each simulation provider belongs to: {exc}",
            },
        ) from exc


#: How often an advertisement that has not changed still refreshes its row's ``last_seen``, per API
#: process. A change of gate (or a row this process has not written yet) is written at once.
ADVERTISEMENT_TOUCH_S = 3600.0


def _token(value) -> str | None:
    v = str(value or "").strip().lower()
    return v or None


def advertised_gate_mappings(workers: Iterable[Mapping], *, now: float, stale_after_s: float) -> dict:
    """``{(kind, id): {gate, advertised_by, worker_pool}}`` that the LIVE workers of a registry
    snapshot advertise: each simulation provider spec and each backend plugin spec with an
    ``access_gate``. Workers are visited in worker-id order, so the first one to advertise an id
    names it, whatever order the registry lists them in."""
    out: dict[tuple[str, str], dict] = {}
    for w in sorted(workers, key=lambda w: str(w.get("worker_id") or "")):
        hb = w.get("last_heartbeat")
        if not (isinstance(hb, (int, float)) and (now - float(hb)) <= stale_after_s):
            continue
        worker_id = _token(w.get("worker_id"))
        for spec in w.get("simulation_providers") or []:
            if not isinstance(spec, Mapping) or not isinstance(spec.get("id"), str) or not spec["id"]:
                continue
            gate = gate_of_spec(spec)
            if gate:
                out.setdefault(
                    ("simulation_providers", spec["id"]),
                    {"gate": gate, "advertised_by": worker_id, "worker_pool": _token(spec.get("capability"))},
                )
        for spec in w.get("plugin_specs") or []:
            if not isinstance(spec, Mapping) or not isinstance(spec.get("slug"), str) or not spec["slug"]:
                continue
            gate = gate_of_spec(spec)
            if gate:
                out.setdefault(
                    ("plugin_jobs", spec["slug"]),
                    {"gate": gate, "advertised_by": worker_id, "worker_pool": _token(spec.get("worker_capability"))},
                )
    return out


class GateAdvertisementRecorder:
    """Writes what the workers advertise (:func:`advertised_gate_mappings`) to the store, cheaply:
    an id is written when this process has not written it yet or its gate changed, and otherwise at
    most once per :data:`ADVERTISEMENT_TOUCH_S` (to move ``last_seen``). The write is an upsert, so
    several API replicas writing the same row are harmless."""

    def __init__(self, touch_after_s: float = ADVERTISEMENT_TOUCH_S, clock: Callable[[], float] = time.monotonic):
        self._touch_after_s = touch_after_s
        self._clock = clock
        self._written: dict[tuple[str, str], tuple[str, float]] = {}

    def forget(self, kind: str, ident: str) -> None:
        """Drop what this process last wrote for (kind, ident): the next advertisement writes again."""
        self._written.pop((kind, ident), None)

    def clear(self) -> None:
        self._written.clear()

    async def record(self, pool, workers: Iterable[Mapping], *, now: float, stale_after_s: float) -> int:
        """Write what changed; how many rows were written. One failed write is logged and retried on
        the next call, not remembered as written."""
        if pool is None:
            return 0
        written = 0
        for (kind, ident), ad in advertised_gate_mappings(workers, now=now, stale_after_s=stale_after_s).items():
            at = self._clock()
            prev = self._written.get((kind, ident))
            if prev is not None and prev[0] == ad["gate"] and at - prev[1] < self._touch_after_s:
                continue
            try:
                await db_module.upsert_advertised_gate(pool, kind=kind, ident=ident, **ad)
            except Exception:
                logger.exception("plugin access: could not remember that %s %r is gated by %r", kind, ident, ad["gate"])
                continue
            if prev is None or prev[0] != ad["gate"]:
                logger.info("plugin access: remembered %s %r -> gate %r", kind, ident, ad["gate"])
            self._written[(kind, ident)] = (ad["gate"], at)
            written += 1
        return written


#: The API process's recorder, fed by the worker-registry refresh (``background_tasks``).
RECORDER = GateAdvertisementRecorder()


def declared_provider_gates() -> dict[str, str]:
    """``{provider id: gate}`` that installed plugins declared in this process
    (``ada.simulation.declare_access_gate``), worker or not. Empty where the seam cannot be read."""
    try:
        from ada.simulation.registry import declared_access_gates
    except Exception:  # noqa: BLE001 - a slim API without the simulation seam declares nothing
        return {}
    try:
        return declared_access_gates()
    except Exception:  # noqa: BLE001
        logger.exception("plugin access: could not read the declared simulation provider gates")
        return {}


def effective_enabled(rows: Iterable[Mapping], gate: str, scope: str, user_sub: str | None) -> bool:
    """Whether ``gate`` is on for ``user_sub`` working in ``scope`` (a storage prefix), by the rows of
    ``plugin_access``: the user's own row decides when there is one, else the scope's, else off."""
    user_row = scope_row = None
    for r in rows:
        if r.get("plugin_id") != gate:
            continue
        if r.get("principal_kind") == "user" and user_sub and r.get("principal") == user_sub:
            user_row = r
        elif r.get("principal_kind") == "scope" and r.get("principal") == scope:
            scope_row = r
    if user_row is not None:
        return bool(user_row.get("enabled"))
    return bool(scope_row is not None and scope_row.get("enabled"))


def access_view(rows: Iterable[Mapping], scope: str, user_sub: str | None) -> dict[str, dict]:
    """``{gate: {enabled, via}}`` for every gate a row bears on: ``via`` is ``user`` when the user's
    own row decided, ``scope`` when the scope's did, null when nothing turned it on."""
    rows = list(rows)
    out: dict[str, dict] = {}
    for gate in sorted({str(r.get("plugin_id")) for r in rows}):
        mine = any(
            r.get("plugin_id") == gate and r.get("principal_kind") == "user" and r.get("principal") == user_sub
            for r in rows
        )
        on = effective_enabled(rows, gate, scope, user_sub)
        out[gate] = {"enabled": on, "via": "user" if mine else ("scope" if on else None)}
    return out


async def rows_for(pool, scope: Scope, user_sub: str | None, gates: Iterable[str] | None = None) -> list[dict]:
    """The rows bearing on ``user_sub`` in ``scope``; 503 when they could not be read."""
    try:
        return await db_module.plugin_access_rows_for(
            pool, scope=scope.prefix(), user_sub=user_sub, plugin_ids=list(gates) if gates is not None else None
        )
    except Exception as exc:
        logger.exception("plugin access: could not read the switches")
        raise HTTPException(
            status_code=503,
            detail={
                "code": ACCESS_UNAVAILABLE_CODE,
                "message": f"could not read which plugins are turned on: {exc}",
            },
        ) from exc


async def require_plugin_access(pool, user, scope: Scope, gates: Iterable[str]) -> None:
    """Refuse (403, ``plugin_access_off``) unless every gate in ``gates`` is on for ``user`` in
    ``scope``. Nothing to check for no gates; not enforced without a database (see the module)."""
    gates = sorted(set(gates))
    if not gates or pool is None:
        return
    sub = getattr(user, "sub", None)
    rows = await rows_for(pool, scope, sub, gates)
    for gate in gates:
        if not effective_enabled(rows, gate, scope.prefix(), sub):
            raise HTTPException(status_code=403, detail=access_off_detail(gate, scope))


class RunAccess:
    """Who may SEE a scope's simulation runs: a run of a gated provider is listed, read and replayed
    (its artefacts fetched) only where that gate is on for the caller in the scope, as its start is.

    Decided from the run's stored record (``provider``, which keeps its ``access_gate``), the
    bindings, the gates declared in code and the gates workers advertised before (migration 063) --
    never from the workers online now, so a provider with no worker online keeps its runs viewable
    where it is on, and hidden where it is not. Reads the switches and the remembered gates once
    (:meth:`load`; 503 when either cannot be read); a run of an ungated provider is always allowed."""

    def __init__(self, scope: Scope, user_sub: str | None, bindings, rows: list[dict] | None, advertised=None) -> None:
        self.scope = scope
        self.user_sub = user_sub
        self._bindings = bindings
        self._advertised = advertised or {}
        #: None: not enforced (no database).
        self._rows = rows

    @classmethod
    async def load(cls, pool, user, scope: Scope) -> "RunAccess":
        sub = getattr(user, "sub", None)
        if pool is None:
            return cls(scope, sub, {k: {} for k in BINDING_KINDS}, None)
        bindings = await read_bindings(pool)
        advertised = await advertised_gates_or_503(pool)
        return cls(scope, sub, bindings, await rows_for(pool, scope, sub), advertised)

    def gates(self, record: Mapping) -> set[str]:
        provider = record.get("provider") if isinstance(record.get("provider"), Mapping) else {}
        return gates_for(
            provider, str(provider.get("id") or ""), "simulation_providers", self._bindings, self._advertised
        )

    def closed_gate(self, record: Mapping) -> str | None:
        """The first gate of the run's provider that is off for the caller here; None when it may be seen."""
        if self._rows is None:
            return None
        for gate in sorted(self.gates(record)):
            if not effective_enabled(self._rows, gate, self.scope.prefix(), self.user_sub):
                return gate
        return None

    def allows(self, record: Mapping) -> bool:
        return self.closed_gate(record) is None

    def require(self, record: Mapping) -> None:
        """403 ``plugin_access_off`` for a run the caller may not see."""
        gate = self.closed_gate(record)
        if gate is not None:
            raise HTTPException(status_code=403, detail=access_off_detail(gate, self.scope))


def access_off_detail(gate: str, scope: Scope) -> dict:
    return {
        "code": ACCESS_OFF_CODE,
        "plugin": gate,
        "scope": scope.prefix(),
        "message": (
            f"the plugin {gate!r} is not turned on for this scope or for you; "
            "an administrator turns it on under Admin > Plugins"
        ),
    }


async def require_provider_access(pool, user, scope: Scope, provider: Mapping) -> None:
    """:func:`require_plugin_access` for a run on simulation provider ``provider`` (a listing entry)."""
    if pool is None:
        return
    bindings = await read_bindings(pool)
    advertised = await advertised_gates_or_503(pool)
    await require_plugin_access(
        pool,
        user,
        scope,
        gates_for(provider, str(provider.get("id") or ""), "simulation_providers", bindings, advertised),
    )
