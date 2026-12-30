"""Direct Sesam SIN (Norsam binary) → :class:`FEAResult` reader.

Builds the same internal state shape :class:`SifReader` produces
(``nodes``, ``node_ids``, ``elements``, ``_other``, ``_sections``,
``_gelref1``, ``results``), but populated *directly* from the binary
records via :mod:`sin_reader`. No SIF text round-trip — the streaming
bake feeds ``MeshData`` and ``FieldArtefactMeta`` straight from this
adapter via the unchanged :class:`Sif2Mesh` consumer.

A separate :mod:`sin_to_sif` module still emits SIF text for
debugging / interop, but isn't on the read path.
"""

from __future__ import annotations

import functools
import math
import pathlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

import numpy as np

from ada.fem.formats.sesam.read import cards
from ada.fem.formats.sesam.results.read_sif import SifReader
from ada.fem.formats.sesam.results.result_catalog import semantic_name
from ada.fem.formats.sesam.results.rv_table import _RaggedRows
from ada.fem.formats.sesam.results.sin_reader import (
    SinFile,
    SuperElementInfo,
    SuperElementSpec,
    open_sin,
)
from ada.fem.results import sin_native
from ada.fem.results.cases import (  # noqa: F401 -- defined there, imported from here too
    CombinationRecipe,
)

if TYPE_CHECKING:
    from ada.fem.results.common import FEAResult

# Mirror the SIF reader's card-group lists so a record-type seen in
# the SIN block index is routed to the same bucket Sif2Mesh expects.
_OTHER_CARDS = (
    cards.UNITS,
    cards.BNDOF,
    cards.BNTRCOS,
    cards.GUNIVEC,
    cards.GELTH,
    cards.TDSECT,
    cards.TDMATER,
    cards.MISOSEL,
    cards.MORSMEL,
    cards.TDSETNAM,
    cards.GSETMEMB,
    cards.TDRESREF,
    cards.GBEAMG,
    # Beam eccentricities. Without these a stiffener is drawn on its element axis
    # instead of offset onto the plate it stiffens -- see ``element_eccentricities``.
    cards.GECCEN,
)
_SECTION_CARDS = (cards.GIORH, cards.GBOX, cards.GPIPE, cards.GLSEC)
_RESULT_CARDS = (
    cards.RVNODDIS,
    cards.RDNODREA,
    cards.RVNODREA,
    cards.RVSTRESS,
    cards.RDPOINTS,
    cards.RDSTRESS,
    cards.RDIELCOR,
    cards.RDRESREF,
    cards.RVFORCES,
    cards.RDFORCES,
)

# Text-typed records: the numeric payload ends with a label string
# that ``iter_text_records`` extracts separately. SifReader's
# ``iter_card`` appends that string as the last list element for
# these names — mirror exactly so ``Sif2Mesh.get_materials`` etc.
# can do ``x[-1]`` to recover the name.
_TEXT_CARDS = {"TDSECT", "TDSETNAM", "TDMATER", "TDRESREF"}


def _records_for(sin: SinFile, card, *, step: int | None = None, elements: set[int] | None = None) -> list[list]:
    """Pull every record of one type into the SifReader-compatible
    list shape.

    SifReader's ``iter_card`` keeps NFIELD as the first list element
    whenever the card's ``components[0] == "nfield"`` (which is true
    for every result card plus the TD* text cards) — downstream
    consumers like ``cards.RVSTRESS.get_indices_from_names`` resolve
    field names *against the components list*, so the NFIELD prefix
    must be in the data array to keep their indices in sync. For
    non-nfield cards (GNODE, GCOORD, GELMNT1) we omit the prefix to
    match SIF reader's behaviour there too.

    ``step``: when not None, only RV* records whose first data word
    (IRES) equals ``step`` are returned. Non-RV cards ignore the
    filter (mesh / section / material data is shared across steps).
    """
    type_name = card.name
    if type_name not in sin.type_blocks:
        return []
    has_nfield = card.components and card.components[0] == "nfield"
    if type_name in _TEXT_CARDS:
        out: list[list] = []
        for prefix, text in sin.iter_text_records(type_name):
            # Numeric fields after NFIELD = len(prefix); +1 for NFIELD
            # itself gives the SIF-style record-length count.
            row: list = [float(len(prefix) + 1), *prefix] if has_nfield else list(prefix)
            if text:
                row.append(text)
            out.append(row)
        return out
    # Only RV* records carry IRES in their first data word — apply the
    # step filter just there.
    rec_filter = step if (step is not None and type_name in _RV_TYPE_NAMES) else None
    # ``elements`` narrows RVFORCES to the records whose IELNO (second data
    # word) the caller needs — a caller that only reads line forces for a small
    # subset of beam elements avoids decoding the whole model's forces.
    elem_filter = elements if type_name == cards.RVFORCES.name else None
    out_num: list[list] = []
    for rec in sin.iter_records(type_name, where_first_word=rec_filter, where_second_word=elem_filter):
        # NFIELD is len(rec) + 1 (the count includes itself); +1 for
        # the implicit prefix word that SIN stores but iter_records
        # strips.
        row = [float(len(rec) + 1), *rec] if has_nfield else list(rec)
        out_num.append(row)
    return out_num


