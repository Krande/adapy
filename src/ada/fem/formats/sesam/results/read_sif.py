from __future__ import annotations

import pathlib
from dataclasses import dataclass, field
from itertools import groupby
from typing import TYPE_CHECKING, Iterator

import numpy as np

from ada.config import logger
from ada.core.utils import Counter
from ada.fem.formats.sesam.common import sesam_eltype_2_general
from ada.fem.formats.sesam.read import cards
from ada.fem.formats.sesam.results.eccentricity import element_eccentricities
from ada.fem.formats.sesam.results.get_version_from_mlg import extract_sestra_version
from ada.fem.formats.sesam.results.rv_table import _RaggedRows

if TYPE_CHECKING:
    from ada import Material, Section
    from ada.fem.formats.sesam.read.cards import DataCard
    from ada.fem.results.common import ElementFieldData, FEAResult, Mesh, NodalFieldData
    from ada.materials.metals import Metal

FEM_SEC_NAME = Counter(prefix="FS")

# Sesam GELMNT1 eltyp codes and their names, as the Input Interface File
# description (section 5, "ELTYP=n") gives them. For the eltype-histogram info
# log emitted from ``get_sif_mesh`` -- an unfamiliar SIF's at-a-glance breakdown
# ("oh, the model is 50% BTSS curved beams, that explains the spiderweb") -- and
# the element type the viewer's Selected Object panel names.
SESAM_ELTYPE_LABELS = {
    2: "BEPS",
    3: "CSTA",
    6: "ILST",
    8: "IQQE",
    9: "LQUA",
    10: "TESS",
    11: "GMAS",
    12: "GLMA",
    13: "GLDA",
    15: "BEAS",
    16: "AXIS",
    17: "AXDA",
    18: "GSPR",
    19: "GDAM",
    20: "IHEX",
    21: "LHEX",
    22: "SECB",
    23: "BTSS",
    24: "FQUS",
    25: "FTRS",
    26: "SCTS",
    27: "MCTS",
    28: "SCQS",
    29: "MCQS",
    30: "IPRI",
    31: "ITET",
    32: "TPRI",
    33: "TETR",
    34: "LCTS",
    35: "LCQS",
    61: "HCQS",
    70: "MATR",
}
_SESAM_ELTYPE_LABELS = SESAM_ELTYPE_LABELS

STRESS_MAP = {
    1: ("SIGXX", "Normal Stress x-direction"),
    2: ("SIGYY", "Normal Stress y-direction"),
    3: ("SIGZZ", "Normal Stress z-direction"),
    4: ("TAUXY", "Shear stress in y-direction, yz-plane"),
    # Transverse shear: the 8-node shells (FTRS6 / FQUS8) store these after the
    # in-plane components.
    5: ("TAUXZ", "Shear stress in z-direction, xz-plane"),
    6: ("TAUYZ", "Shear stress in z-direction, yz-plane"),
}
# Shell element types whose RVSTRESS records become STRESS fields: the 4- and
# 3-node shells (FQUS, FTRS) and their 8- and 6-node counterparts (FQUS8, FTRS6).
_SHELL_STRESS_TYPES = (24, 25, 26, 28)
# Solid element types whose RVSTRESS records become STRESS fields: the 20-node hexahedron (IHEX), whose
# stresses Sestra stores at its 2x2x2 Gauss points, in the model's axes.
_SOLID_STRESS_TYPES = (20,)
# Gauss points of the 8- and 6-node shells, in [0, 1] element coordinates.
_G2 = (0.5 - 0.5 / 3**0.5, 0.5 + 0.5 / 3**0.5)
_TRI3 = ((1 / 6, 1 / 6), (2 / 3, 1 / 6), (1 / 6, 2 / 3))
FORCE_MAP = {
    1: ("NXX", "Normal force in x-direction, yz-plane"),
    2: ("NXY", "Shear force in y-direction, yz-plane"),
    3: ("NXZ", "Shear force in z-direction, yz-plane"),
    10: ("MXX", "Torsion moment around x-axis, yz-plane"),
    11: ("MXY", "Bending moment around y-axis, yz-plane"),
    12: ("MXZ", "Bending moment around z-axis, yz-plane"),
}
# Integration Point location.
# If Integration point is in nodal position
# (Int ID, Node ID, Thickness offset)
# Else
# (Int ID, (X relative Coord, Y relative Coord, Thickness offset))

