"""The local bridge end to end: ``ada client start`` (``BridgeClient``) against a studio, a viewer
asking it to run an action, the progress and the outcome coming back; pairing on a studio with
login; and who may reach whose computer.

The studio is the real REST app served by uvicorn on a free port; its ``current_user`` is replaced by
one that reads ``X-Test-User`` (the signed-in viewer) and otherwise falls through to the real
bridge-credential check, so the pairing path runs as it does in production.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import tempfile
import threading
import time

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-local-bridge-"))

import pytest  # noqa: E402

uvicorn = pytest.importorskip("uvicorn")
pytest.importorskip("websockets")

from fastapi import HTTPException, Request  # noqa: E402

from ada.comms.fb_wrap_model_gen import CommandTypeDC  # noqa: E402
from ada.comms.local_bridge import ActionError, LocalAction  # noqa: E402
from ada.comms.local_bridge.client import (  # noqa: E402
    BridgeClient,
    CredentialStore,
    StateFile,
    http_json,
)
from ada.comms.rest import auth as auth_module  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.auth import User  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.local_bridge import (  # noqa: E402
    BridgeError,
    LocalBridgeHub,
    credential_user,
)
from ada.comms.viewer_wire import command_message, payload_of, read  # noqa: E402

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["studio_url", "run_id", "mode"],
    "properties": {
        "studio_url": {"type": "string", "minLength": 1},
        "run_id": {"type": "string", "minLength": 1, "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]*$"},
        "mode": {"type": "string", "enum": ["input_only", "with_partitions"], "default": "with_partitions"},
        "output_dir": {"type": "string", "maxLength": 1024},
    },
}
SEEN: list[dict] = []


def _mock_open(params, ctx):
    SEEN.append(params)
    ctx.progress("Downloading run", fraction=0.3)
    if params["run_id"] == "fails":
        raise ActionError("no such run")
    if params["run_id"] == "reads":
        ctx.progress(f"got {len(ctx.studio_get('/api/local-bridge/clients'))} bytes")
    ctx.progress("Opening CAE", fraction=0.9)
    return {"output_path": f"{params.get('output_dir') or 'out'}/{params['run_id']}.cae", "message": "opened"}


MOCK = LocalAction("test.cae.open_partition", "Open in CAE (mock)", "mock", SCHEMA, _mock_open)


def _user(sub: str) -> User:
    return User(sub=sub, email=f"{sub}@example.invalid", display_name=sub, groups=frozenset(), is_admin=True)


USERS = {"alice": _user("alice"), "bob": _user("bob")}


def _settings(tmp_path) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(url=None, stream="ada", subject="ada.viewer.jobs.convert", kv_bucket="b", durable="d"),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
        viewer_control="off",
    )


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Studio:
    """The REST app on a free port. ``login=True``: a request needs ``X-Test-User`` or a bridge
    credential (the production shape); ``login=False``: every caller is alice (auth off)."""

    def __init__(self, tmp_path, login: bool) -> None:
        (tmp_path / "store").mkdir(exist_ok=True)
        self.app = create_app(_settings(tmp_path / "store"))

        async def who(request: Request) -> User:
            name = request.headers.get("X-Test-User")
            if name:
                return USERS[name]
            auth = request.headers.get("Authorization", "")
            if auth.startswith("Bearer adabridge_"):
                return credential_user(request, auth.split(" ", 1)[1])
            if not login:
                return USERS["alice"]
            raise HTTPException(status_code=401, detail="missing bearer token")

        self.app.dependency_overrides[auth_module.current_user] = who
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.time() + 20
        while not self.server.started:
            assert time.time() < deadline, "the studio did not start"
            time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(10)

    def call(self, method: str, path: str, body=None, user: str | None = "alice", headers=None):
        h = {"X-Test-User": user} if user else {}
        return http_json(method, self.url + path, body, {**h, **(headers or {})})


class Bridge:
    """A ``BridgeClient`` running on its own loop in a thread."""

    def __init__(
        self, studio: Studio, *, approve=True, auto=(), creds=None, out=None, token=None, work_root=None
    ) -> None:
        self.lines: list[str] = []
        self.asked: list[tuple] = []

        async def confirm(rid, action, params):
            self.asked.append((action, params))
            return approve

        self.client = BridgeClient(
            studio.url,
            {MOCK.name: MOCK},
            confirm=confirm,
            auto_approve=set(auto),
            out=out or self.lines.append,
            credentials=creds or CredentialStore(use_keyring=False),
            token=token,
            work_root=work_root,
        )
        self.loop = asyncio.new_event_loop()
        self.rc: int | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.rc = self.loop.run_until_complete(self.client.run())

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.loop.call_soon_threadsafe(self.client.stopping.set)
        self.thread.join(15)


def _wait_clients(studio: Studio, n: int = 1, user: str = "alice") -> list[dict]:
    deadline = time.time() + 20
    while time.time() < deadline:
        status, body = studio.call("GET", "/api/local-bridge/clients", user=user)
        count_ok = len(body.get("clients", ())) == n if n == 0 else len(body.get("clients", ())) >= n
        if status == 200 and count_ok and all(c["actions"] for c in body["clients"]):
            return body["clients"]
        time.sleep(0.1)
    raise AssertionError("the bridge did not connect")


def _until_final(studio: Studio, rid: str, user: str = "alice") -> tuple[dict, list[dict]]:
    events: list[dict] = []
    after = 0
    deadline = time.time() + 30
    while time.time() < deadline:
        status, body = studio.call("GET", f"/api/local-bridge/requests/{rid}?after={after}&wait_s=5", user=user)
        assert status == 200, body
        events += body["events"]
        after = body["next"]
        if body["final"]:
            return body, events
    raise AssertionError("the request did not finish")


@pytest.fixture(autouse=True)
def _clear():
    SEEN.clear()


# ── end to end, auth off (local dev) ───────────────────────────────────────────────────────────


def test_dev_studio_runs_an_approved_action_and_streams_progress(tmp_path):
    root = (tmp_path / "work").resolve()
    with Studio(tmp_path, login=False) as studio, Bridge(studio, work_root=root) as bridge:
        (client,) = _wait_clients(studio)
        assert [a["name"] for a in client["actions"]] == [MOCK.name]
        assert client["actions"][0]["params_schema"] == SCHEMA
        status, req = studio.call(
            "POST",
            "/api/local-bridge/requests",
            {"action": MOCK.name, "params": {"run_id": "r42", "mode": "input_only", "output_dir": "out"}},
        )
        assert status == 200, req
        final, events = _until_final(studio, req["request_id"])
        assert final["status"] == "done", final
        out = str(root / "out")
        assert final["result"] == {"output_path": f"{out}/r42.cae", "message": "opened"}
        statuses = [e["status"] for e in events]
        assert statuses[0] == "awaiting_approval" and "running" in statuses
        assert [e["message"] for e in events if e["status"] == "progress"] == ["Downloading run", "Opening CAE"]
        assert [e.get("fraction") for e in events if e["status"] == "progress"] == [0.3, 0.9]
        # The bridge filled studio_url in with the studio it is connected to, and the user was asked.
        # The output folder the page named was taken inside the bridge's work root.
        assert SEEN == [{"run_id": "r42", "mode": "input_only", "output_dir": out, "studio_url": studio.url}]
        assert bridge.asked and bridge.asked[0][0] == MOCK.name
        assert any("Request: Open in CAE (mock)" in line for line in bridge.lines)


def test_refused_locally_failed_and_auto_approved(tmp_path):
    with Studio(tmp_path, login=False) as studio:
        with Bridge(studio, approve=False) as bridge:
            _wait_clients(studio)
            _, req = studio.call(
                "POST", "/api/local-bridge/requests", {"action": MOCK.name, "params": {"run_id": "r1"}}
            )
            final, _ = _until_final(studio, req["request_id"])
            assert final["status"] == "rejected" and SEEN == []
        _wait_clients(studio, 0)
        with Bridge(studio, approve=False, auto=[MOCK.name]) as bridge:
            _wait_clients(studio)
            _, req = studio.call(
                "POST", "/api/local-bridge/requests", {"action": MOCK.name, "params": {"run_id": "fails"}}
            )
            final, _ = _until_final(studio, req["request_id"])
            assert final["status"] == "error" and final["error"] == "no such run"
            assert bridge.asked == []  # auto-approved: never asked


def test_a_page_cannot_choose_where_the_computer_writes(tmp_path):
    """Even auto-approved, an output folder outside the bridge's work root is refused on the computer,
    before the action runs: a page names a folder, the user decides where folders may be."""
    root = (tmp_path / "work").resolve()
    outside = str((tmp_path / "elsewhere").resolve())
    with Studio(tmp_path, login=False) as studio, Bridge(studio, auto=[MOCK.name], work_root=root) as bridge:
        _wait_clients(studio)
        for bad in (outside, "../escape", f"{root}/../escape"):
            _, req = studio.call(
                "POST",
                "/api/local-bridge/requests",
                {"action": MOCK.name, "params": {"run_id": "r1", "output_dir": bad}},
            )
            final, _ = _until_final(studio, req["request_id"])
            assert final["status"] == "error", (bad, final)
            assert "outside this bridge's work root" in final["error"]
        assert SEEN == []
        assert not (tmp_path / "elsewhere").exists() and not (tmp_path / "escape").exists()
        assert bridge.asked == []


def test_the_studio_refuses_bad_params_and_unknown_actions_before_the_computer(tmp_path):
    with Studio(tmp_path, login=False) as studio, Bridge(studio):
        _wait_clients(studio)
        status, body = studio.call(
            "POST", "/api/local-bridge/requests", {"action": MOCK.name, "params": {"run_id": "r1", "cmd": "calc.exe"}}
        )
        assert status == 400 and any("cmd: not allowed" in e for e in body["detail"])
        status, _ = studio.call("POST", "/api/local-bridge/requests", {"action": "os.system", "params": {}})
        assert status == 404
        assert SEEN == []


def test_the_bridge_refuses_what_the_studio_should_not_send():
    """A request the studio's checks missed (an unknown action, bad params) is refused on the
    computer too: the fake studio socket below sends them straight down."""
    sent: list = []

    class FakeWS:
        def __init__(self, inbox):
            self.inbox = list(inbox)

        async def send(self, data):
            sent.append(read(data))

        async def recv(self):
            if self.inbox:
                return self.inbox.pop(0)
            await asyncio.sleep(3600)

        async def close(self):
            pass

    asked = []

    async def confirm(*a):
        asked.append(a)
        return True

    async def go():
        client = BridgeClient(
            "http://studio.invalid",
            {MOCK.name: MOCK},
            confirm=confirm,
            out=lambda m: None,
            credentials=CredentialStore(use_keyring=False),
        )
        ws = FakeWS(
            [
                command_message("r1", {"kind": "run", "action": "os.system", "params": {"cmd": "x"}}),
                command_message("r2", {"kind": "run", "action": MOCK.name, "params": {"run_id": "../x"}}),
                command_message("r3", {"kind": "run", "action": MOCK.name, "params": {"run_id": "ok1"}}),
            ]
        )
        task = asyncio.create_task(client._serve(ws))
        for _ in range(200):
            if sum(m.command_type == CommandTypeDC.VIEWER_ANSWER for m in sent) == 3:
                break
            await asyncio.sleep(0.02)
        client.stopping.set()
        await asyncio.wait_for(task, 5)

    asyncio.run(go())
    hello = payload_of(sent[0])
    assert sent[0].command_type == CommandTypeDC.VIEWER_STATE and hello["kind"] == "hello"
    assert [a["name"] for a in hello["actions"]] == [MOCK.name]
    answers = {m.request_id: payload_of(m) for m in sent if m.command_type == CommandTypeDC.VIEWER_ANSWER}
    assert answers["r1"]["status"] == "error" and "unknown action" in answers["r1"]["error"]
    assert answers["r2"]["status"] == "error" and "invalid params" in answers["r2"]["error"]
    assert answers["r3"]["status"] == "done"
    assert len(asked) == 1 and SEEN[0]["studio_url"] == "http://studio.invalid"


# ── pairing (studio with login) ────────────────────────────────────────────────────────────────


def test_pairing_binds_the_bridge_to_the_user_who_entered_the_code(tmp_path):
    with Studio(tmp_path, login=True) as studio:
        code: dict = {}

        def out(line: str):
            bridge.lines.append(line)
            stripped = line.strip()
            if len(stripped) == 9 and stripped[4] == "-":
                code["c"] = stripped

        bridge = Bridge(studio, out=lambda line: out(line))
        with bridge:
            deadline = time.time() + 20
            while "c" not in code:
                assert time.time() < deadline, bridge.lines
                time.sleep(0.05)
            # A wrong code is refused; bob does not see alice's computer.
            assert studio.call("POST", "/api/local-bridge/pair/confirm", {"code": "AAAA-AAAA"})[0] == 404
            status, _ = studio.call("POST", "/api/local-bridge/pair/confirm", {"code": code["c"].lower()})
            assert status == 200
            (client,) = _wait_clients(studio)
            assert studio.call("GET", "/api/local-bridge/clients", user="bob")[1]["clients"] == []
            assert any("Paired as alice@example.invalid" in line for line in bridge.lines)
            # No secret reached the terminal.
            cred = bridge.client.credentials.get(studio.url)
            assert cred and cred.startswith("adabridge_")
            assert not any(cred in line for line in bridge.lines)
            # bob cannot drive it.
            status, _ = studio.call(
                "POST", "/api/local-bridge/requests", {"action": MOCK.name, "params": {"run_id": "r1"}}, user="bob"
            )
            assert status == 404
            # The action's studio_get uses the credential (read-only GET is allowed).
            _, req = studio.call(
                "POST", "/api/local-bridge/requests", {"action": MOCK.name, "params": {"run_id": "reads"}}
            )
            final, events = _until_final(studio, req["request_id"])
            assert final["status"] == "done", final
            assert any(e.get("message", "").startswith("got ") for e in events)
            # The credential is read-only: it cannot POST a request itself.
            status, _ = studio.call(
                "POST",
                "/api/local-bridge/requests",
                {"action": MOCK.name, "params": {"run_id": "r1"}},
                user=None,
                headers={"Authorization": f"Bearer {cred}"},
            )
            assert status == 403
            # Revoking disconnects the bridge and kills the credential.
            assert studio.call("POST", "/api/local-bridge/revoke")[1]["revoked"] == 1
            assert (
                studio.call("GET", "/api/local-bridge/clients", user=None, headers={"Authorization": f"Bearer {cred}"})[
                    0
                ]
                == 401
            )


# ── the hub alone ──────────────────────────────────────────────────────────────────────────────


def test_hub_pairing_limits_and_expiry():
    now = [1000.0]
    hub = LocalBridgeHub(clock=lambda: now[0])
    alice = USERS["alice"]
    start = hub.pair_start({"host": "pc"})
    assert hub.pair_poll(start["device_code"]) == {"status": "pending"}
    assert hub.pair_poll("not-a-code") == {"status": "expired"}
    for _ in range(10):
        with pytest.raises(BridgeError):
            hub.pair_confirm(alice, "ZZZZ-ZZZZ")
    with pytest.raises(BridgeError) as e:
        hub.pair_confirm(alice, start["user_code"])
    assert e.value.status == 429  # too many wrong codes, even for the right one
    now[0] += 700  # the failures age out; the pairing expired too
    with pytest.raises(BridgeError):
        hub.pair_confirm(alice, start["user_code"])
    start = hub.pair_start()
    hub.pair_confirm(alice, start["user_code"])
    got = hub.pair_poll(start["device_code"])
    assert got["status"] == "ok" and hub.credential_owner(got["credential"]).sub == "alice"
    assert hub.pair_poll(start["device_code"]) == {"status": "expired"}  # only once
    now[0] += 13 * 3600
    assert hub.credential_owner(got["credential"]) is None


def test_hub_ticket_is_single_use():
    hub = LocalBridgeHub()
    t = hub.mint_ticket("alice")
    assert hub.redeem_ticket(t) == "alice"
    assert hub.redeem_ticket(t) is None


def test_state_file_round_trip(tmp_path):
    state = StateFile(tmp_path)
    assert state.read() is None
    state.write({"pid": 1, "studio": "http://s"})
    info = state.read()
    assert info["alive"] and info["studio"] == "http://s" and "token" not in json.dumps(info)
    state.request_stop()
    assert state.stop_requested()
    state.clear()
    assert state.read() is None and not state.stop_requested()


def test_cli_parses_the_client_commands():
    from ada_cli.main import _build_parser

    args = _build_parser().parse_args(
        ["client", "start", "--studio", "http://localhost:8000", "--auto-approve", "a.b", "--auto-approve", "c.d"]
    )
    assert args.auto_approve == ["a.b", "c.d"] and args.studio == "http://localhost:8000"
    assert _build_parser().parse_args(["client", "status"]).func.__name__ == "cmd_status"
    assert _build_parser().parse_args(["client", "stop"]).func.__name__ == "cmd_stop"
