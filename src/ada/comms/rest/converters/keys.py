"""Source/derived key conventions: extension families, derived / reconvert / FEA artefact / SIF index
keys, the hidden and published prefixes, and the key predicates the routes gate on.
"""

from __future__ import annotations

import pathlib
import re
from typing import TYPE_CHECKING

from ada.core.source_formats import GENIE_SOURCE_EXTS, SOURCE_EXTS

from .registry import ConverterRegistry, UnsupportedFormat

if TYPE_CHECKING:
    pass


# Extensions we hand to trimesh directly. trimesh will infer the type
# and emit GLB without ada-py needing to be involved at all.
_TRIMESH_EXTS: frozenset[str] = frozenset({".obj", ".stl", ".ply", ".dae", ".off"})


# Extensions we just pass through unchanged (only meaningful for GLB target).
_PASSTHROUGH_EXTS: frozenset[str] = frozenset({".glb"})


# Source formats that ada-py can load. Required for any non-GLB target.
_ADA_LOADABLE_EXTS: frozenset[str] = SOURCE_EXTS  # what ada.cadit.load.load_source reads


# Genie concept-model sources: the XML and the workspace it is zipped into.
# Loaded by the same reader, so every ".xml"-source fast path applies to both.
_GXML_SOURCE_EXTS: frozenset[str] = GENIE_SOURCE_EXTS  # the loader's, so the two cannot disagree


# Multi-file analysis bundles, packaged as zip. Currently only Abaqus
# (`.inp` with `*INCLUDE` chains) is supported; bundle.py rejects other
# families with a clear error.
_BUNDLE_EXTS: frozenset[str] = frozenset({".zip"})


# FEA result files. Sesam SIF is text-based; gets parsed into a
# `FEAResult` and rendered as a tessellated GLB with one chosen
# (step, field) pair. Distinct from `_ADA_LOADABLE_EXTS` because the
# producer is `read_sif_file` → `FEAResult`, not a `Part/Assembly`,
# and the export call signature is different (see `_via_fea_result`).
_FEA_RESULT_EXTS: frozenset[str] = frozenset({".sif", ".sin"})


# FEA result files supported by the streaming-viewer bake endpoint
# (`/api/scopes/{scope}/fea/manifest`) but NOT by the legacy
# `convert` GLB pipeline. RMED lands here so uploads validate and
# the manifest endpoint accepts the source, without forcing the
# legacy `_via_fea_result` SIF-only handler to grow an RMED branch.
_STREAMING_FEA_EXTS: frozenset[str] = frozenset({".rmed", ".radanim"})


# Source extensions accepted by the streaming-viewer bake (manifest
# endpoint). Mirror of ``ada.fem.results.artefacts.FEA_ARTEFACT_EXTENSIONS``,
# duplicated here because the slim API container can't import that
# module — it transitively pulls ada.fem.results.common which the
# image doesn't carry. Keep both in sync; there's no shared parent
# module both can import.
FEA_ARTEFACT_SOURCE_EXTS: frozenset[str] = frozenset(
    # .inp/.fem/.med are design-model FEM meshes — they bake through the same streaming path
    # (mesh + beam-solids, no result fields) so FE-mesh viewing has a single pipeline. They
    # remain legacy-convertible (ifc/xml/step/…) on the /convert page, like .sif.
    # .sqlite is an already-exported Abaqus results database: the BROWSER bakes it (stdlib
    # sqlite3, ada.fem.formats.abaqus.results.sqlite_stream) and uploads the tree, so the API
    # must accept and serve it even with no abaqus worker online. Unlike the others it is not a
    # built-in worker reader — a worker bakes it only where the abaqus plug-in registered it.
    # The native .odb export stays worker-only (advertised by the abaqus pool).
    # .feashow is a result shown from Python (see FEA_SHOW_EXT): its artefacts are uploaded, never baked here.
    {".rmed", ".sif", ".sin", ".inp", ".fem", ".med", ".radanim", ".sqlite", ".feashow"}
)

#: A result shown from Python on the local viewer (``ada.visit.local_runtime.upload_fea_bake``): a
#: small JSON marker whose ``_derived/<key>.fea/`` artefacts are the bake ``show()`` made and uploaded.
#: There is nothing to bake it from again, so a missing or outdated bake is reported, not re-baked.
FEA_SHOW_EXT = ".feashow"


