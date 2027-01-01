"""The ADA Studio FEA object's data model: ``ada.fea/analysis@1`` (see :mod:`ada.fem.analysis`).

Standard library only, so the API (which cannot import ``ada.fem``) reads, checks and saves the object,
and splits a setup for a one-analysis solver, with the same code the worker and the exports use.
"""

from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import io
import json
import pathlib
import re
import uuid
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "BUNDLE_MANIFEST_NAME",
    "BUNDLE_SCHEMA",
    "KIND",
    "MEDIA_TYPE",
    "ONE_ANALYSIS_SOLVERS",
    "SCHEMA",
    "SUFFIX",
    "FeaAnalysis",
    "FeaAnalysisError",
    "FeaMeshRef",
    "FeaPartitionRef",
    "FeaSolverRunRecord",
    "FeaSourceCadRef",
    "build_adafea_bundle",
    "check_setup",
    "file_sha256",
    "is_fea_object_key",
    "mesh_bound_conditions",
    "needs_split",
    "safe_name",
    "split_by_analysis",
    "unpack_adafea_bundle",
]

SCHEMA = "ada.fea/analysis@1"
BUNDLE_SCHEMA = "ada.fea/bundle@1"
BUNDLE_MANIFEST_NAME = "manifest.json"
SUFFIX = ".adafea"
MEDIA_TYPE = "application/vnd.ada.fea+json"
#: The job kind of an FEA object's export: the API submits it, a worker's format handler runs it.
KIND = "fea_object_export"
#: Solvers whose input deck holds one analysis: a mixed setup is run as one solve per analysis.
ONE_ANALYSIS_SOLVERS = frozenset({"sestra", "sesam"})
#: Export formats, by the name adapy's writers take (``Assembly.to_fem``).
EXPORT_FORMATS = ("abaqus", "sesam", "code_aster", "calculix")
#: What ``ada.from_fem`` and hexpipe volume-mesh loaders read, by suffix.
MESH_FORMATS = {
    ".fem": "sesam",
    ".inp": "abaqus",
    ".med": "code_aster",
    ".bin": "hexpipe-vol",
    ".npz": "hexpipe-npz",
}
STEP_TYPES = ("static", "eigen", "buckling")
_SETUP_KEYS = {
    "steps",
    "boundary_conditions",
    "loads",
    "solver",
    "materials",
    "outputs",
    "replace_model_steps",
    "run_deck_as_is",
}
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,23}$")
_SAFE = re.compile(r"[^A-Za-z0-9_]")


class FeaAnalysisError(ValueError):
    """An FEA object or setup that cannot be used; ``problems`` names each."""

    def __init__(self, problems: list[str] | str):
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


def is_fea_object_key(key: str) -> bool:
    return key.rsplit("/", 1)[-1].lower().endswith(SUFFIX)


