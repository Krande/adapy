"""The interactive pages of docs/explain still say what the code says: scripts/docs/explain_pages.py."""

import importlib.util
import json
import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]

# The packaged tests come without the repository. Keyed on pyproject.toml, so that a checkout whose script is
# missing fails.
if not (REPO / "pyproject.toml").is_file():
    pytest.skip("docs/ and scripts/ are not shipped with the packaged tests", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("explain_pages", REPO / "scripts" / "docs" / "explain_pages.py")
explain = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(explain)

CODE = explain.Code()


def test_every_page_holds():
    problems = explain.problems(CODE)
    assert not problems, "\n" + "\n".join(problems)


# --- docs/explain/file_to_screen.html -----------------------------------------------------------------


@pytest.fixture(scope="module")
def text() -> str:
    return CODE.text(f"{explain.PAGES}/file_to_screen.html")


@pytest.fixture(scope="module")
def data(text) -> dict:
    return explain.Page(text).data


def test_the_engine_order_is_the_policys(data):
    orders = {scope: rows[".ifc"] for scope, rows in CODE.engine_orders("read").items()}
    assert data["recording"]["engines"] == orders, "record again: scripts/docs/record_file_to_screen.py"


def test_the_limits_are_the_codes(data):
    for name, limit in data["flow"]["limits"].items():
        (anchor,) = limit["proof"]
        assert limit["value"] == CODE.constant(*anchor.split("::")), name


def test_the_page_shows_the_recording_the_service_is_held_to(data):
    copy = REPO / "tests" / "comms" / "rest" / "recordings" / "file_to_screen.json"
    assert data["recording"] == json.loads(
        copy.read_text(encoding="utf-8")
    ), "the page's recording and its copy differ: run scripts/docs/record_file_to_screen.py"


def test_every_value_in_a_text_exists(data):
    flow, recording = data["flow"], data["recording"]

    def value(kind, what):
        if kind == "limit":
            return flow["limits"][what]["value"]
        if kind == "rank":
            scope, engine = what.split(":")
            return recording["engines"][scope].index(engine)
        assert kind == "rec", kind
        found = recording
        for key in what.split("."):
            if isinstance(found, list):  # a step by its name, else an entry by its number
                found = next((e for e in found if e.get("step") == key), None) or found[int(key)]
            else:
                found = found[key]
        return found

    named = re.findall(r"\{(\w+):([^{}|]+)(?:\|size)?\}", json.dumps(flow))
    assert named
    for kind, what in named:
        value(kind, what)


def test_the_words_tell_every_part(text, data):
    told = [part for parts in re.findall(r'data-parts="([^"]*)"', text) for part in parts.split()]
    assert sorted(told) == sorted(part["id"] for part in data["flow"]["parts"])


# --- that each kind of mistake is caught ----------------------------------------------------------------

ENTRY = {
    "id": "a_page",
    "title": "A page",
    "summary": "It explains something.",
    "file": "a_page.html",
    "system": "something",
    "sources": [{"path": explain.POLICY, "symbols": ["DEFAULT_POLICY"]}],
}
PROOF = f"{explain.POLICY}::DEFAULT_POLICY"


def page(proof=PROOF, more="", **block) -> str:
    return f'<p>Text</p>{more}<script type="application/json" id="d">{json.dumps({"proof": [proof], **block})}</script>'


def test_a_right_page_has_no_problems():
    more = '<a href="https://example.com">followed</a><img src="data:,"><style>p { fill: url(#a) }</style>'
    script = '<script>const [a, b] = ["from", "to"]; element.src = "data:,";</script>'
    assert explain.entry_problems(ENTRY) == []
    assert explain.page_problems(page(more=more + script), ENTRY["sources"], CODE) == []


@pytest.mark.parametrize(
    "proof, message",
    [
        ("src/ada/no_such_file.py", "the file src/ada/no_such_file.py does not exist"),
        (f"{explain.POLICY}::no_such_name", f"{explain.POLICY} has no no_such_name"),
        ("src/frontend/src/state/perfStore.ts::noSuchName", "src/frontend/src/state/perfStore.ts has no noSuchName"),
        (f"{explain.POLICY}::GET /api/nowhere", "the route GET /api/nowhere is not one of the application's"),
        (f"{explain.POLICY}::GET /api/me", f"the route GET /api/me is in {{}}, not in {explain.POLICY}"),
    ],
)
def test_a_proof_that_is_gone_is_named(proof, message):
    path = proof.partition("::")[0]
    message = message.format("src/ada/comms/rest/routes/projects.py")
    assert explain.page_problems(page(proof), [{"path": path, "symbols": []}], CODE)[-1] == message


@pytest.mark.parametrize(
    "attribute, message",
    [
        ("", "a JSON block has no id"),
        (' id=""', "a JSON block has no id"),
        (' id="twice"', "the id 'twice' is given to more than one JSON block"),
    ],
)
def test_blocks_that_share_an_id_or_have_none_are_named_and_all_checked(attribute, message):
    stale = f"{explain.POLICY}::no_such_name"
    text = "".join(
        f'<script type="application/json"{attribute}>{json.dumps({"proof": [proof]})}</script>'
        for proof in (stale, PROOF)
    )
    assert explain.page_problems(text, ENTRY["sources"], CODE) == [message, f"{explain.POLICY} has no no_such_name"]


def test_a_source_or_a_route_that_is_gone_is_named():
    sources = [{"path": explain.POLICY, "symbols": ["no_such_name"]}]
    assert explain.page_problems(page(request="GET /api/nowhere"), sources, CODE) == [
        f"{explain.POLICY} has no no_such_name",
        "the route GET /api/nowhere is not one of the application's",
    ]


def test_sources_and_proofs_name_the_same_files():
    assert explain.page_problems(page(), [{"path": explain.APP, "symbols": []}], CODE) == [
        f"its data names {explain.POLICY}, its sources in the index do not",
        f"its sources in the index name {explain.APP}, its data does not",
    ]


def test_a_connection_to_an_unknown_part_is_named():
    text = page(parts=[{"id": "a"}], connections=[{"from": "a", "to": "b"}])
    assert explain.page_problems(text, ENTRY["sources"], CODE) == ["a connection names the unknown part 'b'"]


@pytest.mark.parametrize(
    "more",
    [
        '<script src="x.js"></script>',
        '<link rel="stylesheet" href="https://example.com/x.css">',
        '<img srcset="x.png 2x">',
        '<svg><use href="x.svg#a"/></svg>',
        "<style>@import 'x.css';</style>",
        "<style>p { background: url(x.png) }</style>",
        '<p style="background: url(//example.com/x.png)">',
        "<script>fetch('x.json')</script>",
        "<script>import('./x.js')</script>",
        '<script type="module">import { a } from "./x.js";</script>',
        '<script type="module">let b;import"./x.js"</script>',
        "<script>image.src = address</script>",
        "<script>new Worker('x.js')</script>",
    ],
)
def test_what_a_page_loads_is_named(more):
    (problem,) = explain.page_problems(page(more=more), ENTRY["sources"], CODE)
    assert problem.startswith("loads from outside: ")


@pytest.mark.parametrize(
    "change",
    [
        {"id": "A page"},
        {"title": ""},
        {"summary": "One sentence. Another one."},
        {"summary": "No full stop"},
        {"file": "other.html"},
        {"sources": [{"path": "a"}]},
        {"more": 1},
    ],
)
def test_an_entry_of_another_form_is_named(change):
    assert explain.entry_problems({**ENTRY, **change})


def test_the_files_and_the_index_agree(tmp_path):
    folder = tmp_path / explain.PAGES
    folder.mkdir(parents=True)
    (tmp_path / explain.POLICY).parent.mkdir(parents=True)
    for path in (explain.POLICY, explain.APP):
        (tmp_path / path).write_text("DEFAULT_POLICY = {}\n", encoding="utf-8")
    entries = [ENTRY, {**ENTRY, "id": "gone", "file": "gone.html"}, {**ENTRY, "id": "big", "file": "big.html"}]
    (folder / "index.json").write_text(json.dumps(entries), encoding="utf-8")
    (folder / "a_page.html").write_text(page(), encoding="utf-8")
    (folder / "big.html").write_text(page() + " " * explain.MAX_BYTES, encoding="utf-8")
    (folder / "unlisted.html").write_text(page(), encoding="utf-8")
    missing, big, unlisted = explain.problems(explain.Code(tmp_path))
    assert missing == "docs/explain/index.json, entry 2: the file docs/explain/gone.html does not exist"
    assert big.startswith("docs/explain/big.html: has ") and big.endswith("more than the 3145728 allowed")
    assert unlisted == "docs/explain/unlisted.html is not in docs/explain/index.json"