def is_fea_show_source(key) -> bool:
    return pathlib.PurePosixPath(str(key)).suffix.lower() == FEA_SHOW_EXT


# Union of source extensions the legacy /convert pipeline knows how
# to handle (any target). Computed at the bottom of this module from
# :class:`ConverterRegistry` so adding a ``@converter`` registration
# also widens this set without manual upkeep. Used by /api/config to
# compute the streaming-only subset of worker-advertised extensions
# — i.e. those the SPA should NOT auto-trigger /convert for after
# upload, because the call would 415.


def is_fea_artefact_source(src_key_or_path) -> bool:
    """True if the source extension is in scope for the streaming bake.

    Phase 1 covers .rmed and .sif. The bake itself runs in the worker
    (see ada.fem.results.artefacts.make_stream_reader for the
    extension dispatch); this predicate is the API-side gate.
    """

    suffix = pathlib.PurePosixPath(str(src_key_or_path)).suffix.lower()
    return suffix in FEA_ARTEFACT_SOURCE_EXTS


# ``TARGET_FORMATS`` is the facade's snapshot of
# :class:`ConverterRegistry.all_targets`, taken on first access once the
# built-in families have registered (see ``converter.target_formats``).
# The set's content is the same shape it always was (no leading dots;
# ``{"glb", "ifc", "xml", ...}``).


def _ext(key: str) -> str:
    return pathlib.PurePosixPath(key).suffix.lower()


def derived_key_for(
    source_key: str,
    target_format: str = "glb",
    *,
    step: int | None = None,
    field: str | None = None,
) -> str:
    """Map a source key to its derived blob key.

    Convention: derived path mirrors the source path under `_derived/`,
    with `.{target_format}` appended so multiple targets coexist for
    the same source (`_derived/wall.ifc.glb`, `_derived/wall.ifc.xml`,
    ...).

    For FEA result sources (.sif), an explicit (step, field) selection
    produces a distinct key so picked combos cache independently from
    the auto-convert default. Leaving both unset (or the source not
    being a SIF) keeps the bare ``_derived/<src>.<fmt>`` shape.
    """
    fmt = target_format.lstrip(".").lower()
    if fmt not in _target_formats():
        raise UnsupportedFormat(f"unknown target format: {target_format!r}")
    src = source_key.strip("/")
    if step is not None and field is not None and is_fea_result_key(source_key):
        # Sanitize field for path-safety: strip / and whitespace,
        # replace anything else weird with _.
        sanitized = "".join(c if c.isalnum() or c in "-_." else "_" for c in field)
        return f"_derived/{src}.s{int(step)}.{sanitized}.{fmt}"
    return f"_derived/{src}.{fmt}"


def reconvert_key_for(source_key: str, target_format: str = "glb") -> str:
    """Output key for a user-triggered *re-conversion* (gallery "Re-convert" button).

    Lives in a SEPARATE ``_reconvert/`` namespace from the ``_derived/`` convert cache, so a
    re-convert never overwrites the audit-run product in a corpus scope — the derived cache
    stays exactly as the audit produced it. One blob per (source, format): re-converting the
    same file again overwrites its own ``_reconvert/`` blob (throwaway, not accumulating).
    """
    fmt = target_format.lstrip(".").lower()
    if fmt not in _target_formats():
        raise UnsupportedFormat(f"unknown target format: {target_format!r}")
    return f"_reconvert/{source_key.strip('/')}.{fmt}"


# Suffix appended to derived keys for cached result-meta JSON. Lives in
# the same _derived/ namespace, so it's hidden from the user file list
# but still scoped to the source.
_FEA_META_SUFFIX = ".meta.json"


# Per-source prefix for the streaming-viewer artefact tree. Holds the
# manifest, the geometry-only mesh GLB, and one binary blob per field.
# Distinct from `_FEA_META_SUFFIX` (the legacy steps/fields inventory)
# so the two can coexist during the streaming-viewer rollout.
_FEA_ARTEFACT_SUFFIX = ".fea/"


