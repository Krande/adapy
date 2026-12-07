"""The local bridge: ADA Studio in the browser triggers allowlisted actions on the user's own computer.

``ada client start --studio URL`` (:mod:`.client`) holds an outbound websocket to the studio's
``/api/local-bridge/ws``; the studio side is ``ada.comms.rest.local_bridge``. Actions come from
installed packages through the ``ada.local_actions`` entry-point group (:mod:`.actions`).

Writing an action::

    # pyproject.toml
    [project.entry-points."ada.local_actions"]
    "mypkg.do_thing" = "mypkg.bridge:DO_THING"

    # mypkg/bridge.py
    from ada.comms.local_bridge import ActionContext, LocalAction

    def _run(params: dict, ctx: ActionContext) -> dict:
        ctx.progress("working", fraction=0.5)
        data = ctx.studio_get(f"/api/dev/partition-feed/runs/{params['run_id']}/report.json")
        return {"output_path": "...", "message": "done"}

    DO_THING = LocalAction(
        name="mypkg.do_thing", title="Do the thing", description="...",
        params_schema={"type": "object", "properties": {"run_id": {"type": "string"}}, "required": ["run_id"]},
        run=_run,
    )

``run`` is called in a worker thread after the params passed the schema (:mod:`.schema`) and the
user approved the request in the terminal; ``params["studio_url"]``, when the schema has it, is
always the connected studio's URL. Return a JSON-able dict (``output_path`` and ``message`` are
shown by the viewer); raise :class:`ActionError` for a clean failure; call
``ctx.check_cancelled()`` in long work.
"""

from .actions import (
    ENTRY_POINT_GROUP,
    ActionCancelled,
    ActionContext,
    ActionError,
    LocalAction,
    discover_actions,
    prepare_params,
    run_action_locally,
)
from .schema import SchemaError, validate

__all__ = [
    "ENTRY_POINT_GROUP",
    "ActionCancelled",
    "ActionContext",
    "ActionError",
    "LocalAction",
    "SchemaError",
    "discover_actions",
    "prepare_params",
    "run_action_locally",
    "validate",
]