@dataclass
class SinReader(SifReader):
    """Drop-in replacement for :class:`SifReader` populated from a
    SIN binary file rather than SIF text.

    Inherits every helper :class:`Sif2Mesh` calls (``get_sections``,
    ``get_sets``, ``get_materials``, ``get_tdsect_map``, …) — those
    only look at ``self._other`` / ``self._sections`` / ``self._gelref1``
    dicts, which we populate from the SIN binary in :meth:`_load_static` and
    :meth:`load_step` / :meth:`load_combination`. The
    base ``file`` field is unused on this path (no text iteration);
    it's set to ``None`` to satisfy the dataclass shape.
    """

    sin: SinFile = None
    file: object = None  # unused — kept for SifReader dataclass shape
    step: int | None = None  # when set, only this IRES is materialised
    # How a COMPLEX result case (RDRESREF COMPLX=1) is presented: as its response
    # at this phase angle, in radians — R cos Φ − I sin Φ per component. The
    # default 0 is the real part; −π/2 gives the imaginary part. Combinations do
    # not use it: they read the raw real and imaginary words and apply their own
    # per-term phases. See :func:`_present_complex_rows`.
    complex_phase: float = 0.0

    def complex_cases(self) -> frozenset[int]:
        """Result IRES the deck flags complex (RDRESREF COMPLX), read once."""
        cached = getattr(self, "_complex_cases", None)
        if cached is None:
            cached = read_complex_result_cases(self.sin)
            self._complex_cases = cached
        return cached

    def combination_terms(self) -> dict[int, CombinationRecipe]:
        """The deck's RDRESCMB recipes, read once."""
        cached = getattr(self, "_combination_terms", None)
        if cached is None:
            cached = read_result_combination_terms(self.sin)
            self._combination_terms = cached
        return cached

    def _load_static(self) -> None:
        """Read the step-invariant blocks once: mesh (GCOORD/GNODE/
        GELMNT1/GELREF1), sections, other, and the non-RV* result cards
        (e.g. the RDPOINTS super-headers). Idempotent-by-reuse: callers
        that stream many steps run this once, then :meth:`load_step` per
        step only re-reads the RV* tables."""
        gcoord_rows = _records_for(self.sin, cards.GCOORD)
        if gcoord_rows:
            self.nodes = np.array(gcoord_rows, dtype=float)
        # GNODE records: SifReader truncates to [nodex, nodeno] (external,
        # internal), and so does this.
        gnode_rows = _records_for(self.sin, cards.GNODE)
        if gnode_rows:
            self.node_ids = np.array([row[:2] for row in gnode_rows], dtype=float)
        # GELMNT1 records: reshape to (eltyp, elno, nids, elnox) — the
        # ``cards.GELMNT1`` field order is (elnox, elno, eltyp,
        # eltyad, nids…), so eltyp is at index 2 and the node-ref
        # list starts at index 4.
        elnox_idx, elno_idx, eltyp_idx, nids_idx = cards.GELMNT1.get_indices_from_names(
            ["elnox", "elno", "eltyp", "nids"],
        )
        gelmnt_rows = _records_for(self.sin, cards.GELMNT1)
        if gelmnt_rows:
            self.elements = [(row[eltyp_idx], row[elno_idx], row[nids_idx:], row[elnox_idx]) for row in gelmnt_rows]
        gelref_rows = _records_for(self.sin, cards.GELREF1)
        if gelref_rows:
            self._gelref1 = gelref_rows

        for card in _OTHER_CARDS:
            rows = _records_for(self.sin, card)
            if rows:
                self._other[card.name] = rows

        for card in _SECTION_CARDS:
            rows = _records_for(self.sin, card)
            if rows:
                self._sections[card.name] = rows

        # Non-RV* result cards (e.g. RDPOINTS) are step-invariant — read
        # them once and stash so load_step can prepend them to each step's
        # results without re-reading.
        self._static_results = []
        for card in _RESULT_CARDS:
            if card.name in _RV_TYPE_NAMES:
                continue
            rec = self._read_result_card(card, step=None)
            if rec is not None:
                self._static_results.append(rec)
        self._static_loaded = True

    def load_step(self, step: int | None, cards: "set[str] | None" = None) -> None:
        """(Re)materialise just the per-step RV* result tables for
        ``step`` on top of the static blocks. ``step is None`` reads every
        step (the full-materialise path). Cheap to call repeatedly: the
        mesh/section/RDPOINTS blocks are not touched.

        ``cards`` restricts which RV blocks are gathered — e.g. just
        ``{"RVNODDIS"}`` when only the nodal field is being emitted. The bake
        iterates one field at a time, so loading only that field's card avoids
        re-gathering the other cards (and, on a range-backed byte source,
        re-fetching their pages) once per field."""
        if not getattr(self, "_static_loaded", False):
            self._load_static()
        self.step = step
        want = None if cards is None else set(cards)
        # Fresh per-step results = static (RDPOINTS …) + this step's RV*.
        self.results = list(self._static_results)
        for card in _RESULT_CARDS:
            if card.name not in _RV_TYPE_NAMES:
                continue
            if want is not None and card.name not in want:
                continue
            rec = self._read_result_card(card, step=step)
            if rec is not None:
                self.results.append(rec)

    def load_combination(
        self,
        step: int,
        recipe: "CombinationRecipe | dict[int, float]",
        cards: "set[str] | None" = None,
    ) -> None:
        """Materialise a linear ``RDRESCMB`` case from its stored basic cases.

        ``recipe`` is a :class:`CombinationRecipe` (factors AND phases, as
        :func:`read_result_combination_terms` returns them) or the legacy
        ``{basic: factor}`` dict, which means a real combination at zero phase.

        Combination is deliberately performed on the raw RV component values,
        before :class:`Sif2Mesh` computes any nonlinear derived quantities such
        as principal or von Mises stress.  The entity columns (node or element,
        result point, descriptor, transformation flag) must be identical across
        contributing cases; a drift is an input/schema error and is surfaced.
        """

        if not getattr(self, "_static_loaded", False):
            self._load_static()
        self.step = int(step)
        want = None if cards is None else set(cards)
        self.results = list(self._static_results)
        for card in _RESULT_CARDS:
            if card.name not in _RV_TYPE_NAMES:
                continue
            if want is not None and card.name not in want:
                continue
            combined = self._combine_card(card, int(step), CombinationRecipe.coerce(recipe))
            if combined is not None:
                self.results.append((card.name, combined))

    def _combine_card(self, card, step: int, recipe: CombinationRecipe, basic_tables: dict | None = None):
        """Superpose one RV card of ``recipe``'s basic cases → the combination's table (or None).

        ``basic_tables`` (``{basic IRES: card read}``), when given, memoises the
        basic cases' reads across calls: a deck's combinations reuse the same few
        basic cases over and over, and reading one is a pass over the card. Its
        tables are only read from, never modified.

        A per-record (ragged) table is superposed as arrays (:class:`_RaggedRows`)
        and turned back into rows once, for the finished combination."""
        complex_cases = self.complex_cases()
        value_start = int(_RV_VALUE_START[card.name])
        combined = None
        reference = None
        for basic_step, factor, phase in recipe.terms:
            if basic_tables is not None and int(basic_step) in basic_tables:
                rows = basic_tables[int(basic_step)]
            else:
                # Raw: the combination needs a complex case's real AND imaginary words.
                rec = self._read_result_card(card, step=int(basic_step), raw=True, ragged=True)
                rows = None if rec is None else rec[1]
                if isinstance(rows, list) and len(rows) > 1:
                    rows = _RaggedRows.from_rows(rows, value_start)
                if basic_tables is not None:
                    basic_tables[int(basic_step)] = rows
            if rows is None or len(rows) <= 1:
                continue
            combined = _accumulate_rv_combination(
                card,
                combined,
                rows,
                float(factor),
                combination_step=int(step),
                phase=float(phase),
                basic_complex=int(basic_step) in complex_cases,
                combination_complex=recipe.complex,
                reference_step=reference,
            )
            if reference is None:
                reference = int(basic_step)
        if isinstance(combined, _RaggedRows):
            combined = combined.to_rows()
        if combined is not None and recipe.complex:
            # A complex combination is presented like any complex case.
            combined = _present_complex_rows(card, combined, frozenset({int(step)}), self.complex_phase)
        return combined

    def stored_steps(self) -> set[int]:
        """Result-case ids the SIN physically stores, from the RV* tables."""
        return stored_result_cases(self.sin)

    def _read_result_card(self, card, step, *, raw: bool = False, ragged: bool = False):
        """Read one result card → ``(name, rows)`` (or None if the block
        is absent), step-filtered for RV* cards.

        Complex result cases' RV* rows are presented at :attr:`complex_phase`
        (one word per component, like a real case) unless ``raw`` — the
        combination path needs their real and imaginary words.

        An RV* table of varying width comes back as :class:`_RaggedRows`, gathered
        as arrays, rather than as a list of rows. ``ragged`` is accepted for older
        callers and no longer changes anything.

        SifReader keeps the first record as the type-block "super-header"
        (`[-ndim, ndim, dim0, …]`) and consumers do ``records[1:]`` to skip
        it; SIN stores the shape in the block header, not as a record, so
        we synthesise the super-header. Always emit it even when the block
        has no rows — Sif2Mesh does ``get_result(name)[0]`` and would crash
        on a card missing from results."""
        from ada.core.heartbeat import tick

        block = self.sin.type_blocks.get(card.name)
        if block is None:
            return None
        tick(f"reading {card.name}")
        super_header = [-float(block.ndim), float(block.ndim)] + [float(d) for d in block.dims]
        # Big RV* tables (RVNODDIS/RVSTRESS/RVFORCES — up to tens of
        # millions of rows) dominate the read's heap. Materialise them as
        # one contiguous float64 ndarray via the vectorised gather instead
        # of a per-record list[float] (≈80 B/row vs ≈376 B), padding the
        # synthetic super-header into row 0 — downstream consumers only ever
        # do ``rows[1:]``, so the pad is never read. ``gather_records``
        # returns None for variable-width tables, which fall through to the
        # per-record path.
        wfw = step if (step is not None and card.name in _RV_TYPE_NAMES) else None
        arr = self.sin.gather_records(card.name, where_first_word=wfw)
        if arr is not None and arr.ndim == 2 and arr.shape[1] >= len(super_header):
            sh = np.zeros((1, arr.shape[1]), dtype=np.float64)
            sh[0, : len(super_header)] = super_header
            rows = np.vstack((sh, arr)) if arr.shape[0] else sh
        else:
            elements = getattr(self, "_forces_elements", None) if card.name == cards.RVFORCES.name else None
            rows = None
            # A variable-width RV table (RVSTRESS / RVFORCES widths vary with the
            # element's descriptor; complex and real cases side by side) is gathered
            # as arrays rather than a Python row per record: on a large deck that row
            # loop was most of the read. Sif2Mesh takes the table in this form too.
            # RDPOINTS too: one record per element, held for the whole read; as rows of
            # Python floats it outweighs the mesh.
            value_start = _RAGGED_VALUE_START.get(card.name)
            if value_start is not None:
                gathered = self.sin.gather_ragged_records(card.name, where_first_word=wfw, where_second_word=elements)
                if gathered is not None:
                    rows = _RaggedRows.from_records(super_header, *gathered, value_start)
            if rows is None:
                rows = _records_for(self.sin, card, step=step, elements=elements)
                rows = [super_header, *rows]
        # The card's record bytes are now copied into ``rows`` — drop the
        # mmap pages so the next (often equally large) RV* table doesn't
        # stack its resident pages on top of this one's.
        self.sin.release_record_pages(card.name)
        if not raw and card.name in _RV_TYPE_NAMES:
            complex_cases = self.complex_cases()
            if step is not None:
                complex_cases = complex_cases & {int(step)}
            rows = _present_complex_rows(card, rows, complex_cases, self.complex_phase)
        return (card.name, rows)


@dataclass
class SinMetadata:
    """Cheap, RSS-bounded enumeration of what a SIN contains.

    Built by :func:`read_sin_metadata` in time proportional to the
    pointer-table sizes (not the record-stream sizes) — touches just
    the IRES word of each RV* record. Suitable for the GLB convert
    picker and any UI that needs to list ``(step, field)`` choices
    before the user commits to a render.

    ``field_steps`` keys are SIN type names (``"RVNODDIS"``,
    ``"RVSTRESS"``, ``"RVFORCES"``) — the GLB/picker layer maps them
    to display names. Values are sorted unique IRES (step / result-
    reference id) values seen in that type's records.

    ``combinations`` maps a combination result IRES → ``{basic IRES:
    factor}`` (read from RDRESCMB); ``result_names`` maps any result
    IRES → its label (from TDRESREF). A combination IRES may *or may
    not* also appear in ``field_steps`` — SESTRA "smart load
    combinations" usually store only the basic cases, so combination
    results must be reconstructed by superposing the basic fields.

    ``combinations`` drops each term's phase and so is exact only for real
    cases at zero phase; ``combination_terms`` is the full recipe (factor AND
    phase in radians per term, and whether the combination is complex).
    ``complex_cases`` are the result IRES whose results are complex (RDRESREF
    COMPLX=1), e.g. quasi-static wave cases.
    """

    types: list[str]
    node_count: int
    element_count: int
    field_steps: dict[str, list[int]]
    combinations: dict[int, dict[int, float]] = None
    result_names: dict[int, str] = None
    combination_terms: dict[int, CombinationRecipe] = None
    complex_cases: frozenset[int] = None
    #: Every superelement in the file (see :meth:`SinFile.hierarchy`).
    super_elements: tuple[SuperElementInfo, ...] = ()
    #: On a superelement assembly, the label (``SEL10.IND1``) of the one read;
    #: None for a SIN that holds one superelement.
    super_element: str | None = None

    def __post_init__(self) -> None:
        if self.combinations is None:
            self.combinations = {}
        if self.result_names is None:
            self.result_names = {}
        if self.combination_terms is None:
            self.combination_terms = {}
        if self.complex_cases is None:
            self.complex_cases = frozenset()

    @property
    def steps(self) -> list[int]:
        """All step IDs seen across any RV* type, sorted."""
        seen: set[int] = set()
        for ids in self.field_steps.values():
            seen.update(ids)
        return sorted(seen)

    @property
    def fields(self) -> list[str]:
        return list(self.field_steps.keys())

    @property
    def combination_ids(self) -> list[int]:
        """All defined combination result IRES, sorted."""
        return sorted(self.combinations)

    @property
    def selectable_cases(self) -> list[int]:
        """Every result case a check can request: basic RV* steps plus any
        defined combinations (which superpose those basic steps)."""
        return sorted(set(self.steps) | set(self.combinations))