# The minimum ``bake_version`` a cached streaming-FEA manifest must carry to
# be served as-is; older (or unstamped) bakes are re-baked so a deck opened
# after an upgrade gains what the newer bake produces (property fields, node
# labels, ...) instead of serving its old artefacts forever. A pinned copy of
# ``ada.fem.results.artefacts.FEA_BAKE_VERSION`` — the slim API container
# cannot import ada.fem — kept equal by a test.
EXPECTED_FEA_BAKE_VERSION = 8


#: How much of a stored manifest's DECOMPRESSED head the API reads to find its
#: ``bake_version`` when the bake wrote no stamp (bake_version <= 5). Every
#: writer since the stamp was introduced puts ``version`` and ``bake_version``
#: first, so it sits in the first ~40 bytes; the bound is what makes the read
#: cheap whatever the manifest weighs (a large SIN model's was 148 MB).
FEA_MANIFEST_HEAD_BYTES = 64 * 1024

_BAKE_VERSION_RE = re.compile(rb'"bake_version"\s*:\s*(\d+)')


def fea_bake_version_from_head(head: bytes) -> int:
    """``bake_version`` as stated in the first bytes of a manifest, 0 if absent.

    0 is also what :func:`fea_manifest_stale_reason` makes of an unstamped
    manifest, so a head without the key reads exactly as the parsed manifest
    would have. Bounded to :data:`FEA_MANIFEST_HEAD_BYTES`: the key, when
    present, is always near the top."""
    m = _BAKE_VERSION_RE.search(head[:FEA_MANIFEST_HEAD_BYTES])
    return int(m.group(1)) if m else 0


def fea_stamp_is_current(stamp_head: dict | None, manifest_head: dict | None) -> bool:
    """Whether a stored ``fea.stamp.json`` describes the stored manifest.

    The bake writes (and the uploaders store) the stamp AFTER the manifest, so
    a stamp OLDER than its manifest is left over from an earlier bake -- the
    manifest was replaced by a writer that knows no stamp (a browser bake from
    an older client) -- and must not vouch for it. Unknown timestamps are
    inconclusive and trust the stamp, the same posture as the source check:
    a backend without timestamps must not churn every open into a re-bake."""
    if not stamp_head:
        return False
    st, mt = _head_ts(stamp_head), _head_ts(manifest_head)
    if st is None or mt is None:
        return True
    try:
        return st >= mt
    except TypeError:
        return True


def _head_ts(head: dict | None):
    raw = (head or {}).get("last_modified")
    if not raw:
        return None
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def fea_manifest_stale_reason(
    manifest: dict,
    source_head: dict | None,
    manifest_head: dict | None,
) -> str | None:
    """Why a cached streaming-FEA manifest should be re-baked, or ``None``.

    ``manifest`` is anything carrying the bake's ``bake_version``: the parsed
    manifest, its ``fea.stamp.json`` (what the API reads, bake_version 6+), or
    ``{"bake_version": fea_bake_version_from_head(...)}`` for an older bake.
    Only that key is read.

    Two independent signals:

    * the bake predates the current bake output (``bake_version`` below
      :data:`EXPECTED_FEA_BAKE_VERSION`; an unstamped manifest counts as 0);
    * the SOURCE object is newer than the manifest — a deck re-solved and
      re-uploaded under the same name, which the key-only cache would
      otherwise serve stale results for indefinitely.

    ``source_head`` / ``manifest_head`` are ``storage.head()`` dicts
    (``last_modified`` as ISO-8601, possibly None). Unknown or unparsable
    timestamps make only that signal inconclusive — a backend without
    timestamps must not churn every open into a re-bake.
    """

    try:
        baked = int(manifest.get("bake_version") or 0)
    except (TypeError, ValueError):
        baked = 0
    if baked < EXPECTED_FEA_BAKE_VERSION:
        return f"bake_version {baked} < {EXPECTED_FEA_BAKE_VERSION}"

    def _ts(head: dict | None):
        raw = (head or {}).get("last_modified")
        if not raw:
            return None
        from datetime import datetime

        try:
            return datetime.fromisoformat(str(raw))
        except ValueError:
            return None

    src_ts = _ts(source_head)
    man_ts = _ts(manifest_head)
    if src_ts is not None and man_ts is not None:
        try:
            if src_ts > man_ts:
                return "source newer than bake"
        except TypeError:
            # Mixed naive/aware timestamps from different backends —
            # inconclusive, same posture as a missing timestamp.
            pass
    return None


