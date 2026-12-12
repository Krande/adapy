"""The local bridge's allowlist: actions from the ``ada.local_actions`` entry points, their params
checked against the schema subset, and one run outside any studio."""

from __future__ import annotations

import pytest

from ada.comms.local_bridge import ActionError, LocalAction, SchemaError
from ada.comms.local_bridge import actions as actions_mod
from ada.comms.local_bridge import (
    discover_actions,
    prepare_params,
    run_action_locally,
    validate,
)

CAE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["studio_url", "run_id", "mode"],
    "properties": {
        "studio_url": {"type": "string", "minLength": 1},
        "run_id": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]*$"},
        "mode": {"type": "string", "enum": ["input_only", "with_partitions"], "default": "with_partitions"},
        "output_dir": {"type": "string", "maxLength": 1024},
    },
}


def _mock_run(params, ctx):
    ctx.progress("downloading", fraction=0.25, files=2)
    ctx.progress("writing")
    return {"output_path": f"{params.get('output_dir', '/tmp')}/{params['run_id']}.cae", "mode": params["mode"]}


MOCK = LocalAction(
    name="test.cae.open_partition", title="Open (mock)", description="", params_schema=CAE_SCHEMA, run=_mock_run
)


class _EP:
    def __init__(self, name, obj):
        self.name, self._obj = name, obj

    def load(self):
        if isinstance(self._obj, Exception):
            raise self._obj
        return self._obj


def test_schema_validates_and_fills_defaults():
    out = validate({"studio_url": "x", "run_id": "r1"} | {"mode": "input_only"}, CAE_SCHEMA)
    assert out["mode"] == "input_only"
    out = validate({"studio_url": "x", "run_id": "r1"}, {**CAE_SCHEMA, "required": ["studio_url", "run_id"]})
    assert out["mode"] == "with_partitions"


@pytest.mark.parametrize(
    "params, fragment",
    [
        ({"studio_url": "x", "mode": "input_only"}, "run_id: required"),
        ({"studio_url": "x", "run_id": "r1", "mode": "everything"}, "must be one of"),
        ({"studio_url": "x", "run_id": "../etc", "mode": "input_only"}, "does not match"),
        ({"studio_url": "x", "run_id": "r1", "mode": "input_only", "cmd": "rm -rf"}, "cmd: not allowed"),
        ({"studio_url": "x", "run_id": 5, "mode": "input_only"}, "expected string"),
    ],
)
def test_schema_refuses(params, fragment):
    with pytest.raises(SchemaError) as e:
        validate(params, CAE_SCHEMA)
    assert fragment in str(e.value)


def test_schema_types():
    assert (
        validate(
            {"n": 3, "f": 1.5, "b": True, "xs": [1, 2]},
            {
                "type": "object",
                "properties": {
                    "n": {"type": "integer", "minimum": 0},
                    "f": {"type": "number", "maximum": 2},
                    "b": {"type": "boolean"},
                    "xs": {"type": "array", "items": {"type": "integer"}, "maxItems": 3},
                },
            },
        )["n"]
        == 3
    )
    with pytest.raises(SchemaError):
        validate({"n": True}, {"type": "object", "properties": {"n": {"type": "integer"}}})
    with pytest.raises(SchemaError):
        validate([], CAE_SCHEMA)


def test_prepare_params_forces_the_connected_studio():
    out = prepare_params(
        MOCK, {"studio_url": "https://evil.example", "run_id": "r1", "mode": "input_only"}, "http://studio"
    )
    assert out["studio_url"] == "http://studio"


def test_discover_loads_actions_mappings_and_factories_and_skips_broken(monkeypatch):
    mapping = {"name": "test.b", "run": lambda p, c: None}
    eps = [
        _EP("test.cae.open_partition", MOCK),
        _EP("test.b", mapping),
        _EP("test.c", lambda: {"name": "test.c", "run": lambda p, c: None}),
        _EP("test.broken", ImportError("no such module")),
        _EP("test.misnamed", MOCK),
        _EP("BadName", {"name": "BadName", "run": print}),
    ]
    monkeypatch.setattr(actions_mod, "entry_points", lambda group: eps if group == "ada.local_actions" else [])
    warnings: list[str] = []
    found = discover_actions(warnings.append)
    assert sorted(found) == ["ada.fea.solve", "test.b", "test.c", "test.cae.open_partition"]
    assert found["test.b"].params_schema == {"type": "object"}
    assert len(warnings) == 3 and any("no such module" in w for w in warnings)
    assert found["test.cae.open_partition"].public()["params_schema"] == CAE_SCHEMA


def test_run_action_locally(capsys):
    out = run_action_locally(
        "test.cae.open_partition",
        {"run_id": "r1", "mode": "input_only", "output_dir": "/x"},
        studio_url="http://studio/",
        actions={MOCK.name: MOCK},
    )
    assert out == {"output_path": "/x/r1.cae", "mode": "input_only"}
    assert "downloading" in capsys.readouterr().out
    with pytest.raises(ActionError):
        run_action_locally("nope.x", {}, studio_url="http://s", actions={})