INT_LOCATIONS = {
    24: [
        (0, 0, -0.5),
        (1, 1, -0.5),
        (2, (0.5, 0.5, -0.5)),
        (3, 2, -0.5),
        (4, 3, -0.5),
        (5, 0, 0.5),
        (6, 1, 0.5),
        (7, (0.5, 0.5, 0.5)),
        (8, 2, 0.5),
        (9, 3, 0.5),
    ],
    25: [
        (0, 0, -0.5),
        (1, 1, -0.5),
        (2, (0.5, 0.5), -0.5),
        (3, 2, -0.5),
        (4, 0, 0.5),
        (5, 1, 0.5),
        (6, (0.5, 0.5), 0.5),
        (7, 2, 0.5),
    ],
    15: [(0, 0), (1, 0.5), (2, 1)],
    # BTSS (three-node curved beam): its RVFORCES record holds the forces at the two end nodes.
    23: [(0, 0), (1, 1)],
    # FQUS8: a 2x2 Gauss grid per surface (RDIELCOR ±1/√3), the first in-plane
    # coordinate running fastest; the lower surface's four points come first, as
    # its RDPOINTS coordinates show.
    28: [(i + 4 * k, (_G2[i % 2], _G2[i // 2]), z) for k, z in enumerate((-0.5, 0.5)) for i in range(4)],
    # FTRS6: the three-point triangle rule per surface, lower surface first.
    26: [(i + 3 * k, _TRI3[i], z) for k, z in enumerate((-0.5, 0.5)) for i in range(3)],
}
#: The element types whose RVFORCES records are beam section forces (G-FORCE, and B-STRESS from them).
_LINE_FORCE_TYPES = frozenset({15, 23})

OTHER_CARDS = [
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
    # Generic beam properties. Parsed alongside the named-section
    # cards so ``get_sections`` can synthesise a CIRCULAR fallback
    # for elements whose sec_id has only GBEAMG data and no real
    # profile geometry. SESAM's Genie writes these for every beam
    # in a model, so without the fallback ~30% of solid-beam render
    # coverage was being silently dropped.
    cards.GBEAMG,
]
SECTION_CARDS = [cards.GIORH, cards.GBOX, cards.GPIPE, cards.GLSEC]
RESULT_CARDS = [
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
]

# Per-step result cards whose rows carry an ``ires`` (result/step id) field.
# These are the multi-step, high-row-count cards the single-step filter
# targets — RVNODDIS/RVSTRESS/RVFORCES each hold every step's records in one
# contiguous block. The RD* metadata cards in RESULT_CARDS are per-deck (one
# block, no steps) and are always kept in full.
_RV_STEP_CARDS = frozenset({cards.RVNODDIS.name, cards.RVNODREA.name, cards.RVSTRESS.name, cards.RVFORCES.name})


@dataclass
class SifReader:
    file: Iterator

    # Result-step filter. ``None`` loads every step (full back-compat). An int
    # keeps only that step's RV* records; the sentinel ``"first"`` locks onto
    # the ``ires`` of the first data row encountered. Filtering at parse time
    # caps peak RSS at one step instead of materialising every step's records
    # at once — the SIF analogue of ``read_sin_file(step=...)``. Only RV* cards
    # (see ``_RV_STEP_CARDS``) are filtered; RD* metadata cards stay whole.
    step: int | str | None = None

    nodes: np.ndarray = None
    node_ids: np.ndarray = None
    elements: list[tuple] = None
    results: list[tuple] = field(default_factory=list)

    skipped_flags: list[str] = field(default_factory=list)

    _last_line: str | None = None

    _gelref1: list = None
    _other: dict[str, list] = field(default_factory=dict)
    _sections: dict[str, list] = field(default_factory=dict)

    def _read_single_line_statements(self, startswith: str, first_line: str):
        first_vals = [float(x) for x in first_line.split()[1:]]
        yield first_vals

        while True:
            line = next(self.file)
            stripped = line.strip()

            if stripped.startswith(startswith) is False:
                self._last_line = line
                break

            yield [float(x) for x in stripped.split()[1:]]

    def _read_multi_line_statements(self, startswith: str, first_line: str):
        curr_elements = [float(x) for x in first_line.split()[1:]]
        while True:
            stripped = next(self.file).strip()

            if stripped.startswith(startswith) is False and stripped[0].isnumeric() is False and stripped[0] != "-":
                self._last_line = stripped
                yield curr_elements
                break

            if stripped.startswith(startswith):
                yield curr_elements
                curr_elements = [float(x) for x in stripped.split()[1:]]
            else:
                curr_elements += [float(x) for x in stripped.split()]

    def read_gcoords(self, first_line: str):
        for data in self._read_single_line_statements("GCOORD", first_line):
            yield data

    def read_gnodes(self, first_line: str):
        for data in self._read_single_line_statements("GNODE", first_line):
            yield data[:2]

    def read_gelmnts(self, first_line: str):
        # (ELTYP, ELNO, NODIN..., ELNOX): the internal number first, which is what the
        # node references and every other record use; the external one last, as a label.
        elnox_id, elno_id, eltyp, members = cards.GELMNT1.get_indices_from_names(["elnox", "elno", "eltyp", "nids"])
        for data in self._read_multi_line_statements("GELMNT1", first_line):
            yield data[eltyp], data[elno_id], data[members:], data[elnox_id]

    def external_number_maps(self) -> tuple[dict[int, int] | None, dict[int, int] | None]:
        """``({internal node: external node}, {internal element: external element})``.

        A Sesam file numbers each node and element twice (GNODE: NODEX, NODENO; GELMNT1:
        ELNOX, ELNO). The internal numbers run 1..n and are what every other record
        refers to: element nodes, sets, loads, boundary conditions and all results. The
        external numbers are the user's, and what GeniE and Xtract show. Each map is
        ``None`` when the deck's two numberings agree, as they do on most decks.
        """
        node_map = None
        if self.node_ids is not None and len(self.node_ids):
            ids = np.asarray(self.node_ids, dtype=np.int64)
            if not np.array_equal(ids[:, 0], ids[:, 1]):
                node_map = dict(zip(ids[:, 1].tolist(), ids[:, 0].tolist()))
        elem_map = None
        if self.elements:
            # A tuple without ELNOX (a caller that builds ``elements`` itself) keeps its number.
            pairs = [(int(e[1]), int(e[3] if len(e) > 3 else e[1])) for e in self.elements]
            if any(internal != external for internal, external in pairs):
                elem_map = dict(pairs)
        return node_map, elem_map

    def read_results(self, result_variable: str, first_line: str) -> tuple:
        for data in self._read_multi_line_statements(result_variable, first_line):
            yield data

    def _read_results_for_step(self, startswith: str, first_line: str, step: int | str):
        """Single-pass RV* reader that float-parses only the control row and
        the rows whose ``ires`` matches ``step``.

        ``step`` is an int (keep that step) or the sentinel ``"first"`` (lock
        onto the ``ires`` of the first data row). This mirrors the boundary
        logic of :meth:`_read_multi_line_statements` line-for-line, but a row
        whose step doesn't match is walked only far enough to find the next
        row boundary — its tokens are never ``float()``-converted or
        accumulated. On a 9-step deck that skips ~8/9 of the per-token float
        work (the parse hotspot), on top of the memory saved by not keeping
        the other steps' rows.

        The block's first record is the control row (every consumer skips it
        via ``[1:]``), so it is always kept; ``ires`` lives at raw token index
        2 (card name + ``nfield`` precede it).
        """
        target = None if step == "first" else int(step)

        # Row 0 is the control record — always materialised so the [1:]
        # contract downstream still holds.
        curr = [float(x) for x in first_line.split()[1:]]
        keep = True

        while True:
            stripped = next(self.file).strip()

            # End of the card block: a line that's neither a new card record
            # nor a numeric continuation. Identical predicate to
            # _read_multi_line_statements.
            if stripped.startswith(startswith) is False and stripped[0].isnumeric() is False and stripped[0] != "-":
                self._last_line = stripped
                if keep:
                    yield curr
                break

            if stripped.startswith(startswith):
                # New record: flush the previous one (if kept), then decide
                # whether this one matches the target step from its ires alone.
                if keep:
                    yield curr
                parts = stripped.split()
                ires = int(float(parts[2])) if len(parts) > 2 else None
                if target is None:
                    target = ires  # "first": lock onto the first data row
                keep = ires == target
                curr = [float(x) for x in parts[1:]] if keep else None
            else:
                # Continuation line — only pay the float cost when keeping.
                if keep:
                    curr += [float(x) for x in stripped.split()]

    def get_sections(self) -> dict[int, Section]:
        import math

        from ada import Section
        from ada.sections.categories import BaseTypes

        sec_map: dict[str, cards.DataCard] = {s.name: s for s in SECTION_CARDS}
        td_sect_map = self.get_tdsect_map()

        sections = dict()
        for sec_name, sec_data in self._sections.items():
            sec_card = sec_map[sec_name]
            sm = cards.SEC_MAP[sec_name]
            sec_type = sm[0]
            keys = [x[0] for x in sm[1]]
            for s in sec_data:
                res = sec_card.get_data_map_from_names(["geono", *keys], s)
                sec_id = int(float(res["geono"]))
                prop_map = {ada_n: res[ses_n] for ses_n, ada_n in sm[1]}
                # GPIPE field 'dy' is the outer DIAMETER; ada Section
                # TUBULAR stores the outer RADIUS in ``r``. Halve here
                # rather than wedging arithmetic into SEC_MAP.
                if sec_name == "GPIPE" and "r" in prop_map:
                    prop_map["r"] = float(prop_map["r"]) / 2.0
                sec_tdsect = td_sect_map.get(sec_id)
                # TDSECT is the named-section card; not every profile
                # card has one in the wild (observed: GPIPE entries
                # written by SESAM Genie without a paired TDSECT).
                # Treat the missing-name case as "anonymous section"
                # rather than failing the whole bake — the geometry
                # is still extractable from the profile card.
                if sec_tdsect is None:
                    sec_name_str = f"S{sec_id}"
                else:
                    sec_name_str = sec_tdsect[-1]
                sec = Section(name=sec_name_str, sec_id=sec_id, sec_type=sec_type, **prop_map)
                sections[sec_id] = sec

        # GBEAMG fallback. For sec_ids that only have generic beam
        # properties (area + Iy/Iz/...) and no profile card, synthesise
        # a CIRCULAR section with radius matching the area so beam-
        # as-solid render fills these in instead of dropping them.
        # The visual is a round bar of the right cross-sectional
        # area — accurate at-a-glance but doesn't reflect the real
        # profile shape. Marked as such in ``name`` so users browsing
        # the tree see it isn't a real profile.
        gbeamg_rows = self._other.get("GBEAMG", []) or []
        for s in gbeamg_rows:
            res = cards.GBEAMG.get_data_map_from_names(
                ["geono", "area"],
                s,
            )
            try:
                sec_id = int(float(res["geono"]))
                area = float(res["area"])
            except (KeyError, TypeError, ValueError):
                continue
            if sec_id in sections:
                continue
            if not (area > 0):
                # Zero / negative / NaN — can't back out a radius.
                # Skip; the beam falls into ``no-section`` and we
                # surface it in the bake's skip-reasons tally.
                continue
            r = math.sqrt(area / math.pi)
            sec_tdsect = td_sect_map.get(sec_id)
            sec_name_str = sec_tdsect[-1] if sec_tdsect is not None else f"GBEAMG{sec_id}"
            sections[sec_id] = Section(
                name=sec_name_str,
                sec_id=sec_id,
                sec_type=BaseTypes.CIRCULAR,
                r=r,
            )

        return sections

    def get_sets(self):
        from ada.fem import FemSet

        member_map = self.get_gsetmemb()
        if member_map is None:
            return None
        set_map = self.get_tdsetnam_map()
        sets = dict()
        for set_id, members_by_type in member_map.items():
            record = set_map.get(set_id)
            if record is None:
                # A set with members (GSETMEMB) and no name (TDSETNAM).
                # Production decks do carry them, and this used to raise
                # KeyError from the middle of a mesh conversion, so the entire
                # bake died with nothing pointing at the cause.
                #
                # There is nothing sensible to call such a set, and inventing a
                # label would be worse than dropping it: `sets` is keyed BY
                # NAME, so a made-up one could collide with a real set and
                # silently replace it. Skipping is what `results/sets.py`'s
                # `manifest_groups` already does with the same records.
                continue
            set_name = record[-1]
            # A set may carry both node (ISTYPE 1) and element (ISTYPE 2) records;
            # prefer the element membership (what element scoping needs) and fall
            # back to nodes for a pure node set.
            if members_by_type["elset"]:
                set_type, members = "elset", members_by_type["elset"]
            else:
                set_type, members = "nset", members_by_type["nset"]
            sets[set_name] = FemSet(set_name, members, set_type=set_type)
        return sets

    def get_materials(self) -> dict[int, Material]:
        from ada import Material
        from ada.materials.metals import CarbonSteel

        mat_map = {int(x[1]): x[-1] for x in self._other.get("TDMATER", [])}
        isotrop_mats = {int(x[0]): x for x in self._other.get("MISOSEL", [])}
        anisotrop_mats = {int(x[0]): x for x in self._other.get("MORSMEL", [])}

        sm_anisotropic = cards.MAT_MAP["MORSMEL"]
        anisotropic_keys = [s[0] for s in sm_anisotropic]

        sm_isotropic = cards.MAT_MAP["MISOSEL"]
        isotropic_keys = [s[0] for s in sm_isotropic]

        materials = dict()
        for mat_id, mat_data in isotrop_mats.items():
            res = cards.MISOSEL.get_data_map_from_names(isotropic_keys, mat_data)
            mat_name = mat_map[mat_id]
            prop_map = {ada_n: res[ses_n] for ses_n, ada_n in sm_isotropic}
            # MISOSEL is generic linear-elastic isotropic — Sesam doesn't
            # tell us the material is steel. Bucket sig_y against the two
            # canonical steel grades; if it matches, emit a CarbonSteel
            # so downstream EC3 / steel-specific helpers light up.
            # Otherwise (S275 / S460 / S690 / aluminium / anything else),
            # emit a plain Metal so we don't fabricate a steel grade we
            # don't know is correct — and so CarbonSteel.GRADES["NA"]
            # doesn't crash mid-conversion.
            grade = get_grade(prop_map["sig_y"])
            if grade in CarbonSteel.GRADES:
                model = CarbonSteel(grade=grade, **prop_map)
            else:
                model = _build_metal(prop_map)
            mat = Material(name=mat_name, mat_id=mat_id, mat_model=model)
            materials[mat_id] = mat

        for mat_id, mat_data in anisotrop_mats.items():
            res = cards.MORSMEL.get_data_map_from_names(anisotropic_keys, mat_data)
            mat_name = mat_map[mat_id]
            prop_map = {ada_n: res[ses_n] for ses_n, ada_n in sm_anisotropic}
            # MORSMEL is the orthotropic counterpart and carries no
            # yield stress at all. Calling get_grade() here used to
            # KeyError on the missing "sig_y" key — emit a plain Metal
            # with zero sig_y/sig_u (sentinel "unknown yield") instead.
            model = _build_metal(prop_map)
            mat = Material(name=mat_name, mat_id=mat_id, mat_model=model)
            materials[mat_id] = mat

        return materials

    def get_vectors(self) -> dict[int, list]:
        res = self._other.get("GUNIVEC")
        if res is None:
            return None
        # TRANSNO, then the unit vector's three components. A record can carry more words
        # after them (some superelements of an assembly do), which are not part of the vector.
        return {x[0]: x[1:4] for x in res}

    def get_unit_factors(self) -> tuple[float, float, float] | None:
        """Return the file's length/force/temperature-to-SI factors.

        ``UNITS`` ID 1 is the FEM unit set defined by the Sesam Input Model
        Interface. Some text exports contain a preceding control/sentinel row,
        so select the last valid ID-1 record rather than assuming row zero.
        """

        rows = self._other.get(cards.UNITS.name, []) or []
        id_i, length_i, force_i, temperature_i = cards.UNITS.get_indices_from_names(
            ["id", "lenfac", "forfac", "tempfac"]
        )
        for row in reversed(rows):
            factors = (float(row[length_i]), float(row[force_i]), float(row[temperature_i]))
            if int(row[id_i]) == 1 and all(np.isfinite(value) and value > 0.0 for value in factors):
                return factors
        return None

    def get_nodal_transforms(self) -> dict[int, tuple[np.ndarray | None, np.ndarray | None]]:
        """Map internal node numbers to local-to-global translation/rotation matrices."""

        transform_rows = self._other.get(cards.BNTRCOS.name, []) or []
        transform_id_i = cards.BNTRCOS.get_indices_from_names(["transno"])
        first_cosine_i = cards.BNTRCOS.get_indices_from_names(["c11"])
        matrices: dict[int, np.ndarray] = {}
        for row in transform_rows:
            # BNTRCOS stores c11,c21,c31,c12,... (columns of C), and C takes global to local: "r0 = C r where r0
            # refers to the local co-ordinate system and r to the global" (SIF 7.2.25) -- its rows are the local
            # axes, as GeniE writes them (genie_supports_frames_T1.FEM: a support with x' = (0.6, 0, 0.8) has that
            # as the first row). So local to global is C^T. This read C itself as local to global, which turned
            # every result at a transformed node by the inverse rotation.
            c = np.asarray(row[first_cosine_i : first_cosine_i + 9], dtype=float).reshape(3, 3, order="F")
            matrices[int(row[transform_id_i])] = c.T

        node_rows = self._other.get(cards.BNDOF.name, []) or []
        node_i, translation_i, rotation_i = cards.BNDOF.get_indices_from_names(["nodeno", "transd", "transr"])
        out: dict[int, tuple[np.ndarray | None, np.ndarray | None]] = {}
        for row in node_rows:
            node_id = int(row[node_i])
            refs = (int(row[translation_i]), int(row[rotation_i]))
            resolved: list[np.ndarray | None] = []
            for reference in refs:
                if reference == 0:
                    resolved.append(None)
                    continue
                matrix = matrices.get(reference)
                if matrix is None:
                    raise ValueError(f"BNDOF node {node_id} references missing BNTRCOS {reference}")
                resolved.append(matrix)
            out[node_id] = (resolved[0], resolved[1])
        return out

    def get_shell_thickness_map(self) -> dict[int, float]:
        rows = self._other.get(cards.GELTH.name, []) or []
        geono_i, th_i = cards.GELTH.get_indices_from_names(["geono", "th"])
        return {int(row[geono_i]): float(row[th_i]) for row in rows}

    def get_gbeamg_map(self) -> dict[int, list]:
        rows = self._other.get(cards.GBEAMG.name, []) or []
        geono_i = cards.GBEAMG.get_indices_from_names(["geono"])
        return {int(row[geono_i]): row for row in rows}

    def get_gelref(self):
        return self._gelref1

    def get_geccen(self):
        """The deck's ``GECCEN`` eccentricity records, or an empty list.

        Empty rather than None so callers do not each need the guard: a deck with
        no eccentricities and a reader that has not read them are the same thing
        as far as beam placement goes.
        """
        return self._other.get("GECCEN", [])

    # Card-name → DataCard dispatch maps. Built lazily on first
    # ``eval_flags`` call so the dataclass default-factory dance
    # stays simple. Replacing the original ``startswith`` chain
    # (one comparison per card per line × ~15 cards × 1.1M lines)
    # with O(1) dict lookups is the hot-path win — SIF profiling
    # showed ``eval_flags`` was 38 s of a 67 s SIF→GLB conversion,
    # dominated by chained ``str.startswith`` calls on every line.
    _other_map: dict | None = None
    _section_map: dict | None = None
    _result_map: dict | None = None

    def _build_dispatch_maps(self) -> None:
        self._other_map = {c.name: c for c in OTHER_CARDS}
        self._section_map = {c.name: c for c in SECTION_CARDS}
        self._result_map = {c.name: c for c in RESULT_CARDS}

    def eval_flags(self, line: str):
        if self._other_map is None:
            self._build_dispatch_maps()

        stripped = line.strip()
        if not stripped:
            return

        # Continuation lines (numeric or signed-numeric prefix) don't
        # carry a card name; they're consumed by the parent
        # ``iter_card`` call. The first-block elif in the original
        # used ``isnumeric()`` for this same gate.
        first = stripped[0]
        if first.isdigit() or first == "-":
            return

        # Single tokenisation: take everything up to the first space
        # as the card name. SIF cards always start at column 0 with
        # the card name immediately followed by whitespace.
        space_idx = stripped.find(" ")
        token = stripped if space_idx < 0 else stripped[:space_idx]

        is_skipped_flag = True  # default; cleared by the GCOORD /
        # GNODE / GELMNT1 / RESULT_CARDS
        # branches to match original semantics

        # First-block exclusive cards (Nodes, Elements).
        if token == cards.GCOORD.name:
            self.nodes = np.array(list(self.read_gcoords(stripped)))
            is_skipped_flag = False
        elif token == cards.GNODE.name:
            self.node_ids = np.array(list(self.read_gnodes(stripped)))
            is_skipped_flag = False
        elif token == cards.GELMNT1.name:
            self.elements = list(self.read_gelmnts(stripped))
            is_skipped_flag = False

        # Sections (GELREF1 is independent in the original).
        if token == cards.GELREF1.name:
            self._gelref1 = list(self.iter_card(cards.GELREF1, self.file, stripped))

        other_card = self._other_map.get(token)
        if other_card is not None:
            new_rows = list(self.iter_card(other_card, self.file, stripped))
            existing = self._other.get(token)
            if existing is None:
                self._other[token] = new_rows
            else:
                existing.extend(new_rows)

        sec_card = self._section_map.get(token)
        if sec_card is not None:
            # SIF files emit section cards in non-contiguous blocks —
            # GIORH records can appear, then a GBEAMG / TDSECT block,
            # then more GIORH later in the file. Each ``iter_card``
            # call only consumes the *current* contiguous block, so
            # we accumulate across encounters rather than overwrite.
            new_rows = list(self.iter_card(sec_card, self.file, stripped))
            existing = self._sections.get(token)
            if existing is None:
                self._sections[token] = new_rows
            else:
                existing.extend(new_rows)

        res_card = self._result_map.get(token)
        if res_card is not None:
            if self.step is not None and token in _RV_STEP_CARDS:
                # Single-step mode: keep only the requested step's RV* rows so
                # an N-step deck costs ~1/N the RAM (see SifReader.step).
                rows = list(self._read_results_for_step(token, stripped, self.step))
            else:
                rows = list(self.read_results(token, stripped))
            # SIF result cards (RVNODDIS / RVSTRESS / RVFORCES / etc.)
            # commonly hold 100k–10M rows. Each row as a Python
            # ``list[float]`` carries ~136 bytes of list overhead +
            # 24 bytes per float — ~376 B / row total. A typical
            # Sesam result file's 1.8 M rows blow that out to
            # ~675 MB just in list-of-list overhead during parse,
            # then again in the rebuilt ndarray during conversion.
            #
            # Convert to a contiguous float64 ndarray here as soon
            # as we have all rows, so the per-row lists are
            # released before the next card runs. Each row drops
            # from ~376 B to 80 B (one ndarray row), and downstream
            # consumers iterate / index the same way they did
            # against list-of-lists.
            #
            # Only convert when every row has the same width AND
            # contains only numeric scalars — some cards (e.g.
            # those with a trailing name string) are intentionally
            # heterogeneous and stay as lists.
            if rows:
                width = len(rows[0])
                uniform = all(
                    isinstance(r, list) and len(r) == width and not any(isinstance(v, str) for v in r) for r in rows
                )
                if uniform:
                    try:
                        rows = np.asarray(rows, dtype=np.float64)
                    except (ValueError, TypeError):
                        pass  # fall back to list-of-lists
            self.results.append((token, rows))
            is_skipped_flag = False

        if is_skipped_flag:
            if token not in self.skipped_flags:
                self.skipped_flags.append(token)

    def iter_card(self, datacard: DataCard, f: Iterator, curr_line: str):
        curr_elements = [float(x) for x in curr_line.split()[1:]]
        startswith = datacard.name
        n_field = None
        if datacard.components[0] == "nfield":
            n_field = int(curr_elements[0])

        while True:
            num_el = len(curr_elements)
            stripped = next(f).strip()

            if n_field is not None and num_el >= n_field:
                result = datacard.str_to_proper_types(stripped)
                if len(result) == 0:
                    curr_elements += [stripped]
                else:
                    if datacard.name in ("TDSECT", "TDSETNAM", "TDMATER", "TDRESREF"):
                        curr_elements += result
                yield curr_elements
                break

            if n_field is None:
                if stripped.startswith(startswith) is False and datacard.is_numeric(stripped) is False:
                    yield curr_elements
                    break

                if stripped.startswith(startswith):
                    yield curr_elements
                    curr_elements = [float(x) if datacard.is_numeric(x) else x for x in stripped.split()[1:]]
                    continue

            curr_elements += datacard.str_to_proper_types(stripped)

        self._last_line = stripped

    def load(self):
        while True:
            try:
                if self._last_line is not None:
                    line = self._last_line
                    self._last_line = None
                else:
                    line = next(self.file)
                self.eval_flags(line)
            except StopIteration:
                break

    def get_result(self, name: str) -> list:
        result = list(filter(lambda x: x[0] == name, self.results))

        if len(result) > 1:
            raise NotImplementedError("")

        return result

    def get_rdpoints_map(self) -> dict:
        blocks = self.get_result(cards.RDPOINTS.name)
        if not blocks:
            # A deck without an RDPOINTS card has no result-point definitions —
            # an empty map, not an error (line forces do not need them).
            return {}
        rdpoints = blocks[0][1]
        if isinstance(rdpoints, _RaggedRows):
            rdpoints = rdpoints.to_rows()
        return {x[2]: x for x in rdpoints[1:]}

    def get_rdpoints_lookup(self, nsp_i: int, eltyp_i: int) -> _RdpointsLookup:
        """:meth:`get_rdpoints_map` as arrays, built once per RDPOINTS table."""
        blocks = self.get_result(cards.RDPOINTS.name)
        table = blocks[0][1] if blocks else None
        cached = getattr(self, "_rdpoints_lookup", None)
        if cached is not None and cached[0] is table and cached[1] == (nsp_i, eltyp_i):
            return cached[2]
        if isinstance(table, _RaggedRows) and max(nsp_i, eltyp_i, 2) < table.heads.shape[1]:
            lookup = _RdpointsLookup.from_columns(table.heads[:, 2], table.heads[:, nsp_i], table.heads[:, eltyp_i])
        else:
            lookup = _RdpointsLookup.from_map(self.get_rdpoints_map(), nsp_i, eltyp_i)
        self._rdpoints_lookup = (table, (nsp_i, eltyp_i), lookup)
        return lookup

    def get_rdstress_map(self) -> dict:
        rdstress = self.get_result(cards.RDSTRESS.name)
        return {int(x[1]): tuple([int(i) for i in x[3:]]) for x in rdstress[0][1]}

    def get_rdielcor_map(self) -> dict:
        rdielcor = self.get_result(cards.RDIELCOR.name)
        return {int(x[1]): x[2:] for x in rdielcor[0][1]}

    def get_rdforces_map(self) -> dict:
        rdforces = self.get_result(cards.RDFORCES.name)
        return {int(x[1]): tuple([int(i) for i in x[3:]]) for x in rdforces[0][1]}

    def get_rdnodrea_map(self) -> dict[int, tuple[int, ...]]:
        """Reaction descriptor id -> stored component codes.

        ``RVNODREA`` is sparse and variable-width: ``IRREA`` points at an
        ``RDNODREA`` record whose bulk contains the component numbers present
        in that row.  Keeping this separate from the value parser prevents a
        one-component constrained node from shifting into the wrong global
        force/moment column.
        """

        descriptors = self.get_result(cards.RDNODREA.name)
        if not descriptors:
            return {}
        irrea_i, lenrec_i, bulk_i = cards.RDNODREA.get_indices_from_names(["irrea", "lenrec", "bulk"])
        out: dict[int, tuple[int, ...]] = {}
        for row in descriptors[0][1]:
            # SIN readers synthesise a type-block super-header as row 0;
            # SIF text does not.  A real descriptor reaches the BULK column.
            if len(row) <= bulk_i:
                continue
            n = int(row[lenrec_i])
            if int(row[irrea_i]) <= 0 or n <= 0:
                continue
            out[int(row[irrea_i])] = tuple(int(v) for v in row[bulk_i : bulk_i + n])
        return out

    def get_tdsect_map(self):
        res = self._other.get(cards.TDSECT.name)
        if res is None:
            return None
        return {x[1]: x for x in res}

    def get_tdsetnam_map(self):
        res = self._other.get(cards.TDSETNAM.name)
        if res is None:
            return None
        return {int(x[1]): x for x in res}

    def get_gsetmemb(self):
        res = self._other.get(cards.GSETMEMB.name)
        if res is None:
            return None
        # A Sesam set with many members is written as several GSETMEMB records
        # that share the same set id (ISREF) but continue the member list, and a
        # single set may mix node records (ISTYPE 1) with element records
        # (ISTYPE 2). Concatenate the member chunks per set and per type — keying
        # by ISREF alone (last record wins) silently dropped most members. ISORIG
        # is a header field, not a member; the members are the fields after it.
        isref_i, istype_i, isorig_i = cards.GSETMEMB.get_indices_from_names(["ISREF", "ISTYPE", "ISORIG"])
        merged: dict[int, dict[str, list[int]]] = {}
        for x in res:
            rec = [int(i) for i in x]
            entry = merged.setdefault(rec[isref_i], {"nset": [], "elset": []})
            key = "nset" if rec[istype_i] == 1 else "elset"
            entry[key].extend(rec[isorig_i + 1 :])
        return merged

    def get_rdresref(self):
        blocks = self.get_result(cards.RDRESREF.name)
        if not blocks:
            # A result-less deck (an exported/plain FEM input file read through
            # this parser) has no result references at all — that is data, not
            # an error.
            return None
        res = blocks[0][1]
        if res is None:
            return None
        return {int(x[1]): [int(i) for i in x] for x in res}

    def get_tdresref(self):
        res = self._other.get(cards.TDRESREF.name)
        if res is None:
            return None
        return {int(x[1]): x for x in res}


def read_sif_file(sif_file: str | pathlib.Path, *, step: int | str | None = None) -> FEAResult:
    """Parse a Sesam SIF result deck into a :class:`FEAResult`.

    ``step`` bounds memory the way :func:`read_sin_file` does: ``None`` loads
    every result step (full fidelity — used by the picker/metadata path and
    every existing caller); an int loads only that step; the sentinel
    ``"first"`` loads the first step in the file. A GLB render only colours one
    (step, field), so the converter passes a single step and keeps peak RSS to
    one step's RV* records instead of the whole multi-step deck (a 20-mode
    eigen deck drops ~20×).
    """
    # Sif2Mesh.convert() calls sif_file.parent to find sibling
    # SESTRA.MLG / SESTRA.LIS files; coerce here so callers passing a
    # plain string (e.g. the legacy converter pipeline's
    # `read_sif_file(str(src_path))`) don't trip an AttributeError.
    sif_file = pathlib.Path(sif_file)
    with open(sif_file, "r") as f:
        sif = SifReader(f, step=step)
        sif.load()

    s2m = Sif2Mesh(sif)
    fea_results = s2m.convert(sif_file)

    return fea_results


def read_sin_file(sin_file: str | pathlib.Path, overwrite=False, super_element=None) -> FEAResult:
    """Read a Sesam SIN / SIF result file → :class:`FEAResult`.

    Despite the name, this is the Sesam-side post-processor entry
    point (``SesamSetup.default_post_processor``) — ``from_fem_res``
    funnels both ``.sif`` (text) and ``.sin`` (Norsam binary) here.

    Routes by extension:

    * ``.sif`` → :func:`read_sif_file` (existing text-parser path).
    * ``.sin`` → :func:`ada.fem.formats.sesam.results.read_sin.read_sin_file`
      — pure-Python direct path: SIN bytes → :class:`SinReader` (mirrors
      SifReader's internal state) → :class:`Sif2Mesh` → FEAResult.
      No Prepost.exe shell-out, no SIF text intermediate, no .NET
      dependency. A standalone SIN-to-SIF text path lives in
      :mod:`sin_to_sif` for debugging / interop only — not on the
      streaming-bake hot path.

    ``overwrite=True`` (legacy callers) materialises a SIF file next
    to the SIN and routes through :func:`read_sif_file` for back-compat.

    ``super_element``: on a superelement assembly SIN, what to read -- None for the
    whole assembly, one superelement, or a list of them (see
    :func:`ada.fem.formats.sesam.results.read_sin.read_sin_file`).
    """
    sin_file = pathlib.Path(sin_file)
    if sin_file.suffix.lower() == ".sif":
        if super_element is not None:
            raise ValueError("a SIF text file holds one superelement; super_element applies to a .SIN")
        return read_sif_file(sin_file)
    if overwrite:
        from ada.fem.formats.sesam.results.sin_to_sif import convert_sin_to_sif_file

        if isinstance(super_element, (list, set, frozenset)):
            raise ValueError("overwrite=True writes one superelement to SIF; pass a single super_element")
        sif_path = convert_sin_to_sif_file(sin_file, super_element=super_element)
        return read_sif_file(sif_path)
    from ada.fem.formats.sesam.results.read_sin import read_sin_file as _native_read_sin

    return _native_read_sin(sin_file, super_element=super_element)


def read_lis_eigen_data(result_file: pathlib.Path):
    """The eigen data of the ``SESTRA.LIS`` beside ``result_file``, or None."""
    from ada.fem.formats.sesam.results._results import get_eigen_data

    lis_file = result_file.parent / "SESTRA.LIS"
    if not lis_file.exists():
        return None
    try:
        return get_eigen_data(lis_file)
    except Exception as e:
        logger.info("Unable to extract eigen data from LIS file. Error: %s", e)
        return None


def stamp_eigen_data(results, eig_data) -> None:
    """Set each nodal field's eigen frequency and value from ``eig_data``."""
    from ada.fem.results.common import NodalFieldData

    if eig_data is None:
        return
    try:
        for result in results:
            if not isinstance(result, NodalFieldData):
                continue
            eig_freq = eig_data.get_eigenmode(result.step)
            if eig_freq is not None:
                result.eigen_freq = eig_freq.f_hz
                result.eigen_value = eig_freq.eigenvalue
    except Exception as e:
        logger.info("Unable to extract eigen data from LIS file. Error: %s", e)


@dataclass
class Sif2Mesh:
    sif: SifReader

    mesh: Mesh = None

    def convert(self, sif_file) -> FEAResult:
        from ada.fem.results.common import FEAResult, FEATypes

        self.mesh = self.get_sif_mesh()
        results = self.get_sif_results()
        rnames = self.get_result_name_map()
        mlg_file = sif_file.parent / "SESTRA.MLG"
        stamp_eigen_data(results, read_lis_eigen_data(sif_file))

        software_version = "N/A"
        if mlg_file.exists():
            software_version = extract_sestra_version(mlg_file)

        result = FEAResult(
            sif_file.stem,
            FEATypes.SESAM,
            results=results,
            mesh=self.mesh,
            results_file_path=sif_file,
            step_name_map=rnames,
            software_version=software_version,
        )
        self._add_modal_mass(result, sif_file)
        return result

    def _add_modal_mass(self, result: FEAResult, sif_file: pathlib.Path) -> None:
        """Attach the eigen run's participation factors + effective masses (``RDMLFACT``).

        Built on the frequency summary the displacement fields already carry, so a mode keeps its
        LIS frequency. A result without the records -- any static run -- is left as it is.
        """
        from ada.fem.formats.sesam.results.modal_mass import (
            add_modal_mass,
            read_modal_load_factors,
        )

        try:
            factors = read_modal_load_factors(sif_file, sin=getattr(self.sif, "sin", None))
        except Exception as e:  # noqa: BLE001 - the modal mass is an extra; the result stands without it
            logger.info("Unable to read modal load factors from %s. Error: %s", sif_file, e)
            return
        if not factors:
            return
        # Modal load factors are written by an eigenvalue run only: the result is modal whether or not
        # its SESTRA.LIS (the frequencies) is at hand. Without this a mode set read from storage alone
        # had no evidence of being modal and was baked as static load cases 1..n.
        result.analysis_kind = "eigen"
        summary = result.get_eig_summary()
        if not summary.modes:
            # The streamed SIN read converts a header with no fields yet (sin_field_stream._open_part), whose summary
            # is empty: built on it, the modal mass hid every frequency (get_eig_summary returned the empty one).
            # The LIS the fields are stamped from is the same frequencies.
            summary = read_lis_eigen_data(sif_file)
            if summary is None or not summary.modes:
                return
        result.eigen_mode_data = add_modal_mass(summary, factors)

    def get_sif_mesh(self) -> Mesh:
        from ada.fem.formats.sesam.node_order import SESAM_ORDER
        from ada.fem.results.common import (
            ElementBlock,
            ElementInfo,
            FEATypes,
            FemNodes,
            Mesh,
        )
        from ada.fem.shapes.definitions import ShapeResolver

        sif = self.sif

        if sif.nodes is None or sif.node_ids is None:
            # Both stay None unless _load_static (read_sin.py) / the SIF parse
            # actually saw a GCOORD/GNODE record — the guard that would
            # otherwise be a bare `TypeError: 'NoneType' object is not
            # subscriptable` several frames below, on the coordinate slice, with
            # nothing in the message to say which of "no such records exist"
            # (wrong file) or "not all of them have arrived yet" (a truncated or
            # still-in-progress upload — see rest/pending_uploads.py, which
            # exists to stop this exact request from reaching here) it was.
            source = getattr(getattr(sif, "sin", None), "path", None)
            where = f" ({source})" if source else ""
            raise ValueError(
                f"no GCOORD/GNODE mesh records found{where} — the file may be truncated "
                "(an interrupted or still-in-progress upload) or is not a Sesam results "
                "deck for the super-element being read"
            )

        # Keyed by the INTERNAL numbers, which is what the file links by: GCOORD,
        # GELMNT1's node references, GSETMEMB, the B* records and every RV* result
        # refer to nodes and elements by them. The EXTERNAL numbers (GNODE NODEX,
        # GELMNT1 ELNOX) are the user's, and what GeniE and Xtract show; they ride
        # along as labels. On most decks the two agree and no label is kept.
        node_map, elem_map = sif.external_number_maps()
        node_identifiers = np.asarray(sif.nodes[:, 0], dtype=int)
        node_labels = None
        if node_map is not None:
            node_labels = np.array([node_map.get(int(i), int(i)) for i in node_identifiers], dtype=int)
        nodes = FemNodes(coords=sif.nodes[:, 1:], identifiers=node_identifiers, labels=node_labels)
        sorted_elem_data = sorted(sif.elements, key=lambda x: x[0])
        elem_blocks = []
        # Per-element-type histogram, logged below. Helps diagnose
        # vis bugs (spiderweb / floating segments) without the source
        # file — the user can grep the conversion log for the line and
        # tell us what their model actually contains.
        eltype_counts: dict[int, int] = {}
        for eltype, elements in groupby(sorted_elem_data, key=lambda x: x[0]):
            elem_type = int(eltype)
            elem_data = list(elements)
            general_elem_type = sesam_eltype_2_general(elem_type)
            num_nodes = ShapeResolver.get_el_nodes_from_type(general_elem_type)
            elem_identifiers = np.array([x[1] for x in elem_data], dtype=int)
            elem_node_refs = np.array([x[2][:num_nodes] for x in elem_data], dtype=int)

            # Sesam interleaves corner and mid-side nodes on SCQS (round the perimeter) and
            # the iso-parametric solids; adapy's shapes, edge tables and viewers assume
            # corners first. Without this an 8-node shell triangulates into slivers. (BTSS
            # is written end, mid, end -- adapy's own LINE3 order -- and passes through.)
            # Same table the input-deck reader uses.
            elem_node_refs = SESAM_ORDER.conn_from_format(general_elem_type, elem_node_refs)

            elem_info = ElementInfo(type=general_elem_type, source_software=FEATypes.SESAM, source_type=elem_type)
            elem_labels = None
            if elem_map is not None:
                elem_labels = np.array([elem_map.get(int(i), int(i)) for i in elem_identifiers], dtype=int)
            elem_blocks.append(
                ElementBlock(
                    elem_info=elem_info, node_refs=elem_node_refs, identifiers=elem_identifiers, labels=elem_labels
                )
            )
            eltype_counts[elem_type] = elem_identifiers.size

        if eltype_counts:
            # DEBUG: it is emitted once per superelement read.
            summary = ", ".join(
                f"{etyp}({_SESAM_ELTYPE_LABELS.get(etyp, '?')})={n}" for etyp, n in sorted(eltype_counts.items())
            )
            logger.debug("sesam-eltype histogram: %s", summary)

        sets = self.sif.get_sets()
        sections = self.sif.get_sections()
        materials = self.sif.get_materials()
        vectors = self.sif.get_vectors()
        gelref = self.sif.get_gelref()
        elem_refs = cards.GELREF1.cast_to_np(["elno", "matno", "geono", "transno"], gelref)

        # Beam eccentricities. Node counts come from the blocks just built rather
        # than re-reading GELMNT1, because the tail layout of a GELREF1 record
        # depends on NNOD and the two must agree.
        node_counts: dict[int, int] = {}
        for block in elem_blocks:
            for label, refs in zip(block.identifiers, block.node_refs):
                node_counts[int(label)] = int(len(refs))
        eccentricities = element_eccentricities(gelref, self.sif.get_geccen(), node_counts)
        _resolve_per_node_refs(elem_refs, gelref, node_counts)
        sets = _with_dummy_mass_set(sets, elem_blocks, nodes, eccentricities)

        return Mesh(
            elements=elem_blocks,
            nodes=nodes,
            sections=sections,
            materials=materials,
            vectors=vectors,
            elem_data=elem_refs,
            sets=sets,
            eccentricities=eccentricities or None,
        )

    def get_sif_results(
        self,
        requested_fields: set[str] | None = None,
        property_fields: bool = True,
    ) -> list[ElementFieldData | NodalFieldData]:
        """The result fields of the loaded cases; ``property_fields=False`` leaves out the
        step-invariant property fields (thickness, material, section)."""
        from ada.fem.formats.sesam.results.derived_fields import (
            build_derived_fields,
            build_nodal_kinematics,
        )

        nodal = self.get_nodal_data()
        raw_fields = self.get_field_data()
        result_blocks = [*nodal, *raw_fields]
        result_blocks += build_nodal_kinematics(
            nodal,
            np.asarray(self.mesh.nodes.identifiers, dtype=int),
            wanted=requested_fields,
            unit_factors=self.sif.get_unit_factors(),
        )
        result_blocks += build_derived_fields(
            raw_fields,
            self.mesh,
            self.sif,
            wanted=requested_fields,
        )
        from ada.fem.formats.sesam.results.property_fields import build_property_fields

        # Property fields ride on a step that is actually loaded, so a
        # step-filtered read stays a single-step result and an empty read
        # (step=999) stays empty rather than growing a phantom step 1.
        present = sorted({int(field.step) for field in result_blocks})
        if present and property_fields:
            result_blocks += build_property_fields(self.mesh, self.sif, wanted=requested_fields, step=present[0])

        if requested_fields is not None:
            result_blocks = [field for field in result_blocks if field.name in requested_fields]
        return result_blocks

    def get_result_name_map(self):
        tdresref = self.sif.get_tdresref()
        rdresref = self.sif.get_rdresref()
        if rdresref is None:
            # Result-less deck: nothing to name.
            return {}
        if tdresref is None:
            # No STEP name is defined
            return {key: key for key, value in rdresref.items()}

        # A deck may name only some of its cases: one with "smart load
        # combinations" added after the analysis names its basic cases but not
        # the combinations. An unnamed case is called by its number, as when
        # the deck names none.
        return {key: tdresref[value[1]][-1] if value[1] in tdresref else key for key, value in rdresref.items()}

    def get_nodal_data(self) -> list[NodalFieldData]:
        # Guard the no-RVNODDIS case symmetric to get_field_data's RVSTRESS /
        # RVFORCES checks. The streaming reader loads one RV card at a time, so
        # a STRESS/FORCES-only pass has no RVNODDIS block — return no nodal data
        # rather than IndexError on an empty get_result.
        fields: list[NodalFieldData] = []
        nodal_transforms = self.sif.get_nodal_transforms()
        res = self.sif.get_result(cards.RVNODDIS.name)
        if res:
            fields.extend(get_nodal_results(res[0][1], nodal_transforms))

        reactions = self.sif.get_result(cards.RVNODREA.name)
        if reactions:
            fields.extend(
                get_nodal_reactions(
                    reactions[0][1],
                    self.sif.get_rdnodrea_map(),
                    np.asarray(self.mesh.nodes.identifiers, dtype=int),
                    nodal_transforms,
                )
            )
        return fields

    def get_field_data(self) -> list[ElementFieldData | NodalFieldData]:
        sif = self.sif
        field_results = []

        if len(sif.get_result(cards.RVSTRESS.name)) > 0:
            field_results += self.get_field_shell_data()

        if len(sif.get_result(cards.RVFORCES.name)) > 0:
            field_results += self.get_field_line_data()

        return field_results

    def get_field_line_data(self):
        ires_i, ielno_i, irforc_i = cards.RVFORCES.get_indices_from_names(["ires", "ielno", "irforc|"])
        nsp_i, eltyp_i = cards.RDPOINTS.get_indices_from_names(["nsp", "ieltyp"])

        rdpoints = self.sif.get_rdpoints_lookup(nsp_i, eltyp_i)
        # RDPOINTS supplies the element type and result-point count, but it is
        # only needed by the *shell* (stress) path. Some SINs (e.g. SESTRA
        # "smart load combination" / force-only runs) ship no RDPOINTS at all,
        # or one that lists only a few elements, yet still carry every beam's
        # forces in RVFORCES. For line elements both pieces are recoverable
        # without it — the element type from the mesh and the result-point
        # count from the record length — so an element RDPOINTS does not list
        # takes that fallback instead of being dropped. The mesh map is built
        # the first time such an element turns up, and only then.
        rdforces_map = self.sif.get_rdforces_map()
        table = _RaggedRows.from_any(self.sif.get_result(cards.RVFORCES.name)[0][1], irforc_i + 1, dtype=np.float64)
        if len(table) <= 1:
            return []
        elno = table.heads[:, ielno_i].astype(np.int64)
        nsp, elem_type, listed = _rdpoints_per_row(elno, rdpoints)
        unlisted = np.flatnonzero(~listed)
        if unlisted.size:
            elem_type_by_id = self._element_source_type_map()
            elem_type[unlisted] = [elem_type_by_id.get(int(e), -1) for e in elno[unlisted]]
            ncomp = np.array(
                [len(rdforces_map.get(int(d), ())) or 1 for d in table.heads[unlisted, irforc_i]], dtype=np.int64
            )
            nsp[unlisted] = table.lengths[unlisted] // ncomp

        field_results = []
        for ires, group_nsp, group_type, irforc, rows in _element_groups(
            table.heads[:, ires_i], nsp, elem_type, table.heads[:, irforc_i]
        ):
            # The beams: BEAS and the three-node BTSS (a curved-beam model can be mostly BTSS).
            # A spring's (GSPR) forces are not a beam's section forces.
            if group_type not in _LINE_FORCE_TYPES:
                continue
            field_data = self._get_line_field_data(table, rows, int(ires), int(irforc), group_type, group_nsp)
            field_results.append(field_data)

        return field_results

    def _element_source_type_map(self) -> dict[int, int]:
        """Map element id → Sesam source element type, from the converted mesh.

        Fallback for the element type of an element RDPOINTS does not list
        (line-force path).
        """
        out: dict[int, int] = {}
        if self.mesh is None:
            return out
        for block in self.mesh.elements:
            ids = np.asarray(block.identifiers, dtype=int).tolist()
            out.update(dict.fromkeys(ids, int(block.elem_info.source_type)))
        return out

    def _get_line_field_data(self, table: _RaggedRows, rows, ires, irforc, elem_type, nsp) -> ElementFieldData:
        from ada.fem.results.common import ElementFieldData

        rdforces_map = self.sif.get_rdforces_map()
        force_types = [FORCE_MAP[c][0] for c in rdforces_map[irforc]]
        ielno_i = cards.RVFORCES.get_indices_from_names(["ielno"])
        data = _per_point_rows(table, rows, ielno_i, nsp, len(rdforces_map[irforc]), "RVFORCES")
        elem_type_ada = sesam_eltype_2_general(elem_type)
        positions = INT_LOCATIONS.get(elem_type)
        return ElementFieldData(
            "FORCES",
            int(ires),
            components=force_types,
            elem_type=elem_type_ada,
            values=data,
            field_pos=ElementFieldData.field_pos.INT,
            # The listed points when the record has as many; else spaced along the beam downstream.
            int_positions=positions if positions is not None and len(positions) == nsp else None,
        )

    def get_field_shell_data(self):
        sif = self.sif
        ires_i, irstrs_i, iielno_i = cards.RVSTRESS.get_indices_from_names(["ires", "irstrs", "iielno"])
        nsp_i, eltyp_i = cards.RDPOINTS.get_indices_from_names(["nsp", "ieltyp"])

        rdpoints = sif.get_rdpoints_lookup(nsp_i, eltyp_i)
        table = _RaggedRows.from_any(sif.get_result(cards.RVSTRESS.name)[0][1], irstrs_i + 1, dtype=np.float64)
        if len(table) <= 1:
            return []
        elno = table.heads[:, iielno_i].astype(np.int64)
        nsp, elem_type, listed = _rdpoints_per_row(elno, rdpoints)

        # Skip stress records whose element has no RDPOINTS entry — without the
        # result-point definition there is no integration-point field to build.
        # Real models occasionally carry such RVSTRESS rows; dropping them is
        # safer than failing the whole read.
        keep = np.flatnonzero(listed)

        field_results = []
        for ires, group_nsp, group_type, irstrs, rows in _element_groups(
            table.heads[keep, ires_i], nsp[keep], elem_type[keep], table.heads[keep, irstrs_i]
        ):
            if group_type not in _SHELL_STRESS_TYPES + _SOLID_STRESS_TYPES:
                continue

            field_data = self._get_shell_field_data(table, keep[rows], ires, irstrs, group_type, group_nsp)
            field_results.append(field_data)

        return field_results

    def _get_shell_field_data(self, table: _RaggedRows, rows, ires, irstrs, elem_type: int, nsp) -> ElementFieldData:
        from ada.fem.results.common import ElementFieldData

        rdstress_map = self.sif.get_rdstress_map()
        stress_types = [STRESS_MAP[c][0] for c in rdstress_map[int(irstrs)]]
        iielno_i = cards.RVSTRESS.get_indices_from_names(["iielno"])
        data = _per_point_rows(table, rows, iielno_i, nsp, len(rdstress_map[int(irstrs)]), "RVSTRESS")
        elem_type_ada = sesam_eltype_2_general(elem_type)
        return ElementFieldData(
            "STRESS",
            int(ires),
            elem_type=elem_type_ada,
            components=stress_types,
            values=data,
            field_pos=ElementFieldData.field_pos.INT,
            int_positions=INT_LOCATIONS.get(elem_type),  # none listed for the solids
        )

    def get_int_positions(self, rdpoints_res, nlay_i, nsptra_i) -> list:
        iielno_i, ieltyp_i, icoref_i, ijkdim_i = cards.RDPOINTS.get_indices_from_names(
            ["iielno", "ieltyp", "icoref", "ijkdim"]
        )
        iielno = int(rdpoints_res[iielno_i])
        elem = self.mesh.get_elem_by_id(iielno)
        points = [n.p for n in elem.nodes]
        nsptra_len = int(rdpoints_res[nsptra_i] * 9)
        # rmat = np.array(rdpoints_res[-nsptra_len:]).reshape((3, 3))
        nox_data = _get_rdpoints_nox_data(rdpoints_res, nlay_i, nsptra_len)
        p0 = points[0]
        relative_points = np.zeros((len(nox_data), 3))
        for i, v in enumerate(nox_data.values()):
            rel_p = p0 - np.array(v)
            relative_points[i] = rel_p
        # rdielcor_map = sif.get_rdielcor_map()
        # ijkdim = rdpoints_res[ijkdim_i]
        # nok = int(ijkdim / 10000)
        # noj = int((ijkdim % 10000) / 100)
        # noi = int(ijkdim % 100)

        # rdielcor_res = rdielcor_map[int(rdpoints_res[icoref_i])]
        # rdielcor_res_copy = copy.deepcopy(rdielcor_res)
        # gamma = [rdielcor_res_copy.pop() for x in range(0, nok)]
        # beta = [rdielcor_res_copy.pop() for x in range(0, noj)]
        # alpha = [rdielcor_res_copy.pop() for x in range(0, noi)]
        el_type = int(rdpoints_res[ieltyp_i])

        return INT_LOCATIONS[el_type]


def _nodal_vector_to_model(
    values,
    node_id: int,
    transforms: dict[int, tuple[np.ndarray | None, np.ndarray | None]] | None,
) -> np.ndarray:
    """Transform six local nodal components to the super-element system."""

    matrices = (transforms or {}).get(node_id)
    if matrices is None or all(matrix is None for matrix in matrices):
        raise ValueError(f"transformed nodal result at node {node_id} has no BNDOF/BNTRCOS definition")
    result = np.asarray(values, dtype=float).copy()
    if result.shape != (6,):
        raise ValueError(f"transformed nodal result at node {node_id} must contain six components")
    translation, rotation = matrices
    if translation is not None:
        result[:3] = translation @ result[:3]
    if rotation is not None:
        result[3:] = rotation @ result[3:]
    return result


#: The set GeniE's dummy-mass beams are gathered into (see :mod:`.dummy_mass`).
DUMMY_MASS_SET = "Dummy masses"


def _with_dummy_mass_set(sets, elem_blocks, nodes, eccentricities):
    """``sets`` plus an elset with the ``dummy_mass`` role, when the deck has any.

    The deck has no set for them -- GeniE does not write one -- so this is the only
    thing that tells a viewer those beams are not structure.
    """
    from ada.fem import FemSet
    from ada.fem.formats.sesam.results.dummy_mass import dummy_mass_elements
    from ada.fem.shapes.definitions import LineShapes

    if not eccentricities:
        return sets
    line_types = {LineShapes.LINE, LineShapes.LINE3}
    elements = [
        (int(elem_id), block.elem_info.type in line_types, [int(n) for n in refs])
        for block in elem_blocks
        for elem_id, refs in zip(block.identifiers, block.node_refs)
    ]
    coords = {int(i): np.asarray(c, dtype=float) for i, c in zip(nodes.identifiers, nodes.coords)}
    members = dummy_mass_elements(elements, coords, eccentricities)
    if not members:
        return sets
    sets = dict(sets or {})
    name = DUMMY_MASS_SET
    while name in sets:
        # Never shadow a set the deck itself names.
        name = f"{name} (adapy)"
    sets[name] = FemSet(name, members, set_type=FemSet.TYPES.ELSET, role=FemSet.ROLES.DUMMY_MASS)
    return sets


def _resolve_per_node_refs(elem_refs: np.ndarray, gelref_rows, node_counts: dict[int, int]) -> None:
    """Replace a ``-1`` geono / transno in ``elem_refs`` (``elno, matno, geono, transno``) by the
    element's first node's entry, in place.

    ``-1`` is GELREF1's OPT convention for "one per node, in the record's tail" (the
    tail order -- geono, fixno, eccno, transno, each NNOD long, only those that are
    ``-1`` -- is described in :mod:`.eccentricity`). Sesam's 3-node beams carry their
    local axes this way. Kept as ``-1``, the reference matched no GUNIVEC vector (or
    section), and the beam lost its orientation. One value per element is all a
    beam section takes; the nodes of a straight beam share it.
    """
    if elem_refs is None or len(elem_refs) == 0 or not gelref_rows:
        return
    elno_i, geono_i, fixno_i, eccno_i, transno_i = cards.GELREF1.get_indices_from_names(
        ["elno", "geono", "fixno", "eccno", "transno"]
    )
    per_node = elem_refs[:, 2:4] == -1
    if not per_node.any():
        return
    row_of = {int(e): i for i, e in enumerate(elem_refs[:, 0])}
    for row in gelref_rows:
        geono, transno = int(row[geono_i]), int(row[transno_i])
        if geono != -1 and transno != -1:
            continue
        elno = int(row[elno_i])
        nnod, at = node_counts.get(elno), row_of.get(elno)
        if not nnod or at is None:
            continue
        cursor = transno_i + 1
        for col, opt in ((2, geono), (None, int(row[fixno_i])), (None, int(row[eccno_i])), (3, transno)):
            if opt != -1:
                continue
            if col is not None and cursor < len(row):
                elem_refs[at, col] = float(row[cursor])
            cursor += nnod


@dataclass
class _RdpointsLookup:
    """RDPOINTS by element id as sorted arrays: ids, result-point counts, element types."""

    ids: np.ndarray
    nsp: np.ndarray
    elem_type: np.ndarray

    @classmethod
    def from_map(cls, rdpoints_map: dict, nsp_i: int, eltyp_i: int) -> _RdpointsLookup:
        ids = np.fromiter((float(k) for k in rdpoints_map), dtype=np.float64, count=len(rdpoints_map))
        nsp = np.fromiter((int(r[nsp_i]) for r in rdpoints_map.values()), dtype=np.int64, count=len(rdpoints_map))
        elem_type = np.fromiter(
            (int(r[eltyp_i]) for r in rdpoints_map.values()), dtype=np.int64, count=len(rdpoints_map)
        )
        order = np.argsort(ids, kind="stable")
        return cls(ids[order], nsp[order], elem_type[order])

    @classmethod
    def from_columns(cls, ids: np.ndarray, nsp: np.ndarray, elem_type: np.ndarray) -> _RdpointsLookup:
        """From one value per record; a later record of an id replaces an earlier one, as in
        :meth:`SifReader.get_rdpoints_map`."""
        ids = np.asarray(ids, dtype=np.float64)
        last = ids.size - 1 - np.unique(ids[::-1], return_index=True)[1]
        return cls(ids[last], np.asarray(nsp)[last].astype(np.int64), np.asarray(elem_type)[last].astype(np.int64))


def _rdpoints_per_row(elno: np.ndarray, lookup: _RdpointsLookup):
    """Per row of element ids ``elno``: its RDPOINTS result-point count, element type and
    whether RDPOINTS lists the element at all (``nsp``/type are -1 where it does not)."""
    unique, inverse = np.unique(elno, return_inverse=True)
    at = np.searchsorted(lookup.ids, unique)
    found = at < lookup.ids.size
    found[found] = lookup.ids[at[found]] == unique[found]
    nsp = np.full(unique.size, -1, dtype=np.int64)
    elem_type = np.full(unique.size, -1, dtype=np.int64)
    nsp[found] = lookup.nsp[at[found]]
    elem_type[found] = lookup.elem_type[at[found]]
    return nsp[inverse], elem_type[inverse], found[inverse]


def _element_groups(ires: np.ndarray, nsp: np.ndarray, elem_type: np.ndarray, descriptor: np.ndarray):
    """``(ires, nsp, element type, descriptor, rows)`` per distinct key, in key order.

    The rows of each group keep their table order: the same groups, in the same order, as
    ``groupby(sorted(rows, key=key), key=key)`` over a key of those four.
    """
    if len(ires) == 0:
        return
    order = np.lexsort((descriptor, elem_type, nsp, ires))
    keys = np.column_stack((ires, nsp, elem_type, descriptor))[order]
    change = np.flatnonzero(np.any(keys[1:] != keys[:-1], axis=1)) + 1
    for rows in np.split(order, change):
        first = rows[0]
        yield ires[first], int(nsp[first]), int(elem_type[first]), descriptor[first], rows


def _per_point_rows(table: _RaggedRows, rows: np.ndarray, elno_i: int, nsp: int, ncomp: int, card: str) -> np.ndarray:
    """``rows`` of an RVSTRESS / RVFORCES table as one row per result point:
    ``(element id, point number from 1, *components)``."""
    width = nsp * ncomp
    lengths = table.lengths[rows]
    if np.any(lengths != width):
        bad = int(rows[int(np.argmax(lengths != width))])
        raise ValueError(
            f"{card} element {int(table.heads[bad, elno_i])}: {int(table.lengths[bad])} values, "
            f"expected {nsp} result points x {ncomp} components"
        )
    values = table.take(rows, width).reshape(len(rows) * nsp, ncomp)
    out = np.empty((len(rows) * nsp, 2 + ncomp), dtype=float)
    out[:, 0] = np.repeat(table.heads[rows, elno_i].astype(np.int64), nsp)
    out[:, 1] = np.tile(np.arange(1, nsp + 1), len(rows))
    out[:, 2:] = values
    return out


def _runs(keys: np.ndarray):
    """``(key, first, last)`` for each run of equal consecutive ``keys`` -- ``itertools.groupby`` over rows."""
    keys = np.asarray(keys)
    if keys.size == 0:
        return []
    starts = np.flatnonzero(np.concatenate(([True], keys[1:] != keys[:-1])))
    ends = np.concatenate((starts[1:], [keys.size]))
    return [(keys[s], int(s), int(e)) for s, e in zip(starts, ends)]


def get_nodal_results(
    res,
    transforms: dict[int, tuple[np.ndarray | None, np.ndarray | None]] | None = None,
) -> list[NodalFieldData]:
    from ada.fem.results.common import NodalFieldData
    from ada.fem.results.field_data import NodalFieldType

    comps = "U1|", "U2|", "U3|", "U4|", "U5|", "U6|"
    indices = cards.RVNODDIS.get_indices_from_names(["ires", "inod", "itrans|", *comps])
    ires_i, nid, itrans_i, start = indices[0], indices[1], indices[2], indices[3]
    table = _RaggedRows.from_any(res, start, dtype=np.float64)
    n_rows = table.heads.shape[0]
    if n_rows == 0:
        return []

    # Every row's components into one (rows, 6) array. A node only solids touch has 3 dofs, and Sestra writes its
    # record with 3 components. In a model that also has 6-dof nodes (shells, beams, a coupling's reference node)
    # the rows would not stack; the rotations it does not have are reported as zero.
    n_comp = len(comps)
    # As intp: np.repeat refuses an int64 count on a 32-bit build (wasm32, the browser).
    lengths = np.minimum(table.lengths, n_comp).astype(np.intp)
    row_of = np.repeat(np.arange(n_rows), lengths)
    within = np.arange(int(lengths.sum()), dtype=np.int64) - np.repeat(np.cumsum(lengths) - lengths, lengths)
    data = np.zeros((n_rows, 1 + n_comp), dtype=float)
    data[:, 0] = table.heads[:, nid].astype(np.int64)
    data[row_of, 1 + within] = table.values[table.offsets[row_of] + within]
    for row in np.flatnonzero(table.heads[:, itrans_i].astype(np.int64) != 0):
        data[row, 1:] = _nodal_vector_to_model(data[row, 1:], int(data[row, 0]), transforms)

    results = []
    for ires, first, last in _runs(table.heads[:, ires_i]):
        field_data = data[first:last]

        fd = NodalFieldData(
            name=cards.RVNODDIS.name,
            step=int(ires),
            components=[x.replace("|", "") for x in comps],
            values=field_data,
            field_type=NodalFieldType.DISP,
        )
        results.append(fd)

    return results


def get_nodal_reactions(
    res,
    descriptors: dict[int, tuple[int, ...]],
    node_ids: np.ndarray,
    transforms: dict[int, tuple[np.ndarray | None, np.ndarray | None]] | None = None,
) -> list[NodalFieldData]:
    """Expand sparse ``RVNODREA`` rows to a dense six-component nodal field.

    The reference postprocessor lists reactions for every model node and displays zero at nodes
    without a stored reaction.  SIN stores only constrained nodes, and each
    row may contain a different subset of F1..F6 selected by ``RDNODREA``.
    This function reconstructs that dense, stable node order without treating
    an inapplicable/missing descriptor as a shifted value vector.

    Non-zero ``ITRANS`` values are transformed from their BNDOF/BNTRCOS local
    system into the model (super-element) system, independently for forces and
    moments.
    """

    from ada.fem.results.common import NodalFieldData
    from ada.fem.results.field_data import NodalFieldType

    components = ["X-FORCE", "Y-FORCE", "Z-FORCE", "RX-MOMENT", "RY-MOMENT", "RZ-MOMENT"]
    ires_i, inod_i, irrea_i, itrans_i = cards.RVNODREA.get_indices_from_names(["ires", "inod", "irrea|", "itrans|"])
    value_i = cards.RVNODREA.get_indices_from_names(["F1|"])
    node_index = {int(node_id): i for i, node_id in enumerate(node_ids)}
    results: list[NodalFieldData] = []
    if isinstance(res, _RaggedRows):
        # Reactions are stored for the constrained nodes only: few rows, so the row loop below stays.
        res = res.to_rows()

    for ires, rows in groupby(res[1:], key=lambda x: int(x[ires_i])):
        dense = np.zeros((len(node_ids), 7), dtype=float)
        dense[:, 0] = node_ids
        for row in rows:
            node_id = int(row[inod_i])
            target = node_index.get(node_id)
            if target is None:
                continue
            codes = descriptors.get(int(row[irrea_i]))
            if codes is None:
                raise ValueError(f"RVNODREA references unknown reaction descriptor IRREA={int(row[irrea_i])}")
            values = row[value_i : value_i + len(codes)]
            if len(values) != len(codes):
                raise ValueError(
                    f"RVNODREA node {node_id} has {len(values)} values for {len(codes)} descriptor components"
                )
            local = np.zeros(6, dtype=float)
            for code, value in zip(codes, values):
                if 1 <= code <= 6:
                    local[code - 1] = float(value)
            if int(row[itrans_i]) != 0:
                local = _nodal_vector_to_model(local, node_id, transforms)
            dense[target, 1:] = local

        results.append(
            NodalFieldData(
                name="REACTION-FORCE",
                step=int(ires),
                components=components,
                values=dense,
                field_type=NodalFieldType.FORCE,
            )
        )
    return results


def _get_rdpoints_nox_data(rdpoints_res, nlay_i, nsptra_len):
    nox_data = rdpoints_res[nlay_i + 1 : -nsptra_len]
    nox_data_clean = dict()
    data_iter = iter(nox_data)
    init_int_point = next(data_iter)
    if init_int_point == -1:
        remaining_el = 0
    else:
        remaining_el = 3

    curr_int_id = int(init_int_point)
    nox_data_clean[curr_int_id] = []

    while True:
        try:
            curr_int_point = next(data_iter)
        except StopIteration:
            break

        if remaining_el > 0:
            nox_data_clean[curr_int_id].append(curr_int_point)
            remaining_el -= 1
        else:
            curr_int_id = int(curr_int_point)
            if curr_int_id == -1:
                remaining_el = 0
            else:
                remaining_el = 3
                nox_data_clean[curr_int_id] = []

    return nox_data_clean


def get_grade(sig_y, tol=1):
    from ada.materials.metals import CarbonSteel

    if abs(sig_y - 420e6) < tol:
        grade = CarbonSteel.TYPES.S420
    elif abs(sig_y - 355e6) < tol:
        grade = CarbonSteel.TYPES.S355
    else:
        grade = "NA"

    return grade


def _build_metal(prop_map: dict) -> "Metal":
    """Build a plain ``Metal`` from a MISOSEL / MORSMEL prop dict.

    Used when the SIF material doesn't match a canonical steel grade
    (where we'd promote it to ``CarbonSteel``) or when the source card
    is orthotropic and carries no yield info at all. ``Metal``
    requires sig_y / sig_u positionally; for the orthotropic case
    those aren't on the card, so we fall back to 0.0 — a sentinel
    meaning "yield unknown" rather than a real value the downstream
    code should believe.
    """
    from ada.materials.metals import Metal

    sig_y = prop_map.get("sig_y", 0.0)
    sig_u = prop_map.get("sig_u", sig_y)
    return Metal(
        E=prop_map["E"],
        rho=prop_map["rho"],
        sig_y=sig_y,
        sig_u=sig_u,
        v=prop_map["v"],
        zeta=prop_map["zeta"],
        alpha=prop_map["alpha"],
    )
