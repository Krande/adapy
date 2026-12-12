"""``POST /api/rpc``: the FlatBuffers envelope the viewer sends over REST.

A body the server cannot read is the client's error (400), and a failure inside the server is a
500 that does not echo the exception to the client.
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

import pytest
from fastapi.testclient import TestClient

import flatbuffers
from ada.comms.fb.wsock import Message
from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import CommandTypeDC, MessageDC, TargetTypeDC
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.rest import handlers
from ada.comms.rest.app import create_app
from ada.comms.rest.config import AuthConfig, LocalConfig, QueueConfig, Settings

OCTET = {"Content-Type": "application/octet-stream"}


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(url=None, stream="ada", subject="ada.viewer.jobs.convert", kv_bucket="kv", durable="d"),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )
    with TestClient(create_app(settings)) as c:
        yield c


def _rpc(client: TestClient, command: CommandTypeDC, request_id: str = "r-1"):
    body = serialize_root_message(
        MessageDC(
            instance_id=7,
            command_type=command,
            target_group=TargetTypeDC.SERVER,
            client_type=TargetTypeDC.WEB,
            request_id=request_id,
        )
    )
    return client.post("/api/rpc", content=body, headers=OCTET)


def test_server_info_round_trips_with_the_request_id(client):
    r = _rpc(client, CommandTypeDC.GET_SERVER_INFO)
    assert r.status_code == 200, r.text
    reply = deserialize_root_message(r.content)
    assert reply.command_type == CommandTypeDC.SERVER_REPLY
    assert reply.request_id == "r-1"
    assert reply.target_id == 7


def test_listing_an_empty_scope(client):
    r = _rpc(client, CommandTypeDC.LIST_FILE_OBJECTS)
    assert r.status_code == 200, r.text
    reply = deserialize_root_message(r.content)
    assert reply.request_id == "r-1"
    assert not reply.server_reply.file_objects


def test_an_unsupported_command_is_an_error_reply(client):
    r = _rpc(client, CommandTypeDC.RUN_PROCEDURE)
    assert r.status_code == 200, r.text
    reply = deserialize_root_message(r.content)
    assert reply.command_type == CommandTypeDC.ERROR
    assert reply.request_id == "r-1"


def _unknown_command() -> bytes:
    b = flatbuffers.Builder(64)
    Message.MessageStart(b)
    Message.MessageAddInstanceId(b, 7)
    Message.MessageAddCommandType(b, 120)
    b.Finish(Message.MessageEnd(b))
    return bytes(b.Output())


@pytest.mark.parametrize(
    "body",
    [_unknown_command(), b"\x01\x02\x03", serialize_root_message(MessageDC(command_type=CommandTypeDC.PING))[:6]],
    ids=["unknown-command", "garbage", "truncated"],
)
def test_a_malformed_envelope_is_a_400(client, body):
    r = client.post("/api/rpc", content=body, headers=OCTET)
    assert r.status_code == 400, r.text
    assert "unreadable message" in r.json()["detail"]


def test_an_empty_body_is_a_400(client):
    assert client.post("/api/rpc", content=b"", headers=OCTET).status_code == 400


def test_a_server_failure_is_a_500_without_its_details(client, monkeypatch):
    async def boom(self):
        raise RuntimeError("secret internals /srv/data")

    monkeypatch.setattr(handlers._RestCommands, "list_file_objects", boom)
    r = _rpc(client, CommandTypeDC.LIST_FILE_OBJECTS)
    assert r.status_code == 500
    assert "secret" not in r.text