def fea_case_stale_reason(
    case: dict,
    source_head: dict | None,
    case_head: dict | None,
    manifest_head: dict | None,
) -> str | None:
    """Why a cached materialised load-combination case should be rebuilt, or ``None``.

    The manifest's rule (:func:`fea_manifest_stale_reason`) on the case's own
    ``bake_version`` and timestamp, plus one more: a case older than the base
    manifest was superposed from a previous base bake, whose strides may no
    longer be what the manifest describes. Inconclusive timestamps do not churn.
    """
    reason = fea_manifest_stale_reason(case, source_head, case_head)
    if reason is not None:
        return reason

    def _ts(head: dict | None):
        raw = (head or {}).get("last_modified")
        if not raw:
            return None
        from datetime import datetime

        try:
            return datetime.fromisoformat(str(raw))
        except ValueError:
            return None

    case_ts, man_ts = _ts(case_head), _ts(manifest_head)
    if case_ts is not None and man_ts is not None:
        try:
            if man_ts > case_ts:
                return "base bake newer than case"
        except TypeError:
            pass
    return None


def fea_case_prefix_for(source_key: str, case_dir: str) -> str:
    """Storage prefix of one materialised load-combination case:
    ``_derived/<src>.fea/cases/<n>-<recipeHash8>/`` (see artefacts/combine.py)."""
    return f"{fea_artefact_prefix_for(source_key)}cases/{case_dir}/"


def fea_artefact_prefix_for(source_key: str) -> str:
    """Per-source storage prefix for streaming-viewer FEA artefacts.

    For source ``models/wall.rmed`` the manifest lives at
    ``_derived/models/wall.rmed.fea/fea.manifest.json``; field blobs
    at ``_derived/models/wall.rmed.fea/fea.<field>.bin``; mesh GLB at
    ``_derived/models/wall.rmed.fea/fea.mesh.glb``.
    """

    src = source_key.strip("/")
    return f"_derived/{src}{_FEA_ARTEFACT_SUFFIX}"


def fea_artefact_manifest_key_for(source_key: str) -> str:
    return fea_artefact_prefix_for(source_key) + "fea.manifest.json"


def fea_artefact_stamp_key_for(source_key: str) -> str:
    """The bake's ``fea.stamp.json`` (bake_version 6+): the manifest's
    freshness stamps in a few bytes, so the API never reads the manifest to
    decide whether to serve it. Name pinned to
    ``ada.fem.results.artefacts.STAMP_NAME`` (the slim API cannot import it)."""
    return fea_artefact_prefix_for(source_key) + "fea.stamp.json"


def fea_meta_key_for(source_key: str) -> str:
    src = source_key.strip("/")
    return f"_derived/{src}{_FEA_META_SUFFIX}"


# Suffix for the SIF byte-offset index sidecar (see
# ada.fem.formats.sesam.results.sif_index). Built once per SIF deck; lets the
# worker range-fetch only one result step's bytes instead of the whole file.
_SIF_INDEX_SUFFIX = ".sifindex.json"


def sif_index_key_for(source_key: str) -> str:
    src = source_key.strip("/")
    return f"_derived/{src}{_SIF_INDEX_SUFFIX}"


#: What a stored result was made from (``ada.comms.rest.derived_cache``): ``<result key>`` + this.
#: Hidden from listings; renamed, purged and deleted with the result.
RECORD_SUFFIX = ".madefrom.json"


def is_record_key(key: str) -> bool:
    return key.endswith(RECORD_SUFFIX)


#: Files a worker also fetches from beside a source, by the source's extension, because the reader
#: looks for them there by basename: ``.adapy_fem.json`` is the code_aster lineage + per-element
#: tessellation companion. An absent one is skipped; each entry costs a request per fetch.
SIDECAR_SIBLINGS: dict[str, tuple[str, ...]] = {".rmed": (".adapy_fem.json",)}


#: Where a Sesam result's SESTRA.LIS (its eigenfrequencies) is kept beside it in storage: the same
#: folder, or a simulation run's ``logs/`` beside its artefacts.
SESTRA_LIS_CANDIDATES = ("SESTRA.LIS", "logs/SESTRA.LIS")


def sestra_lis_keys(source_key: str) -> list[str]:
    """The storage keys a ``.SIN``'s SESTRA.LIS may be at, nearest first."""
    folder = source_key.rsplit("/", 1)[0] + "/" if "/" in source_key else ""
    return [folder + c for c in SESTRA_LIS_CANDIDATES]


