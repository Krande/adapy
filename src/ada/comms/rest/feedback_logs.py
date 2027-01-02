"""A feedback report's console lines and recorded trace, attached to the issue it opened.

Off until an admin switches it on (:data:`ENABLED_SETTING`). A zip is attached to an issue only when all of
this is so:

* the page that sent the report had told its reporter so, and the setting was on when the report came in.
  Both are noted with the report then (``issue_reports.tracker_logs``, which no request can write);
* the setting is on when the issue is posted;
* the tracker can take files (:func:`takes_files`);
* the forge, asked directly before the upload (and before a release is made for it) and never from a cache, says
  that the repository is private. There is no exception for a forge on an internal host, as debug bundles have
  one (:mod:`ada.comms.rest.host_exposure`).

The zip holds ``console.json`` and ``trace.json``, each when there is one, and nothing else. Both were redacted
when the report came in, and are again. What keeps a secret in any common form (:func:`_without_secrets`) is then
taken out, which the texts that stay on the instance are not put through.

Of the models the trace tells of, the zip says how many there are and the kind of each, and no other field
(:func:`_of_models`). The names and scopes of these and of the models the report refers to are replaced by
``[model]`` in every other text, as in the issue's title and notes
(:func:`ada.comms.rest.report_model.hide_models`), and here so are their ids, sizes, dates, checksums and versions.
A number below :data:`_NUMBER_MIN`, such as a revision, is not recognised in a text. The reporter's name and id go
in the same step: a path may hold them, and a scope does. Mail addresses become ``[mail]``, also with an encoded
"@". The trace that is kept on the instance stays whole.

Forgejo attaches it to the issue. GitHub's interface can't, so there it goes on a draft release of its own
(:data:`RELEASE`) and the issue links it: only people with write access to the repository can open it, and the
token needs the right to write contents.

It is attached once the issue is posted and saved as such, so nothing that happens here costs the issue or posts
it again. There is one attempt for each report (:func:`ada.comms.rest.db.claim_report_logs`): an upload whose
answer got lost may have arrived, and a second would attach the zip twice. Only on GitHub is such an upload sent
again, once, as it refuses a second file of the same name and the one that is there is linked then. What became
of it is noted with the report, for the admins.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import zipfile

from ada.config import logger

from . import db as db_module
from . import feedback as fb
from . import issue_report as ir
from . import report_model as rm
from .issue_client import DraftRelease, IssueClientError

#: The admin's switch (Admin > Issues). Off by default.
ENABLED_SETTING = "feedback.attach_logs"

CONSOLE_NAME = "console.json"
#: The largest zip that is sent: the smallest limit a Forgejo or Gitea server had by default for an attachment.
ZIP_MAX_BYTES = 4 * 1024 * 1024
#: How long each step may take, in seconds.
BUILD_TIMEOUT_S = 60.0
ASK_TIMEOUT_S = 20.0
PREPARE_TIMEOUT_S = 45.0
UPLOAD_TIMEOUT_S = 60.0
EDIT_TIMEOUT_S = 30.0

#: Where the zips go on GitHub.
RELEASE = DraftRelease(
    tag="feedback-logs",
    name="Feedback logs",
    body=(
        "Console lines and recorded traces of feedback reports: one zip for each report, linked from its issue, "
        "redacted and without the names of the models the report refers to. Keep this a draft: only people with "
        "write access to the repository can open the files then, and publishing it would show them to everyone who "
        "can read the repository. A release holds 1000 files at most; old ones can be deleted."
    ),
)

#: Why nothing was attached. ``no_answer``: the zip was sent, and may have arrived. ``no_right``: the token may not
#: write contents. ``no_release``: there is no draft release for the zip, and it was not sent.
REASONS = (
    "off",
    "not_told",
    "nothing",
    "no_files",
    "public",
    "unknown",
    "too_large",
    "refused",
    "no_right",
    "no_release",
    "no_answer",
    "error",
)


def takes_files(kind: str | None) -> bool:
    """Whether a tracker of this kind can take the zip."""
    return kind in ("forgejo", "gitea") or on_release(kind)


def on_release(kind: str | None) -> bool:
    """Whether the zip goes on :data:`RELEASE` there, and the issue links it."""
    return kind == "github"


async def switched_on(pool) -> bool:
    return (await db_module.get_setting(pool, ENABLED_SETTING) or "").strip().lower() == "true"


async def admin_state(pool, cfg: dict | None, private: bool | None) -> str:
    """What the setting does now, for the admins: ``off``, or ``attached``, or why nothing is attached
    (``no_target``, ``no_files``, ``public``, ``unknown``)."""
    if not await switched_on(pool):
        return "off"
    if cfg is None:
        return "no_target"
    if not takes_files(cfg["kind"]):
        return "no_files"
    return {True: "attached", False: "public"}.get(private, "unknown")


# ── The zip ──────────────────────────────────────────────────────────────────────────────────────

#: A text of this length may have been cut by one of the limits on the way here, in the middle of a name.
_MAY_BE_CUT = 80
#: Redacting a redacted address again marks it once more.
_MARKED_TWICE = re.compile(r"(?:<redacted>){2,}")
#: The "@" of a mail address, also URL-encoded, more than once too, and what follows it.
_AT = re.compile(r"@|%(?:25){0,4}40")
_MAIL_HOST = re.compile(r"(?:[\w-]{1,63}\.){1,8}[^\W\d_]{2,24}\b")
_BEFORE_AT = re.compile(r"[\w.%+-]")
#: The trace format's own words (``traceBuilder.ts``), kept even when a model is called the same.
_KEYS = frozenset(
    "format started_at duration_ms truncated scene env device events t kind label state position target up count "
    "sources level message text at models path scope builder name".split()
)
_WORDS = {
    "format": frozenset({fb.TRACE_FORMAT}),
    "kind": frozenset("action camera selection model console note stored local other builder".split()),
    "state": frozenset(("done", "undone")),
    "level": frozenset("log info warn error debug unhandled".split()),
}


# ── Models ──
#
# Of a model only its kind may leave, and how many there are. What is not listed in ``_of_models`` is dropped, so a
# field that the trace gets later does not leave by itself. Names, scopes, ids, sizes, dates and versions are
# collected from what is dropped, and hidden wherever else the trace or the console holds them.

#: The fields of a trace that tell of models, wherever they stand.
_MODEL_FIELDS = frozenset(("scene", "models", "sources", "source", "builder", "model"))
_MODEL_KINDS = frozenset(("stored", "local", "other", "builder"))
#: What a model's own fields hold: a name, a scope, or what tells one file or version from another.
_NAMES = re.compile(r"(?:path|name|source|file|title|label|url|href)s?$|^(?:models?|scene|builder)$", re.I)
_SCOPES = re.compile(r"scope", re.I)
_IDENTITY = re.compile(
    r"ids?$|uuid|tag|hash|sha|md5|crc|checksum|digest|version|revision|modified|updated|created|date|size|bytes|key",
    re.I,
)
#: Fields of a model that describe none of this.
_TELLS_NOTHING = frozenset(("kind", "status", "state", "view", "t", "undoable", "redoable"))
#: A smaller number is hidden in the scene alone: it is in too many other places.
_NUMBER_MIN = 10_000
_INSTANT = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d")


class _Models:
    """What a report and its trace say of models that a tracker must not see."""

    def __init__(self) -> None:
        self.paths: set[str] = set()
        self.scopes: set[str] = set()
        self.marks: set[str] = set()

    def words(self) -> set[str]:
        refs = [{"path": "", "scope": scope} for scope in self.scopes]
        return {*rm.private_words({"refs": refs, "sources": list(self.paths)}), *self.marks}

    def _mark(self, text: str) -> None:
        text = text.strip().removeprefix("W/").strip("\"'")
        if len(text) >= rm.STEM_MIN or any(c.isalpha() for c in text):
            self.marks.add(text)
        if m := _INSTANT.match(text):  # the same time may be written with another end
            self.marks.add(m[0])

    def add(self, value, key: str) -> None:
        """All that ``value``, the field ``key`` of a model or a list of them, tells."""
        if key in _TELLS_NOTHING or isinstance(value, (bool, float)):
            return
        if isinstance(value, dict):
            # Models by their names, rather than the fields of one.
            by_name = key in ("models", "sources") and not {"path", "name", "kind"} & value.keys()
            for k, v in value.items():
                if by_name and k.strip():
                    self.paths.add(k)
                self.add(v, key if by_name and isinstance(v, str) else k)
        elif isinstance(value, list):
            for v in value:
                self.add(v, "model" if key in ("models", "sources") else key)
        elif isinstance(value, int):
            if abs(value) >= _NUMBER_MIN:
                self.marks.add(str(abs(value)))
        elif isinstance(value, str) and value.strip():
            if _SCOPES.search(key):
                self.scopes.add(value)
            elif _NAMES.search(key):
                self.paths.add(value)
            elif _IDENTITY.search(key) or (len(value) >= 8 and any(c.isdigit() for c in value)):
                self._mark(value)

    def add_trace(self, value) -> None:
        """The same for every field of ``value`` that tells of models."""
        if isinstance(value, list):
            for v in value:
                self.add_trace(v)
        elif isinstance(value, dict):
            if value.get("kind") == "model":
                self.add(value, "model")
                return
            for k, v in value.items():
                if k in _MODEL_FIELDS:
                    self.add(v, k)
                else:
                    self.add_trace(v)


def _of_models(value, key: str):
    """What may leave of ``value``, the field ``key`` of a trace."""
    if key == "scene":
        shown = ("models", "sources", "source", "builder")
        return {k: _of_models(value[k], k) for k in shown if k in value} if isinstance(value, dict) else None
    if key == "models":
        models = value if isinstance(value, list) else list(value.values()) if isinstance(value, dict) else []
        kinds = [m.get("kind") if isinstance(m, dict) else None for m in models]
        return [
            {**({"kind": k} if isinstance(k, str) and k in _MODEL_KINDS else {}), "path": rm.MODEL_WORD} for k in kinds
        ]
    if key == "sources":
        return [rm.MODEL_WORD] * (len(value) if isinstance(value, (list, dict)) else 0)
    if not value:
        return None
    return {"name": rm.MODEL_WORD} if key == "builder" else rm.MODEL_WORD


def _without_models(value):
    """``value``, a trace or a part of one, with only what may leave of each model."""
    if isinstance(value, list):
        return [_without_models(v) for v in value]
    if not isinstance(value, dict):
        return value
    shown = ("t", "kind", "sources") if value.get("kind") == "model" else value
    return {
        k: _of_models(value[k], k) if k in _MODEL_FIELDS else _without_models(value[k]) for k in shown if k in value
    }


# ── Secrets ──
#
# Stricter than ``issue_report.redact``, for what leaves the instance: rather too much than too little. Every
# function goes through a text once, forwards, and hides to its end what does not close, as a cut leaves it.

_HIDDEN = "<redacted>"
#: What the name of a field that keeps a secret has in it.
_SECRET_NAME = re.compile(
    r"token|secret|passw(?:or)?d|passphrase|pwd|api[-_. ]?key|private[-_. ]?key|authori[sz]ation|cookie|credential"
    r"|signature|session[-_. ]?id",
    re.I,
)
#: A text without any of these (in lower case) has no such name.
_NAME_HINTS = ("token", "secret", "passw", "passphrase", "pwd", "key", "authori", "cookie", "credential", "signature")
_NAME_HINTS += ("session",)
_NAME_REST = re.compile(r"[\w.$\[\]-]*")
#: From a name to its value: ``=`` ``:`` ``=>``, after a closing quote, maybe an escaped one.
_BETWEEN = re.compile(r"(?P<quote>\\*['\"`]|%2[27])?\]?\??\s*(?:=>|[:=]{1,3}|%3[ad])(?P<space>\s*)", re.I)
#: The first step may have hidden what stands before the quote.
_QUOTED = re.compile(r"(?P<before>(?:<redacted>)?[\w.]{0,40}\(?)(?P<escapes>\\*)['\"`]")
_RUN = re.compile(r"digest\s[^\r\n]*|(?:(?:bearer|basic|negotiate|ntlm|token|apikey)\s+)?\S*", re.I)
#: The value of a password in a query string, which goes on with the next name.
_QUERY_VALUE = re.compile(r"(?:<redacted>|[^\s&'\"<>]*)(?=&[\w.%\[\]-]+=)")
#: What a digest has after its scheme.
_PARAMETERS = re.compile(r"[\w-]{1,40}=\\*['\"][^\r\n]*")
_GAP = re.compile(r"[ \t]+")
_LINE = re.compile(r"[^\r\n]*")
_GLUED = re.compile(r"[^\s,;:&(){}\[\]\\'\"`<>]\S*")
_JSON_WORD = re.compile(r"(?:-?\d[\d.eE+-]*|true|false|null)(?=\s*[,}\]])")
_NESTING = re.compile(r"['\"`(){}\[\]]")
_COUNT = re.compile(r"\d{1,9}(?=[\s,;)}\]]|\.?$|\.\s)")
_PLACE = re.compile(r"\d+(?::\d+)?(?![\w.:-])")
_FILE = re.compile(r"\.(?:[cm]?[jt]sx?|py|vue|html?|css|wasm|json)$", re.I)
#: A parser's complaint about a colon or an equals sign.
_UNEXPECTED = re.compile(r"\s['\"`]?[:=]['\"`]?(?=\s+(?:in|at)\b|[.,](?:\s|$)|\s*$)")

_PRIVATE_KEY = re.compile(r"-----BEGIN[ A-Z0-9]{0,40}PRIVATE KEY.*?(?:-----END[ A-Z0-9]{0,60}-----|\Z)", re.S)
#: Where a key may begin: not inside a word, but after an encoded character or an escaped line end.
_START = r"(?:(?<![A-Za-z0-9])|(?<=%[0-9A-Fa-f]{2})|(?<=\\[nrt]))"
_KNOWN_KEYS = re.compile(
    rf"{_START}(?:eyJ[\w.%+/=-]*|gh[pousr]_\w*|github_pat_\w*|glpat-[\w-]*|xox[a-z]-[\w-]*|(?:AKIA|ASIA)[A-Z0-9]*)"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
)
_BASIC = re.compile(r"\b(Basic|basic|BASIC)\s+(?=[a-z+/]{0,200}[A-Z0-9=])[A-Za-z0-9+/=]{8,}")
#: The beginning of a key that the end of a text cuts off.
_CUT_KEY = re.compile(r"\b(bearer|basic)\s+[\w.~+/=-]+\Z", re.I)

_ADDRESS = re.compile(r"(:\\{0,8}/\\{0,8}/)")
_ADDRESS_RUN = re.compile(r"[^\s'\"`]*")
_HOST = re.compile(r"[^/?#\\]*")
_UNTIL_PATH = re.compile(r"[^/#\\]*")
_PORT = re.compile(r"(?:\[[^\]]*\]|[^:]*)(?P<port>:\d{0,5}(?!\.?\w|[@%$!*~-]))?")


def _string_end(text: str, at: int, escapes: int) -> tuple[int, bool]:
    """Where the string ends that the quote at ``at``, behind ``escapes`` backslashes, opens, and whether it is
    closed. Inside JSON inside JSON a quote is ``\\"``, and one in the string's own text ``\\\\\\"``."""
    end = text.find(text[at], at + 1)
    while end >= 0:
        first = end
        while first - 1 > at and text[first - 1] == "\\":
            first -= 1
        if (end - first) % (2 * (escapes + 1)) == escapes:
            return end + 1, True
        end = text.find(text[at], end + 1)
    return len(text), False


def _nested_end(text: str, at: int) -> int:
    """Where the object or list ends that opens at ``at``."""
    depth = 0
    while m := _NESTING.search(text, at):
        c, at = m[0], m.end()
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth <= 0:
                return at
        else:
            first = m.start()
            while first > 0 and text[first - 1] == "\\":
                first -= 1
            at, _ = _string_end(text, m.start(), m.start() - first)
    return len(text)


def _says_no_secret(text: str, name: str, space: str, at: int, cut: bool) -> bool:
    """Whether what follows ``name`` is no value of it: a count of tokens, a line of a source file, or the first
    line of a stack trace."""
    if name.lower() == "tokens" and (m := _COUNT.match(text, at)):
        return not (cut and m.end() == len(text))
    if _FILE.search(name) and _PLACE.match(text, at):
        return True
    return "\n" in space and text.startswith("at ", at)


def _after_hidden(text: str, at: int) -> int:
    """Where a value ends of which a ``<redacted>`` that ends at ``at`` may be the first word alone: texts were stored
    with only the scheme hidden of ``token=Bearer ...``. The next word is hidden then, also when it is another."""
    gap = _GAP.match(text, at)
    if gap is None or gap.end() == len(text):
        return at
    at = gap.end()
    if m := _PARAMETERS.match(text, at):
        return m.end()
    end = _RUN.match(text, at).end()
    if (m := _QUOTED.match(text, at)) and not m["before"]:
        end = max(end, _string_end(text, m.end() - 1, len(m["escapes"]))[0])
    return end


def _hidden_value(text: str, at: int, name: str, between: re.Match) -> tuple[int, str]:
    """Where the value at ``at`` of the field ``name`` ends, and what stands for it."""
    lower = name.lower()
    plain = between["quote"] is None and not lower.endswith(("error", "exception"))
    password = "pass" in lower or "pwd" in lower
    assigned = between[0].strip() == "="
    if password and assigned and (m := _QUERY_VALUE.match(text, at)):
        return m.end(), _HIDDEN
    m = _QUOTED.match(text, at)
    # Of a header all that follows belongs to it; a password may have spaces, and ends with its quotes.
    whole_line = plain and (
        "authori" in lower
        or "cookie" in lower
        or (password and "%" not in between[0] and not (assigned and m and not m["before"]))
    )
    line_end = _LINE.match(text, at).end() if whole_line else at
    if m:
        end, closed = _string_end(text, m.end() - 1, len(m["escapes"]))
        if m["before"]:
            return max(end, line_end, _RUN.match(text, at).end()), _HIDDEN
        glued = _GLUED.match(text, end)
        if line_end <= end and glued is None:
            return end, m[0] + _HIDDEN + (m[0] if closed else "")
        return max(end, line_end, glued.end() if glued else 0), _HIDDEN
    if text[at] in "{[(":
        return max(_nested_end(text, at), line_end), _HIDDEN
    if whole_line:
        return line_end, _HIDDEN
    if between["quote"] and (m := _JSON_WORD.match(text, at)):
        return m.end(), _HIDDEN
    end = _RUN.match(text, at).end()
    return _after_hidden(text, end) if text[at:end] == _HIDDEN else end, _HIDDEN


def _without_values(text: str, cut: bool) -> str:
    """``text`` with the value of every field whose name keeps a secret replaced."""
    out: list[str] = []
    done = at = name_end = 0
    while m := _SECRET_NAME.search(text, at):
        at = m.end()
        if at <= name_end:  # the same name, which has no value
            continue
        name_end = _NAME_REST.match(text, at).end()
        between = _BETWEEN.match(text, name_end)
        if between is None or between.end() == len(text):
            continue
        before = text[max(0, m.start() - 11) : m.start()].lower()
        if before == "unexpected " and _UNEXPECTED.match(text, name_end):
            continue
        name = text[m.start() : name_end]
        if _says_no_secret(text, name, between["space"], between.end(), cut):
            continue
        end, instead = _hidden_value(text, between.end(), name, between)
        out += [text[done : between.end()], instead]
        done = at = end
    return "".join(out) + text[done:] if out else text


def _without_user(run: str, cut: bool) -> str:
    """An address (without its scheme) without the name and password before its host. ``cut``: it may go on."""
    host = _HOST.match(run)[0]
    port = _PORT.match(host)
    if "@" in host or (port["port"] is None and port.end() < len(host)):
        # What is no port is a password. One may have any of "@/?#" in it: then the last "@" ends it, and a "?" has
        # taken its rest, and the host, for a query.
        rest = run.rpartition("@")[2]
        no_host = cut or "@" not in run or "?" in _UNTIL_PATH.match(rest)[0]
        return _HIDDEN if no_host else f"{_HIDDEN}@{rest}"
    # The beginning of a user is not told from a host of one word.
    if cut and host == run and "." not in host and not host.startswith(("localhost", "[")):
        return _HIDDEN
    return run


def _without_users(text: str, cut: bool) -> str:
    parts = _ADDRESS.split(text)
    for i in range(2, len(parts), 2):
        run = _ADDRESS_RUN.match(parts[i])[0]
        to_end = cut and i == len(parts) - 1 and run == parts[i]
        parts[i] = _without_user(run, to_end) + parts[i][len(run) :]
    return "".join(parts)


def _without_secrets(text: str, cut: bool) -> str:
    """``text`` without the values of fields named like a secret, the keys known by their form, and the names and
    passwords in addresses. ``cut``: its end may be missing."""
    lower = text.lower()
    if "private key" in lower:
        text = _PRIVATE_KEY.sub(_HIDDEN, text)
    if any(hint in lower for hint in _NAME_HINTS):
        text = _without_values(text, cut)
    if "/" in text and ":" in text:
        text = _without_users(text, cut)
    text = _KNOWN_KEYS.sub(_HIDDEN, text)
    if "basic" in lower or "bearer" in lower:
        text = _BASIC.sub(rf"\1 {_HIDDEN}", text)
        if cut:
            text = _CUT_KEY.sub(rf"\1 {_HIDDEN}", text)
    return text


def _without_mail(text: str) -> str:
    """``text`` with each mail address replaced. What stands before an "@" is read backwards from it, 64 characters at
    most, and only where a host follows."""
    out: list[str] = []
    done = 0
    for at in _AT.finditer(text):
        host = _MAIL_HOST.match(text, at.end()) if at.start() > done else None
        if host is None:
            continue
        start, first = at.start(), max(done, at.start() - 64)
        while start > first and _BEFORE_AT.match(text[start - 1]):
            start -= 1
        if start < at.start():
            out += [text[done:start], "[mail]"]
            done = host.end()
    return "".join(out) + text[done:] if out else text


def _cleaner(words: list[str]):
    """What takes secrets, ``words`` and mail addresses out of one text."""
    hide = rm.hider(words)
    done: dict[str, str] = {}

    def clean(text: str) -> str:
        if text == rm.MODEL_WORD:  # a model may be called "model"
            return text
        if text not in done:
            out = _MARKED_TWICE.sub("<redacted>", text)
            cut = len(text) >= _MAY_BE_CUT
            # Before the models: one may be called like a field.
            out = _MARKED_TWICE.sub("<redacted>", _without_secrets(ir.redact(out), cut))
            out = hide(out, len(out) if cut else None)
            done[text] = _without_mail(out)
        return done[text]

    return clean


def _clean(value, clean, key: str | None = None):
    """Every string of ``value`` (decoded JSON), the names of its fields among them, through ``clean``. So is a whole
    number in a field that is not the format's own: it may be a model's size."""
    if isinstance(value, str):
        return value if value in _WORDS.get(key, ()) else clean(value)
    if isinstance(value, int) and abs(value) >= _NUMBER_MIN and key not in _KEYS:
        text = str(value)
        return value if (out := clean(text)) == text else out
    if isinstance(value, list):
        return [_clean(v, clean, key if key in _KEYS and key not in _WORDS else None) for v in value]
    if isinstance(value, dict):
        out: dict = {}
        for k, v in value.items():
            name = told = k if k in _KEYS else clean(k)
            n = 1
            while name in out:  # two names that became one
                n += 1
                name = f"{told} ({n})"
            out[name] = _HIDDEN if k not in _KEYS and _SECRET_NAME.search(k) else _clean(v, clean, k)
        return out
    return value


def build_zip(console: list | None, trace: bytes | None, *, model: dict | None, people: list[str]) -> bytes | None:
    """The zip of a report's stored console lines and trace, or None without either. ``model`` is the report's;
    ``people``: the reporter's id and name. The same report gives the same bytes. Takes seconds for a large
    trace: not for the event loop."""
    doc = json.loads(trace) if trace else None
    models = _Models()
    models.add(model, "model")
    if isinstance(doc, dict):
        # The versions of the viewer and what the device is name no model.
        told = {k: v for k, v in doc.items() if k not in ("env", "device")}
        models.add_trace(told)
        doc = {**doc, **_without_models(told)}
    words = {*rm.private_words(model), *models.words()}
    words |= {p.strip() for p in people if p and p.strip()}
    clean = _cleaner(sorted(words, key=lambda w: (-len(w), w)))
    files: list[tuple[str, str]] = []
    if console:
        lines = [{k: e[k] for k in ("at", "level", "message") if k in e} for e in console]
        files.append((CONSOLE_NAME, json.dumps(_clean(lines, clean), indent=2, ensure_ascii=False)))
    if doc is not None:
        files.append((fb.TRACE_NAME, json.dumps(_clean(doc, clean), separators=(",", ":"), ensure_ascii=False)))
    if not files:
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            # A cut may have left half of a character.
            zf.writestr(info, text.encode("utf-8", "replace"))
    return buf.getvalue()


# ── Attaching it ─────────────────────────────────────────────────────────────────────────────────


def _not_attached(reason: str, **more) -> dict:
    return {"state": "not_attached", "reason": reason, **more}


async def attach(pool, storage, row: dict, *, cfg: dict, client, number: int) -> None:
    """Attach the logs of the report ``row`` to its issue ``number``, just posted to ``cfg`` by ``client``, when
    that is wanted and allowed; what became of it is noted with the report. Never raises."""
    report_id = row["id"]
    try:
        told = (row.get("tracker_logs") or {}).get("told") is True
        on = await switched_on(pool)
        if not told:
            if on:
                await db_module.set_report_logs(pool, report_id, _not_attached("not_told"))
            return
        if not await db_module.claim_report_logs(pool, report_id):
            return
        try:
            outcome, link = await _attach(storage, row, cfg, client, number) if on else (_not_attached("off"), "")
        except Exception as exc:  # noqa: BLE001 - noted with the report
            _log(row, "its logs were not attached", exc)
            outcome, link = _not_attached("error"), ""
        await db_module.set_report_logs(pool, report_id, outcome)
        if outcome["state"] == "attached":
            await _say_so(pool, row, client, number, outcome, link)
    except Exception as exc:  # noqa: BLE001 - the issue is posted, whatever happens here
        _log(row, "what became of its logs is not noted", exc)


def _log(row: dict, what: str, exc: BaseException) -> None:
    # A forge may quote what it was sent.
    why = ir.redact(rm.hide_models(str(exc), rm.private_words(row.get("model"))))
    logger.warning("feedback: report %s: %s (%s): %s", row["id"], what, type(exc).__name__, why[:300])


async def _stored_trace(storage, row: dict) -> bytes | None:
    from .routes.issue_reports import _report_scope

    entry = (row.get("assets") or {}).get(fb.TRACE_NAME)
    return await storage.get_bytes(_report_scope(), entry["key"]) if entry else None


class _NotPrivate(Exception):
    """The repository is not known to be private now."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def _attach(storage, row: dict, cfg: dict, client, number: int) -> tuple[dict, str]:
    """What became of the zip, and its address."""
    if not takes_files(cfg["kind"]):
        return _not_attached("no_files"), ""
    console = row.get("console_errors") or None

    async def build() -> tuple[bytes | None, bool]:
        trace = await _stored_trace(storage, row)
        people = [row.get(k) for k in ("user_sub", "user_name", "user_email")]
        zipped = await asyncio.to_thread(build_zip, console, trace, model=row.get("model"), people=people)
        return zipped, trace is not None

    data, has_trace = await asyncio.wait_for(build(), BUILD_TIMEOUT_S)
    if data is None:
        return _not_attached("nothing"), ""
    if len(data) > ZIP_MAX_BYTES:
        return _not_attached("too_large"), ""
    release = on_release(cfg["kind"])
    attached = {"state": "attached", "name": f"report-{row['id']}.zip", "console": console is not None}
    attached |= {"trace": has_trace, **({"on_release": True} if release else {})}
    outcome, link = await _send(row, client, number, attached["name"], data, release)
    if outcome is not None and outcome["reason"] == "no_answer" and release:
        again, link = await _send(row, client, number, attached["name"], data, release)
        # Refused this time, it may still have arrived the first time.
        outcome = None if again is None else outcome
    return outcome or attached, link


