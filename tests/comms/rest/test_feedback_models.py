"""The models and the view a feedback item refers to (report_model.py): what is accepted, what the
server stamps itself, what an admin may open again, and that none of it reaches the issue tracker."""

from __future__ import annotations

import json
import os
import time
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from ada.comms.rest import db as db_module
from ada.comms.rest import feedback as fb
from ada.comms.rest import issue_report as ir
from ada.comms.rest import report_model as rm
from ada.comms.rest.scope import Scope

from .test_feedback import (  # noqa: F401 - fdb is a fixture
    _app,
    _as,
    _feedback,
    _user,
    fdb,
)

PROJECT = "11111111-2222-3333-4444-555555555555"
PATH = "parts/Bracket One.glb"
CAMERA = {"position": [10, 2, 3], "target": [0, 0, 0], "up": [0, 0, 1], "translation": [-5, 0, 0]}
VIEW = {
    "v": 1,
    "camera": CAMERA,
    "planes": [{"label": "X", "normal": [1, 0, 0], "constant": -2.5, "enabled": True}],
    "caps": {"visible": True, "own_color": False, "color": "#9099a1"},
    "options": {"showEdges": False, "pointSize": 0.02, "pointSizeAbsolute": True},
    "appearance": {"background": "#102030", "toneMapping": "neutral", "bloom": True},
}


def _ref(path=PATH, scope="shared", **claimed) -> dict:
    return {"kind": "stored", "scope": scope, "path": path, **({"claimed": claimed} if claimed else {})}


def _item(category="question", **over) -> dict:
    return _feedback(**{"category": category, "trail": [], "model": None, **over})


@pytest.fixture
def client(tmp_path, fdb, monkeypatch):  # noqa: F811
    """The app as ``member-1``; ``client.members`` says who is in the project."""
    members = {"member-1"}

    async def _is_member(pool, project_id, sub):
        return project_id == PROJECT and sub in members

    async def _slug(pool, slug):
        return PROJECT if slug == "demo" else None

    monkeypatch.setattr(db_module, "is_project_member", _is_member)
    monkeypatch.setattr(db_module, "project_id_from_slug", _slug)
    app = _app(tmp_path)
    with TestClient(app) as c:
        app.state.db_pool = object()
        _as(app, _user())
        c.members, c.root, c.fdb = members, tmp_path, fdb
        yield c
        app.dependency_overrides.clear()


def _put(client, scope: Scope, path=PATH, data=b"glTF-one"):
    f = client.root / scope.prefix() / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)
    return f


def _file(client, models=None, **over) -> dict:
    """File an item; its stored row."""
    r = client.post("/api/feedback", json=_item(models=models or [], **over))
    assert r.status_code == 201, r.text
    # Nothing in the answer says whether a model exists.
    assert set(r.json()) == {"id", "created_at"}
    return client.fdb["rows"][r.json()["id"]]


def _states(client, row, sub="boss") -> list[dict]:
    _as(client.app, _user(sub=sub, is_admin=True))
    r = client.get(f"/api/admin/issue-reports/{row['id']}/models")
    assert r.status_code == 200, r.text
    _as(client.app, _user())
    return r.json()["models"]


# ── What is stored ───────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("category", list(fb.CATEGORIES))
def test_every_category_keeps_the_model_with_the_servers_stamp_and_the_view(client, category):
    file = _put(client, Scope.shared())
    row = _file(client, [_ref(size=8)], category=category, steps="Open it and look", view=VIEW)
    (ref,) = row["model"]["refs"]
    assert (ref["scope"], ref["path"], ref["status"]) == ("shared", PATH, "found")
    assert ref["claimed"] == {"size": 8}
    assert ref["found"]["size"] == 8 and ref["found"]["e_tag"] and ref["found"]["last_modified"]
    assert "changed_since_opened" not in ref and file.exists()
    assert row["model"]["view"]["camera"] == CAMERA and row["model"]["view"]["options"] == VIEW["options"]
    assert _states(client, row) == [{"index": 0, "kind": "stored", "path": PATH, "state": "ok", "scope": "shared"}]


def test_a_claim_never_becomes_what_the_server_found(client):
    _put(client, Scope.shared())
    forged = {**_ref(size=3), "found": {"size": 1}, "status": "found", "note": "x"}
    ref = _file(client, [forged], model={"refs": [{"kind": "stored", "path": "x"}], "view": {}})["model"]["refs"][0]
    assert ref["found"]["size"] == 8 and ref["claimed"] == {"size": 3} and "note" not in ref
    # Another size than the one opened: marked.
    assert ref["changed_since_opened"] is True