def file_meta_record_key(key: str) -> str:
    """Where the record of ``key``'s provenance sidecar is (``x/A.meta.json``, shared by the files of
    one stem): under the file's own derived prefix, one for each file."""
    return f"_derived/{key.strip('/')}.file-meta{RECORD_SUFFIX}"


def is_simulation_key(key: str) -> bool:
    """A key under the simulation runs' prefix, which only a run's job may write."""
    return key.lstrip("/").startswith("_simulations/")


def _normalized_key_parts(key: str) -> list[str]:
    """Path segments of ``key`` after normalising whitespace, backslashes, ``.`` and ``..``."""
    parts: list[str] = []
    for part in key.strip().replace("\\", "/").split("/"):
        if part == "..":
            parts[-1:] = []
        elif part not in ("", "."):
            parts.append(part)
    return parts


def is_preference_key(key: str) -> bool:
    """A key under the per-user preference files (routes/preferences.py, a server with no
    database), or derived from one. Private to the user they belong to: the blob routes and
    any route reading referenced keys refuse them outright (including leading slashes, dot
    segments, backslashes, and ``_derived/``/``_reconvert/`` wrappers), since a scope's
    members may read its blobs but not each other's preferences."""
    root = PREFERENCES_PREFIX.rstrip("/")
    if root not in key:
        return False
    made = False
    begins = True
    for part in _normalized_key_parts(key):
        if begins and part == root:
            return True
        result = begins and part in ("_derived", "_reconvert")
        made = made or result
        begins = result or (made and part == "file")
    return False


def is_derived_key(key: str) -> bool:
    return key.lstrip("/").startswith("_derived/")


# Internal namespaces hidden from file listings / the storage explorer. ``_derived/`` is the
# admin-managed convert-output cache; ``_overlays/`` is the auto-disposed utility overlay bucket
# (merge-preview / diff GLBs). Neither is a user file. Use this for DISPLAY filtering; keep
# is_derived_key for derived-product logic (rename/cleanup/grouping), which must not treat an
# ephemeral overlay as a source's derived product.
# Internal namespaces that are not user files. ONE definition: is_hidden_key answers "is this key
# hidden?", and storage.list(skip_prefixes=...) uses the same tuple to avoid ENUMERATING them —
# a listing that skipped a different set than it filtered would be a silent correctness bug (a real
# file vanishing from the browser), so the two must not drift.
#
# DO NOT add PUBLISHED_ASSET_PREFIX ("assets/") to this tuple. It looks like it belongs — those
# blobs are machine-published rather than hand-uploaded, and a scope can hold thousands of them —
# but they are the *only* record of what has been published: clients project a browsable hierarchy
# out of the key listing returned by GET /api/scopes/{scope}/files, because that route is the sole
# index of the prefix (it returns no per-prefix filter and no pagination, so one listing is the
# whole answer). Hiding them would not degrade such a client, it would silently blank it — every
# published dataset would read as "never published" with no error anywhere. If the listing really
# has to shrink, add a prefix filter to the route rather than making the keys invisible.
#: Internal managed assets belonging to ``.adafea`` FEA objects (raw CAD, adjusted/partitioned
#: topology, partition documents, volume meshes, and solver result files). Kept hidden from the
#: user file listing so dependent files cannot be accidentally deleted next to the ``.adafea``
#: object, and never cleared by "Clear temp files".
FEA_OBJECT_ASSETS_PREFIX = "_fea_objects/"

#: Per-user preference files on a server with no database (routes/preferences.py).
PREFERENCES_PREFIX = "_prefs/"

#: The hidden namespaces of DERIVED or SYSTEM data -- made by the server or a tool from something
#: else (a cache, a build product, a throwaway, bookkeeping), never content a user made. Hidden from
#: every file listing like the rest of HIDDEN_PREFIXES, and also left out of the admin Storage tab's
#: source rows (routes/admin_storage.py), where only the convert cache (``_derived/``) is shown, under
#: the source it was made from. One list: a new derived namespace is added here and nowhere else.
DERIVED_DATA_PREFIXES: tuple[str, ...] = (
    "_derived/",
    "_overlays/",
    "_reconvert/",
    # The connection-inspect tool's built joints (routes/connections.py: GLB and weld-assembly JSON,
    # keyed by spec and digest) and the dev connection builder's (dev_connections.py, under
    # ``_dev/connections/``): derived products, read by key.
    "_connections/",
    "_dev/",
    # The element-association store (ada.assoc.store) and its reindex markers.
    "_assoc/",
    # Uploads staged before they are taken in (robot_bundles.py ``_staging/robot-bundles``).
    "_staging/",
)


