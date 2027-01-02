"""What keeps a secret is taken out of a feedback report's zip in every common form, however it was logged and
wherever it was cut; lines that only speak of tokens and passwords keep what they say."""

from __future__ import annotations

import io
import json
import time
import zipfile

import pytest

from ada.comms.rest import feedback as fb
from ada.comms.rest import feedback_logs as logs
from ada.comms.rest import issue_report as ir

#: Letters that stand nowhere else, in pieces no longer than the shortest that may be left.
V = "Qz7Xw9Kv3Jq5Zx8Wk2Vj"
HEADER = "eyJhbGciOiJIUzI1NiJ9"
TWICE = json.dumps(json.dumps({"token": V, "n": 1}))

#: Each with one or more secrets made of V.
FORMS = {
    "basic": f"Authorization: Basic {V}==",
    "digest": f'authorization: Digest username="{V}", response="{V}"',
    "unknown scheme": f"Proxy-Authorization: Made-Up {V} {V}",
    "header in an object": f"{{ Authorization: 'Basic {V}', accept: 'x' }}",
    "json": f'{{"access_token":"{V}"}}',
    "json, spaced": f'{{ "access_token" : "{V} {V}" }}',
    "single quotes": f"{{'apiKey': '{V}'}}",
    "json in json": json.dumps(json.dumps({"token": V, "x": 1}))[1:-1],
    "json in json in json": json.dumps(TWICE),
    "a quote in the value": json.dumps({"password": f'{V}" {V}'}),
    "the same, in json": json.dumps(json.dumps({"password": f'{V}" {V}\\'})),
    "an object": f'"credentials": {{"user": "{V}", "list": ["}}", "{V}"]}}',
    "token:": f"token: {V}",
    "token: with a scheme": f"x-auth-token: Basic {V}",
    "password:": f"password: {V} {V}",
    "x-api-key": f"x-api-key: {V}",
    "upper case": f"API_KEY={V}",
    "client_secret": f"client_secret={V}",
    "refresh_token": f"refresh_token={V}",
    "odd characters": f"db_passwd={V}&{V},{V}<{V}",
    "quoted with a space": f'pwd="{V} {V}"',
    "bytes": f"secret=b'{V} {V}'",
    "session id": f"sessionId={V}",
    "credential": f"aws-credential => {V}",
    "signature": f"signature = '{V}'",
    "encoded": f"x%22token%22%3A%22{V}%22",
    "on the next line": f'"token":\n  "{V}"',
    "scheme after =": f"token=Bearer {V}",
    "basic after =": f"api_key=Basic {V}==",
    "scheme after =, a name of two words": f"refresh_token=Bearer {V}",
    "digest after =": f'token=Digest username="{V}", response="{V}"',
    "digest after :": f'x-token: Digest username="{V}", response="{V}"',
    "a quoted value after the scheme": f'token=Bearer "{V} {V}"',
    "password=, with spaces": f"password={V} {V} {V}",
    "passwd =, with spaces": f"db_passwd = {V} {V}",
    "password=, with a quote": f"password=it's {V} \"{V}",
    "password= in a query": f"password={V}&page=2",
    "cookie": f"cookie: session={V}; other={V}",
    "set-cookie": f'set-cookie: a="{V}"; Path=/; b={V}',
    "jwt": f"got {HEADER}.eyJ{V}.{V}-{V}",
    "jwt, encoded": f"got %22{HEADER}.eyJ{V}.{V}%22",
    "ghp": f"with ghp_{V}",
    "github_pat": f"with github_pat_{V}_{V}",
    "gho": f"with gho_{V}",
    "ghs": f"with ghs_{V}",
    "ghu": f"with ghu_{V}",
    "ghr": f"with ghr_{V}",
    "akia": f"with AKIA{V.upper()}",
    "pem": f"-----BEGIN RSA PRIVATE KEY-----\n{V}\n{V}\n-----END RSA PRIVATE KEY-----",
    "pem, escaped": f"-----BEGIN PRIVATE KEY-----\\n{V}\\n{V}",
    "address": f"GET https://user:{V}@forge.invalid/a",
    "address without a dot": f"GET http://user:{V}@localhost:3000/a",
    "address of a service": f"redis://:{V}@cache/0",
    "address, odd password": f"https://user:{V}@{V}/{V}#{V}@localhost/a",
    "address, question mark": f"https://user:{V}@{V}?{V}@localhost/a",
    "address, name alone": f"https://{V}@localhost/a",
    "address, escaped": f"https:\\/\\/user:{V}@localhost\\/a",
    "basic alone": f"sent Basic {V}==",
}