def test_the_keys_the_server_writes_are_not_taken_from_a_client():
    report = ir.validate_report(_feedback(model={"kind": "file", "refs": [_ref()], "view": VIEW}))
    assert report.model == {"kind": "file"}


def test_a_time_within_a_second_is_the_same_version():
    a, b = {"size": 1, "last_modified": "2026-01-01T00:00:05.900Z"}, {
        "size": 1,
        "last_modified": "2026-01-01T00:00:05+00:00",
    }
    assert not rm.is_other_version(a, b)
    assert rm.is_other_version(a, {**b, "last_modified": "2026-01-01T00:00:07+00:00"})
    assert not rm.is_other_version({"e_tag": 'W/"x"'}, {"e_tag": "x", "size": 9})
    assert not rm.is_other_version({}, b)


def test_changed_gone_and_refused(client):
    project = Scope.project(PROJECT)
    kept, gone = _put(client, Scope.shared()), _put(client, Scope.shared(), "gone.glb")
    _put(client, project, "p.glb")
    models = [
        _ref(),
        _ref("gone.glb"),
        _ref("p.glb", f"project:{PROJECT}"),
        _ref("p.glb", "project:demo"),
        {"kind": "local", "path": "mine.glb", "claimed": {"size": 5}},
        {"kind": "other", "path": "assets:a/b"},
    ]
    row = _file(client, models)
    # A slug is stored as the project it names.
    assert [r.get("scope") for r in row["model"]["refs"][2:4]] == [project.prefix()] * 2
    kept.write_bytes(b"another content")
    os.utime(kept, (time.time() + 5,) * 2)
    gone.unlink()

    changed, missing, theirs, _, local, other = _states(client, row)
    assert changed["state"] == "changed" and missing["state"] == "gone"
    assert theirs == {"index": 2, "kind": "stored", "path": "p.glb", "state": "refused", "reason": "project"}
    assert local["reason"] == "local" and other["reason"] == "not_stored"
    client.members.add("boss")
    assert _states(client, row)[2] == {
        "index": 2,
        "kind": "stored",
        "path": "p.glb",
        "state": "ok",
        "scope": f"project:{PROJECT}",
    }


def test_the_reporters_own_files_never_become_the_admins(client):
    _put(client, Scope.user("member-1"))
    _put(client, Scope.user("boss"))
    row = _file(client, [_ref(scope="user:me")])
    assert row["model"]["refs"][0]["scope"] == "users/member-1"
    assert "user:me" not in json.dumps(row["model"])
    refused = [{"index": 0, "kind": "stored", "path": PATH, "state": "refused", "reason": "personal"}]
    assert _states(client, row) == refused
    # The same answer once the file is gone: it does not say whether it is there.
    # An admin's own report opens the admin's own file.
    own = {"index": 0, "kind": "stored", "path": PATH, "state": "ok", "scope": "user:me"}
    assert _states(client, row, sub="member-1") == [own]
    (client.root / "users/member-1" / PATH).unlink()
    assert _states(client, row) == refused


@pytest.mark.parametrize(
    "scope, path",
    [
        ("user:boss", PATH),
        ("users/boss", PATH),
        ("project:99999999-2222-3333-4444-555555555555", PATH),
        ("project:unknown", PATH),
        ("corpus:audit", PATH),
        ("providers", PATH),
        ("shared", "not-there.glb"),
        ("shared", "../users/boss/" + PATH),
    ],
)
def test_what_the_reporter_cannot_read_stays_a_claim(client, scope, path):
    for s in (Scope.user("boss"), Scope.corpus("audit"), Scope.providers()):
        _put(client, s)
    (ref,) = _file(client, [_ref(path, scope)])["model"]["refs"]
    assert ref["status"] == "unverified" and "found" not in ref
    if scope != "shared":
        # Kept as text, never as a scope an admin's button would open.
        assert ref["scope"] is None and ref["scope_claimed"] == scope
        row = list(client.fdb["rows"].values())[-1]
        assert _states(client, row) == [
            {"index": 0, "kind": "stored", "path": path, "state": "refused", "reason": "unverified"}
        ]