def is_derived_data_key(key: str) -> bool:
    """A key under one of DERIVED_DATA_PREFIXES: derived or system data, not a user's file."""
    return key.lstrip("/").startswith(DERIVED_DATA_PREFIXES)


HIDDEN_PREFIXES: tuple[str, ...] = (
    *DERIVED_DATA_PREFIXES,
    "_procedural/",
    "_equipment/",
    # The equipment/system catalogs of a server with no database (catalog_store.py).
    "_catalogs/",
    "_engines/",
    "_groups/",
    # Saved scene states (``_scenes/states.json``), written by the viewer like the saved groups.
    "_scenes/",
    # Convex-contact clash runs (ada.clash.sidecar). Not client-written through the blob route: a
    # browser's run is POSTed to /clash-contacts/runs, which validates it before storing it.
    "_clash/",
    # Simulation runs (ada.simulation.runs): the run record and what the provider stored. Written by
    # the run's job only, never through the blob route, and kept when temp files are cleared: a run
    # can take hours to make.
    "_simulations/",
    # Dependent assets owned by `.adafea` FEA objects (raw CAD, partition docs, volume meshes,
    # solver results). Hidden from the root file tree and expanded inline under the `.adafea` row.
    FEA_OBJECT_ASSETS_PREFIX,
    # A user's preference documents on a server with no database (routes/preferences.py): the
    # viewer's panel layout, say. Never through the blob route (``is_preference_key``).
    PREFERENCES_PREFIX,
)


# The hidden namespaces that are only caches or throwaways, regenerated on demand: the convert-output
# cache, auto-disposed utility overlays and the gallery's throwaway re-conversions. What "Clear temp
# files" removes. NOT the rest of HIDDEN_PREFIXES: procedural models, equipment, engine wheels, saved
# clash groups and clash runs are content a user made.
TEMP_PREFIXES: tuple[str, ...] = ("_derived/", "_overlays/", "_reconvert/")


def is_hidden_key(key: str) -> bool:
    return key.lstrip("/").startswith(HIDDEN_PREFIXES)


def is_fea_object_asset_key(key: str) -> bool:
    """A managed artefact belonging to an ``.adafea`` FEA object under ``_fea_objects/``."""
    return key.lstrip("/").startswith(FEA_OBJECT_ASSETS_PREFIX)


# Per-scope state the VIEWER writes through the generic blob route -- the saved groups at
# ``_groups/groups.json`` and the saved scene states at ``_scenes/states.json``. Hidden like the rest
# (it is not a user file), but unlike ``_derived/`` it is client-written, so the upload route exempts
# it from the source-extension whitelist rather than refusing a ``.json`` that no converter reads.
SCOPE_STATE_PREFIXES: tuple[str, ...] = ("_groups/", "_scenes/")


def is_scope_state_key(key: str) -> bool:
    return key.lstrip("/").startswith(SCOPE_STATE_PREFIXES)


#: The files the viewer keeps for EVERYBODY in a scope, each one document that many people change: saved
#: groups, scene states, and per collection the tree sets, the tree view and the provider options. Whoever
#: can open the scope may replace them; every other stored file is its uploader's (ada.comms.rest.replacing).
#: The exact names, so that no other file is open to all by lying beside them.
VIEWER_SHARED_FILES: tuple[re.Pattern[str], ...] = (
    re.compile(r"_groups/groups\.json"),
    re.compile(r"_scenes/states\.json"),
    re.compile(r"assets/_(sets|view|options)/[^/]+\.json"),
)


def is_viewer_shared_file(key: str) -> bool:
    return any(p.fullmatch(key.lstrip("/")) for p in VIEWER_SHARED_FILES)


