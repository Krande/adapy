"""One small model on its way through the service: the recording in docs/explain/file_to_screen.html.

:func:`record` makes a model with adapy, starts the service on local storage as the tests here do, uploads the
file, converts it, asks for it again and fetches the result. It returns what was sent, stored and answered:
formats, keys and sizes. No times, machine paths or random ids, so two runs give the same document.

The recorder and its result (``recordings/file_to_screen.json``) are beside the REST tests, not in docs/ or
scripts/docs/: the job that can run the service does not run for a change there.
``python scripts/docs/record_file_to_screen.py`` writes the result anew.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import pathlib
import re
import shutil
import struct
import tempfile
import time

RECORDING = pathlib.Path(__file__).resolve().parent / "recordings" / "file_to_screen.json"

SCOPE = "shared"
KEY = "small_frame.ifc"
GZIP_MAGIC = b"\x1f\x8b"

#: 22 characters of IFC's base 64, the first of them 0 to 3.
_GUID = re.compile(r"'([0-3][0-9A-Za-z_$]{21})'")


def model():
    """Three beams and a plate, with made-up names."""
    import ada

    beams = [ada.Beam(f"beam_{i + 1}", (0, y, 0), (4, y, 0), "IPE200") for i, y in enumerate((0, 1, 2))]
    plate = ada.Plate("plate_1", [(0, 0), (4, 0), (4, 2), (0, 2)], 0.01)
    return ada.Assembly("small_frame") / (ada.Part("deck") / [*beams, plate])


def model_file() -> bytes:
    """The model as adapy writes it to IFC, with its random ids and its times replaced by fixed ones of the same
    length: they would change the compressed sizes a little from run to run."""
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / KEY
        model().to_ifc(path)
        text = path.read_text(encoding="utf-8")
    fixed: dict[str, str] = {}
    text = _GUID.sub(lambda m: "'" + fixed.setdefault(m[1], f"0{len(fixed):021d}") + "'", text)
    text = re.sub(r"'\d{4}-\d\d-\d\dT[^']*'", "'2000-01-01T00:00:00+00:00'", text)
    text = re.sub(r"(IFCOWNERHISTORY\(.*,)\d{10}\)", r"\g<1>0946684800)", text)
    return text.encode()


def _settings(folder: pathlib.Path):
    from ada.comms.rest.config import AuthConfig, LocalConfig, QueueConfig, Settings

    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(folder), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None, stream="ada", subject="ada.viewer.jobs.convert", kv_bucket="ada-viewer-jobs", durable="w"
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


@contextlib.contextmanager
def _one_processor(queue):
    """The conversion on one thread: on several, the objects come into the GLB in the order they get ready."""
    from ada.comms.rest.local_queue import limits_from

    before = queue.limits
    queue.configure(limits_from(1, 1))
    try:
        yield
    finally:
        queue.configure(before)


def _stored(folder: pathlib.Path, key: str) -> dict:
    """An object as it lies in the store."""
    raw = (folder / SCOPE / key).read_bytes()
    packed = raw[:2] == GZIP_MAGIC
    return {"key": key, "encoding": "gzip" if packed else "none", "size": len(raw)}


def _glb(data: bytes) -> dict:
    """What a GLB says about itself in its JSON chunk."""
    magic, version, _ = struct.unpack_from("<4sII", data)
    assert magic == b"glTF", magic
    (length,) = struct.unpack_from("<I", data, 12)
    doc = json.loads(data[20 : 20 + length])
    extras = doc["scenes"][doc.get("scene", 0)].get("extras", {})
    return {
        "format": f"GLB (glTF {version})",
        "size": len(data),
        "meshes": len(doc.get("meshes", [])),
        "extensions": sorted(doc.get("extensionsUsed", [])),
        "scene_extras": sorted(extras),
        "tree_rows": len(extras.get("id_hierarchy", {})),
        "drawn_objects": sum(len(v) for k, v in extras.items() if k.startswith("draw_ranges_")),
    }


def _until_ended(client, job_id: str) -> dict:
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        status = client.get(f"/api/convert/{job_id}").json()
        if status["status"] not in ("queued", "running"):
            return status
        time.sleep(0.1)
    raise AssertionError(f"the conversion did not end: {status}")


def _storage_for_the_import() -> None:
    """Importing the app makes one from the environment, whose folder has to exist (as in the tests here).

    That app, and any made from the environment later, uses the folder until the process ends. So a folder made
    here is removed then, and not by a forked child, which ends earlier."""
    os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
    if "ADA_VIEWER_LOCAL_PATH" in os.environ:
        return
    folder, owner = tempfile.mkdtemp(prefix="ada-test-storage-"), os.getpid()
    os.environ["ADA_VIEWER_LOCAL_PATH"] = folder
    atexit.register(lambda: os.getpid() == owner and shutil.rmtree(folder, ignore_errors=True))


def record() -> dict:
    _storage_for_the_import()

    from fastapi.testclient import TestClient

    import ada
    from ada.comms.rest import local_queue
    from ada.comms.rest.app import create_app
    from ada.comms.rest.config import WORKER_SCOPE_OWN
    from ada.comms.rest.execution_policy import default_policy, extension_of, lookup

    source = model_file()
    steps: list[dict] = []

    def step(name: str, request: str, response, **facts) -> None:
        steps.append({"step": name, "request": request, "status": response.status_code, **facts})

    with tempfile.TemporaryDirectory(prefix="ada-recording-") as tmp:
        folder = pathlib.Path(tmp)
        app = create_app(_settings(folder))
        with TestClient(app) as client, _one_processor(local_queue.queue):
            scope = f"/api/scopes/{SCOPE}"

            r = client.put(f"{scope}/blobs/{KEY}", content=source)
            step("upload", "PUT /api/scopes/{scope}/blobs/{key}", r, stored=_stored(folder, KEY))

            r = client.post(f"{scope}/upload-url", json={"key": KEY, "size": len(source)})
            step("upload_link", "POST /api/scopes/{scope}/upload-url", r)

            r = client.get(f"{scope}/derived", params={"source": KEY})
            answer = r.json()
            step("lookup_before", "GET /api/scopes/{scope}/derived", r, valid=answer["valid"], reason=answer["reason"])

            r = client.post(f"{scope}/convert", json={"source_key": KEY, "target_format": "glb"})
            job = r.json()
            assert r.status_code == 202, job
            derived = job["derived_key"]
            step("convert", "POST /api/scopes/{scope}/convert", r, cached=job["cached"], derived_key=derived)

            ended = _until_ended(client, job["job_id"])
            assert ended["status"] == "done", ended
            files = sorted(p for p in (folder / SCOPE).rglob("*") if p.is_file())
            made = [_stored(folder, p.relative_to(folder / SCOPE).as_posix()) for p in files if p.name != KEY]
            for entry in made:
                if job["job_id"] in entry["key"]:  # the job's log: its name is random, and its text holds times
                    entry["key"] = entry["key"].replace(job["job_id"], "{job_id}")
                    del entry["size"]
            step(
                "poll",
                "GET /api/convert/{job_id}",
                client.get(f"/api/convert/{job['job_id']}"),
                job_status=ended["status"],
                # The first part only: the rest is random.
                job_id_prefix=job["job_id"].split("-")[0] + "-",
                stored=made,
            )

            r = client.post(f"{scope}/convert", json={"source_key": KEY, "target_format": "glb"})
            step("convert_again", "POST /api/scopes/{scope}/convert", r, cached=r.json()["cached"])

            r = client.get(f"{scope}/derived", params={"source": KEY})
            step("lookup_after", "GET /api/scopes/{scope}/derived", r, valid=r.json()["valid"])

            r = client.post(f"{scope}/download-url", json={"key": derived})
            step("download_link", "POST /api/scopes/{scope}/download-url", r)

            r = client.get(f"{scope}/blobs/{derived}")
            step(
                "fetch",
                "GET /api/scopes/{scope}/blobs/{key}",
                r,
                content_encoding=r.headers.get("content-encoding", "none"),
                glb=_glb(r.content),
            )

            # The transport decides whether an own worker goes first: this server's says what it runs.
            own = default_policy(WORKER_SCOPE_OWN, supports=app.state.rest.jobs.supports)

    extension = extension_of(KEY)
    head = source[:4000].decode()
    return {
        "adapy_version": ada.__version__,
        "server": "local storage, no queue, no database, no sign-in",
        "model": {
            "name": "small_frame",
            "beams": 3,
            "plates": 1,
            "key": KEY,
            "format": re.search(r"FILE_SCHEMA\(\('(\w+)'\)\)", head)[1],
            "size": len(source),
        },
        "engines": {"shared": lookup(default_policy(), "read", extension), "own": lookup(own, "read", extension)},
        "steps": steps,
    }


def dumps(recording: dict) -> str:
    return json.dumps(recording, indent=2, ensure_ascii=False) + "\n"
