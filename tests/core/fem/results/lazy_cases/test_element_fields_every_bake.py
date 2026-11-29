"""An element field holds the same value for every element whichever bake made it.

The worker bakes a SIN from its path (:func:`bake_fea_artefacts_from_source`); the browser
streams it (``run_stream("fea")``: the first stored case) and bakes the other stored cases
on request (``run_stream("fea_case")``: a case overlay). The viewer paints a case's blob
through the base bake's element labels, so for every element field -- shells and beams,
the three-node curved beams (BTSS) among them -- each element's values must be the worker
bake's, whichever of the three wrote the blob. A deck of mostly BTSS beams whose forces the
reader dropped painted most of its beams grey in every bake.
"""

from __future__ import annotations

import json
import pathlib

import numpy as np
import pytest

from ada.cadit import wasm_convert
from ada.fem.results.artefacts import bake_fea_artefacts_from_source, read_manifest
from ada.fem.results.artefacts.combine import CASE_OVERLAY_NAME

from .synthetic_sin import build_synthetic_deck

N_CURVED = 6


class _Fetcher:
    def __init__(self, path: pathlib.Path) -> None:
        self._data = path.read_bytes()

    def size(self) -> int:
        return len(self._data)

    def fetch(self, offset: int, length: int) -> bytes:
        return self._data[offset : offset + length]

    def close(self) -> None:
        pass


class _DirSink:
    def __init__(self, root: pathlib.Path) -> None:
        self.root = root

    def __call__(self, name: str, data) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes(data))


@pytest.fixture(scope="module")
def bakes(tmp_path_factory):
    root = tmp_path_factory.mktemp("elem-fields-every-bake")
    deck = build_synthetic_deck(root / "deck.SIN", n_real=3, n_complex=0, n_combinations=2, n_curved_beams=N_CURVED)
    worker = root / "worker"
    bake_fea_artefacts_from_source(deck.path, worker, lazy_combinations=False)
    browser = root / "browser"
    wasm_convert.run_stream("fea", "sin", "glb", _Fetcher(deck.path), upload=_DirSink(browser), src_key="deck.sin")
    base = read_manifest(browser / "fea.manifest.json")
    case = next(e for e in base["combination_steps"] if e.get("stored"))
    out = json.loads(
        wasm_convert.run_stream(
            "fea_case",
            "sin",
            "glb",
            _Fetcher(deck.path),
            upload=_DirSink(browser),
            manifest=json.dumps(base),
            case=case["n"],
        )
    )
    return deck, worker, browser, base, int(case["n"]), browser / "cases" / out["case_dir"]


def _per_element(root: pathlib.Path, manifest: dict, name: str, step_value: float, case_dir=None) -> dict:
    """``(elem_type, label) -> (n_ips, n_components)`` as the viewer pairs them: the base
    bucket's labels, and the blob of the base bake or of the case overlay."""
    field = next(f for f in manifest["fields"] if f["name_canonical"] == name)
    n_comp = len(field["components"])
    if case_dir is not None:
        overlay = json.loads((case_dir / CASE_OVERLAY_NAME).read_text(encoding="utf-8"))
        blobs = {
            pt["elem_type"]: pt["blob"]
            for f in overlay["fields"]
            if f["name_canonical"] == name
            for pt in f["per_type"]
        }
        blob_root, step_i = case_dir, 0
    else:
        blobs = {pt["elem_type"]: pt["blob"] for pt in field["per_type"]}
        blob_root = root
        step_i = next(s["i"] for s in field["steps"] if float(s["value"]) == float(step_value))
    out = {}
    for bucket in field["per_type"]:
        blob = blobs[bucket["elem_type"]]
        with open(blob_root / blob["url"], "rb") as f:
            f.seek(blob["header_bytes"] + step_i * blob["stride_bytes"])
            raw = np.frombuffer(f.read(blob["stride_bytes"]), dtype="<f4")
        values = raw.reshape(bucket["n_elements"], bucket["n_ips"], n_comp)
        for label, v in zip(bucket["element_labels"], values):
            out[(bucket["elem_type"], int(label))] = v
    return out


def _element_fields(manifest: dict) -> list[str]:
    return [f["name_canonical"] for f in manifest["fields"] if f.get("per_type") and f.get("category") != "property"]


def _line_elements(manifest: dict) -> set[tuple[str, int]]:
    """Every line element of the mesh, by the section property every beam carries."""
    section = next(f for f in manifest["fields"] if f["name_canonical"] == "props.section")
    return {
        (b["elem_type"], int(label))
        for b in section["per_type"]
        if b["elem_type"].startswith("line")
        for label in b["element_labels"]
    }


def test_every_beam_has_its_section_forces(bakes):
    deck, worker, browser, base, _, _ = bakes
    for manifest in (read_manifest(worker / "fea.manifest.json"), base):
        lines = _line_elements(manifest)
        assert sum(1 for t, _ in lines if t == "line3") == deck.n_curved_beams == N_CURVED
        for name in ("sesam.element_average.g_force", "sesam.elements.g_force", "sesam.element_average.b_stress"):
            field = next(f for f in manifest["fields"] if f["name_canonical"] == name)
            have = {(b["elem_type"], int(label)) for b in field["per_type"] for label in b["element_labels"]}
            assert lines <= have, f"{name}: no value for {sorted(lines - have)[:5]}"


@pytest.mark.parametrize("which", ["browser base bake", "case overlay"])
def test_element_values_equal_the_worker_bake(bakes, which):
    deck, worker, browser, base, case_n, case_dir = bakes
    worker_manifest = read_manifest(worker / "fea.manifest.json")
    step = float(deck.basics[0]) if which == "browser base bake" else float(case_n)
    names = _element_fields(base)
    assert names
    kinds: set[str] = set()
    for name in names:
        want = _per_element(worker, worker_manifest, name, step)
        got = _per_element(browser, base, name, step, case_dir if which == "case overlay" else None)
        assert got.keys() == want.keys(), name
        for key, v in got.items():
            np.testing.assert_array_equal(v, want[key], err_msg=f"{which} {name} {key}")
            kinds.add(key[0])
    # Shells and both kinds of beam were compared.
    assert {"line", "line3"} <= kinds
    assert kinds - {"line", "line3"}