def read_result_combination_terms(sin: SinFile) -> dict[int, CombinationRecipe]:
    """Read every ``RDRESCMB`` record → ``{combination IRES: CombinationRecipe}``.

    A record is ``[ires, complx, nres, *triplets]`` with ``nres`` triplets
    ``(basic IRES, FACT, PHASE)`` (Results Interface File 4.3.1.11); PHASE is in
    radians. Basic IRES values are the first RV* data word of the basic case's
    records, so they double as the streaming step id.

    A record that cannot be a combination of this file is left out, with a
    warning (see :func:`_combination_record`). The pointer table of a 1-D type
    is read one slot past its dimension (a 1-based table keeps its last record
    there); when the table is 0-based that slot is the word after it, and a
    stale word there can pass the pointer check and point at another type's
    record. Seen on a GeniE results file: the extra ``RDRESCMB`` slot pointed at
    an ``RDRESREF`` record, which read as "combination 6 = 6.0 x case 10",
    replaced the real recipe of case 6 and sent a code check after a basic case
    the file does not have.
    """
    if "RDRESCMB" not in sin.type_blocks:
        return {}
    defined = read_defined_result_cases(sin)
    out: dict[int, CombinationRecipe] = {}
    for rec in sin.iter_records("RDRESCMB"):
        parsed = _combination_record(rec, defined)
        if parsed is None:
            from ada.config import get_logger

            get_logger().warning(
                "RDRESCMB record %s is no combination of this file's result cases (defined: %s); left out",
                [float(x) for x in rec],
                sorted(defined) if defined is not None else "unknown",
            )
            continue
        ires, recipe = parsed
        if ires in out:
            from ada.config import get_logger

            get_logger().warning(
                "RDRESCMB defines combination %s twice; the later record %s replaces %s",
                ires,
                recipe,
                out[ires],
            )
        out[ires] = recipe
    return out


def _combination_record(
    rec: "tuple[float, ...]", defined: "frozenset[int] | None"
) -> "tuple[int, CombinationRecipe] | None":
    """``(IRES, recipe)`` of one ``RDRESCMB`` record, or None when it is not one.

    A genuine record (4.3.1.11) is ``[IRES, COMPLX, NRES, *NRES triplets]`` with
    COMPLX 0 or 1, at least one term with a non-zero factor, and the triplets
    present (the last PHASE may be cut, as before; a record with fewer words is
    left out as a whole). Every term with a factor refers to a result case other
    than the combination itself and, when the file has an ``RDRESREF`` table
    (``defined``), to a case defined there. A word that fails any of these is
    not a recipe to superpose from, whatever the pointer table says.
    """
    if len(rec) < 3:
        return None
    ires = int(round(rec[0]))
    complx = int(round(rec[1]))
    nres = int(round(rec[2]))
    if complx not in (0, 1) or nres < 1:
        return None
    triplets = rec[3:]
    if len(triplets) < 3 * nres - 1:
        return None
    terms: list[tuple[int, float, float]] = []
    for i in range(nres):
        base = 3 * i
        basic = int(round(triplets[base]))
        factor = float(triplets[base + 1])
        phase = float(triplets[base + 2]) if base + 2 < len(triplets) else 0.0
        if factor == 0.0:
            continue
        if basic == ires or (defined is not None and basic not in defined):
            return None
        terms.append((basic, factor, phase))
    if not terms:
        return None
    return ires, CombinationRecipe(complex=complx != 0, terms=tuple(terms))


def read_defined_result_cases(sin: SinFile) -> "frozenset[int] | None":
    """The result IRES the file defines (``RDRESREF``, 4.3.1.12), or None without that table."""
    if "RDRESREF" not in sin.type_blocks:
        return None
    return frozenset(int(round(rec[0])) for rec in sin.iter_records("RDRESREF") if len(rec) >= 1)


def read_result_combinations(sin: SinFile) -> dict[int, dict[int, float]]:
    """Read result-case combination definitions from a SIN as ``{combination
    IRES: {basic IRES: factor}}``.

    The long-standing shape, kept for callers that only list or label
    combinations. It drops each term's PHASE (the third RDRESCMB word, an angle
    in radians — not an imaginary factor), so it is only a faithful recipe for a
    real combination of real cases at zero phase. Anything that superposes
    results must use :func:`read_result_combination_terms`. Zero factors are
    dropped (the basic case contributes nothing and need not be read).
    """
    return {ires: recipe.factors for ires, recipe in read_result_combination_terms(sin).items()}


def read_complex_result_cases(sin: SinFile) -> frozenset[int]:
    """Result IRES whose ``RDRESREF`` COMPLX flag is set (4.3.1.12).

    Their RV* records carry a real AND an imaginary word per component —
    interleaved, ``R1, I1, R2, I2, …`` — which doubles the value words of the
    record (4.3.1.29 RVFORCES, 4.3.1.35 RVNODDIS, 4.3.1.36 RVNODREA,
    4.3.1.49 RVSTRESS). Quasi-static linear cases (ICALTY 6) are the usual
    source. A reader that did not know would take ``R1, I1, R2`` for three
    components.
    """
    if "RDRESREF" not in sin.type_blocks:
        return frozenset()
    out: set[int] = set()
    for rec in sin.iter_records("RDRESREF"):
        # [ires, irno, ieres, icalty, complx, numtyp, ...] — NFIELD stripped.
        if len(rec) >= 5 and int(round(rec[4])) != 0:
            out.add(int(round(rec[0])))
    return frozenset(out)


def read_result_names(sin: SinFile) -> dict[int, str]:
    """Map result IRES → label from the SIN's TDRESREF text records."""
    if "TDRESREF" not in sin.type_blocks:
        return {}
    out: dict[int, str] = {}
    for prefix, text in sin.iter_text_records("TDRESREF"):
        if not prefix or not text:
            continue
        out[int(round(prefix[0]))] = text
    return out


_RV_TYPE_NAMES = ("RVNODDIS", "RVNODREA", "RVSTRESS", "RVFORCES")

# Element field name (as the adapter advertises it) → its RV card, so the
# streaming reader gathers only that field's card per step instead of all of
# them once per field. Nodal fields use their card name directly (RVNODDIS).
_ELEM_FIELD_TO_CARD = {"STRESS": "RVSTRESS", "FORCES": "RVFORCES"}
for _position in ("resultpoints", "elements", "element_average"):
    for _attribute in ("G-STRESS", "P-STRESS", "PM-STRESS", "D-STRESS", "R-STRESS"):
        _ELEM_FIELD_TO_CARD[semantic_name(_position, _attribute)] = "RVSTRESS"
    for _attribute in ("G-FORCE", "B-STRESS"):
        _ELEM_FIELD_TO_CARD[semantic_name(_position, _attribute)] = "RVFORCES"
_NODAL_FIELD_TO_CARD = {
    "RVNODDIS": "RVNODDIS",
    semantic_name("nodes", "DISPLACEMENT"): "RVNODDIS",
    "REACTION-FORCE": "RVNODREA",
}
for _attribute in ("G-STRESS", "P-STRESS", "PM-STRESS", "D-STRESS", "R-STRESS"):
    _NODAL_FIELD_TO_CARD[semantic_name("nodes", _attribute)] = "RVSTRESS"


_RV_VALUE_START = {
    "RVNODDIS": cards.RVNODDIS.get_indices_from_names(["U1|"]),
    "RVNODREA": cards.RVNODREA.get_indices_from_names(["F1|"]),
    "RVSTRESS": cards.RVSTRESS.get_indices_from_names(["irstrs"]) + 1,
    "RVFORCES": cards.RVFORCES.get_indices_from_names(["irforc|"]) + 1,
}
# Cards read as arrays (:class:`_RaggedRows`) rather than as rows of Python floats.
_RAGGED_VALUE_START = {
    **{name: int(start) for name, start in _RV_VALUE_START.items()},
    "RDPOINTS": int(cards.RDPOINTS.get_indices_from_names(["bulk"])),
}


# The columns that say WHICH entity a row belongs to, per RV card. Two basic
# cases superpose row by row, so these must agree; the other header words are
# per-case descriptors and may differ. RVNODREA's IRBOC is the case in point: it
# references the boundary-condition description RDNODBOC (4.3.1.36), which a
# deck may number per basic case while the node, its reaction components and
# its transformation are the same.
_RV_ENTITY_COLUMNS = {
    "RVNODDIS": ("inod", "irdva|", "itrans|"),
    "RVNODREA": ("inod", "irrea|", "itrans|"),
    "RVSTRESS": ("iielno", "ispalt", "irstrs"),
    "RVFORCES": ("ielno", "ispalt", "irforc|"),
}


def _combination_values(values, factor: float, phase: float, *, basic_complex: bool, combination_complex: bool):
    """One basic case's contribution to a combination, per value word.

    ``values`` is a float32 array whose last axis holds value words — one row's
    components, or several rows' concatenated, which is the same thing as long
    as every row of a complex case has an even count. A complex case's words are
    interleaved ``R1, I1, R2, I2, …`` (the RDIS/IDIS, STRESS/ISTRESS pairs of
    4.3.1.35 / 4.3.1.49 sit INSIDE the per-component repeat).

    The contribution is Table 4.1 of the Results Interface File (4.3.1.1,
    applied to RDRESCMB by 4.3.1.11), with ``phase`` in radians::

        combination real:     R cos Φ − I sin Φ                     (I = 0 for a real case)
        combination complex:  R cos Φ − I sin Φ,  I cos Φ + R sin Φ  (interleaved again)

    all times FACT. The result has the COMBINATION's shape: half the words of a
    complex case when the combination is real, twice a real case's when it is
    complex. The minus sign on I sin Φ, and the interleaving, were also checked
    against Sesam Xtract's own evaluation of a deck's stored recipes: they agree
    to float32 noise, where a plus sign is off by about half the displacement.
    A complex combination (RDRESCMB COMPLX=1) follows the same table but has
    not been checked against a reference.

    FACT·cos Φ and FACT·sin Φ are formed in double and rounded to float32 once,
    then applied in float32 like the rest of the superposition. At Φ = 0 that is
    exactly ``float32(FACT)``, so a real term at zero phase is bit-for-bit the
    long-standing ``value * float32(FACT)``; the rounding order for a non-zero
    phase is our choice, not something the manual specifies.
    """
    c = np.float32(factor * math.cos(phase))
    s = np.float32(factor * math.sin(phase))
    if basic_complex:
        re, im = values[..., 0::2], values[..., 1::2]
    else:
        re, im = values, None
    real = re * c
    if im is not None and s != 0:
        real = real - im * s
    if not combination_complex:
        return real
    imag = re * s
    if im is not None:
        imag = im * c + imag
    out = np.empty(real.shape[:-1] + (2 * real.shape[-1],), dtype=np.float32)
    out[..., 0::2] = real
    out[..., 1::2] = imag
    return out


