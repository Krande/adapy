"""Which models a feedback item is about and how the view looked: what is accepted, what the server
finds out itself, what an admin may open again, and how the models' names are kept out of the issue
tracker.

The browser sends ``models`` (references, never bytes) and ``view``. A report's ``model`` column then
holds ``{"refs": [...], "view": {...}}`` beside what the report carried there before. A reference:

* ``kind``: ``stored`` (a file in a scope), ``local`` (opened from the reporter's own computer) or
  ``other`` (published or generated geometry, which is no stored file);
* ``path``, and for a stored file ``scope`` as its storage prefix (``users/<sub>``, never ``user:me``,
  which would name whoever reads it later) -- only when the reporter may read that scope;
* ``claimed``: what the browser said of the version it opened;
* ``found``: what the server read from storage itself when the report came in;
* ``status``: ``found``, or ``unverified`` -- a claim the server could not confirm, whatever the reason.
"""

from __future__ import annotations

import asyncio
import codecs
import math
import re
import unicodedata
from collections.abc import Callable
from datetime import datetime, timezone
from urllib.parse import unquote_to_bytes

from . import issue_report as ir
from .scope import Scope, can_access

MODELS_MAX = 50
PATH_MAX = 1024
SCOPE_MAX = 200
PLANES_MAX = 32
#: Numbers beyond this are no place in a model.
NUMBER_MAX = 1e12
#: Seconds storage has to answer for all the references of one report.
STAMP_TIMEOUT_S = 10.0

KINDS = ("stored", "local", "other")

#: The keys of a report's ``model`` that only the server writes.
SERVER_KEYS = ("refs", "view")

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

#: The display settings that change how a model looks, by the shape of their value. In step with
#: ``KEPT_OPTIONS`` (optionsStore.ts) and ``AppearanceSettings`` (appearanceStore.ts).
_OPTIONS = {
    "showEdges": bool,
    "hideTessellationEdges": bool,
    "pointSizeAbsolute": bool,
    "pointSize": float,
    "orthographic": bool,
}
_APPEARANCE = {
    "defaultColor": "hex",
    "brightness": float,
    "ambientShare": float,
    "background": "hex",
    "shadeResults": bool,
    "edgeColor": "hex",
    "edgeBrightness": float,
    "toneMapping": ("off", "neutral", "aces"),
    "exposure": float,
    "bloom": bool,
    "bloomStrength": float,
    "environment": bool,
    "environmentIntensity": float,
    "environmentRotation": float,
    "selectionColor": "hex",
    "selectionOutlineColor": "hex",
}


# ── What the browser sends ───────────────────────────────────────────────────────────────────────


def _bad(field: str, why: str) -> ir.ReportRejected:
    return ir.ReportRejected(f"{field}: {why}", fields=[field])


