"""The ADA Studio FEA object's data model: ``ada.fea/analysis@1`` (see :mod:`ada.fem.analysis`).

Standard library only, so the API (which cannot import ``ada.fem``) reads, checks and saves the object,
and splits a setup for a one-analysis solver, with the same code the worker and the exports use.
"""

from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import pathlib
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "KIND",
    "MEDIA_TYPE",
    "ONE_ANALYSIS_SOLVERS",
    "SCHEMA",
    "SUFFIX",
    "FeaAnalysis",
    "FeaAnalysisError",
    "FeaMeshRef",
    "check_setup",
    "file_sha256",
    "is_fea_object_key",
    "needs_split",
    "safe_name",
    "split_by_analysis",
]

SCHEMA = "ada.fea/analysis@1"
SUFFIX = ".adafea"
MEDIA_TYPE = "application/vnd.ada.fea+json"
#: The job kind of an FEA object's export: the API submits it, a worker's format handler runs it.
KIND = "fea_object_export"
#: Solvers whose input deck holds one analysis: a mixed setup is run as one solve per analysis.
ONE_ANALYSIS_SOLVERS = frozenset({"sestra", "sesam"})
#: Export formats, by the name adapy's writers take (``Assembly.to_fem``).
EXPORT_FORMATS = ("abaqus", "sesam", "code_aster", "calculix")
#: What ``ada.from_fem`` reads, by suffix.
MESH_FORMATS = {".fem": "sesam", ".inp": "abaqus", ".med": "code_aster"}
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


@dataclass
class FeaMeshRef:
    key: str
    sha256: str | None = None
    size: int | None = None
    format: str | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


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

    # -- storage --------------------------------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "schema": self.schema,
            "id": self.id,
            "name": self.name,
            "revision": self.revision,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "mesh": self.mesh.to_dict(),
            "setup": self.setup,
        }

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
        if problems:
            raise FeaAnalysisError(problems)
        return cls(
            name=raw["name"],
            mesh=FeaMeshRef(
                key=mesh["key"],
                sha256=mesh.get("sha256"),
                size=mesh.get("size"),
                format=mesh.get("format"),
            ),
            setup=setup,
            id=raw["id"],
            revision=rev,
            created_at=raw.get("created_at") or _now(),
            updated_at=raw.get("updated_at") or raw.get("created_at") or _now(),
        )

    @classmethod
    def loads(cls, text: str | bytes) -> FeaAnalysis:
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