def _check_rv_entities(card, reference, current, *, combination_step, current_step, reference_step) -> None:
    """Raise when two contributors' rows do not describe the same entities.

    ``reference`` / ``current`` are ``(rows, n_entity_columns)`` arrays of the
    card's :data:`_RV_ENTITY_COLUMNS`. Superposing rows that belong to different
    nodes or elements would produce numbers that look valid and mean nothing.
    """
    differ = reference != current
    if not differ.any():
        return
    row, col = (int(x) for x in np.argwhere(differ)[0])
    name = _RV_ENTITY_COLUMNS[card.name][col].rstrip("|").upper()
    earlier = f"basic case {reference_step}" if reference_step is not None else "an earlier basic case"
    raise ValueError(
        f"{card.name} combination {combination_step}: basic case {current_step} and {earlier} disagree on "
        f"{name} at data row {row + 1} ({reference[row, col]:g} vs {current[row, col]:g}); "
        "their rows do not describe the same entities, so they cannot be superposed"
    )


def _accumulate_rv_combination(
    card,
    accumulated,
    rows,
    factor: float,
    *,
    combination_step: int,
    phase: float = 0.0,
    basic_complex: bool = False,
    combination_complex: bool = False,
    reference_step: int | None = None,
):
    """Accumulate one basic RV table into a synthetic combination table.

    ``rows`` is the basic case's table as read (row 0 the super-header), either
    one ndarray or a list of rows. ``phase`` (radians), ``basic_complex`` (the
    basic case's RDRESREF COMPLX) and ``combination_complex`` (the RDRESCMB
    COMPLX) select the Table 4.1 formula — see :func:`_combination_values`. The
    accumulated table has the combination's shape, and each row's NFIELD word
    counts the words it now holds. ``reference_step`` names the first
    contributor in an error message.
    """

    value_start = int(_RV_VALUE_START[card.name])
    ires_i = int(card.get_indices_from_names(["ires"]))
    entity_i = card.get_indices_from_names(list(_RV_ENTITY_COLUMNS[card.name]))
    kind = dict(basic_complex=basic_complex, combination_complex=combination_complex)

    # One case can arrive vectorised and another per record (a table is ragged
    # when its cases differ in width); they meet on the per-record form below.
    if isinstance(rows, np.ndarray) and (accumulated is None or isinstance(accumulated, np.ndarray)):
        current = np.asarray(rows, dtype=np.float64)
        current_step = int(current[1, ires_i]) if current.shape[0] > 1 else None
        values = np.asarray(current[1:, value_start:], dtype=np.float32)
        if basic_complex and values.shape[1] % 2:
            raise ValueError(f"{card.name} case {current_step} is flagged complex but stores an odd count of values")
        # NORSAM result values and factors are IEEE float32 words. The reference postprocessor
        # superposes them in that precision, one contributor at a time.
        # Keeping the accumulator in float64 changes cancellation-heavy
        # combinations by visible amounts (several tenths for stresses of
        # order 1e6), even though every input word is identical.
        contribution = _combination_values(values, factor, phase, **kind)
        if accumulated is None:
            width = value_start + contribution.shape[1]
            if width == current.shape[1]:
                out = current.copy()
            else:
                out = np.zeros((current.shape[0], width), dtype=np.float64)
                out[:, :value_start] = current[:, :value_start]
                keep = min(width, current.shape[1])
                out[0, :keep] = current[0, :keep]
                # NFIELD counts the words the record holds (4.3.1.35: NFIELD-5 =
                # NDIS·(COMPLX+1)); a consumer that trusts it must see the new width.
                out[1:, 0] = float(width)
            out[1:, value_start:] = contribution
            out[1:, ires_i] = combination_step
            return out
        out = accumulated
        if out.shape[0] != current.shape[0]:
            raise ValueError(f"{card.name} combination contributors have different row counts")
        if out.shape[1] != value_start + contribution.shape[1]:
            raise ValueError(
                f"{card.name} combination {combination_step}: basic case {current_step} has "
                f"{contribution.shape[1]} values per row where the combination holds {out.shape[1] - value_start}"
            )
        _check_rv_entities(
            card,
            out[1:, entity_i],
            current[1:, entity_i],
            combination_step=combination_step,
            current_step=current_step,
            reference_step=reference_step,
        )
        accumulated_values = np.asarray(out[1:, value_start:], dtype=np.float32)
        accumulated_values += contribution
        out[1:, value_start:] = accumulated_values
        return out

    # Per-record tables (RVSTRESS / RVFORCES widths vary with the element's
    # descriptor): superposed as one flat array of value words (_RaggedRows), so
    # the arithmetic is vectorised. Handed _RaggedRows, the result stays one, and
    # a caller adding up many terms turns it back into rows once at the end.
    keep_ragged = isinstance(rows, _RaggedRows) or isinstance(accumulated, _RaggedRows)
    if not isinstance(rows, _RaggedRows):
        rows = _RaggedRows.from_rows(rows, value_start)
    if accumulated is not None and not isinstance(accumulated, _RaggedRows):
        accumulated = _RaggedRows.from_rows(accumulated, value_start)

    current_step = int(rows.heads[0, ires_i]) if len(rows) > 1 else None
    lengths = rows.lengths
    if basic_complex and np.any(lengths % 2):
        raise ValueError(f"{card.name} case {current_step} is flagged complex but stores an odd count of values")
    contribution = _combination_values(rows.values, factor, phase, **kind)
    out_lengths = lengths
    if basic_complex and not combination_complex:
        out_lengths = lengths // 2
    elif combination_complex and not basic_complex:
        out_lengths = lengths * 2

    if accumulated is None:
        heads = rows.heads.copy()
        heads[:, ires_i] = float(combination_step)
        if np.any(out_lengths != lengths):
            heads[:, 0] = value_start + out_lengths
        out = _RaggedRows(list(rows.header), heads, out_lengths, np.array(contribution, dtype=np.float32))
        return out if keep_ragged else out.to_rows()

    out = accumulated
    if len(out) != len(rows):
        raise ValueError(f"{card.name} combination contributors have different row counts")
    if not np.array_equal(out.lengths, out_lengths):
        bad = int(np.argmax(out.lengths != out_lengths))
        raise ValueError(
            f"{card.name} combination {combination_step}: basic case {current_step} has {int(out_lengths[bad])} "
            f"values at data row {bad + 1} where the combination holds {int(out.lengths[bad])}"
        )
    _check_rv_entities(
        card,
        out.heads[:, entity_i],
        rows.heads[:, entity_i],
        combination_step=combination_step,
        current_step=current_step,
        reference_step=reference_step,
    )
    out.values += contribution
    return out if keep_ragged else out.to_rows()


def _present_complex_rows(card, rows, complex_steps: frozenset[int], phase: float):
    """Reduce the complex cases' rows of an RV table to one real value per component.

    Everything downstream of the reader (:class:`Sif2Mesh`, the mesh and result
    adapters) expects one word per component: handed a complex row it would
    read ``R1, I1, R2`` as three components, or fail to reshape a stress record.
    A complex case is therefore PRESENTED as its response at ``phase`` (radians):
    ``R cos Φ − I sin Φ`` (Table 4.1, a real combination of the one case at
    factor 1). Φ = 0 gives the real part exactly, Φ = −π/2 the imaginary part.
    Real cases' rows pass through untouched.
    """
    if not complex_steps:
        return rows
    value_start = int(_RV_VALUE_START[card.name])
    ires_i = int(card.get_indices_from_names(["ires"]))

    if isinstance(rows, _RaggedRows):
        return _present_complex_ragged(card, rows, complex_steps, phase, value_start, ires_i)

    if isinstance(rows, np.ndarray):
        if rows.shape[0] <= 1:
            return rows
        is_complex = np.isin(rows[1:, ires_i].astype(np.int64), np.fromiter(complex_steps, dtype=np.int64))
        if not is_complex.any():
            return rows
        if not is_complex.all():
            # Real and complex cases side by side: the complex rows shrink, so the
            # table no longer has one width.
            return _present_complex_ragged(
                card, _RaggedRows.from_rows(rows, value_start), complex_steps, phase, value_start, ires_i
            )
        values = np.asarray(rows[1:, value_start:], dtype=np.float32)
        if values.shape[1] % 2:
            raise ValueError(f"{card.name}: a case flagged complex stores an odd count of values")
        real = _combination_values(values, 1.0, phase, basic_complex=True, combination_complex=False)
        width = value_start + real.shape[1]
        out = np.zeros((rows.shape[0], width), dtype=np.float64)
        out[:, :value_start] = rows[:, :value_start]
        keep = min(width, rows.shape[1])
        out[0, :keep] = rows[0, :keep]
        out[1:, 0] = float(width)
        out[1:, value_start:] = real
        return out

    out = [rows[0]]
    for row in rows[1:]:
        if int(row[ires_i]) not in complex_steps:
            out.append(row)
            continue
        values = np.asarray(row[value_start:], dtype=np.float32)
        if values.size % 2:
            raise ValueError(
                f"{card.name}: case {int(row[ires_i])} is flagged complex but stores an odd count of values"
            )
        real = _combination_values(values, 1.0, phase, basic_complex=True, combination_complex=False)
        head = list(row[:value_start])
        head[0] = float(value_start + real.size)
        out.append(head + real.tolist())
    return out


