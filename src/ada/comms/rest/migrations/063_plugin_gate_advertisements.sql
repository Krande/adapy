-- 063_plugin_gate_advertisements.sql -- the plugin-access gates workers have advertised, remembered.
--
-- A simulation provider (or a backend plugin) says which scope-gated plugin it belongs to on the
-- spec its worker advertises (`access_gate`). The API only sees that while such a worker is online,
-- and an API without the plugin's code declares nothing itself. This table keeps what was seen, so
-- the gate keeps applying -- to a stored run that names only its provider id, and in the list under
-- Admin > Plugins -- while no worker of it is online (``ada.comms.rest.plugin_access``).
--
-- One row per (kind, ident):
--   kind  'simulation_providers' -- `ident` is a simulation provider id;
--         'plugin_jobs'          -- `ident` is a backend plugin's slug;
--   as the keys of the admin bindings setting (`admin.plugin_access.bindings`).
--
-- Written by the API when a worker advertises a gate, only when it changes (or, to keep
-- `last_seen` honest, at most about once an hour per row and API process). An admin removes a stale
-- row under Admin > Plugins; a worker that still advertises it writes it again.
--
-- Precedence (``plugin_access.gates_for``): the admin bindings and the gates declared in code win;
-- a row here is used only for an id neither of them, nor the spec or run record at hand, names.

CREATE TABLE IF NOT EXISTS plugin_gate_advertisements (
    kind           TEXT NOT NULL,
    ident          TEXT NOT NULL,
    gate           TEXT NOT NULL,
    first_seen     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- The worker that advertised it last, and the pool (capability) it advertised it for.
    advertised_by  TEXT,
    worker_pool    TEXT,
    PRIMARY KEY (kind, ident),
    CONSTRAINT plugin_gate_advertisements_kind CHECK (kind IN ('simulation_providers', 'plugin_jobs')),
    CONSTRAINT plugin_gate_advertisements_ident CHECK (length(ident) BETWEEN 1 AND 255),
    CONSTRAINT plugin_gate_advertisements_gate CHECK (gate ~ '^[a-z0-9][a-z0-9._-]{0,79}$')
);