def test_storage_that_fails_loses_no_report(client, monkeypatch):
    from ada.comms.rest.storage import Storage

    async def broken(self, scope, key):
        raise RuntimeError("no answer")

    _put(client, Scope.shared())
    with monkeypatch.context() as m:
        m.setattr(Storage, "head", broken)
        row = _file(client, [_ref()])
        assert row["model"]["refs"][0]["status"] == "unverified"
        assert _states(client, row)[0]["reason"] == "storage"
    assert _states(client, row) == [
        {"index": 0, "kind": "stored", "path": PATH, "state": "ok", "scope": "shared", "unverified": True}
    ]


def test_a_reference_that_cannot_be_read_moves_no_other(client):
    _put(client, Scope.shared())
    row = _file(client, [_ref()])
    row["model"] = {"refs": [{"kind": "stored"}, None, {"kind": "local", "path": "own.glb"}, *row["model"]["refs"]]}
    assert [(s["index"], s["path"]) for s in _states(client, row)] == [(2, "own.glb"), (3, PATH)]


def test_only_an_admin_asks_and_older_reports_answer_empty(client):
    row = _file(client, [_ref()])
    assert client.get(f"/api/admin/issue-reports/{row['id']}/models").status_code == 403
    for old in (None, {"scope": "shared", "sources": ["a.glb"]}, {"refs": "x"}, {"refs": [None, {"path": 3}]}):
        row["model"] = old
        assert _states(client, row) == []


@pytest.mark.parametrize(
    "field, value",
    [
        ("models", {}),
        ("models", [_ref()] * (rm.MODELS_MAX + 1)),
        ("models", ["x"]),
        ("models", [{"kind": "stored", "path": "a.glb"}]),
        ("models", [{"kind": "url", "path": "a.glb"}]),
        ("models", [_ref("a" * 1025)]),
        ("models", [_ref("a\nb")]),
        ("models", [_ref("")]),
        ("models", [_ref(size=-1)]),
        ("models", [_ref(size="8")]),
        ("models", [_ref(e_tag="x" * 201)]),
        ("view", []),
        ("view", {"v": 2}),
        ("view", {"v": 1, "camera": {**CAMERA, "position": [1, 2]}}),
        ("view", {"v": 1, "camera": {**CAMERA, "position": [1, 2, True]}}),
        ("view", {"v": 1, "camera": {**CAMERA, "position": [1, 2, float("nan")]}}),
        ("view", {"v": 1, "camera": {**CAMERA, "position": [1, 2, float("inf")]}}),
        ("view", {"v": 1, "camera": {**CAMERA, "position": [0, 0, 0]}}),
        ("view", {"v": 1, "planes": VIEW["planes"] * (rm.PLANES_MAX + 1)}),
        ("view", {"v": 1, "planes": [{**VIEW["planes"][0], "normal": [0, 0, 0]}]}),
        ("view", {"v": 1, "caps": {"color": "red"}}),
        ("view", {"v": 1, "options": {"showEdges": 1}}),
        ("view", {"v": 1, "appearance": {"toneMapping": "x"}}),
    ],
)
def test_bad_data_is_refused_by_the_name_of_its_field(client, field, value):
    # As a browser could write it: NaN and Infinity are not JSON, but Python reads them.
    r = client.post("/api/feedback", content=json.dumps(_item(**{field: value})))
    assert r.status_code == 422 and r.json()["missing"] == [field]
    assert not client.fdb["rows"]


def test_unknown_fields_of_the_view_are_dropped():
    extra = {**VIEW, "secret": 1, "camera": {**CAMERA, "fov": 3}, "options": {"showPerf": True, "showEdges": True}}
    view = rm.validate_view(extra)
    assert set(view) == set(VIEW) and view["camera"] == CAMERA and view["options"] == {"showEdges": True}