async def _send(row: dict, client, number: int, name: str, data: bytes, release: bool) -> tuple[dict | None, str]:
    """Upload the zip: why it is not attached (None when it is), and its address."""

    async def allowed() -> None:
        try:
            private = await asyncio.wait_for(client.repo_is_private(), ASK_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - not known to be private
            _log(row, "the repository's visibility is unknown", exc)
            raise _NotPrivate("unknown") from exc
        if private is not True:
            raise _NotPrivate("public" if private is False else "unknown")

    sent = False
    try:
        await asyncio.wait_for(client.prepare_upload(RELEASE, allowed=allowed), PREPARE_TIMEOUT_S)
        # Nothing comes between this answer and the upload.
        await allowed()
        sent = True
        upload = client.upload_bundle(number, name=name, data=data, release=RELEASE)
        return None, await asyncio.wait_for(upload, UPLOAD_TIMEOUT_S)
    except _NotPrivate as exc:
        return _not_attached(exc.reason), ""
    except Exception as exc:  # noqa: BLE001 - noted with the report
        _log(row, "its logs were not attached", exc)
        return _why_not(exc, sent=sent, release=release), ""


def _why_not(exc: Exception, *, sent: bool, release: bool) -> dict:
    status = exc.status if isinstance(exc, IssueClientError) else None
    told = {"http": status} if status is not None else {}
    # The issue was just posted with the same token, so it is the right for releases that is missing.
    if release and status in (403, 404) and "rate limit" not in exc.body.lower():
        return _not_attached("no_right", **told)
    if not sent:
        return _not_attached("no_release", **told)
    if status is not None and 400 <= status < 500:
        return _not_attached("too_large" if status == 413 else "refused", **told)
    return _not_attached("no_answer")


async def _say_so(pool, row: dict, client, number: int, attached: dict, link: str) -> None:
    """Let the issue say that the zip is attached, or link it. Its text is changed, rather than a comment added,
    because it says until then that the trace and the console lines are kept on the instance. Read again first:
    somebody may have changed it meanwhile."""

    async def edit() -> None:
        body = (await client.get_issue(number)).body or ""
        said = fb.with_logs(
            body,
            attached["name"],
            console=attached["console"],
            trace=attached["trace"],
            release=RELEASE.name if attached.get("on_release") else None,
            link=link,
        )
        if said != body:
            await client.update_issue_body(number, body=said)

    try:
        await asyncio.wait_for(edit(), EDIT_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - the zip is there
        _log(row, "its issue does not say that the logs are attached", exc)
        await db_module.set_report_logs(pool, row["id"], {"issue_says": False})


__all__ = [
    "ENABLED_SETTING",
    "REASONS",
    "RELEASE",
    "admin_state",
    "attach",
    "build_zip",
    "on_release",
    "switched_on",
    "takes_files",
]