def _zip(console=None, trace=None) -> dict:
    data = logs.build_zip(console, trace and json.dumps(trace).encode(), model=None, people=[])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: json.loads(zf.read(n)) for n in zf.namelist()}


def _line(text: str) -> str:
    return _zip([{"level": "error", "message": text}])["console.json"][0]["message"]


def _left(text: str) -> list[str]:
    """The pieces of V that are left."""
    lower = text.lower()
    return [V[i : i + 4] for i in range(len(V) - 3) if V[i : i + 4].lower() in lower]


@pytest.mark.parametrize("form", FORMS)
def test_no_form_of_a_secret_gets_into_the_zip(form):
    text = f"before {FORMS[form]}"
    assert _left(text)
    trace = {
        "format": fb.TRACE_FORMAT,
        "events": [
            {"t": 1, "kind": "console", "level": "error", "message": text},
            {"t": 2, "kind": "x", "deep": [{"er": [text]}]},
            {"t": 3, "kind": "x", text: 1},
        ],
    }
    got = _zip([{"level": "error", "message": text}], trace)
    assert _left(json.dumps(got)) == []
    message = got["console.json"][0]["message"]
    assert message.startswith("before ") and "<redacted>" in message
    assert got["trace.json"]["events"][0]["message"] == message == got["trace.json"]["events"][1]["deep"][0]["er"][0]


@pytest.mark.parametrize("form", FORMS)
def test_nothing_is_left_of_a_secret_that_a_cut_ends_in(form):
    text = "x" * logs._MAY_BE_CUT + " " + FORMS[form]
    first = text.lower().index(V.lower())
    for end in range(first + 4, len(text)):
        # As it is stored: redacted, then cut.
        assert _left(_line(text[:end])) == [], text[:end]
        assert _left(_line(ir.redact(text)[:end])) == [], text[:end]


#: What was stored while only the scheme, or the first word, was hidden.
STORED = {
    "scheme": f"token=<redacted> {V}",
    "scheme, basic": f"api_key=<redacted> {V}==",
    "scheme, digest": f'token=<redacted> username="{V}", response="{V}"',
    "scheme, quoted": f'signature=<redacted> "{V} {V}" end',
    "scheme, quoted in json": json.dumps(f'secret=<redacted> "{V} {V}" end'),
    "password": f"password=<redacted> {V} {V}",
    "password, quoted": f'password=<redacted>"{V} {V}" {V}',
}


@pytest.mark.parametrize("form", STORED)
def test_what_an_earlier_redaction_left_is_hidden(form):
    text = "x" * logs._MAY_BE_CUT + " " + STORED[form]
    trace = {"events": [{"kind": "console", "level": "error", "message": text}, {"kind": "x", "deep": [text]}]}
    assert _left(json.dumps(_zip([{"message": text}], trace))) == []
    for end in range(text.index(V[:4]) + 4, len(text)):
        assert _left(_line(text[:end])) == [], text[:end]


@pytest.mark.parametrize(
    "text, zipped",
    [
        ("password=x&page=2 failed", "password=<redacted>&page=2 failed"),
        ("password=<redacted>&page=2 failed", "password=<redacted>&page=2 failed"),
        ("password=a b\nnext line", "password=<redacted>\nnext line"),
        ('pwd="a b" at line 4', 'pwd="<redacted>" at line 4'),
        ("token=<redacted>\nnext line", "token=<redacted>\nnext line"),
        ("token=<redacted>", "token=<redacted>"),
        ("GET https://h.invalid/token?<redacted> failed", "GET https://h.invalid/token?<redacted> failed"),
    ],
)
def test_what_is_beside_a_value_stays(text, zipped):
    assert _line(text) == zipped


def test_the_name_stays_and_what_follows_the_value_too():
    assert _line('{"access_token":"a b","n":1}') == '{"access_token":"<redacted>","n":1}'
    assert _line(r"{\"token\":\"a\\\"b\",\"n\":1}") == r"{\"token\":\"<redacted>\",\"n\":1}"
    assert _line('{"token":123,"n":1}') == '{"token":<redacted>,"n":1}'
    assert _line("client_secret=a at line 4") == "client_secret=<redacted> at line 4"
    assert _line("Cookie: a=b; c=d\nnext") == "Cookie: <redacted>\nnext"
    assert _line("https://u:p@h.invalid:80/a failed") == "https://<redacted>@h.invalid:80/a failed"