# ── What the issue tracker gets ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("category", ["bug", "docs"])
def test_no_name_path_scope_or_link_reaches_the_tracker(client, private, category):
    _put(client, Scope.project(PROJECT))
    client.fdb["forge"].private = private
    encoded, link = quote(PATH, safe=""), f"https://viewer.example.com/api/scopes/project:{PROJECT}/blobs/{quote(PATH)}"
    words = {
        "summary": "bracket one is torn, see BRACKET ONE.GLB",
        "what_happened": f"In {PATH} ({encoded}, {encoded.lower()}) at {link}/meta there is a hole. It stays.",
        "expected": f"{link}?token=abc closed, as https://viewer.example.com/?file={encoded}&scope=project:{PROJECT}",
        "steps": "open parts\\bracket one.glb then Bracket%20One",
    }
    row = _file(
        client,
        [_ref(scope=f"project:{PROJECT}", size=1), {"kind": "local", "path": "Desk Copy.glb"}],
        category=category,
        view=VIEW,
        env={"adapy_version": "1.2.3", "renderer": "webgpu", "gpu": "made-up card 7"},
        **words,
    )
    assert row["summary"] == words["summary"] and row["what_happened"] == words["what_happened"]
    ref = row["model"]["refs"][0]
    assert ref["status"] == "found"

    # Posted by itself, and once more by an admin, for a forge that has lost the first.
    row["post_status"] = "failed"
    client.fdb["forge"].issues.clear()
    _as(client.app, _user(sub="boss", is_admin=True))
    assert client.post(f"/api/admin/issue-reports/{row['id']}/post").json()["status"] == "posted"
    first, again = client.fdb["forge"].created
    assert (first["title"], first["body"]) == (again["title"], again["body"])
    sent = json.dumps(first).lower()
    for secret in ("bracket", "parts/", "%2f", PROJECT, "project:", "desk copy", "/blobs/", "?file", "9099a1"):
        assert secret.lower() not in sent, secret
    for value in (ref["found"]["e_tag"], ref["found"]["last_modified"]):
        assert value.strip('"').lower() not in sent
    assert "- Models referred to: 2" in first["body"]
    # What draws the view is named, as in every report.
    assert "- Renderer: `webgpu`" in first["body"] and "- Graphics card: `made-up card 7`" in first["body"]
    assert "[model] is torn, see [model]" in first["title"]
    if private and category == "bug":
        assert "there is a hole. It stays." in first["body"] and "> open [model] then [model]" in first["body"]


def test_names_are_found_in_any_form_and_other_words_are_left():
    words = rm.private_words({"refs": [_ref("a/Bräcket.v2.step.glb"), _ref("a/ab"), _ref("rig.glb")]})
    hide = lambda t: rm.hide_models(t, words)  # noqa: E731
    assert hide("BRÄCKET.V2 and Bra\u0308cket and br%c3%a4cket.v2.step.glb") == "[model] and [model] and [model]"
    assert hide(quote(quote("a/Bräcket.v2.step.glb", safe=""), safe="")) == "[model]"
    # A short name without its extension is a common word; one that has none counts as a whole word only.
    assert hide("the rig turns, rig.glb not; ab, cab") == "the rig turns, [model] not; [model], cab"
    assert hide("100% of it, %zz %e4") == "100% of it, %zz %e4"
    assert rm.hide_models("", words) == "" and rm.hide_models("kept", []) == "kept"


def test_the_beginning_of_a_name_that_a_cut_left_is_hidden():
    words = rm.private_words({"refs": [_ref("Quiet Folder/Brücket Nine.v2.glb")]})
    hide = lambda t: rm.hide_models(t, words, limit=len(t))  # noqa: E731
    name, path = "Brücket Nine.v2.glb", "Quiet Folder/Brücket Nine.v2.glb"
    for whole in (
        name,
        name.upper(),
        path,
        path.replace("/", "\\"),
        "https://viewer.invalid/x/" + name.replace(" ", "+"),
    ):
        for n in range(whole.lower().find("ü") + 3 if whole.lower().startswith("br") else 5, len(whole) + 1):
            cut = whole[:n]
            if cut.startswith("https") and n < len("https://viewer.invalid/x/") + 5:
                continue
            assert hide(f"see {cut}") == "see [model]", cut
    # Encoded, once to three times, the cut may fall inside a character.
    coded = path
    for _ in range(3):
        coded = quote(coded, safe="")
        for text in (coded, coded.lower()):
            for n in range(5, len(text) + 1):
                assert hide(f"see {text[:n]}") == "see [model]", text[:n]
    # Shorter beginnings, other endings, and beginnings that stand elsewhere are left.
    for text in ("it is quie", "the fold", "a rocket", "brück is short, 5% or 50%", "a quiet one", "Brü", "100%25"):
        assert hide(text) == text