def file_sha256(path_or_bytes) -> str:
    h = hashlib.sha256()
    if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
        h.update(path_or_bytes)
    else:
        with open(path_or_bytes, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def safe_name(name: str) -> str:
    """A name every solver deck accepts (letters, digits, underscore, at most 24, starting with a letter)."""
    s = _SAFE.sub("_", str(name))[:24]
    return s if s[:1].isalpha() else f"m{s}"[:24]


def _keys_of(ref: Mapping[str, Any]) -> list[str]:
    """The storage keys a reference names: its ``key`` and every ``..._key``."""
    return [str(v).lstrip("/") for k, v in ref.items() if v and (k == "key" or k.endswith("_key"))]


@dataclass
class FeaMeshRef:
    key: str
    sha256: str | None = None
    size: int | None = None
    format: str | None = None
    glb_key: str | None = None
    npz_key: str | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass
class FeaPartitionRef:
    """Self-contained partitioning artefacts and reproducibility metadata for an FEA object.

    Stores references to the full partition document (``partition.json`` with journal, options,
    and cell techniques), partitioned B-rep topology (``topo.glb``), run diagnostics report
    (``report.json``), and ignored-body exclusions (``excludes.json``) so both Partition mode
    and FEA Setup mode reopen with full fidelity independently of any dev feed.

    ``specs_key`` may name the document with the bodies and welds the run was given, which a partition run or
    ``hexpipe --specs`` reads again. The bundle and the download carry it when the object names one; nothing
    fills it in by itself.
    """

    partition_doc_key: str | None = None
    partition_step_key: str | None = None
    topo_key: str | None = None
    report_key: str | None = None
    excludes_key: str | None = None
    journal_key: str | None = None
    specs_key: str | None = None
    build: str | None = None
    coverage: float | None = None
    cell_count: int | None = None
    run_id: str | None = None
    sha256: str | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> FeaPartitionRef:
        if not isinstance(raw, Mapping):
            raise FeaAnalysisError("partition: must be an object")
        return cls(
            partition_doc_key=str(raw["partition_doc_key"]) if raw.get("partition_doc_key") else None,
            partition_step_key=str(raw["partition_step_key"]) if raw.get("partition_step_key") else None,
            topo_key=str(raw["topo_key"]) if raw.get("topo_key") else None,
            report_key=str(raw["report_key"]) if raw.get("report_key") else None,
            excludes_key=str(raw["excludes_key"]) if raw.get("excludes_key") else None,
            journal_key=str(raw["journal_key"]) if raw.get("journal_key") else None,
            specs_key=str(raw["specs_key"]) if raw.get("specs_key") else None,
            build=str(raw["build"]) if raw.get("build") else None,
            coverage=float(raw["coverage"]) if raw.get("coverage") is not None else None,
            cell_count=int(raw["cell_count"]) if raw.get("cell_count") is not None else None,
            run_id=str(raw["run_id"]) if raw.get("run_id") else None,
            sha256=str(raw["sha256"]) if raw.get("sha256") else None,
        )


@dataclass
class FeaSourceCadRef:
    """Provenance of the raw CAD model that an FEA object was built from.

    ``kind`` is ``"file"`` (a raw CAD file stored in Studio) or ``"provider"`` (geometry fetched
    from an external provider, recording ``provider`` / ``collection`` / ``subject`` / ``revision``
    / ``url`` so the source stays visible on the FEA object). Optional input/adjusted geometry
    artefacts keep the full raw -> adjusted CAD trail self-contained on the FEA object.
    """

    kind: str = "file"
    key: str | None = None
    sha256: str | None = None
    size: int | None = None
    format: str | None = None
    label: str | None = None
    provider: str | None = None
    collection: str | None = None
    subject: str | None = None
    revision: str | None = None
    url: str | None = None
    input_glb_key: str | None = None
    input_topo_key: str | None = None
    input_manifest_key: str | None = None
    adjusted_step_key: str | None = None
    adjusted_glb_key: str | None = None
    adjusted_key: str | None = None
    partition_key: str | None = None
    run_id: str | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> FeaSourceCadRef:
        if not isinstance(raw, Mapping):
            raise FeaAnalysisError("source_cad: must be an object")
        kind = str(raw.get("kind") or ("provider" if raw.get("provider") else "file"))
        if kind not in ("file", "provider"):
            raise FeaAnalysisError(f"source_cad.kind: expected 'file' or 'provider', got {kind!r}")
        return cls(
            kind=kind,
            key=str(raw["key"]) if raw.get("key") else None,
            sha256=str(raw["sha256"]) if raw.get("sha256") else None,
            size=int(raw["size"]) if raw.get("size") is not None else None,
            format=str(raw["format"]) if raw.get("format") else None,
            label=str(raw["label"]) if raw.get("label") else None,
            provider=str(raw["provider"]) if raw.get("provider") else None,
            collection=str(raw["collection"]) if raw.get("collection") else None,
            subject=str(raw["subject"]) if raw.get("subject") else None,
            revision=str(raw["revision"]) if raw.get("revision") else None,
            url=str(raw["url"]) if raw.get("url") else None,
            input_glb_key=str(raw["input_glb_key"]) if raw.get("input_glb_key") else None,
            input_topo_key=str(raw["input_topo_key"]) if raw.get("input_topo_key") else None,
            input_manifest_key=str(raw["input_manifest_key"]) if raw.get("input_manifest_key") else None,
            adjusted_step_key=str(raw["adjusted_step_key"]) if raw.get("adjusted_step_key") else None,
            adjusted_glb_key=str(raw["adjusted_glb_key"]) if raw.get("adjusted_glb_key") else None,
            adjusted_key=str(raw["adjusted_key"]) if raw.get("adjusted_key") else None,
            partition_key=str(raw["partition_key"]) if raw.get("partition_key") else None,
            run_id=str(raw["run_id"]) if raw.get("run_id") else None,
        )


@dataclass
class FeaSolverRunRecord:
    """An FEA solver execution associated with this object and its result output file(s)."""

    id: str
    solver: str
    status: str = "done"
    revision: int = 1
    created_at: str = field(default_factory=_now)
    result_key: str | None = None
    result_format: str | None = None
    scope: str | None = None
    size_bytes: int | None = None
    deck_key: str | None = None
    solve_s: float | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "id": self.id,
            "solver": self.solver,
            "status": self.status,
            "revision": self.revision,
            "created_at": self.created_at,
        }
        for k in ("result_key", "result_format", "scope", "size_bytes", "deck_key", "solve_s", "error"):
            v = getattr(self, k)
            if v is not None:
                out[k] = v
        if self.summary:
            out["summary"] = self.summary
        return out

    def files(self) -> list[str]:
        """The storage keys of this execution's files: its result and its deck."""
        return _keys_of(self.to_dict())

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> FeaSolverRunRecord:
        if not isinstance(raw, Mapping):
            raise FeaAnalysisError("runs[]: must be an object")
        rid = str(raw.get("id") or uuid.uuid4().hex[:12])
        solver = str(raw.get("solver") or "").strip()
        if not solver:
            raise FeaAnalysisError("runs[].solver: required")
        return cls(
            id=rid,
            solver=solver,
            status=str(raw.get("status") or "done"),
            revision=int(raw.get("revision") or 1),
            created_at=str(raw.get("created_at") or _now()),
            result_key=str(raw["result_key"]) if raw.get("result_key") else None,
            result_format=str(raw["result_format"]) if raw.get("result_format") else None,
            scope=str(raw["scope"]) if raw.get("scope") else None,
            size_bytes=int(raw["size_bytes"]) if raw.get("size_bytes") is not None else None,
            deck_key=str(raw["deck_key"]) if raw.get("deck_key") else None,
            solve_s=float(raw["solve_s"]) if raw.get("solve_s") is not None else None,
            summary=copy.deepcopy(dict(raw.get("summary") or {})),
            error=str(raw["error"]) if raw.get("error") else None,
        )