# The viewer's animated sequences (a recording of a modelling session and its camera, replayed on the
# viewer's timeline): ``animated-sequences/<name>.sequence.json``, written by the viewer, and the
# compiled results a sequence shows copied beside it (``<name>.files/*.glb``, an accepted source
# already). A user's file -- listed in the folder, opened from the Timeline panel -- but a ``.json``
# no converter reads, so the upload route exempts it from the source-extension whitelist.
ANIMATED_SEQUENCES_PREFIX = "animated-sequences/"


def is_animated_sequence_key(key: str) -> bool:
    clean = key.lstrip("/")
    return clean.startswith(ANIMATED_SEQUENCES_PREFIX) and clean.lower().endswith(".sequence.json")


def is_subject_key(key: str) -> bool:
    """A simulation subject's file (``<name>.<kind>.json``, ``ada.simulation.subjects``): a ``.json``
    no converter reads, put through the blob route by whatever offers the subject -- a studio
    handing a run to this one (``ada.comms.rest.simulation_relay``) -- so the upload route exempts
    it from the source-extension whitelist, as it does viewer-written scope state."""
    from ada.simulation.subjects import SUBJECT_KINDS

    clean = key.lstrip("/")
    name = clean.rsplit("/", 1)[-1].lower()
    if name.endswith((".adafea", ".vol.bin", ".npz")):  # ADA Studio FEA objects & hexpipe volume meshes
        return True
    # Self-contained FEA object bundle artefacts (partition.json, report.json, excludes.json, manifests)
    if clean.startswith("fea-objects/") and name.endswith(".json"):
        return True
    return any(name.endswith(f".{kind}.json") or name.endswith(f".{kind}.json.gz") for kind in SUBJECT_KINDS)


def is_versions_artefact_key(key: str) -> bool:
    """``versions/<branch>/<commit>/<file>`` blobs are pre-built outputs
    pushed by CI rather than conversion sources, so the supported-source
    extension whitelist doesn't apply to them. The ``_derived/`` guard
    still does.
    """
    return key.lstrip("/").startswith("versions/")


# Prefix for published dataset blobs, written under an opaque
# ``assets/<collection>/<subject>/<revision>/<file>`` convention. Core attaches no meaning to any
# segment: they are opaque tokens owned by whoever publishes them.
PUBLISHED_ASSET_PREFIX = "assets/"


def is_published_asset_key(key: str) -> bool:
    """``assets/<collection>/<subject>/<revision>/<file>`` blobs are published
    datasets — index/manifest JSON and packed data files — rather than
    conversion sources, so the supported-source extension whitelist doesn't
    apply to them. The ``_derived/`` guard still does.

    Deliberately a **separate** predicate from :func:`is_versions_artefact_key`
    rather than one more prefix inside it, because the two differ on
    *deletability*, not just on the write gate:

    * ``versions/`` blobs are pushed by CI and are admin-managed for their
      whole life — a user must not be able to remove a build output.
    * These are published by a user, so whoever published them must be able to
      remove them, including (especially) when they published the wrong bytes.

    ``_reject_protected_key`` in :mod:`ada.comms.rest.app` reads
    ``is_versions_artefact_key``, so folding ``assets/`` into it would buy the
    write exemption at the cost of making every published dataset permanently
    undeletable by its own publisher — a one-way door on every byte written.
    """
    return key.lstrip("/").startswith(PUBLISHED_ASSET_PREFIX)


# Prefix for images a user keeps beside their models (a screenshot of a view, a figure for a
# report): ``images/<any path>/<file>.<png|jpg|jpeg|webp>``. A stored blob like ``assets/``, not a
# conversion source, so the upload gates exempt it from the source-extension whitelist; unlike
# ``assets/`` the exemption is for image extensions only, so the prefix is no back door for any
# file type. Visible in the plain file listing (they are the user's files) and kept out of the
# convert page's source list (nothing converts an image). The ``_derived/`` guard still applies.
IMAGE_ASSET_PREFIX = "images/"
IMAGE_ASSET_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})


def is_image_asset_key(key: str) -> bool:
    """``images/.../<file>.png`` (or ``.jpg``, ``.jpeg``, ``.webp``): an image a user keeps in the scope."""
    clean = key.lstrip("/")
    return clean.startswith(IMAGE_ASSET_PREFIX) and _ext(clean) in IMAGE_ASSET_EXTS