def _present_complex_ragged(card, rows: _RaggedRows, complex_steps, phase: float, value_start: int, ires_i: int):
    """:func:`_present_complex_rows` for a table held as arrays: the same words, in one pass.

    A complex row's words are ``R1, I1, R2, I2, …``; each pair becomes one word,
    ``R cos Φ − I sin Φ`` in float32 exactly as :func:`_combination_values` forms it.
    Real rows are untouched.
    """
    if len(rows) <= 1:
        return rows
    is_complex = np.isin(rows.heads[:, ires_i].astype(np.int64), np.fromiter(complex_steps, dtype=np.int64))
    if not is_complex.any():
        return rows
    lengths = rows.lengths
    bad = is_complex & (lengths % 2 == 1)
    if bad.any():
        ires = int(rows.heads[int(np.argmax(bad)), ires_i])
        raise ValueError(f"{card.name}: case {ires} is flagged complex but stores an odd count of values")

    native = sin_native.kernels()
    if (
        native is not None
        and rows.values.dtype == np.float32
        and rows.heads.dtype == np.float64
        and rows.heads.ndim == 2
        and rows.heads.shape[1] == value_start
    ):
        heads, new_lengths, values = native.present_complex(
            np.ascontiguousarray(rows.heads),
            np.ascontiguousarray(lengths, dtype=np.int64),
            np.ascontiguousarray(rows.values),
            np.ascontiguousarray(is_complex),
            float(phase),
        )
        return _RaggedRows(list(rows.header), heads, new_lengths, values)

    # Word positions of the complex rows' (R, I) pairs only -- a table may be mostly real.
    complex_rows = np.flatnonzero(is_complex)
    pairs = (lengths[complex_rows] // 2).astype(np.intp)  # np.repeat counts: intp on wasm32
    pairs_before = np.cumsum(pairs) - pairs  # pairs (= imaginary words dropped) in earlier complex rows
    j = np.arange(int(pairs.sum()), dtype=np.int64) - np.repeat(pairs_before, pairs)
    real_pos = np.repeat(rows.offsets[complex_rows], pairs) + 2 * j
    imag_pos = real_pos + 1

    presented = _combination_values(
        np.stack((rows.values[real_pos], rows.values[imag_pos]), axis=-1).ravel(),
        1.0,
        phase,
        basic_complex=True,
        combination_complex=False,
    )
    values = np.delete(rows.values, imag_pos)
    # Each pair's word lands where its real word was, less the imaginary words dropped before it.
    values[real_pos - np.repeat(pairs_before, pairs) - j] = presented

    new_lengths = np.where(is_complex, lengths // 2, lengths)
    heads = rows.heads.copy()
    heads[is_complex, 0] = value_start + new_lengths[is_complex]
    return _RaggedRows(list(rows.header), heads, new_lengths, values)


def read_sin_metadata(sin_file: str | pathlib.Path, *, super_element: SuperElementSpec | None = None) -> SinMetadata:
    """Enumerate steps + fields in a SIN without loading any values.

    Opens ``sin_file``, describes it (:func:`sin_metadata`) and closes it. A caller that
    goes on to read values from the same file should open it once and call
    :func:`sin_metadata` on the open file instead: every open walks the pointer tables
    again, which over a range source is most of the file.

    ``super_element``: on a superelement assembly SIN, which superelement to
    describe (see :func:`~.sin_reader.open_sin`). The result lists every
    superelement in ``super_elements`` either way.
    """
    sin = open_sin(sin_file, super_element=super_element)
    try:
        return sin_metadata(sin)
    finally:
        sin.close()


def sin_metadata(sin: SinFile) -> SinMetadata:
    """Enumerate the steps + fields of an open SIN without loading any values; ``sin`` is
    left open and as it was, so the values can then be read from it.

    Walks each RV* type's pointer table reading only the first data
    word per record (= IRES, the step index). For million-record-
    scale eigen files this touches a few MB of mmap pages, not the
    multi-GB record streams. The full record materialisation lives
    in :func:`read_sin_file` and only runs when a caller asks for
    actual values.
    """
    types = list(sin.types)
    node_count = sin.get_count("GCOORD")
    element_count = sin.get_count("GELMNT1")
    field_steps: dict[str, list[int]] = {}
    for rv_name in _RV_TYPE_NAMES:
        if rv_name not in sin.type_blocks:
            continue
        # Bulk-read every record's IRES as a numpy float32 array,
        # then np.unique → cast to int. On large RVFORCES blocks
        # (tens of millions of records) the per-record Python
        # yield path allocates ~600 MiB of transient float objects
        # before GC catches up; the bulk gather caps that at
        # ~80 MiB and runs in <1s.
        ires_floats = sin.gather_first_words(rv_name)
        if ires_floats.size == 0:
            field_steps[rv_name] = []
            continue
        unique = np.unique(ires_floats.astype(np.int64))
        field_steps[rv_name] = [int(x) for x in unique.tolist()]
    terms = read_result_combination_terms(sin)
    return SinMetadata(
        types=types,
        node_count=node_count,
        element_count=element_count,
        field_steps=field_steps,
        combinations={ires: recipe.factors for ires, recipe in terms.items()},
        result_names=read_result_names(sin),
        combination_terms=terms,
        complex_cases=read_complex_result_cases(sin),
        super_elements=sin.hierarchy(),
        super_element=selected.label if (selected := sin.selected) is not None else None,
    )


def read_sin_file(
    sin_file: str | pathlib.Path,
    *,
    step: int | None = None,
    complex_phase: float = 0.0,
    super_element: "SuperElementSpec | Iterable[SuperElementSpec] | None" = None,
    field_cache: "bool | str | pathlib.Path" = False,
) -> "FEAResult":
    """Read a Sesam ``.sin`` (Norsam binary) result file → :class:`FEAResult`.

    Pure-Python — no Prepost.exe shell-out, no on-disk SIF
    intermediate, no .NET dependency. Reuses :class:`Sif2Mesh` for
    the record → mesh / FEAResult mapping so any SIF schema additions
    land in the SIN path for free.

    ``step``: when given, only RV* records whose IRES equals this
    value are materialised. Streaming-bake workers use this to load
    one mode/load-case at a time, capping per-step heap at
    ``n_nodes × n_components × 8 B`` instead of the full
    ``n_steps × …`` materialisation that hundreds-of-modes /
    millions-of-RVNODDIS-rows decks won't fit under the 4 GiB
    worker budget.

    ``complex_phase``: the phase angle, in radians, at which a COMPLEX result
    case (RDRESREF COMPLX=1) is presented — ``R cos Φ − I sin Φ`` per
    component. 0 (the default) is the real part, −π/2 the imaginary part.
    Combinations are unaffected: their terms carry their own phases.

    ``super_element``: on a superelement assembly SIN, what to read.

    * None (the default) reads the whole assembly: every superelement with a mesh,
      placed and merged into one result (see :mod:`.assembly`). A SIN of one
      superelement reads as it always has.
    * One superelement -- ``"SEL12.IND1"``, ``"12"``, ``12``, ``(12, 1)`` (see
      :func:`~.sin_reader.open_sin`) -- reads that superelement alone, with its own
      numbering.
    * A list or set of them reads just those, placed and merged like the whole
      assembly.

    ``field_cache``: keep the field values in a temporary file, memory-mapped, instead of in
    memory (see :class:`~ada.fem.results.field_cache.FieldCache`); a directory puts the file
    there. The fields are read one result case and RV card at a time, so the peak is about
    one case's worth. The result is the same, byte for byte.

    The fields come in :func:`in_field_order`.
    """
    # ``sin_file`` may be a local path or an s3://, http(s):// URI — open_sin picks the
    # backend, and the source's display name (basename) names the result.
    if field_cache:
        directory = None if field_cache is True else field_cache
        result = _read_through_cache(sin_file, step, complex_phase, super_element, directory)
    else:
        result = _read_streamed(sin_file, step, complex_phase, super_element)
    result.statics_source = functools.partial(_statics_of_file, sin_file, super_element)
    return result


def _statics_of_file(sin_file, super_element, geom):
    """:meth:`SinFieldStream.statics` of a file that was read and closed: opened again for it."""
    from ada.fem.formats.sesam.results.sin_field_stream import SinFieldStream

    opened = SinFieldStream.open(sin_file, super_element=super_element)
    try:
        return opened.statics(geom)
    finally:
        opened.close()


def in_field_order(fields: list) -> list:
    """``fields`` in the order every SIN read gives them: the fields as stored, then the
    derived ones, then the property fields; within each, by step, name and type."""
    return sorted(fields, key=_field_order_key)


def _field_order_key(field) -> tuple:
    if field.name.startswith("props."):
        kind = 2
    elif field.presentation is not None and field.presentation.derived:
        kind = 1
    else:
        kind = 0
    return (
        kind,
        int(field.step),
        field.name,
        type(field).__name__,
        str(getattr(field, "elem_type", None)),
        str(getattr(field, "field_pos", None)),
    )


def read_sin_file_deferred(
    sin_file: str | pathlib.Path,
    *,
    complex_phase: float = 0.0,
    super_element: "SuperElementSpec | Iterable[SuperElementSpec] | None" = None,
    field_cache: "bool | str | pathlib.Path" = False,
):
    """:func:`read_sin_file` in two halves: ``(result, load, close)``.

    ``result`` comes back with its mesh, sets and case names -- everything the
    file's header records give -- and no fields yet; ``load()`` reads the fields
    into it, exactly as :func:`read_sin_file` would have (same order, same
    values, same field cache), and closes the file; ``close()`` closes the file
    without reading them (a bake that stopped early). One of the two must be
    called.

    What this buys is order: a bake can write and ship the mesh while the fields
    -- nearly all of the file's bytes on a large deck -- are still to be read."""
    from ada.fem.formats.sesam.results.sin_field_stream import SinFieldStream

    opened = SinFieldStream.open(sin_file, super_element=super_element, complex_phase=complex_phase)
    result = opened.header
    # A bake asks before it reads the fields, while the file is open.
    result.statics_source = opened.statics

    def load() -> None:
        try:
            if field_cache:
                from ada.fem.results.field_cache import FieldCache

                directory = None if field_cache is True else field_cache
                with FieldCache(directory) as cache:
                    fields = _consume_fields(opened, None, cache.spill)
            else:
                fields = _consume_fields(opened, None, None)
        finally:
            opened.close()
            result.statics_source = functools.partial(_statics_of_file, sin_file, super_element)
        result.results = in_field_order(fields)

    return result, load, opened.close


def _consume_fields(stream, step, keep) -> list:
    if step is not None:
        stream.steps = [s for s in stream.steps if s == step]
    fields = []
    for _, chunk in stream.iter_chunks():
        if keep is not None:
            keep(chunk)
        fields += chunk
    return fields


def _read_through_cache(sin_file, step, complex_phase, super_element, directory) -> "FEAResult":
    from ada.fem.results.field_cache import FieldCache

    with FieldCache(directory) as cache:
        return _read_streamed(sin_file, step, complex_phase, super_element, cache.spill)


def _read_streamed(sin_file, step, complex_phase, super_element, keep=None, *, close: bool = True) -> "FEAResult":
    """Every field read one case and RV card at a time; ``keep(chunk)`` sees each chunk.
    ``sin_file``: a path or URI, or an open :class:`SinFile` -- closed on return unless
    ``close`` is False (then its caller closes it, having read more from it)."""
    from ada.fem.formats.sesam.results.sin_field_stream import SinFieldStream
    from ada.fem.formats.sesam.results.sin_reader import SinFile

    if isinstance(sin_file, SinFile):
        opened = SinFieldStream.over(sin_file, super_element=super_element, complex_phase=complex_phase)
    else:
        opened = SinFieldStream.open(sin_file, super_element=super_element, complex_phase=complex_phase)
    if not close and isinstance(sin_file, SinFile):
        fields = _consume_fields(opened, step, keep)
        result = opened.header
    else:
        with opened as stream:
            fields = _consume_fields(stream, step, keep)
            result = stream.header
    result.results = in_field_order(fields)
    return result


def plan_sin_read(sin_file, super_element=None) -> "tuple[SinFile, list | None, list | None]":
    """``(open SinFile, hierarchy rows, superelements to merge)`` for ``super_element`` (see
    :func:`read_sin_file`). With one superelement to read, it is selected on the SinFile and
    the rows and superelements are None.

    ``sin_file``: a path or URI, or a :class:`SinFile` open already (as ``open_sin`` opens
    it, with no superelement chosen), which is then the one returned."""

    def _open(spec=None) -> SinFile:
        if isinstance(sin_file, SinFile):
            if spec is not None:
                sin_file.select_super_element(spec)
            return sin_file
        return open_sin(sin_file, super_element=spec)

    selection = _super_element_selection(super_element)
    if selection is not None and len(selection) == 1:
        super_element, selection = selection[0], None
    if selection is not None:
        sin = _open()
        rows = sin.hierarchy()
        parts, seen = [], set()
        for spec in selection:
            row = sin.resolve_super_element(spec)  # refuses a name it cannot read, listing the alternatives
            if row.iref not in seen:
                seen.add(row.iref)
                parts.append(row)
        if len(parts) > 1:
            return sin, rows, parts
        sin.select_super_element(parts[0])
        return sin, None, None

    sin = _open(super_element)
    if super_element is None:
        rows, parts = assembly_parts(sin)
        if parts is not None:
            return sin, rows, parts
    return sin, None, None


def assembly_parts(sin: SinFile) -> "tuple[list | None, list | None]":
    """``(hierarchy rows, superelements to merge)`` when ``sin`` is an assembly of more than
    one superelement with a mesh, else ``(None, None)``."""
    if not sin.is_assembly():
        return None, None
    rows = sin.hierarchy()
    parts = [r for r in rows if r.iref is not None and r.has_mesh]
    return (rows, parts) if len(parts) > 1 else (None, None)


def _super_element_selection(super_element) -> list | None:
    """``super_element`` as a list of superelement specs when it names several (a list, set or
    tuple of them), else None. A ``(type, instance)`` pair of numbers is ONE superelement."""
    if isinstance(super_element, (list, set, frozenset)):
        return list(super_element)
    if isinstance(super_element, tuple):
        is_pair = len(super_element) == 2 and all(isinstance(x, int) and not isinstance(x, bool) for x in super_element)
        return None if is_pair else list(super_element)
    return None


def attach_sesam_metadata(result: "FEAResult", reader: SinReader, sin: SinFile, *, concepts: bool = True) -> None:
    """The deck's named sets and result case names, read from records ``reader`` has parsed.

    ``concepts``: also its supports, masses and load scenarios (``fem_concepts``). A superelement
    of an assembly says no: they are in its own frame and the merged result has no one frame for
    them."""
    from ada.fem.formats.sesam.results.case_names import (
        result_case_names,
        selectable_result_cases,
    )
    from ada.fem.formats.sesam.results.sets import manifest_groups

    # The deck's named sets travel with the result. They are decoded from records
    # this reader has already parsed, and the reader is discarded on return — so
    # not carrying them here means the only way to get them back is a second full
    # parse of the file, which on a 400 MB SIN is not a thing to do for a picker.
    result.sesam_groups = manifest_groups(reader)
    # And what the deck calls its result cases. Same reasoning as the sets: read
    # from records this parse already walked, and unreachable afterwards without
    # opening the file again.
    result.sesam_case_names = result_case_names(sin)
    result.sesam_result_cases = selectable_result_cases(sin)
    # A linearized buckling run's stability factors (RDRESREF ICALTY 9), as Code_Aster's CHAR_CRIT are read.
    from ada.fem.formats.sesam.results.structural import read_buckling_factors

    result.buckling_factors = read_buckling_factors(sin)
    result.sesam_fem_concepts = _read_fem_concepts_or_none(sin) if concepts else None


def _read_fem_concepts_or_none(sin: SinFile):
    """The deck's ``fem_concepts``; a deck whose loads cannot be read has none, and is still read."""
    from ada.config import logger
    from ada.fem.formats.sesam.results.fem_concepts import read_fem_concepts

    try:
        return read_fem_concepts(sin)
    except Exception as why:
        logger.warning("SIN fem_concepts not read: %s", why)
        return None


def _refuse_selected_without_mesh(sin: SinFile) -> None:
    if "GELMNT1" not in sin.type_blocks and sin.is_assembly():
        # Defensive: the default pick lands on an entry with elements, so this
        # takes an assembly whose chosen entry lost its mesh.
        rows = sin.hierarchy()
        sin.close()
        readable = [r.label for r in rows if r.iref is not None and r.has_mesh]
        listing = "\n".join(f"  {r.describe()}" for r in rows)
        raise ValueError(
            f"this SIN holds {len(rows)} superelements and the one opened has no mesh; "
            f"pass super_element=<label>, one of {readable}:\n{listing}"
        )


def iter_sin_step_results(
    sin_file: str | pathlib.Path,
    steps,
    *,
    forces_elements: set[int] | None = None,
    complex_phase: float = 0.0,
    super_element: SuperElementSpec | None = None,
):
    """Yield ``(step, FEAResult)`` reading the SIN once and reusing the mesh.

    On large multi-step SINs this is dramatically faster than calling
    :func:`read_sin_file` per step: the file is opened and its type blocks
    decoded **once**, the step-invariant static blocks and the mesh are read
    **once**, and only each step's RV* tables are re-read. Each yielded
    ``FEAResult`` shares the same cached :class:`~ada.fem.results.common.Mesh`
    instance. No LIS/MLG enrichment (not needed for value extraction).

    ``forces_elements``: when given, the per-step RVFORCES decode is narrowed to
    these element ids (IELNO). A caller that only reads line forces for a small
    subset of beam elements avoids decoding the whole model's forces every step.
    Leave ``None`` (the bake / full-materialise paths) to read all.

    ``complex_phase``, ``super_element``: see :func:`read_sin_file`.
    """
    sin = open_sin(sin_file, super_element=super_element)
    with SinStreamReader(sin, forces_elements=forces_elements, complex_phase=complex_phase) as reader:
        for step in steps:
            yield int(step), reader._load_step(int(step))


def stored_result_cases(sin: SinFile) -> set[int]:
    """The result cases (IRES) the active superelement's RV* tables store."""
    steps: set[int] = set()
    for rv in _RV_TYPE_NAMES:
        if rv not in sin.type_blocks:
            continue
        steps.update(sin.first_word_values(rv))
    return steps


class SinCases:
    """One superelement's result cases, read one at a time over its step-invariant blocks.

    The one place a streamed SIN read turns a case into fields: :class:`SinStreamReader` (the
    bake) and :class:`~.sin_field_stream.SinFieldStream` (compare, the field cache) both read
    through it. The static blocks and the mesh are read once; each :meth:`fields` call reads
    one case's RV* cards and maps them with :class:`Sif2Mesh`, as a full read does. A case
    the file stores is read as stored; a combination it does not store is superposed from
    its recipe (``RDRESCMB``).

    ``iref``: the superelement's entry, made active before each read, when several share
    ``sin``; None reads whichever is active.
    """

    def __init__(self, sin: SinFile, *, iref=None, complex_phase: float = 0.0, forces_elements=None):
        self.sin = sin
        self.iref = iref
        self.complex_phase = float(complex_phase)
        self.forces_elements = set(forces_elements) if forces_elements is not None else None
        self.recipes = read_result_combination_terms(sin)
        self.stored = stored_result_cases(sin)
        self.unstored = {i: r for i, r in self.recipes.items() if r and i not in self.stored}
        self._reader: SinReader | None = None
        self._mesh = None

    @property
    def cases(self) -> list[int]:
        """Every case there is to read: stored, or a combination to superpose."""
        return sorted(self.stored | set(self.unstored))

    @property
    def reader(self) -> SinReader:
        """The reader holding the step-invariant blocks, read on first use."""
        if self._reader is None:
            self._activate()
            self._reader = SinReader(sin=self.sin, complex_phase=self.complex_phase)
            self._reader._forces_elements = self.forces_elements
            self._reader._load_static()
        return self._reader

    @property
    def mesh(self):
        """The superelement's mesh, built once."""
        from ada.fem.formats.sesam.results.read_sif import Sif2Mesh

        if self._mesh is None:
            reader = self.reader
            self._activate()
            self._mesh = Sif2Mesh(reader).get_sif_mesh()
        return self._mesh

    @mesh.setter
    def mesh(self, mesh) -> None:
        self._mesh = mesh

    def fields(
        self,
        step: int | None,
        cards: "set[str] | None" = None,
        *,
        property_fields: bool = True,
        requested_fields: "set[str] | None" = None,
    ) -> list:
        """The fields of ``cards`` (None: every card) in case ``step``; ``step=None`` with
        ``cards=set()`` reads no case, only what the static blocks give."""
        from ada.fem.formats.sesam.results.read_sif import Sif2Mesh

        reader, mesh = self.reader, self.mesh
        self._activate()
        if step is None:
            reader.load_step(None, cards=cards)
        elif int(step) in self.stored:
            reader.load_step(int(step), cards=cards)
        elif int(step) in self.unstored:
            reader.load_combination(int(step), self.unstored[int(step)], cards=cards)
        else:
            return []
        s2m = Sif2Mesh(reader)
        s2m.mesh = mesh
        fields = s2m.get_sif_results(requested_fields=requested_fields, property_fields=property_fields)
        # The case's tables are mapped: free them before the next one is read.
        reader.results = list(reader._static_results)
        return fields

    def _activate(self) -> None:
        if self.iref is not None:
            self.sin.use_super_element(self.iref)


def _rows_in(spec, step_spec, step_index: int) -> "np.ndarray | None":
    """Where each element of ``step_spec`` (one case's) sits in ``spec`` (the bake's, from
    the first case); None when they are the same elements in the same order."""
    if step_spec.element_labels == spec.element_labels:
        return None
    if step_spec.n_ips != spec.n_ips:
        raise RuntimeError(
            f"SIN element field {spec.name!r} has {step_spec.n_ips} points per element at step index "
            f"{step_index}, {spec.n_ips} at the first"
        )
    position = {label: k for k, label in enumerate(spec.element_labels)}
    extra = [label for label in step_spec.element_labels if label not in position]
    if extra:
        raise RuntimeError(
            f"SIN element field {spec.name!r} lists elements at step index {step_index} that the first "
            f"case does not ({extra[:5]}); a streamed bake lays every case out as the first -- bake "
            "this deck from a full read (ADA_FEA_SIN_STREAMER=off, ADA_FEA_SIN_FIELD_CACHE=1)"
        )
    return np.fromiter((position[label] for label in step_spec.element_labels), dtype=np.int64)


class SinStreamReader:
    """Memory-bounded ``FEAStreamReader`` for Sesam SIN.

    Reads one step at a time from a single, warm-cached :class:`SinFile`, so
    the whole multi-step ``FEAResult`` is never resident — at most ~2 steps
    (the representative first step kept for geometry/specs, plus the step
    currently being emitted). This is what lets a many-mode deck *bake* in
    the browser without the full result blowing the wasm32 ceiling, on top
    of the source itself being range-streamed.

    The SIN→artefact mapping is **not** reimplemented: each step is mapped
    through the validated :class:`Sif2Mesh` + ``FEAResultStreamAdapter``
    path; only the per-step orchestration and the global ``(n_steps,
    step_values)`` of the specs are new. Step labels are the RV* IRES
    indices (a remote SIN has no ``SESTRA.LIS`` eigen-frequency sidecar, so
    the index *is* the label); the server/path bake keeps the full-
    materialise adapter, which can enrich labels from LIS.

    Accepts a :class:`SinFile` or any ``ByteSource`` (wrapped into one).

    ``steps``: when given, only these result cases (IRES, stored or combined)
    are offered and read -- the others are never touched, which is what makes a
    bake of one case out of hundreds cost one case. See :meth:`select_steps`.

    ``super_element``: on a superelement assembly SIN, which superelement to
    read (see :meth:`SinFile.resolve_super_element`); None keeps the source's
    active one.
    """

    #: Each step is decoded once per RV card and every field of that card is
    #: derived from it (see :meth:`_field_adapter`), so a bake that feeds all its
    #: fields a step at a time reads each step once; field by field, it would
    #: read the step again for every field.
    step_major_bake = True

    def __init__(
        self,
        source,
        *,
        forces_elements: set[int] | None = None,
        complex_phase: float = 0.0,
        steps: "Iterable[int] | None" = None,
        super_element: SuperElementSpec | None = None,
        prefetch_case: "int | str | None" = None,
        index=None,
    ) -> None:
        from ada.fem.formats.sesam.results.sin_field_stream import SinFieldStream
        from ada.fem.formats.sesam.results.sin_reader import SinFile

        self.sin = None
        #: The record index this reader was opened from (a SinIndex), or None when the file was
        #: scanned: a bake that writes the index again ships this one instead of rebuilding it.
        self.source_index = None
        if isinstance(source, SinFile):
            self.sin = source
        elif index is not None:
            # A persisted record index of this source (sin_index): open from it, no scan.
            from ada.fem.formats.sesam.results.sin_index import (
                IndexMismatch,
                open_with_index,
            )

            try:
                self.sin = open_with_index(source, index)
                self.source_index = index
            except IndexMismatch as why:
                from ada.config import logger

                logger.warning("SIN record index not used (%s); scanning the source", why)
        if self.sin is None:
            # With a selection, skip decoding the default entry on the way. ``prefetch_case``
            # (a case number, or "first"): on a range source the pointer tables' read keeps
            # that case's records as it passes them (SinFile.prefetch_case), so the bake
            # about to read it does not fetch its pages again.
            self.sin = SinFile(source=source, _decode_default=super_element is None, prefetch_case=prefetch_case)
        # The cases are read and mapped by the same stream as a full read, an assembly's
        # superelements placed and merged. Phase (radians) at which complex result cases
        # are presented: see :attr:`SinReader.complex_phase`. ``forces_elements``: an
        # optional RVFORCES element-id narrowing for callers that read line forces for a
        # few beams of one superelement only.
        self._stream = SinFieldStream.over(
            self.sin, super_element=super_element, complex_phase=complex_phase, forces_elements=forces_elements
        )
        # The recipes and complex cases are the deck's, the same in every superelement.
        self._cases = self._stream._parts[0].cases
        self._combinations = self._cases.recipes
        self._steps = list(self._stream.steps)
        self._offered = list(self._steps)  # every case, before any narrowing
        self._rep = None  # FEAResultStreamAdapter over the first step (geometry/specs/beams)
        # A field-less adapter over the stream's header, for the mesh alone (see read_mesh_geometry).
        self._mesh_adapter = None
        # The step whose RV cards were decoded last, as (step index, {card: adapter}).
        self._step_cache: "tuple[int, dict[str | None, object]] | None" = None
        # No step chosen on purpose (``steps=[]``): geometry only, no RV* record read.
        self._geometry_only = False
        if steps is not None:
            self.select_steps(steps)

    def select_steps(self, steps: "Iterable[int | float]") -> None:
        """Offer and read only these result cases (IRES), in ascending order.

        Must come before the first read: the representative step, which the
        geometry and the field specs come from, is the first chosen one. A case
        the deck neither stores nor defines as a combination is a ValueError.

        No case at all offers the geometry only: the mesh, sections, sets and
        property fields come from the step-invariant blocks, and no RV* record is
        read, so the cost is the model's and not a case's.
        """
        wanted: set[int] = set()
        for s in steps:
            value = float(s)
            if not value.is_integer():
                raise ValueError(f"SIN result steps are case numbers; got {s!r}")
            wanted.add(int(value))
        # Against every case the deck offers, not the last selection: a reader kept open
        # between bakes (the browser's session) is narrowed to one case after another.
        missing = sorted(wanted - set(self._offered))
        if missing:
            raise ValueError(f"result cases not in this SIN: {missing}")
        self._steps = sorted(wanted)
        self._geometry_only = not wanted
        self._rep = None
        self._step_cache = None

    def stored_steps(self) -> list[int]:
        """The result cases the deck STORES as RV* records (every superelement's), ascending.

        Cheap: each RV* record's first word, read when the reader opened -- no result
        value. The other cases the reader offers are load combinations to superpose.
        """
        stored: set[int] = set()
        for part in self._stream._parts:
            stored |= set(part.cases.stored)
        return sorted(stored)

    # ── lifecycle ─────────────────────────────────────────────────────
    def close(self) -> None:
        self.sin.close()

    def __enter__(self) -> "SinStreamReader":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ── helpers ───────────────────────────────────────────────────────
    def _step_values(self) -> list[float]:
        return [float(s) for s in self._steps]

    def _load_step(
        self,
        step: int | None,
        cards: "set[str] | None" = None,
        requested_fields: "set[str] | None" = None,
    ):
        """Materialise just one step's FEAResult from the shared SinFile.

        The mesh topology is step-invariant, so :meth:`Sif2Mesh.get_sif_mesh`
        — the dominant per-step cost (a pure-Python pass over every element:
        groupby, type resolution, node-order reconciliation) — is run **once**
        and the built ``Mesh`` reused for every subsequent step. Only the
        per-step RV* field extraction (``get_sif_results``) re-runs. ``cards``
        restricts which RV blocks are gathered so a per-field bake pass reads
        only that field's card, not every field's records. (No LIS/MLG
        enrichment here — same as before; the source is a bare SinFile.)
        ``step=None`` with ``cards=set()`` is the geometry-only load: the
        static blocks and no RV* card."""
        return self._result(self._stream.fields(step, cards, requested_fields=requested_fields))

    def _result(self, fields: list):
        """The stream's header -- mesh, sets, case names -- with ``fields``."""
        import copy

        result = copy.copy(self._stream.header)
        result.results = in_field_order(fields)
        return result

    def _load_geometry(self):
        """The model without a case: the static blocks, no RV* card, and the
        property fields (thickness, material, section), which a loaded case
        would otherwise have carried. They are stamped with the deck's first
        case, as a bake of every case stamps them."""
        step = self._offered[0] if self._offered else 1
        return self._result([*self._stream.fields(None, set()), *self._stream.property_fields(step)])

    def _adapter_for(self, idx: int):
        """``FEAResultStreamAdapter`` over step ``idx``; step 0 is cached as
        the representative (its result stays resident for geometry/specs)."""
        from ada.fem.results.artefacts import FEAResultStreamAdapter

        if idx == 0:
            if self._rep is None:
                if self._geometry_only:
                    self._rep = FEAResultStreamAdapter(self._load_geometry())
                    return self._rep
                if not self._steps:
                    raise RuntimeError("SIN result has no RV* result steps to bake")
                self._rep = FEAResultStreamAdapter(self._load_step(self._steps[0]))
            return self._rep
        return FEAResultStreamAdapter(self._load_step(self._steps[idx]))

    def _field_adapter(self, idx: int, card: str | None, field_name: str):
        """Adapter over step ``idx`` holding every field of ``card``'s block.

        Reuses the cached step-0 representative when available; every other
        step gathers just the one RV card instead of all of them — so iterating
        a field does not re-read (and, on a range source, re-fetch) the other
        cards' records.

        The decoded card is kept until the next step is asked for. One RV card
        feeds many fields — RVSTRESS alone gives some thirty (every stress
        attribute at result points, element nodes and element averages, per
        element type, plus the nodal averages) — and decoding it is the dominant
        cost of a step, so a bake that visits every field of a step before
        moving on (``step_major_bake``) decodes each card once per step rather
        than once per field. ``field_name`` is no longer used to narrow the
        decode: narrowing saves only the derivation, which is small beside the
        decode that would then be repeated per field.
        """
        from ada.fem.results.artefacts import FEAResultStreamAdapter

        if idx == 0 and self._rep is not None:
            return self._rep
        if self._step_cache is None or self._step_cache[0] != idx:
            # Drop the previous step's tables before decoding the next.
            self._step_cache = None
            self._step_cache = (idx, {})
        by_card = self._step_cache[1]
        adapter = by_card.get(card)
        if adapter is None:
            cards = {card} if card else None
            adapter = FEAResultStreamAdapter(self._load_step(self._steps[idx], cards=cards))
            by_card[card] = adapter
        return adapter

    def _with_global_steps(self, specs):
        import dataclasses

        labels = self._step_values()
        # A real-valued RDRESCMB recipe is conclusive static-case metadata.
        # Do not let the generic monotonic-step heuristic reinterpret case
        # numbers 1..N as eigen frequencies merely because they increase.
        analysis_kind = "static" if self._combinations else None
        return [
            (
                s
                if s.category == "property"
                # Property fields do not vary by load case: one step, however
                # many cases the deck stores. Expanding them to the global step
                # list would bake ten identical copies of a constant.
                else dataclasses.replace(
                    s,
                    n_steps=len(labels),
                    step_values=labels,
                    analysis_kind=analysis_kind or s.analysis_kind,
                )
            )
            for s in specs
        ]

    # ── FEAStreamReader protocol ──────────────────────────────────────
    def read_mesh_geometry(self):
        """The mesh, without decoding a case.

        The mesh is the stream header's whatever case is read, so it is taken from a
        field-less adapter over the header when the first case is not decoded yet: a
        bake then writes and ships the mesh (and a preliminary manifest) before the
        first case's RV* records -- most of a large deck's bytes -- are read."""
        if self._rep is not None:
            return self._rep.read_mesh_geometry()
        if self._mesh_adapter is None:
            from ada.fem.results.artefacts import FEAResultStreamAdapter

            self._mesh_adapter = FEAResultStreamAdapter(self._result([]))
        return self._mesh_adapter.read_mesh_geometry()

    def field_specs(self):
        return self._with_global_steps(self._adapter_for(0).field_specs())

    def element_field_specs(self):
        return self._with_global_steps(self._adapter_for(0).element_field_specs())

    def iter_field_steps(self, field_name: str):
        import dataclasses

        labels = self._step_values()
        # A nodal field's name is its RV card (RVNODDIS) — gather only that one.
        card = _NODAL_FIELD_TO_CARD.get(field_name)
        for i in range(len(self._steps)):
            ad = self._field_adapter(i, card, field_name)
            emitted = 0
            for sv in ad.iter_field_steps(field_name):
                yield dataclasses.replace(sv, step_index=i, step_value=labels[i])
                emitted += 1
            if emitted != 1:
                raise RuntimeError(
                    f"SIN nodal field {field_name!r} yielded {emitted} steps at step "
                    f"index {i} (expected 1) — field missing or duplicated for a step"
                )

    def iter_element_field_steps(self, spec):
        import dataclasses

        if spec.category == "property":
            # Single-step by construction (see _with_global_steps); the values
            # come from the deck's property tables, not any step's RV block.
            ad = self._adapter_for(0)
            ad_spec = next(
                (s for s in ad.element_field_specs() if s.name == spec.name and s.elem_type == spec.elem_type),
                None,
            )
            if ad_spec is None:
                raise RuntimeError(f"SIN property field {spec.name!r}/{spec.elem_type} missing")
            yield from ad.iter_element_field_steps(ad_spec)
            return

        labels = self._step_values()
        card = _ELEM_FIELD_TO_CARD.get(spec.name)
        for i in range(len(self._steps)):
            ad = self._field_adapter(i, card, spec.name)
            ad_spec = next(
                (s for s in ad.element_field_specs() if s.name == spec.name and s.elem_type == spec.elem_type),
                None,
            )
            if ad_spec is None:
                raise RuntimeError(f"SIN element field {spec.name!r}/{spec.elem_type} missing at step index {i}")
            rows = _rows_in(spec, ad_spec, i)
            for esv in ad.iter_element_field_steps(ad_spec):
                values = esv.values
                if rows is not None:
                    # A case that lists other elements, or the same in another order: placed
                    # by label, and an element it does not list has no value -- as a full
                    # read's bake places it.
                    values = np.full((spec.n_elements, *esv.values.shape[1:]), np.nan, dtype=esv.values.dtype)
                    values[rows] = esv.values
                yield dataclasses.replace(esv, step_index=i, step_value=labels[i], values=values)

    def try_solid_beams(self, **kwargs):
        return self._adapter_for(0).try_solid_beams(**kwargs)

    def try_suppressed_line_edges(self):
        return self._adapter_for(0).try_suppressed_line_edges()

    def try_element_properties(self):
        return self._adapter_for(0).try_element_properties()

    def try_history_records(self):
        return None

    def try_fem_concepts(self):
        """The deck's supports, point masses and load scenarios for the manifest's ``fem_concepts``
        (see :func:`~.fem_concepts.read_fem_concepts`), read with the header by
        :func:`attach_sesam_metadata` so a streamed and a materialised bake agree.

        One superelement only: an assembly's superelements are placed and merged, and the records of
        each are in its own frame, so an assembly contributes nothing here rather than loads drawn
        in the wrong place."""
        return getattr(self._stream.header, "sesam_fem_concepts", None)

    def try_statics(self, geom):
        """Mass, loads and reactions of every static case of the deck, whatever cases were chosen to be baked."""
        return self._stream.statics(geom)

    def try_groups(self):
        """The deck's named sets (an assembly's, merged) and the sets the reader made
        (dummy-mass beams), as the representative step's adapter has them."""
        return self._adapter_for(0).try_groups()

    def try_step_names(self):
        """What the deck calls each result case, for the manifest's steps."""
        return self._adapter_for(0).try_step_names()

    def try_result_cases(self):
        """Every result case the deck OFFERS, which is not the same as its steps.

        A "smart load combination" deck stores only its basic cases as RV*
        records, so the manifest's steps miss the combinations — which are the
        design cases anyone actually checks.
        """
        return self._adapter_for(0).try_result_cases()

    def try_combination_recipes(self):
        """The deck's load combinations as recipes over its result cases.

        ``{"recipes": {n: (complex, [(basic, factor, phase), ...])}, "complex_cases":
        frozenset}`` -- terms in file order, phases in radians, the factors and
        phases as the file's float32 words; ``complex_cases`` the result cases
        whose records are complex (RDRESREF COMPLX). The bake lists the
        combinations it leaves out so they can be materialised on request.
        """
        recipes = {
            int(n): (bool(r.complex), [(int(b), float(f), float(p)) for b, f, p in r.terms])
            for n, r in self._combinations.items()
            if r
        }
        self._cases._activate()
        return {"recipes": recipes, "complex_cases": read_complex_result_cases(self.sin)}


__all__ = [
    "CombinationRecipe",
    "SinCases",
    "SinMetadata",
    "SinReader",
    "SinStreamReader",
    "iter_sin_step_results",
    "read_complex_result_cases",
    "read_result_combination_terms",
    "read_result_combinations",
    "read_result_names",
    "read_sin_file",
    "read_sin_metadata",
    "sin_metadata",
    "stored_result_cases",
]