def _line(value, field: str, name: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or _CONTROL.search(value):
        raise _bad(field, f"{name} must be one line of at most {limit} characters")
    return value


def _number(value, field: str, name: str, lo: float = -NUMBER_MAX, hi: float = NUMBER_MAX) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
        raise _bad(field, f"{name} must be a number from {lo:g} to {hi:g}")
    return value


def _flag(value, field: str, name: str) -> bool:
    if not isinstance(value, bool):
        raise _bad(field, f"{name} must be true or false")
    return value


def _object(value, field: str, name: str) -> dict:
    if not isinstance(value, dict):
        raise _bad(field, f"{name} must be an object")
    return value


def _claimed(raw) -> dict:
    """What the browser knows of the version it opened."""
    if raw is None:
        return {}
    raw = _object(raw, "models", "claimed")
    out: dict = {}
    if raw.get("size") is not None:
        out["size"] = int(_number(raw["size"], "models", "size", 0, 2**53))
    for key, limit in (("last_modified", 64), ("e_tag", 200)):
        if raw.get(key) is not None:
            out[key] = _line(raw[key], "models", key, limit)
    return out


def validate_models(raw) -> list[dict]:
    """The references as the browser gave them, checked and bounded; :class:`ir.ReportRejected`
    (field ``models``) for anything else. Unknown fields are dropped."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MODELS_MAX:
        raise _bad("models", f"must be a list of at most {MODELS_MAX}")
    out = []
    for item in raw:
        item = _object(item, "models", "a reference")
        kind = item.get("kind")
        if kind not in KINDS:
            raise _bad("models", "unknown kind")
        ref = {"kind": kind, "path": _line(item.get("path"), "models", "path", PATH_MAX)}
        if kind == "stored":
            ref["scope"] = _line(item.get("scope"), "models", "scope", SCOPE_MAX)
        claimed = _claimed(item.get("claimed"))
        if claimed:
            ref["claimed"] = claimed
        out.append(ref)
    return out


def _vec3(value, name: str) -> list[float]:
    if not isinstance(value, list) or len(value) != 3:
        raise _bad("view", f"{name} must be three numbers")
    return [_number(v, "view", name) for v in value]


def _settings(raw, name: str, shapes: dict) -> dict:
    raw = _object(raw, "view", name)
    out: dict = {}
    for key, shape in shapes.items():
        if key not in raw:
            continue
        value = raw[key]
        if shape is bool:
            out[key] = _flag(value, "view", key)
        elif shape is float:
            out[key] = _number(value, "view", key)
        elif shape == "hex":
            if not isinstance(value, str) or not _HEX.match(value):
                raise _bad("view", f"{key} must be a colour")
            out[key] = value
        else:
            if value not in shape:
                raise _bad("view", f"unknown {key}")
            out[key] = value
    return out


def validate_view(raw) -> dict | None:
    """How the view looked, in the known shape, or None when none was sent; :class:`ir.ReportRejected`
    (field ``view``) for a value that cannot be one. Unknown fields are dropped.

    ``{v: 1, camera?: {position, target, up, translation}, planes?: [{label, normal, constant,
    enabled}], caps?: {visible, own_color, color}, options?, appearance?}``. The camera and the planes
    are in the models' own coordinates; ``translation`` is the offset they were drawn by."""
    if raw is None:
        return None
    raw = _object(raw, "view", "the view")
    if raw.get("v") != 1:
        raise _bad("view", "unknown version")
    out: dict = {"v": 1}
    if raw.get("camera") is not None:
        cam = _object(raw["camera"], "view", "camera")
        camera = {k: _vec3(cam.get(k), k) for k in ("position", "target", "up")}
        if camera["position"] == camera["target"] or not any(camera["up"]):
            raise _bad("view", "the camera looks nowhere")
        moved = cam.get("translation")
        camera["translation"] = None if moved is None else _vec3(moved, "translation")
        out["camera"] = camera
    planes = raw.get("planes") or []
    if not isinstance(planes, list) or len(planes) > PLANES_MAX:
        raise _bad("view", f"at most {PLANES_MAX} section planes")
    out["planes"] = []
    for p in planes:
        p = _object(p, "view", "a section plane")
        normal = _vec3(p.get("normal"), "normal")
        if not math.isclose(math.hypot(*normal), 1.0, abs_tol=1e-3):
            raise _bad("view", "a section plane's normal must have length 1")
        out["planes"].append(
            {
                "label": _line(p.get("label"), "view", "label", 40),
                "normal": normal,
                "constant": _number(p.get("constant"), "view", "constant"),
                "enabled": _flag(p.get("enabled"), "view", "enabled"),
            }
        )
    if raw.get("caps") is not None:
        out["caps"] = _settings(raw["caps"], "caps", {"visible": bool, "own_color": bool, "color": "hex"})
    if raw.get("options") is not None:
        out["options"] = _settings(raw["options"], "options", _OPTIONS)
    if raw.get("appearance") is not None:
        out["appearance"] = _settings(raw["appearance"], "appearance", _APPEARANCE)
    return out


# ── What the server finds out itself ─────────────────────────────────────────────────────────────


def _instant(text) -> float | None:
    try:
        at = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()


def _tag(text) -> str:
    return str(text).removeprefix("W/").strip('"')


def is_other_version(a: dict, b: dict) -> bool:
    """Whether two descriptions of one stored file (size, last_modified, e_tag) are of different
    versions, by what both of them say. A time counts from a second apart: object stores give it to
    the millisecond in a listing and to the second for one object."""
    if a.get("e_tag") and b.get("e_tag"):
        return _tag(a["e_tag"]) != _tag(b["e_tag"])
    if a.get("size") is not None and b.get("size") is not None and a["size"] != b["size"]:
        return True
    ta, tb = _instant(a.get("last_modified")), _instant(b.get("last_modified"))
    return ta is not None and tb is not None and abs(ta - tb) >= 1.0


async def _readable_scope(named: str, user, pool) -> Scope | None:
    """The scope ``named`` means for ``user``, when they may read it."""
    from .routes.deps import parse_scope, resolve_project_scope

    scope = await resolve_project_scope(pool, parse_scope(named, user))
    if not await can_access(user, scope, pool):
        return None
    # Only what can be read back from its stored form.
    return Scope.from_prefix(scope.prefix())


async def _stamp(ref: dict, user, storage, pool) -> dict:
    if ref["kind"] != "stored":
        return ref
    out = {**ref, "status": "unverified", "scope": None, "scope_claimed": ref["scope"]}
    try:
        scope = await _readable_scope(ref["scope"], user, pool)
        if scope is None:
            return out
        out["scope"] = scope.prefix()
        del out["scope_claimed"]
        found = await storage.head(scope, ref["path"])
    except Exception:  # noqa: BLE001 - whatever went wrong, the report is kept with the claim alone
        return out
    if found is None:
        return out
    out["found"] = {**found, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    out["status"] = "found"
    if is_other_version(ref.get("claimed") or {}, found):
        out["changed_since_opened"] = True
    return out


async def stamp_models(refs: list[dict], user, storage, pool) -> list[dict]:
    """``refs`` as they are stored: each stored file's scope resolved for ``user``, and its size, time
    and tag read from storage now. Never raises: what cannot be confirmed is ``unverified``."""

    async def one(ref: dict) -> dict:
        try:
            return await asyncio.wait_for(_stamp(ref, user, storage, pool), STAMP_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - storage or the database did not answer in time
            return {**ref, "status": "unverified", "scope": None, "scope_claimed": ref.get("scope")}

    return list(await asyncio.gather(*(one(r) for r in refs)))


# ── What an admin may open again ─────────────────────────────────────────────────────────────────


def stored_refs(model) -> list[dict]:
    """The references in a report's ``model``; none in a report made before there were any."""
    refs = model.get("refs") if isinstance(model, dict) else None
    return [r for r in refs if isinstance(r, dict) and isinstance(r.get("path"), str)] if isinstance(refs, list) else []


async def _state(index: int, ref: dict, user, storage, pool) -> dict:
    out = {"index": index, "kind": ref.get("kind"), "path": ref["path"]}
    if ref.get("kind") != "stored":
        return {**out, "state": "refused", "reason": "local" if ref.get("kind") == "local" else "not_stored"}
    try:
        scope = Scope.from_prefix(ref["scope"])
    except (KeyError, TypeError, AttributeError, ValueError):
        return {**out, "state": "refused", "reason": "unverified"}
    if not await can_access(user, scope, pool):
        # Before anything is asked of storage: the answer does not say whether the file is there.
        reason = {"user": "personal", "project": "project"}.get(scope.kind, "scope")
        return {**out, "state": "refused", "reason": reason}
    out["scope"] = "user:me" if scope.kind == "user" else scope.wire()
    try:
        now = await storage.head(scope, ref["path"])
    except ValueError:  # not a storage key
        now = None
    except Exception:  # noqa: BLE001 - said for this file, not for the whole report
        return {**out, "state": "refused", "reason": "storage"}
    if now is None:
        return {**out, "state": "gone"}
    found = ref.get("found")
    if not isinstance(found, dict):
        return {**out, "state": "ok", "unverified": True}
    # Compared with what the reporter had open, when the browser knew: it may have changed before the report.
    changed = is_other_version(found, now)
    return {**out, "state": "changed" if changed or ref.get("changed_since_opened") else "ok"}


async def model_states(model, user, storage, pool) -> list[dict]:
    """Per reference, in order, its ``index`` in the report's ``models`` (which a shared copy names as its
    ``model``) and whether ``user`` can open it now: ``state`` ``ok`` | ``changed`` |
    ``gone`` | ``refused`` (with a ``reason``), and ``scope`` as the routes take it -- only when
    ``user`` may read it by the ordinary rule."""
    refs = model.get("refs") if isinstance(model, dict) else None
    places = [(i, r) for i, r in enumerate(refs) if stored_refs({"refs": [r]})] if isinstance(refs, list) else []
    return list(await asyncio.gather(*(_state(i, r, user, storage, pool) for i, r in places)))


# ── Keeping the names out of the issue tracker ───────────────────────────────────────────────────

MODEL_WORD = "[model]"
#: A name without its extension is replaced from this length on: a shorter one is a common word.
STEM_MIN = 5
#: So many names are compared with each other, to look for fewer.
_COMPARED_MAX = 2000
#: An encoded character is at most this long: four bytes of ``%2525xx``.
_ENCODED_MAX = 28
_ENDS_ADDRESS = frozenset(" \t\r\n\f\v'\"<>()[]`|,;")


def _strings(value) -> list[str]:
    return [v for v in value if isinstance(v, str) and v.strip()] if isinstance(value, list) else []


def model_count(model) -> int:
    if not isinstance(model, dict):
        return 0
    return len(stored_refs(model)) or len(_strings(model.get("sources")))


def private_words(model) -> list[str]:
    """What a report's ``model`` says that a tracker must not: the paths, the file names, the names
    without their extension, and the scopes. Longest first."""
    if not isinstance(model, dict):
        return []
    refs = stored_refs(model)
    paths = [r["path"] for r in refs] + _strings(model.get("sources")) + _strings([model.get("source")])
    builder = model.get("builder")
    if isinstance(builder, dict):
        paths += _strings([builder.get("name")])
    words: set[str] = set()
    for path in paths:
        name = re.split(r"[/\\]", path.rstrip("/\\"))[-1]
        words |= {path, name}
        stem = name
        while "." in stem.strip("."):
            stem = stem.rpartition(".")[0]
            if len(stem) >= STEM_MIN:
                words.add(stem)
    for scope in [r.get(k) for r in refs for k in ("scope", "scope_claimed")] + [model.get("scope")]:
        if isinstance(scope, str) and scope not in ("shared", "providers", "user:me"):
            ident = re.split(r"[:/]", scope, maxsplit=1)[-1]
            words |= {scope} | ({ident} if len(ident) >= STEM_MIN else set())
    return sorted((w for w in words if w.strip()), key=len, reverse=True)


def _folded(text: str) -> tuple[str, list[int], list[int]]:
    """``text`` as names are compared -- URL-decoded (also when encoded more than once), in one letter
    case and one Unicode form -- and per character of it where it starts and ends in ``text``."""
    units: list[tuple[str | int, int, int]] = [(c, i, i + 1) for i, c in enumerate(text)]
    for _ in range(3):
        read: list[tuple[str | int, int, int]] = []
        i = 0
        while i < len(units):
            pair = "".join(str(u[0]) for u in units[i + 1 : i + 3]) if units[i][0] == "%" else ""
            if len(pair) == 2 and all(c in "0123456789abcdefABCDEF" for c in pair):
                read.append((int(pair, 16), units[i][1], units[i + 2][2]))
                i += 3
            else:
                read.append(units[i])
                i += 1
        units = _decoded(read)
        if "%" not in (u[0] for u in units):
            break
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for c, start, end in units:
        c = {"\\": "/", "+": " "}.get(c, c)
        for folded in unicodedata.normalize("NFD", unicodedata.normalize("NFD", c).casefold()):
            chars.append(folded)
            starts.append(start)
            ends.append(end)
    return "".join(chars), starts, ends


def _decoded(units: list) -> list:
    """``units`` with each run of bytes read as UTF-8; a byte that is none stays a character of its own."""
    out: list = []
    i = 0
    while i < len(units):
        if not isinstance(units[i][0], int):
            out.append(units[i])
            i += 1
            continue
        for n in (1, 2, 3, 4):
            run = units[i : i + n]
            if len(run) < n or not all(isinstance(u[0], int) for u in run):
                n = 0
                break
            try:
                c = bytes(u[0] for u in run).decode("utf-8")
            except UnicodeDecodeError:
                continue
            out.append((c, run[0][1], run[-1][2]))
            break
        else:
            n = 0
        if not n:
            out.append((chr(units[i][0]), units[i][1], units[i][2]))
        i += n or 1
    return out


def _cut_character(text: str) -> int:
    """Where an URL-encoded character starts that the end of ``text`` cuts off; its length when there is none."""
    for at in range(max(0, len(text) - _ENCODED_MAX), len(text)):
        if text[at] != "%":
            continue
        rest = text[at:].encode("utf-8", "replace")
        for _ in range(3):
            rest = unquote_to_bytes(rest)
            whole = re.sub(rb"%[0-9a-fA-F]?$", b"", rest)
            try:
                if whole != rest or whole[:1] >= b"\x80":
                    if not codecs.getincrementaldecoder("utf-8")().decode(whole):
                        return at
            except UnicodeDecodeError:
                pass
    return len(text)


def _cut_word(text: str, words: list[str]) -> tuple[int, bool] | None:
    """Where in ``text`` the longest beginning of one of ``words`` (folded) starts that ``text`` ends in --
    what a length limit left of a name -- and whether a ``/`` stands before it. None when it ends in none
    of :data:`STEM_MIN` characters."""
    found: list[tuple[int, bool]] = []
    for end in {len(text), _cut_character(text)}:
        folded, starts, _ = _folded(text[:end])
        last = folded[-STEM_MIN:]
        for word in words:
            if last not in word:
                continue
            for n in range(min(len(word), len(folded)), STEM_MIN - 1, -1):
                if folded[-1] == word[n - 1] and folded.endswith(word[:n]):
                    i = len(folded) - n
                    found.append((starts[i], folded[i - 1 : i] == "/"))
                    break
    return min(found, default=None)


def _at_limit(text: str, limit: int) -> bool:
    """Whether ``text`` is what a cut to ``limit`` characters leaves: by the server's count, or by the
    browser's, whose fields count a character outside the basic plane as two."""
    return limit in (len(text), len(text.encode("utf-16-le", "surrogatepass")) // 2)


def hide_models(text: str | None, words: list[str], *, limit: int | None = None) -> str:
    """``text`` with each of ``words`` (:func:`private_words`) replaced by ``[model]``, in any letter
    case and URL-encoded too. A name inside an address or a longer path takes all of that with it.

    ``limit``: the length ``text`` was cut to before. When it is that long, the beginning of a word that it
    ends in is replaced too. A shorter one ends as it was written, maybe in a common word that a path
    starts with."""
    return hider(words)(text, limit)


def hider(words: list[str]) -> Callable[[str | None, int | None], str]:
    """:func:`hide_models` for many texts: what of ``words`` is the same for each is done once."""
    names = list(dict.fromkeys(_folded(w)[0] for w in words))
    # A text that holds none of the shortest holds none of the names.
    shortest: list[str] = []
    for name in sorted(names, key=len):
        if len(names) > _COMPARED_MAX or not any(s in name for s in shortest):
            shortest.append(name)
    joined = "\0".join(names)

    def hide(text: str | None, limit: int | None = None) -> str:
        if not text or not names:
            return text or ""
        may_be_cut = limit is not None and _at_limit(text, limit)
        if text.isascii() and "%" not in text:
            # Folded in one step; most texts name nothing, and do not end in the beginning of a name either.
            plain = text.lower().replace("\\", "/").replace("+", " ")
            end = plain[-STEM_MIN:]
            if not (may_be_cut and end in joined) and not any(name in plain for name in shortest):
                return text
        return _hide(text, names, may_be_cut)

    return hide


def _hide(text: str, names: list[str], may_be_cut: bool) -> str:
    folded, starts, ends = _folded(text)
    spans: list[tuple[int, int]] = []
    for word in names:
        # A very short name without an extension only as a word of its own.
        alone = len(word) < STEM_MIN and "." not in word
        i = folded.find(word)
        while i >= 0:
            j = i + len(word)
            if not (alone and (folded[i - 1 : i].isalnum() or folded[j : j + 1].isalnum())):
                start, end = starts[i], ends[j - 1]
                if folded[i - 1 : i] == "/":
                    while start > 0 and text[start - 1] not in _ENDS_ADDRESS:
                        start -= 1
                    while end < len(text) and text[end] not in _ENDS_ADDRESS:
                        end += 1
                spans.append((start, end))
            i = folded.find(word, j)
    cut = _cut_word(text, names) if may_be_cut else None
    if cut is not None:
        start, in_address = cut
        while in_address and start > 0 and text[start - 1] not in _ENDS_ADDRESS:
            start -= 1
        spans.append((start, len(text)))
    out: list[str] = []
    at = 0
    for start, end in sorted(spans):
        if end <= at:
            continue
        if start >= at:
            out += [text[at:start], MODEL_WORD]
        at = end
    return "".join(out) + text[at:]


__all__ = [
    "KINDS",
    "MODELS_MAX",
    "SERVER_KEYS",
    "hide_models",
    "hider",
    "is_other_version",
    "model_count",
    "model_states",
    "private_words",
    "stamp_models",
    "stored_refs",
    "validate_models",
    "validate_view",
]