@dataclass
class FeaAnalysis:
    name: str
    mesh: FeaMeshRef
    setup: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    revision: int = 1
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    schema: str = SCHEMA
    source_cad: FeaSourceCadRef | None = None
    partition: FeaPartitionRef | None = None
    fea_setup: dict[str, Any] | None = None
    runs: list[FeaSolverRunRecord] = field(default_factory=list)

    def files(self, *, mesh: bool = True) -> list[str]:
        """The storage keys of what the object is made of: its source CAD, its partition and, unless
        ``mesh`` is false, its mesh with what goes with it. Those of its solver executions are theirs
        (:meth:`FeaSolverRunRecord.files`)."""
        made_of = [self.source_cad, self.partition, self.mesh if mesh else None]
        return sorted({key for ref in made_of if ref is not None for key in _keys_of(ref.to_dict())})

    # -- the link to its runs -------------------------------------------------------------------
    @property
    def batch_id(self) -> str:
        """The API run-batch every run started from this object is filed in (``ada.simulation.batches``)."""
        return f"fea-{self.id}"

    def batch(self, key: str | None = None) -> dict:
        out: dict[str, Any] = {"id": self.batch_id, "label": self.name[:200]}
        if key:
            out["source"] = {"kind": "fea-object", "key": key}
        return out

    def run_reference(self) -> dict:
        """What a run records of the object it was started from (its summary's ``fea_object``)."""
        return {"id": self.id, "name": self.name, "revision": self.revision, "mesh_sha256": self.mesh.sha256}

    # -- changing it ----------------------------------------------------------------------------
    def with_setup(self, setup: Mapping[str, Any]) -> FeaAnalysis:
        """A copy with new settings: the revision goes up when they differ."""
        new = copy.deepcopy(self)
        clean = check_setup(setup)
        if clean != self.setup:
            new.setup = clean
            new.revision = self.revision + 1
            new.updated_at = _now()
        return new

    def with_fea_setup(self, fea_setup: Mapping[str, Any] | None) -> FeaAnalysis:
        """A copy with an updated interactive FEA setup document (``ada.hexpipe/fea-setup@1``)."""
        new = copy.deepcopy(self)
        clean = json.loads(json.dumps(dict(fea_setup))) if fea_setup is not None else None
        if clean != self.fea_setup:
            new.fea_setup = clean
            new.revision = self.revision + 1
            new.updated_at = _now()
        return new

    def with_run(self, run: FeaSolverRunRecord) -> FeaAnalysis:
        """A copy with ``run`` recorded (upserted by ``run.id``); does not bump model revision."""
        new = copy.deepcopy(self)
        replaced = False
        for i, existing in enumerate(new.runs):
            if existing.id == run.id:
                new.runs[i] = copy.deepcopy(run)
                replaced = True
                break
        if not replaced:
            new.runs.append(copy.deepcopy(run))
        new.updated_at = _now()
        return new

    # -- storage --------------------------------------------------------------------------------
    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "schema": self.schema,
            "id": self.id,
            "name": self.name,
            "revision": self.revision,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "mesh": self.mesh.to_dict(),
            "setup": self.setup,
        }
        if self.source_cad is not None:
            out["source_cad"] = self.source_cad.to_dict()
        if self.partition is not None:
            out["partition"] = self.partition.to_dict()
        if self.fea_setup is not None:
            out["fea_setup"] = self.fea_setup
        if self.runs:
            out["runs"] = [r.to_dict() for r in self.runs]
        return out

    def dumps(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=False)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> FeaAnalysis:
        problems = []
        if not isinstance(raw, Mapping):
            raise FeaAnalysisError("an FEA object is a JSON object")
        if raw.get("schema") != SCHEMA:
            problems.append(f"schema: expected {SCHEMA!r}, got {raw.get('schema')!r}")
        mesh = raw.get("mesh")
        if not isinstance(mesh, Mapping) or not isinstance(mesh.get("key"), str) or not mesh.get("key"):
            problems.append("mesh.key: the storage key of the mesh is required")
        if not isinstance(raw.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", raw.get("id") or ""):
            problems.append("id: a stable id (8-64 letters, digits, - or _) is required")
        if not isinstance(raw.get("name"), str) or not raw.get("name"):
            problems.append("name: required")
        rev = raw.get("revision", 1)
        if not isinstance(rev, int) or isinstance(rev, bool) or rev < 1:
            problems.append("revision: a positive integer")
        setup = raw.get("setup") or {}
        try:
            setup = check_setup(setup)
        except FeaAnalysisError as exc:
            problems += [f"setup.{p}" for p in exc.problems]
        source_cad = None
        if raw.get("source_cad") is not None:
            try:
                source_cad = FeaSourceCadRef.from_dict(raw["source_cad"])
            except FeaAnalysisError as exc:
                problems += exc.problems
        partition = None
        if raw.get("partition") is not None:
            try:
                partition = FeaPartitionRef.from_dict(raw["partition"])
            except FeaAnalysisError as exc:
                problems += exc.problems
        fea_setup = None
        if raw.get("fea_setup") is not None:
            if not isinstance(raw["fea_setup"], Mapping):
                problems.append("fea_setup: an object")
            else:
                fea_setup = json.loads(json.dumps(dict(raw["fea_setup"])))
        runs: list[FeaSolverRunRecord] = []
        if raw.get("runs") is not None:
            if not isinstance(raw["runs"], list):
                problems.append("runs: a list")
            else:
                for item in raw["runs"]:
                    try:
                        runs.append(FeaSolverRunRecord.from_dict(item))
                    except FeaAnalysisError as exc:
                        problems += exc.problems
        if problems:
            raise FeaAnalysisError(problems)
        return cls(
            name=raw["name"],
            mesh=FeaMeshRef(
                key=mesh["key"],
                sha256=mesh.get("sha256"),
                size=mesh.get("size"),
                format=mesh.get("format"),
                glb_key=mesh.get("glb_key"),
                npz_key=mesh.get("npz_key"),
            ),
            setup=setup,
            id=raw["id"],
            revision=rev,
            created_at=raw.get("created_at") or _now(),
            updated_at=raw.get("updated_at") or raw.get("created_at") or _now(),
            source_cad=source_cad,
            partition=partition,
            fea_setup=fea_setup,
            runs=runs,
        )

    @classmethod
    def loads(cls, text: str | bytes) -> FeaAnalysis:
        if isinstance(text, (bytes, bytearray, memoryview)):
            raw_bytes = bytes(text)
            if raw_bytes[:4] == b"PK\x03\x04":
                try:
                    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                        manifest_bytes = zf.read(BUNDLE_MANIFEST_NAME)
                except (zipfile.BadZipFile, KeyError) as exc:
                    raise FeaAnalysisError(f"invalid .adafea bundle: {exc}") from None
                text = manifest_bytes
        try:
            raw = json.loads(text)
        except ValueError as exc:
            raise FeaAnalysisError(f"not JSON: {exc}") from None
        return cls.from_dict(raw)

    @classmethod
    def new(cls, name: str, mesh_key: str, setup: Mapping[str, Any], mesh_bytes_or_path=None) -> FeaAnalysis:
        sha = size = None
        if mesh_bytes_or_path is not None:
            sha = file_sha256(mesh_bytes_or_path)
            if isinstance(mesh_bytes_or_path, (bytes, bytearray, memoryview)):
                size = len(mesh_bytes_or_path)
            else:
                size = pathlib.Path(mesh_bytes_or_path).stat().st_size
        fmt = MESH_FORMATS.get(pathlib.PurePosixPath(mesh_key).suffix.lower())
        return cls(name=name, mesh=FeaMeshRef(mesh_key, sha, size, fmt), setup=check_setup(setup))


# -- the setup ----------------------------------------------------------------------------------
def check_setup(setup: Mapping[str, Any]) -> dict[str, Any]:
    """The setup, checked for what makes it unusable (the providers check the rest, by schema)."""
    if not isinstance(setup, Mapping):
        raise FeaAnalysisError("setup: an object")
    problems = [f"{k}: unknown key (known: {', '.join(sorted(_SETUP_KEYS))})" for k in setup if k not in _SETUP_KEYS]
    steps = setup.get("steps") or []
    names = []
    for i, s in enumerate(steps):
        if not isinstance(s, Mapping):
            problems.append(f"steps[{i}]: an object")
            continue
        if s.get("type", "static") not in STEP_TYPES:
            problems.append(f"steps[{i}].type: one of {', '.join(STEP_TYPES)}")
        n = s.get("name") or f"{s.get('type', 'static')}{i + 1}"
        if not _NAME.match(str(n)):
            problems.append(f"steps[{i}].name: letters, digits and _, starting with a letter")
        names.append(n)
    if len(set(names)) != len(names):
        problems.append("steps: names must be unique")
    for i, ld in enumerate(setup.get("loads") or []):
        if isinstance(ld, Mapping) and ld.get("step") and ld["step"] not in names:
            problems.append(f"loads[{i}].step: no step {ld['step']!r}")
    mats = setup.get("materials") or {}
    if not isinstance(mats, Mapping):
        problems.append("materials: {material name: {E, nu, rho, sig_y}}")
    else:
        for mname, props in mats.items():
            bad = [k for k in (props or {}) if k not in ("E", "nu", "rho", "sig_y")]
            if bad:
                problems.append(f"materials.{mname}: unknown {', '.join(bad)} (E, nu, rho, sig_y)")
    if problems:
        raise FeaAnalysisError(problems)
    return json.loads(json.dumps(dict(setup)))  # a plain, deep copy


def _steps(setup: Mapping[str, Any]) -> list[dict]:
    return [
        {**s, "name": s.get("name") or f"{s.get('type', 'static')}{i + 1}", "type": s.get("type", "static")}
        for i, s in enumerate(setup.get("steps") or [])
    ]


def split_by_analysis(setup: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The solves a one-analysis solver (Sestra) needs for ``setup``: ``[(label, sub_setup), ...]``.

    The static steps go together (each a load case of one deck), every eigen or buckling step goes
    alone; each sub-setup keeps the supports, the solver options and the loads of its own steps (a load
    that names no step goes with every static or buckling solve). A setup of one analysis comes back
    whole, labelled by its step (or ``"static"``)."""
    steps = _steps(setup)
    groups: list[tuple[str, list[dict]]] = []
    statics = [s for s in steps if s["type"] == "static"]
    if statics:
        groups.append(("static" if len(statics) > 1 else statics[0]["name"], statics))
    groups += [(s["name"], [s]) for s in steps if s["type"] != "static"]
    if len(groups) <= 1:
        label = groups[0][0] if groups else "static"
        return [(label, check_setup(setup))]
    out = []
    for label, members in groups:
        names = {s["name"] for s in members}
        takes_loads = any(s["type"] in ("static", "buckling") for s in members)
        sub = {k: copy.deepcopy(v) for k, v in setup.items() if k not in ("steps", "loads")}
        sub["steps"] = copy.deepcopy(members)
        sub["loads"] = [
            copy.deepcopy(ld)
            for ld in setup.get("loads") or []
            if (ld.get("step") in names) or (not ld.get("step") and takes_loads)
        ]
        out.append((label, sub))
    return out


def needs_split(solver: str, setup: Mapping[str, Any]) -> bool:
    return solver in ONE_ANALYSIS_SOLVERS and len(split_by_analysis(setup)) > 1


# -- mesh-bound condition detection & self-contained .adafea bundle -----------------------------
_MESH_TARGET_KINDS = frozenset({"mesh-node", "mesh-element", "mesh-face"})


def _mesh_target_detail(target: Mapping[str, Any]) -> str | None:
    kind = str(target.get("kind") or "")
    if kind == "mesh-node":
        n = len(target.get("nodeIds") or ())
        return f"{n} mesh node(s)" if n else "mesh nodes"
    if kind == "mesh-element":
        n = len(target.get("elementIds") or ())
        return f"{n} mesh element(s)" if n else "mesh elements"
    if kind == "mesh-face":
        n = len(target.get("faces") or ())
        return f"{n} element face(s)" if n else "element faces"
    if kind in _MESH_TARGET_KINDS:
        return kind
    return None


def mesh_bound_conditions(obj: FeaAnalysis | Mapping[str, Any]) -> list[dict[str, str]]:
    """Return every enabled FEA condition (BC, load, coupling) assigned directly to mesh nodes,
    elements, element faces, or mesh node sets (as opposed to CAD/partition geometry).

    Used to warn the user before downloading an ``.adafea`` bundle without its mesh.
    """
    raw = obj.to_dict() if isinstance(obj, FeaAnalysis) else obj
    out: list[dict[str, str]] = []

    fea_setup = raw.get("fea_setup")
    if isinstance(fea_setup, Mapping):
        for bc in fea_setup.get("bcs") or ():
            if not isinstance(bc, Mapping) or bc.get("enabled") is False:
                continue
            target = bc.get("target")
            if isinstance(target, Mapping):
                detail = _mesh_target_detail(target)
                if detail:
                    out.append(
                        {
                            "category": "BC",
                            "name": str(bc.get("name") or bc.get("id") or "BC"),
                            "target_kind": str(target.get("kind") or "mesh"),
                            "detail": detail,
                        }
                    )
        for ld in fea_setup.get("loads") or ():
            if not isinstance(ld, Mapping) or ld.get("enabled") is False:
                continue
            target = ld.get("target")
            if isinstance(target, Mapping):
                detail = _mesh_target_detail(target)
                if detail:
                    out.append(
                        {
                            "category": "Load",
                            "name": str(ld.get("name") or ld.get("id") or ld.get("kind") or "Load"),
                            "target_kind": str(target.get("kind") or "mesh"),
                            "detail": detail,
                        }
                    )
        for cp in fea_setup.get("couplings") or ():
            if not isinstance(cp, Mapping) or cp.get("enabled") is False:
                continue
            cname = str(cp.get("name") or cp.get("id") or "Coupling")
            master = cp.get("master")
            if isinstance(master, Mapping) and master.get("kind") == "mesh-node":
                out.append(
                    {
                        "category": "Coupling",
                        "name": cname,
                        "target_kind": "mesh-node",
                        "detail": f"master node {master.get('nodeId', '')}".strip(),
                    }
                )
            slave = cp.get("slave")
            if isinstance(slave, Mapping):
                detail = _mesh_target_detail(slave)
                if detail:
                    out.append(
                        {
                            "category": "Coupling",
                            "name": cname,
                            "target_kind": str(slave.get("kind") or "mesh"),
                            "detail": f"slave {detail}",
                        }
                    )

    setup = raw.get("setup")
    if isinstance(setup, Mapping):
        for bc in setup.get("boundary_conditions") or ():
            if isinstance(bc, Mapping) and isinstance(bc.get("target"), Mapping) and bc["target"].get("set"):
                out.append(
                    {
                        "category": "BC",
                        "name": str(bc.get("name") or "BC"),
                        "target_kind": "mesh-set",
                        "detail": f"node set {bc['target']['set']}",
                    }
                )
        for ld in setup.get("loads") or ():
            if isinstance(ld, Mapping) and isinstance(ld.get("target"), Mapping) and ld["target"].get("set"):
                out.append(
                    {
                        "category": "Load",
                        "name": str(ld.get("name") or ld.get("type") or "Load"),
                        "target_kind": "mesh-set",
                        "detail": f"node set {ld['target']['set']}",
                    }
                )

    return out


def _archive_leaf(key: str, fallback: str) -> str:
    leaf = pathlib.PurePosixPath(key).name
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", leaf).strip(".")
    return clean or fallback


def build_adafea_bundle(
    obj: FeaAnalysis,
    read_blob: Callable[[str, str | None], bytes | None],
    *,
    include_mesh: bool = True,
    include_results: bool = True,
) -> bytes:
    """Package ``obj`` into a self-contained ``.adafea`` ZIP archive.

    Always includes ``manifest.json`` (with all FEA loads, BCs, couplings, steps, and materials),
    original & regularised CAD, and full partition settings/artefacts (``partition.json``,
    ``partition.step``, ``excludes.json``, ``journal.json``, ``report.json``, ``topo.glb``).
    Optionally includes the volume mesh (``include_mesh=True``) and solver run outputs
    (``include_results=True``).
    """
    buf = io.BytesIO()
    manifest = obj.to_dict()
    bundled_files: dict[str, str] = {}
    missing_files: list[str] = []
    mesh_bound = mesh_bound_conditions(obj)

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:

        def _add_blob(role: str, arc_dir: str, key: str | None, fallback: str, scope: str | None = None) -> None:
            if not key:
                return
            data = read_blob(key, scope)
            if data is None:
                missing_files.append(key)
                return
            arc_path = f"{arc_dir}/{_archive_leaf(key, fallback)}"
            # Avoid archive path collisions when two roles share a filename
            if arc_path in bundled_files.values():
                stem, dot, ext = arc_path.rpartition(".")
                arc_path = f"{stem}_{role}.{ext}" if dot else f"{arc_path}_{role}"
            zf.writestr(arc_path, data)
            bundled_files[role] = arc_path

        # 1. Source & adjusted CAD
        if obj.source_cad is not None:
            sc = obj.source_cad
            _add_blob("raw_cad", "cad", sc.key, "raw_input.step")
            _add_blob("input_manifest", "cad", sc.input_manifest_key, "input_all.json")
            _add_blob("adjusted_step", "cad", sc.adjusted_step_key, "input_regularised.step")
            _add_blob("input_glb", "cad", sc.input_glb_key, "input.glb")
            _add_blob("input_topo_glb", "cad", sc.input_topo_key, "input_topo.glb")
            _add_blob("adjusted_glb", "cad", sc.adjusted_glb_key, "input_adjusted.glb")
            _add_blob("adjusted_topo_glb", "cad", sc.adjusted_key, "input_adjusted_topo.glb")

        # 2. Partition settings, topology, excludes, journal, report, and pre-split STEP
        if obj.partition is not None:
            pt = obj.partition
            _add_blob("partition_doc", "partition", pt.partition_doc_key, "partition.json")
            _add_blob("partition_step", "partition", pt.partition_step_key, "partition.step")
            _add_blob("excludes", "partition", pt.excludes_key, "excludes.json")
            _add_blob("journal", "partition", pt.journal_key, "journal.json")
            _add_blob("specs", "partition", pt.specs_key, "specs.json")
            _add_blob("report", "partition", pt.report_key, "report.json")
            _add_blob("partition_topo_glb", "partition", pt.topo_key, "topo.glb")
        elif obj.source_cad is not None and obj.source_cad.partition_key:
            _add_blob("partition_topo_glb", "partition", obj.source_cad.partition_key, "topo.glb")

        # 3. FEA setup, loads, boundary conditions, couplings, materials
        if obj.fea_setup is not None:
            zf.writestr("fea/fea_setup.json", json.dumps(obj.fea_setup, indent=2).encode("utf-8"))
            bundled_files["fea_setup"] = "fea/fea_setup.json"
        if obj.setup:
            zf.writestr("fea/setup.json", json.dumps(obj.setup, indent=2).encode("utf-8"))
            bundled_files["setup"] = "fea/setup.json"

        # 4. Volume / FEA mesh (included by default)
        if include_mesh:
            _add_blob("mesh", "mesh", obj.mesh.key, "mesh.vol.bin")
            _add_blob("mesh_npz", "mesh", obj.mesh.npz_key, "mesh.npz")
            _add_blob("mesh_glb", "mesh", obj.mesh.glb_key, "mesh.glb")

        # 5. Solver runs & result files (included by default)
        if include_results:
            for r in obj.runs:
                rdir = f"results/{safe_name(r.id)}"
                _add_blob(f"run_{r.id}_result", rdir, r.result_key, f"{r.solver}.{r.result_format or 'out'}", r.scope)
                _add_blob(f"run_{r.id}_deck", rdir, r.deck_key, f"{r.solver}_deck.zip", r.scope)

        manifest["bundle"] = {
            "schema": BUNDLE_SCHEMA,
            "include_mesh": bool(include_mesh),
            "include_results": bool(include_results),
            "mesh_bound_conditions": mesh_bound,
            "files": bundled_files,
            **({"missing": missing_files} if missing_files else {}),
        }
        zf.writestr(BUNDLE_MANIFEST_NAME, json.dumps(manifest, indent=2).encode("utf-8"))

    return buf.getvalue()


def _safe_arc_path(arc_path: str) -> str | None:
    clean = str(arc_path or "").replace("\\", "/").lstrip("/")
    if not clean or ".." in pathlib.PurePosixPath(clean).parts:
        return None
    return clean


def unpack_adafea_bundle(
    data: bytes,
    target_key: str,
    *,
    asset_prefix: str | None = None,
) -> tuple[FeaAnalysis, dict[str, bytes]]:
    """Unpack a self-contained ``.adafea`` ZIP bundle into a rewritten :class:`FeaAnalysis`
    and a mapping of ``_fea_objects/<prefix>/...`` storage blobs to persist alongside it.

    Every bundled asset (raw & adjusted CAD, partition docs/STEP/excludes/journal/report/topo,
    optional volume mesh, and optional solver results/decks) is rewritten to its own isolated
    ``_fea_objects/`` subtree so re-importing into any scope — including the same scope under a
    new filename — never collides with or leaks references to another FEA object's files.
    """
    if not data[:4] == b"PK\x03\x04":
        raise FeaAnalysisError("expected a .adafea ZIP archive")
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(data), "r")
    except zipfile.BadZipFile as exc:
        raise FeaAnalysisError(f"corrupt .adafea ZIP archive: {exc}") from None

    with zf_ctx as zf:
        try:
            raw = json.loads(zf.read(BUNDLE_MANIFEST_NAME).decode("utf-8"))
        except KeyError:
            raise FeaAnalysisError(f"missing {BUNDLE_MANIFEST_NAME} in .adafea archive") from None
        except (ValueError, UnicodeDecodeError) as exc:
            raise FeaAnalysisError(f"invalid {BUNDLE_MANIFEST_NAME}: {exc}") from None

        obj = FeaAnalysis.from_dict(raw)
        bundle = raw.get("bundle") if isinstance(raw, Mapping) else None
        files_map = (
            bundle.get("files") if isinstance(bundle, Mapping) and isinstance(bundle.get("files"), Mapping) else {}
        )
        include_mesh = bool(bundle.get("include_mesh", True)) if isinstance(bundle, Mapping) else True
        include_results = bool(bundle.get("include_results", True)) if isinstance(bundle, Mapping) else True

        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", pathlib.PurePosixPath(target_key).stem).strip("._") or "imported"
        root = (asset_prefix or f"_fea_objects/{stem}_{uuid.uuid4().hex[:8]}").strip("/")
        blobs: dict[str, bytes] = {}
        arc_to_key: dict[str, str] = {}

        def _extract(role: str) -> str | None:
            arc_raw = files_map.get(role)
            if not isinstance(arc_raw, str):
                return None
            arc = _safe_arc_path(arc_raw)
            if not arc:
                return None
            if arc in arc_to_key:
                return arc_to_key[arc]
            try:
                blob = zf.read(arc)
            except KeyError:
                return None
            dest_key = f"{root}/{arc}"
            blobs[dest_key] = blob
            arc_to_key[arc] = dest_key
            return dest_key

        # 1. Source & adjusted CAD
        extracted_part_topo = _extract("partition_topo_glb")
        if obj.source_cad is not None:
            sc = obj.source_cad
            sc.key = _extract("raw_cad")
            sc.input_manifest_key = _extract("input_manifest")
            sc.adjusted_step_key = _extract("adjusted_step")
            sc.input_glb_key = _extract("input_glb")
            sc.input_topo_key = _extract("input_topo_glb")
            sc.adjusted_glb_key = _extract("adjusted_glb")
            sc.adjusted_key = _extract("adjusted_topo_glb")
            sc.partition_key = extracted_part_topo

        # 2. Partition artefacts
        if obj.partition is not None:
            pt = obj.partition
            pt.partition_doc_key = _extract("partition_doc")
            pt.partition_step_key = _extract("partition_step")
            pt.excludes_key = _extract("excludes")
            pt.journal_key = _extract("journal")
            pt.specs_key = _extract("specs")
            pt.report_key = _extract("report")
            pt.topo_key = extracted_part_topo

        # 3. Mesh
        extracted_mesh = _extract("mesh") if include_mesh else None
        extracted_mesh_npz = _extract("mesh_npz") if include_mesh else None
        extracted_mesh_glb = _extract("mesh_glb") if include_mesh else None
        if extracted_mesh:
            obj.mesh.key = extracted_mesh
            obj.mesh.npz_key = extracted_mesh_npz
            obj.mesh.glb_key = extracted_mesh_glb
            obj.mesh.size = len(blobs[extracted_mesh])
            obj.mesh.sha256 = file_sha256(blobs[extracted_mesh])
        else:
            # Mesh was intentionally excluded (or absent): keep an isolated non-existent key
            # under this import's prefix so opening it never silently reads another object's mesh.
            obj.mesh.key = f"{root}/mesh/{_archive_leaf(obj.mesh.key, 'mesh.vol.bin')}"
            obj.mesh.npz_key = None
            obj.mesh.glb_key = None
            obj.mesh.size = 0
            obj.mesh.sha256 = None

        # 4. Solver runs & results
        if not include_results:
            obj.runs = []
        else:
            for r in obj.runs:
                r.result_key = _extract(f"run_{r.id}_result")
                r.deck_key = _extract(f"run_{r.id}_deck")
                r.scope = None
                if r.result_key and r.result_key in blobs:
                    r.size_bytes = len(blobs[r.result_key])

        obj.updated_at = _now()
        return obj, blobs
