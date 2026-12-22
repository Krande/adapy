"""The order in which providers are tried when a collection's published models are opened in one step.

Stored as the public setting ``public.assets.open_order``: a JSON array of provider ids, first
tried first. The viewer loads from the first provider in that order with any geometry in the
collection being opened, and falls back to the next provider of that collection when it has none
there; providers the list leaves out come after the listed ones, by display name. Unset (or an
empty list) means display-name order for every provider.

``public.`` so every viewer may read it; written by an admin only, like every setting. Validated
here, the one place it is written, so a hand-typed value the viewer would drop is refused instead.

Pure, so the route and the tests share it.
"""

from __future__ import annotations

import json

from ada.assets.keys import is_valid_segment

__all__ = ["OPEN_ORDER_SETTING", "MAX_OPEN_ORDER_PROVIDERS", "OpenOrderError", "normalise_open_order"]

#: The public setting holding the provider order.
OPEN_ORDER_SETTING = "public.assets.open_order"

#: More providers than any deployment runs: a bound on what one setting row holds.
MAX_OPEN_ORDER_PROVIDERS = 64


class OpenOrderError(ValueError):
    """A submitted provider order that is not one."""


def normalise_open_order(value: str) -> str:
    """``value`` as it is stored: a JSON array of distinct provider ids, in the given order.

    Empty text (or an empty list) is stored as empty text -- the setting unset. Ids are trimmed; a
    repeat keeps its first place. Anything other than an array of valid provider ids is refused.
    """
    text = (value or "").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise OpenOrderError(f"not JSON: {exc.msg}") from exc
    if not isinstance(parsed, list):
        raise OpenOrderError(f"must be a JSON array of provider ids, not {type(parsed).__name__}")
    out: list[str] = []
    for item in parsed:
        if not isinstance(item, str):
            raise OpenOrderError(f"a provider id must be a string, not {type(item).__name__}")
        pid = item.strip()
        if not is_valid_segment(pid):
            raise OpenOrderError(f"{item!r} is not a provider id")
        if pid not in out:
            out.append(pid)
    if len(out) > MAX_OPEN_ORDER_PROVIDERS:
        raise OpenOrderError(f"at most {MAX_OPEN_ORDER_PROVIDERS} providers (this is {len(out)})")
    return json.dumps(out) if out else ""
