"""The JSON-schema subset a local action declares for its params, and the validator for it.

Small on purpose (no ``jsonschema`` dependency): the bridge on the user's machine and the studio
validate with the same code, so a request the viewer may send is exactly one the bridge accepts.

Supported keywords: ``type`` (a name or a list of names), ``properties``, ``required``,
``additionalProperties`` (bool), ``enum``, ``const``, ``default`` (filled in for a missing
property before ``required`` is checked, so a required property with a default may be left out), ``minLength``, ``maxLength``, ``pattern``, ``minimum``, ``maximum``, ``items``,
``minItems``, ``maxItems``. Others (``title``, ``description``, ``format``, ...) are ignored.
"""

from __future__ import annotations

import copy
import re
from typing import Any

__all__ = ["SchemaError", "validate"]

_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list, tuple),
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (type(None),),
}


class SchemaError(ValueError):
    """The params do not match the action's schema; ``errors`` lists ``"path: what"`` lines."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def _is_type(value: Any, name: str) -> bool:
    if name in ("integer", "number") and isinstance(value, bool):
        return False
    if name == "integer" and isinstance(value, float):
        return value.is_integer()
    return isinstance(value, _TYPES.get(name, ()))


def _check(value: Any, schema: dict, path: str, errors: list[str]) -> Any:
    if not isinstance(schema, dict):
        return value
    want = schema.get("type")
    if want is not None:
        names = [want] if isinstance(want, str) else list(want)
        if not any(_is_type(value, n) for n in names):
            errors.append(f"{path}: expected {' or '.join(names)}")
            return value
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: must be one of {', '.join(repr(v) for v in schema['enum'])}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']}")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            errors.append(f"{path}: does not match {schema['pattern']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: less than {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: more than {schema['maximum']}")
    if isinstance(value, (list, tuple)):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        if isinstance(schema.get("items"), dict):
            value = [_check(v, schema["items"], f"{path}[{i}]", errors) for i, v in enumerate(value)]
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        out = dict(value)
        for key, sub in props.items():
            if key not in out and isinstance(sub, dict) and "default" in sub:
                out[key] = copy.deepcopy(sub["default"])
        for key in schema.get("required") or []:
            if key not in out:
                errors.append(f"{path}.{key}: required")
        if schema.get("additionalProperties") is False:
            for key in out:
                if key not in props:
                    errors.append(f"{path}.{key}: not allowed")
        for key, sub in props.items():
            if key in out:
                out[key] = _check(out[key], sub, f"{path}.{key}", errors)
        value = out
    return value


def validate(params: Any, schema: dict) -> dict:
    """``params`` checked against ``schema``, with defaults filled in; :class:`SchemaError` otherwise."""
    errors: list[str] = []
    if not isinstance(params, dict):
        raise SchemaError(["params: expected object"])
    out = _check(params, schema or {"type": "object"}, "params", errors)
    if errors:
        raise SchemaError(errors)
    return out