@pytest.mark.parametrize("value", ["a", 7, True, None, ["a"], {"a": "b"}])
@pytest.mark.parametrize("name", ["accessToken", "X-API-Key", "Set-Cookie", "session_id", "PASSWD", "credentials"])
def test_a_field_named_like_a_secret_has_no_value(name, value):
    got = _zip(trace={"events": [{"kind": "x", "deep": {name: value, "beside": 1}}]})["trace.json"]
    assert got["events"][0]["deep"] == {name: "<redacted>", "beside": 1}


@pytest.mark.parametrize(
    "text",
    [
        "token expired",
        "tokens: 15",
        "max_tokens: 4096, used 15",
        "unexpected token < in JSON at position 4",
        "SyntaxError: Unexpected token : in JSON at position 4",
        "Unexpected token '='. Expected a name.",
        "password field is empty",
        "signature of f(x)",
        "the session ended, sign in again",
        "at getToken (http://localhost:5173/src/token.ts:12:34)",
        "readCookie@http://127.0.0.1:3000/assets/cookie-store.js:1:2",
        "Invalid token:\n    at read (https://h.invalid:8443/a.js:1:2)",
        "from https://h.invalid:443, then https://h.invalid/@scope/pkg@1.0.0 and blob:http://127.0.0.1:80/ab",
        "GET http://[::1]:3000/node_modules/three@0.160.0/a.js 404",
        "keyJoint of the KeyJson file, basic functionality, highs_and_lows",
    ],
)
def test_lines_that_hold_no_secret_stay_as_they_are(text):
    assert _line(text) == text
    long = "x" * logs._MAY_BE_CUT + " " + text + " ."
    assert _line(long) == long


@pytest.mark.parametrize(
    "text, zipped",
    [
        ("to person@example.com.", "to [mail]."),
        ("GET /users/person%40example.com/avatar 404", "GET /users/[mail]/avatar 404"),
        ("GET /users/person%2540example.com/avatar 404", "GET /users/[mail]/avatar 404"),
        ("by=first.last%2Ba%252540mail.example.com&n=1", "by=[mail]&n=1"),
        ("a%40example.com,b@example.com", "[mail],[mail]"),
        ("three%400.160.0 and @scope%2Fname and %40types/node", "three%400.160.0 and @scope%2Fname and %40types/node"),
        ("40 of 100% at 2540", "40 of 100% at 2540"),
    ],
)
def test_a_mail_address_is_hidden_with_an_encoded_at_too(text, zipped):
    got = _zip([{"message": text}], {"events": [{"kind": "console", "message": text}, {"kind": "x", text: [text]}]})
    assert got["console.json"][0]["message"] == zipped == got["trace.json"]["events"][0]["message"]
    assert got["trace.json"]["events"][1] == {"kind": "x", zipped: [zipped]}


#: Texts that a pattern which looks back or starts again would take minutes for.
HOSTILE = [
    "token",
    "token_",
    "pwd",
    "token ",
    'token:"',
    "token:{",
    'token":\\',
    "\\",
    '\\"',
    "token=(",
    "token=<redacted> ",
    "password=a&",
    "password=a&b",
    "password=a&b=",
    "token=digest ",
    "x-amz-",
    "://",
    "://a:",
]
HOSTILE += ["://a@", "eyJ", "eyJ.", "ghp_", "-----BEGIN PRIVATE KEY", "basic ", "basic a", "{'token':'a'}", "token\\"]
HOSTILE += ["%40", "a%40", "%2540a.", "a%40b.c", "%25", "a@b.cd", " ", "token: ", "session ", "[", "a.", "a@", "%22"]


def test_a_hostile_line_takes_no_longer_than_its_length_asks_for():
    for piece in HOSTILE:
        for text in (
            (piece * 200_000)[:200_000],
            "token" + (piece * 200_000)[:199_000],
            'token:"' + (piece * 199_000)[:199_000],
        ):
            started = time.process_time()
            logs._without_mail(logs._without_secrets(ir.redact(text), True))
            assert time.process_time() - started < 2, piece


def test_what_is_stored_is_redacted_as_before():
    """The stricter step is the zip's alone: these stay as they came in."""
    lines = [FORMS[k] for k in ("basic", "json", "token:", "refresh_token", "cookie", "ghp", "address")]
    trace = {"format": fb.TRACE_FORMAT, "events": [{"kind": "x", "accessToken": V, "message": m} for m in lines]}
    item = fb.validate_feedback(
        {
            "category": "bug",
            "summary": "A made-up title",
            "what_happened": "Something is drawn in the wrong place.",
            "expected": "The right place",
            "steps": "Open, then close",
            "console_errors": [{"level": "error", "message": m} for m in lines],
            "trace": json.dumps(trace),
        }
    )
    assert [c["message"] for c in item.report.console_errors] == lines
    assert json.loads(item.trace) == trace