def is_supported_source(key: str) -> bool:
    ext = _ext(key)
    return (
        ext in ConverterRegistry.all_sources()
        or ext in _BUNDLE_EXTS
        or ext in _STREAMING_FEA_EXTS
        or ext == FEA_SHOW_EXT
    )


def supported_targets_for(source_key: str) -> list[str]:
    """Return the target formats viable for a given source key.

    Reads from :class:`ConverterRegistry` so new ``@converter``
    registrations show up here automatically. Bundles
    (``.zip``) inherit the targets of the inner-deck format the
    bundle currently emits — which is the same Abaqus ``.inp``
    family the ada-loadable group covers, so we mirror that
    group's targets without re-implementing bundle inspection
    just to answer the dropdown.
    """
    ext = _ext(source_key)
    if ext in _BUNDLE_EXTS:
        # Bundles unpack to a single Abaqus deck; the inner deck is
        # ada-loadable, so it can target any of that group's
        # registrations. We synthesize the answer rather than peek
        # inside the zip on every dropdown call.
        return ConverterRegistry.targets_for(".inp")
    return ConverterRegistry.targets_for(ext)


_TRUE = {"1", "true", "yes", "on"}


_FALSE = {"0", "false", "no", "off"}


def is_fea_result_key(key: str) -> bool:
    return _ext(key) in _FEA_RESULT_EXTS


def _target_formats() -> frozenset[str]:
    """The facade's ``TARGET_FORMATS`` snapshot (taken once every built-in family has registered),
    read at call time so this module carries no import-time dependency on the facade."""
    from ..converter import target_formats

    return target_formats()


#: Per-file siblings written BESIDE a user file (not under ``_derived/``): the export provenance
#: sidecar and its thumbnail, ``x/A.ifc`` -> ``x/A.meta.json`` / ``x/A.thumb.png``
#: (``ada.comms.rest.search_export.sidecar_key``). Hidden from listings, carried by rename/move,
#: removed with the file.
FILE_SIDECAR_SUFFIXES: tuple[str, ...] = (".meta.json", ".thumb.png")
#: A folder-level list of what an export wrote (``<folder>/_export.json``); hidden from listings.
EXPORT_INDEX_FILENAME = "_export.json"


def is_file_sidecar_key(key: str) -> bool:
    """A per-file sibling or an export index -- metadata about files, not a file to list."""
    name = key.rsplit("/", 1)[-1]
    return name == EXPORT_INDEX_FILENAME or name.endswith(FILE_SIDECAR_SUFFIXES)


def file_sidecar_keys(key: str) -> list[str]:
    """The per-file siblings ``key`` may have (its last extension replaced by each suffix)."""
    head, _, name = key.rpartition("/")
    stem = name.rsplit(".", 1)[0] if "." in name.lstrip(".") else name
    base = f"{head}/{stem}" if head else stem
    return [f"{base}{suffix}" for suffix in FILE_SIDECAR_SUFFIXES]


_JOINT_THUMB_RE = re.compile(r"\.j\d+\.thumb\.png$")


def joint_thumb_keys(key: str, live_keys) -> list[str]:
    """The per-hit thumbnails of a merged export file among ``live_keys``: ``x/A.ifc`` ->
    ``x/A.j0000.thumb.png``, ... (``ada.comms.rest.search_export.joint_thumb_key``)."""
    base = file_sidecar_keys(key)[0][: -len(".meta.json")]
    return sorted(k for k in live_keys if k.startswith(base) and _JOINT_THUMB_RE.fullmatch(k[len(base) :]) is not None)


def stats_sidecar_key(glb_key: str) -> str:
    """The quantity take-off written ALONGSIDE a converted GLB.

    A sibling of the GLB's own key -- the same path with ``.stats.json`` in place of ``.glb`` --
    so one rule covers every variant a conversion can produce and the two keys cannot drift
    apart. Deliberately the same rule ``procedural_stats_key`` uses for a compiled model: the
    viewer's Stats panel asks the same question of both, and an ordinary uploaded file had no
    answer at all before this (the take-off existed only for models compiled by the procedural
    engine, so `Stats` and `Take-off` sat empty for every IFC anyone loaded).
    """
    if glb_key.endswith(".glb"):
        return f"{glb_key[: -len('.glb')]}.stats.json"
    return f"{glb_key}.stats.json"
