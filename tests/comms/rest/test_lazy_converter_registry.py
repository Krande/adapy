"""The converter registry fills on first use, not at import.

Registering the built-in converters builds option schemas that ask adacpp which tessellation tracks
it compiled -- which imports adacpp, and with it gmsh's native library. That used to happen on
``import ada.comms.rest.queue``, so every worker (whatever its pool) and every probe that only
wanted ``capability_token`` loaded the whole native CAD stack, and a broken native library took
all of them down at startup.

Each check runs in a FRESH interpreter: this test session has long since imported adacpp (the root
conftest asks which CAD backends exist), so ``sys.modules`` here says nothing about what an import
costs.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap

import pytest

pytest.importorskip("nats")
pytest.importorskip("asyncpg")

#: The native stacks a worker that never converts must not load at startup. ``ada.fem.meshing``
#: imports the ``gmsh`` Python package at module level, so it must stay off these paths too.
NATIVE = ("adacpp", "gmsh", "ada.fem.meshing")


def _run(*parts: str, env: dict[str, str] | None = None) -> dict:
    """Run the code ``parts`` (each dedented on its own) in a fresh interpreter with this session's
    import path; return the JSON it prints on its last line."""
    code = "\n".join(textwrap.dedent(p) for p in parts)
    child_env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    for name in ("ADA_WORKER_CAPABILITIES", "ADA_WORKER_BASE_CONVERSIONS", "ADA_WORKER_EXT_ALLOW"):
        child_env.pop(name, None)
    child_env.update(env or {})
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=child_env,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stderr[-4000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


_REPORT = """
import json, sys
from ada.comms.rest.converters.registry import ConverterRegistry
print(json.dumps({
    "loaded": [m for m in %r if m in sys.modules],
    "populated": ConverterRegistry._populated,
    "entries": len(ConverterRegistry._entries),
    **globals().get("extra", {}),
}))
""" % (
    NATIVE,
)


def test_capability_token_loads_no_native_stack_and_registers_nothing():
    out = _run(
        """
        import ada.comms.rest.queue as q
        assert q.capability_token("cad-Site A") == q.capability_token("CAD-site a")
        """,
        _REPORT,
    )
    assert out["loaded"] == []
    assert out["populated"] is False and out["entries"] == 0


def test_the_worker_imports_load_no_native_stack():
    out = _run(
        """
        import ada.comms.rest.worker
        import ada.comms.rest.worker.loop
        """,
        _REPORT,
    )
    assert out["loaded"] == []
    assert out["populated"] is False


_REGISTRATION = """
import asyncio, json, sys

from ada.comms.rest.worker.registration import build_registration


class _Queue:
    payload = {}
    docs = {}

    async def set_meta(self, *a, **k):
        return None

    async def get_meta(self, *a, **k):
        return None

    async def register_worker(self, worker_id, payload):
        _Queue.payload = payload

    async def put_template_doc(self, doc_hash, doc):
        _Queue.docs[doc_hash] = doc
        return True

    async def get_template_doc(self, doc_hash):
        return _Queue.docs.get(doc_hash)


async def _main():
    reg = await build_registration(_Queue())
    await reg.publish()


asyncio.run(_main())
p = _Queue.payload
extra = {
    "conversions": p["conversions"],
    "source_exts": p["source_exts"],
    "clash_passes": sorted(e["name"] for e in p["clash_passes"]),
    "clash_checkers": sorted(e["name"] for e in p["clash_checkers"]),
}
"""


def test_a_worker_scoped_to_a_plugin_pool_starts_without_the_native_stack():
    out = _run(
        _REGISTRATION,
        _REPORT,
        env={"ADA_WORKER_CAPABILITIES": "some-plugin", "ADA_WORKER_BASE_CONVERSIONS": "false"},
    )
    assert out["loaded"] == []
    assert out["populated"] is False
    assert out["conversions"] == []
    # Core's clash passes run on the default pool, which this worker does not serve.
    assert "convex-contact" not in out["clash_passes"]


def test_a_conversion_pool_advertises_what_an_eagerly_populated_registry_did():
    """The lazy registry fills at the advertisement itself, and advertises exactly the matrix a
    registry populated up front (the old import-time behaviour) does."""
    env = {"ADA_WORKER_CAPABILITIES": "base"}
    lazy = _run(_REGISTRATION, _REPORT, env=env)
    eager = _run(
        "from ada.comms.rest.converters.registry import ConverterRegistry\n" "ConverterRegistry.ensure_populated()\n",
        _REGISTRATION,
        _REPORT,
        env=env,
    )
    assert lazy["populated"] is True
    assert lazy["conversions"] == eager["conversions"]
    assert lazy["source_exts"] == eager["source_exts"]
    assert lazy["clash_passes"] == eager["clash_passes"]
    assert lazy["clash_checkers"] == eager["clash_checkers"]
    by_from = {row["from"]: row for row in lazy["conversions"]}
    assert "glb" in by_from[".step"]["to"]
    assert any(o["name"] == "step_glb_pipeline" for o in by_from[".step"]["options"]["glb"])


def test_a_conversion_in_a_fresh_process_finds_its_converter(tmp_path):
    src = tmp_path / "model.glb"
    src.write_bytes(b"glTF\x02\x00\x00\x00" + b"\x00" * 16)
    out = _run(
        f"""
        import pathlib
        from ada.comms.rest import converter
        result = converter.convert(pathlib.Path({str(src)!r}), "x/model.glb", "glb")
        assert converter.result_bytes(result) == pathlib.Path({str(src)!r}).read_bytes()
        assert "glb" in converter.TARGET_FORMATS and ".step" in converter.LEGACY_CONVERT_EXTS
        assert "glb" in converter.supported_targets_for("x/a.step")
        """,
        _REPORT,
    )
    assert out["populated"] is True and out["entries"] > 0
    # Filling the registry probes adacpp, but meshes nothing: the gmsh package stays unloaded.
    assert "gmsh" not in out["loaded"] and "ada.fem.meshing" not in out["loaded"]


def test_a_pair_registered_before_first_use_still_overrides_the_builtin():
    """A plugin registering a pair before anything read the registry keeps its override: the
    built-ins used to register at import, so a plugin's registration always landed after them."""
    out = _run(
        """
        from ada.comms.rest.converters.registry import ConverterRegistry

        def mine(src, on_progress, **_):
            return b"mine"

        ConverterRegistry.register(".glb", "glb", mine)
        assert ConverterRegistry._populated is False
        assert ConverterRegistry.lookup(".glb", "glb") is mine
        assert ConverterRegistry.lookup(".step", "glb") is not None
        """,
        _REPORT,
    )
    assert out["populated"] is True


def test_population_is_once_per_process_and_thread_safe():
    out = _run(
        """
        import threading
        from ada.comms.rest import converters
        from ada.comms.rest.converters.registry import ConverterRegistry

        calls = []
        real = converters.populate

        def counting():
            calls.append(1)
            real()

        converters.populate = counting
        barrier = threading.Barrier(8)
        seen = []

        def read():
            barrier.wait()
            seen.append(len(ConverterRegistry.matrix()))

        threads = [threading.Thread(target=read) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(calls) == 1, calls
        assert len(set(seen)) == 1 and seen[0] > 0, seen
        """,
        _REPORT,
    )
    assert out["populated"] is True