@pytest.mark.parametrize("scope", ["user:me", f"project:{PROJECT}", "shared"])
def test_a_text_that_was_not_cut_ends_as_it_was_written(client, scope):
    forge, make = client.fdb["forge"], client.fdb["forge"].create_issue
    path = "models/kitchen cabinets.glb"
    for i, end in enumerate(("for all users", "in two projects", "in the model", "in the models", "in the kitchen")):
        words = {k: f"An export fails {end}" for k in ("summary", "what_happened", "expected", "steps")}

        async def fails(**_):
            raise RuntimeError(f"refused {end}")

        client.fdb["rows"].clear()
        forge.create_issue = make
        _file(client, [_ref(path, scope=scope)], category="bug", **words)
        issue = forge.created[i]
        assert f"An export fails {end} [" in issue["title"]
        assert issue["body"].count(f"> An export fails {end}") == 3
        client.fdb["rows"].clear()
        forge.create_issue = fails
        assert f"refused {end} (error id" in _file(client, [_ref(path, scope=scope)])["post_error"]


def test_only_a_text_of_its_whole_limit_was_cut():
    model = {"refs": [_ref("models/bracket.glb", scope="shared")]}
    facts = ir.ReportFacts.of_row({})

    def body(notes):
        texts = {"notes": notes, "expected": notes, "steps": notes}
        return fb.issue_body(
            report_id="r",
            category="bug",
            created_at=None,
            facts=facts,
            link=None,
            attachments={},
            text=texts,
            model=model,
        )

    # The path itself makes the title short enough for its end to be seen.
    start = "models/bracket.glb " * 5
    for limit, told in ((ir.SUMMARY_MAX, lambda t: fb.issue_title("bug", "r" * 8, t, model)), (ir.TEXT_MAX, body)):
        fill = start + "x" * (limit - len(start) - 6)
        assert told(fill + " model").count("x [model]") == (1 if limit == ir.SUMMARY_MAX else 3)
        assert told(fill[:-1] + " model").count("x model") == (1 if limit == ir.SUMMARY_MAX else 3), "one less"
        # A browser's field counts this character as two.
        assert "x model" not in told("\U0001f600" + fill[:-2] + " model")


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("coded", [False, True])
def test_a_name_cut_at_a_texts_limit_reaches_no_tracker(client, private, coded):
    client.fdb["forge"].private = private
    path = "Quiet Folder/Bracket Number Nine.glb"
    name = quote(path, safe="") if coded else path
    # Several names, so that the title is short once they are replaced; the last one is cut inside.
    title = " ".join([name] * 9)
    title = title[len(name) - 20 :] if (ir.SUMMARY_MAX % (len(name) + 1)) < 5 else title
    left = title[: ir.SUMMARY_MAX].rpartition(name)[2].strip()
    assert 5 <= len(left) < len(name)
    texts = {k: "x" * (ir.TEXT_MAX - 13) + " " + name for k in ("what_happened", "expected", "steps")}
    row = _file(client, [{"kind": "local", "path": path}], category="bug", summary=title, **texts)
    assert row["summary"].endswith(left) and row["steps"].endswith(name[:12])
    (issue,) = client.fdb["forge"].created
    assert issue["title"].count("[model]") == len(title[: ir.SUMMARY_MAX].split(name)) and "..." not in issue["title"]
    sent = json.dumps(issue).lower()
    assert "quiet" not in sent and "brack" not in sent
    assert issue["body"].count("x [model]") == (3 if private else 0)


def test_the_title_and_the_stored_error_are_cut_after_the_names_are_taken_out(client):
    path = "Quiet Folder/Bracket Number Nine.glb"
    for before in range(30, 80):
        title = fb.issue_title("bug", "a" * 32, "y" * before + " " + path, {"refs": [_ref(path)]})
        assert "quiet" not in title.lower() and len(title) <= len("Bug:  [aaaaaaaa]") + 80
    forge, body = client.fdb["forge"], {"path": path, "kind": "local"}

    async def fails(**_):
        raise RuntimeError("z" * 470 + " " + path)

    forge.create_issue = fails
    error = _file(client, [body])["post_error"]
    assert error.startswith("z" * 470 + " [model]") and "Quiet" not in error


def test_a_report_from_before_the_references_hides_its_names_too():
    model = {"scope": f"project:{PROJECT}", "sources": ["old/plate.ifc"], "builder": {"name": "Frame study"}}
    title = fb.issue_title("bug", "a" * 32, "Plate.ifc and frame study fail", model)
    assert title.startswith("Bug: [model] and [model] fail")
    assert rm.model_count(model) == 1 and rm.model_count(None) == 0


def test_hiding_many_long_names_is_quick():
    words = rm.private_words({"refs": [_ref("d/" * 500 + f"{i:05}.glb") for i in range(rm.MODELS_MAX)]})
    start = time.perf_counter()
    rm.hide_models("d/" * 4000, words)
    assert time.perf_counter() - start < 5
