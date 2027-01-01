from __future__ import annotations

import pathlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

import h5py
import numpy as np

from ada.config import logger
from ada.fem.formats.code_aster.results.get_version_from_comm import (
    get_code_aster_version_from_mess,
)

if TYPE_CHECKING:
    from ada.fem.results.common import (
        ElementBlock,
        ElementFieldData,
        FEAResult,
        FemNodes,
        FemSet,
        Mesh,
        NodalFieldData,
    )

#: The time (``PDT``) Code_Aster prints for every field of a result without instants: ``MACRO_ELAS_MULT``'s load cases,
#: told apart by their order number (``NDT``) instead (measured, 18.1.8: one case or several, all ``PDT = 999.999``,
#: ``NDT`` 1, 2, ...; a ``MECA_STATIQUE`` without instants prints ``PDT = 0.0``, ``NDT = 1``).
NO_INSTANT = 999.999


def read_rmed_file(rmed_file: str | pathlib.Path) -> FEAResult:
    from ada.fem.results.common import FEAResult, FEATypes

    if isinstance(rmed_file, str):
        rmed_file = pathlib.Path(rmed_file)

    mr = MedReader(rmed_file)
    mr.load()

    mess_file = rmed_file.with_suffix(".mess")
    software_version = "N/A"
    if mess_file.exists():
        software_version = get_code_aster_version_from_mess(mess_file)

    # Eigen runs: pull mode frequencies + the effective modal mass /
    # participation factors (global axes) the writer dumped next to the
    # .rmed, so they surface through FEAResult.get_eig_summary.
    eigen_mode_data = None
    with h5py.File(rmed_file, "r") as f:
        has_modes = "CHA/modes___DEPL" in f
    if "eigen" in (mr.field_kinds or {}).values() and has_modes:
        from ada.fem.formats.code_aster.results.results import get_eigen_data

        eigen_mode_data = get_eigen_data(rmed_file)

    from ada.fem.formats.code_aster.results.analysis_kind import result_kind

    return FEAResult(
        rmed_file.stem,
        software=FEATypes.CODE_ASTER,
        results=mr.results,
        mesh=mr.mesh,
        results_file_path=rmed_file,
        software_version=software_version,
        eigen_mode_data=eigen_mode_data,
        buckling_factors=read_buckling_factors(rmed_file),
        analysis_kind=result_kind((mr.field_kinds or {}).values()),
        step_name_map=load_case_names(rmed_file, mr.results),
    )


def read_buckling_factors(rmed_file: pathlib.Path) -> list[float] | None:
    """A buckling step's critical load factors, ``CHAR_CRIT`` by ``NUME_MODE``, from the table the writer prints next
    to the ``.rmed`` (``<name>.buckling.csv``, write/steps/buckle.py); None without one."""
    csv_path = pathlib.Path(rmed_file).with_suffix(".buckling.csv")
    if not csv_path.is_file():
        return None
    header, rows = None, []
    for raw in csv_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        cells = [c.strip() for c in raw.split(",")]
        if header is None:
            if "NUME_MODE" in cells and "CHAR_CRIT" in cells:
                header = cells
            continue
        if len(cells) < len(header):
            continue
        row = dict(zip(header, cells))
        try:
            rows.append((int(float(row["NUME_MODE"])), float(row["CHAR_CRIT"])))
        except (KeyError, ValueError):
            continue
    return [v for _, v in sorted(rows)] or None


def load_case_names(rmed_file: pathlib.Path, results) -> dict[int, str] | None:
    """``{order number: load case name}`` of a result of load cases (``MACRO_ELAS_MULT``), for ``FEAResult.
    step_name_map``; None for anything else.

    The MED file numbers a load case by its order (``NDT``) only; its name is in the command file the writer put
    beside it, as the comment above the ``MACRO_ELAS_MULT`` (``# Load cases of step <step>, by order number:`` and
    ``#   <k>: <name>`` per case). Read only when the deck has one such step and every field is of its result
    (``result__...``): the order numbers of two results would overlap in one map. Sesam's reader gives the result
    cases their names the same way, so the two can be compared case by case by name.
    """
    import re

    comm = pathlib.Path(rmed_file).with_suffix(".comm")
    if not comm.exists() or not results:
        return None
    text = comm.read_text(encoding="utf-8", errors="replace")
    blocks = re.findall(r"^# Load cases of step .*?, by order number:\n((?:#   \d+: .*\n)+)", text, re.M)
    if len(blocks) != 1 or not all(str(r.name).startswith("result__") for r in results):
        return None
    return {int(k): name.strip() for k, name in re.findall(r"^#   (\d+): (.*)$", blocks[0], re.M)}


@dataclass
class MedReader:
    rmed_file: str | pathlib.Path
    f: h5py.File = None

    mesh: Mesh = None
    results: list[ElementFieldData | NodalFieldData] = None

    _dim: int = None
    is_eigen_analysis: bool = False
    #: ``{MED field name: "static" | "eigen" | "transient"}`` (:mod:`.analysis_kind`).
    field_kinds: dict = None

    def __post_init__(self):
        if isinstance(self.rmed_file, str):
            self.rmed_file = pathlib.Path(self.rmed_file)

    def load(self):
        self.f = h5py.File(self.rmed_file)
        self.mesh = self.get_mesh()
        self.results = self.get_results()
        self.f.close()

    def get_mesh(self) -> Mesh:
        from ada.fem.results.common import Mesh

        mesh = self._load_mesh()

        nodes = self.get_nodes(mesh)
        elements = self.get_elements(mesh)
        sets = self.get_sets(nodes, elements)

        return Mesh(elements=elements, nodes=nodes, sets=sets)

    def get_nodes(self, mesh) -> FemNodes:
        from ada.fem.results.common import FemNodes

        pts_dataset = mesh["NOE"]["COO"]
        n_points = pts_dataset.attrs["NBR"]
        coords = pts_dataset[()].reshape((n_points, self._dim), order="F")
        node_identifiers = np.array(range(1, len(coords) + 1))

        # TODO: Figure out where the actual point identifiers are stored in med files
        return FemNodes(coords=coords, identifiers=node_identifiers)

    def get_elements(self, mesh) -> list[ElementBlock]:
        from ada.fem.formats.code_aster.common import med_to_ada_type
        from ada.fem.results.common import ElementBlock, ElementInfo, FEATypes

        cell_types = []
        med_cells = mesh["MAI"]

        blocks = []
        for med_cell_type, med_cell_type_group in med_cells.items():
            if med_cell_type == "PO1":
                logger.warning("Point elements are still not supported")
                continue

            cell_type = med_to_ada_type(med_cell_type)
            cell_types.append(cell_type)

            nod = med_cell_type_group["NOD"]
            n_cells = nod.attrs["NBR"]
            node_refs = nod[()].reshape(n_cells, -1, order="F")

            if "NUM" in med_cell_type_group.keys():
                num = np.array(med_cell_type_group["NUM"])
            else:
                num = np.arange(0, len(node_refs))

            elem_info = ElementInfo(type=cell_type, source_software=FEATypes.CODE_ASTER, source_type=med_cell_type)
            elem_block = ElementBlock(elem_info=elem_info, node_refs=node_refs, identifiers=num)
            blocks.append(elem_block)

        return blocks

    def get_results(self) -> list[ElementFieldData | NodalFieldData]:
        from .analysis_kind import companion_commands, field_kind

        fields = self.f.get("CHA")
        results = []
        commands = companion_commands(self.rmed_file)
        self.field_kinds = {}

        for name, data in fields.items():
            nom = data.attrs.get("NOM")
            if nom is None:
                raise ValueError()

            components = nom.decode().split()
            time_step = sorted(data.keys())  # associated time-steps
            time_steps = []
            if len(time_step) == 1:  # single time-step
                names = [name]  # do not change field name
                res = data[time_step[0]].attrs.get("PDT")
                time_steps.append(res)
            else:  # many time-steps
                names = [None] * len(time_step)
                for i, key in enumerate(time_step):
                    t = data[key].attrs["PDT"]  # current time
                    time_steps.append(float(t))
                    names[i] = name + f"[{i:d}] - {t:g}"
            if len(set(time_steps)) < len(time_steps) or all(
                t is not None and abs(float(t) - NO_INSTANT) < 1e-9 for t in time_steps
            ):
                # MACRO_ELAS_MULT's load cases all carry PDT = 999.999 (NO_INSTANT) and are told apart by their order
                # number NDT, one per case in the order given -- also a step of one case, whose fields read back with
                # step 999.999 when this applied to two cases or more only.
                time_steps = [int(data[key].attrs["NDT"]) for key in time_step]

            pdts = [float(data[key].attrs["PDT"]) for key in time_step]
            kind = self.field_kinds[name] = field_kind(name, pdts, commands)
            # A mode's PDT is its frequency. Per field: a deck of a static and an eigen step prints both, and the
            # static fields are no modes.
            self.is_eigen_analysis = kind == "eigen"

            # MED field can contain multiple types of data
            for i, key in enumerate(time_step):
                med_data = data[key]  # at a particular time step
                step_name = names[i]
                ts = time_steps[i]
                step_index = i + 1
                for supp in med_data:
                    if supp == "NOE":  # continuous nodal (NOEU) data
                        result = self._load_nodal_field_data(step_index, step_name, med_data, ts, components)
                        results.append(result)
                    else:  # Gauss points (ELGA) or DG (ELNO) data
                        results += self._load_element_fields(
                            step_index, step_name, supp, med_data[supp], ts, components
                        )

        return results

    def _cell_type(self, support: str) -> str | None:
        """The MED cell type whose cells a field's ``support`` (``MAI.QU4``, ``NOE.TR3``, ``STR.SP_SHELLQU4``) is on.

        A structure element (a shell with its layers, a beam with its fibres) is described in the group ``STRUCT``,
        whose ``GEO`` is the code of its geometric type: the one the cells of that type carry in the mesh. None for
        a support the file doesn't describe."""
        name = support.split(".", 1)[-1]
        cells = self._load_mesh()["MAI"]
        if name in cells:
            return name
        structure = self.f.get(f"STRUCT/{name}")
        geometry = None if structure is None else structure.attrs.get("GEO")
        return next((t for t in cells if geometry is not None and cells[t].attrs.get("GEO") == geometry), None)

    def _cell_labels(self, med_cell_type: str) -> np.ndarray:
        """The ids of the cells of a MED cell type, numbered as :meth:`get_elements` does."""
        cells = self._load_mesh()["MAI"][med_cell_type]
        return cells["NUM"][()] if "NUM" in cells else np.arange(cells["NOD"].attrs["NBR"])

    def _elements_of(self, support: str, n_cells: int) -> tuple[object, np.ndarray | None, str | None]:
        """``(element type, element ids, None)`` of a field with values for ``n_cells`` cells of ``support``, or
        ``(None, None, why)`` when the file doesn't tell which elements they are."""
        from ada.fem.formats.code_aster.common import med_to_ada_type

        cell_type = self._cell_type(support)
        if cell_type is None:
            return None, None, f"the file doesn't say which cells its support {support!r} is on"
        labels = self._cell_labels(cell_type)
        if len(labels) != n_cells:
            return None, None, f"it has values for {n_cells} cells, and the mesh {len(labels)} of type {cell_type!r}"
        return med_to_ada_type(cell_type), labels, None

    def _load_element_fields(self, i, name, support, med_data, step, components) -> list[ElementFieldData]:
        """The field on one support: one for each family of points, nearly always a single one.

        A support has a group for each profile, the part of its cells that the values in it are of: shells and
        membranes of one cell shape are two profiles of it. Those with the same points are one field.

        The points keep the file's order, in which the layers of one integration point follow each other: with 3
        layers points 1, 2, 3 are the bottom, the middle and the top at the first one (measured on a bent plate)."""
        main_profile = med_data.attrs["PFL"].decode()
        families: dict[tuple, list[str]] = {}
        for profile in sorted(med_data, key=lambda p: p != main_profile):
            attrs = med_data[profile].attrs
            families.setdefault((attrs.get("GAU", b"").decode(), int(attrs["NGA"])), []).append(profile)
        structure = support.split(".", 1)[-1] if support.startswith("STR.") else None
        fields = []
        for (points, n_points), profiles in families.items():
            values, unknown = self._cell_values(med_data, profiles, n_points)
            point_set = structure
            if len(families) > 1:
                point_set = " ".join(x for x in (structure, points.strip() or f"{n_points} points") if x)
            fields.append(self._element_field(i, name, support, values, step, components, point_set, unknown))
        return fields

    def _cell_values(self, med_data, profiles: list[str], n_points: int) -> tuple[np.ndarray, str | None]:
        """The values of ``profiles`` as ``[cell, point, component]``, a row for every cell of the type and NaN for
        one that none of them has. With a profile that the file lacks, its values as they are stored, and why
        nobody can tell their cells."""
        from ada.fem.formats.code_aster.common import med_cell_values

        parts = []
        for profile in profiles:
            data = med_data[profile]
            n_cells = int(data.attrs["NBR"])
            cells = None
            if profile != "MED_NO_PROFILE_INTERNAL":
                # A field computed over some element groups only (CALC_CHAMP / IMPR_RESU with GROUP_MA, as for the
                # membranes, trusses and cables beside shells), or on elements of one kind.
                # PROFILS/<profile>/PFL holds the 1-based numbers of its cells among all of the geometric type, also
                # for a structure element, and CO one row per cell of it.
                listed = self.f.get(f"PROFILS/{profile}/PFL")
                if listed is None:
                    co = data["CO"][()]
                    n_components = int(med_data.parent.parent.attrs["NCO"])
                    values = med_cell_values(co, co.size // (n_components * n_points), n_points)
                    return values, f"the file lacks the profile {profile!r} that lists its cells"
                cells = listed[()].astype(int) - 1
            values = med_cell_values(data["CO"][()], n_cells if cells is None else len(cells), n_points)
            if cells is None and len(profiles) == 1:
                return values, None
            parts.append((np.arange(n_cells) if cells is None else cells, values, n_cells))
        n_total = max(max(n_cells, int(cells.max(initial=-1)) + 1) for cells, _, n_cells in parts)
        out = np.full((n_total, n_points, parts[0][1].shape[-1]), np.nan, dtype=float)
        for cells, values, _ in parts:
            out[cells] = values
        return out, None

    def _element_field(
        self, i, name, support, values, step, components, point_set, unknown: str | None
    ) -> ElementFieldData:
        from ada.fem.results.common import ElementFieldData

        elem_type = labels = None
        if unknown is None:
            elem_type, labels, unknown = self._elements_of(support, len(values))
        if unknown is not None:
            logger.warning(f"{self.rmed_file.name}: field {name!r} is read without element ids: {unknown}")
            point_set = point_set or support

        # Only 1 data point per cell, shape -> (n_cells, n_components)
        if values.shape[1] == 1:
            values = values[:, 0, :]
            if values.shape[-1] == 1:  # cut off for scalars
                values = values[:, 0]

        eig_freq = None
        if self.is_eigen_analysis:
            eig_freq = step
            step = i

        return ElementFieldData(
            name,
            step,
            components,
            values,
            eigen_freq=eig_freq,
            elem_type=elem_type,
            elem_labels=labels,
            point_set=point_set,
            elements_unknown=unknown,
        )

    def _load_nodal_field_data(self, i, name, med_data, step, components) -> NodalFieldData:
        from ada.fem.results.common import NodalFieldData, NodalFieldType

        profile = med_data["NOE"].attrs["PFL"]
        data_profile = med_data["NOE"][profile]
        n_points = data_profile.attrs["NBR"]
        if profile.decode() == "MED_NO_PROFILE_INTERNAL":  # default profile with everything
            values = data_profile["CO"][()].reshape(n_points, -1, order="F")
        else:
            # Partial profile: the field is defined on a subset of nodes (e.g. the
            # structural nodes only, excluding orphan mass-point nodes). The named
            # MED profile's PFL dataset holds the 1-based node ids of that subset;
            # the CO data array has one row per profile node (NOT per mesh node —
            # data_profile.attrs["NBR"] is the total mesh-node count here, so it
            # can't size the reshape). Scatter the subset values back to a full
            # per-node array (missing nodes -> NaN) so they align with the mesh
            # node identifiers prepended below.
            prof_nodes = self.f["PROFILS"][profile.decode()]["PFL"][()].astype(int)
            n_sub = len(prof_nodes)
            sub_values = data_profile["CO"][()].reshape(n_sub, -1, order="F")
            n_total = len(self.mesh.nodes.identifiers)
            values = np.full((n_total, sub_values.shape[1]), np.nan, dtype=float)
            values[prof_nodes - 1, :] = sub_values

        if values.shape[-1] == 1:  # cut off for scalars
            values = values[:, 0]

        node_ids = self.mesh.nodes.identifiers
        values = np.insert(values, 0, node_ids, axis=1)

        eig_freq = None
        if self.is_eigen_analysis:
            eig_freq = step
            step = i

        # Code_Aster writes REAC_NODA / FORC_NODA with the same DX..DRZ components as DEPL, so the
        # components alone would call a reaction a displacement -- and a bake would then warp the mesh
        # by newtons. The field name decides first, as the streaming MED reader already does.
        field_type = NodalFieldType.UNKNOWN
        if any(token in name.upper() for token in ("REAC", "FORC")):
            field_type = NodalFieldType.FORCE
        elif "DX" in components:
            field_type = NodalFieldType.DISP

        return NodalFieldData(
            name=name,
            step=step,
            components=components,
            values=values,
            eigen_freq=eig_freq,
            field_type=field_type,
        )

    def _load_mesh(self):
        mesh_ensemble = self.f["ENS_MAA"]
        meshes = mesh_ensemble.keys()
        if len(meshes) != 1:
            raise ValueError("Must only contain exactly 1 mesh, found {}.".format(len(meshes)))

        mesh_name = list(meshes)[0]
        mesh = mesh_ensemble[mesh_name]
        self._dim = mesh.attrs["ESP"]

        # Possible time-stepping
        if "NOE" not in mesh:
            # One needs NOE (node) and MAI (French maillage, meshing) data. If they
            # are not available in the mesh, check for time-steppings.
            time_step = mesh.keys()
            if len(time_step) != 1:
                raise ValueError(f"Must only contain exactly 1 time-step, found {len(time_step)}.")
            mesh = mesh[list(time_step)[0]]
        return mesh

    def get_sets(self, nodes: FemNodes, elements: list[ElementBlock]) -> dict[str, FemSet]:
        """
        Extract finite element sets (node sets and element sets) from MED file.

        Returns:
            list[FemSet]: List of FemSet objects containing both node sets and element sets
        """
        from ada.fem.sets import FemSet

        fem_sets = dict()

        # Get mesh reference
        mesh = self._load_mesh()
        mesh_name = list(self.f["ENS_MAA"].keys())[0]

        # Check if families (FAS) group exists
        if "FAS" not in self.f:
            logger.warning("No families (FAS) found in MED file - no sets available")
            return fem_sets

        families_group = self.f["FAS"]
        if mesh_name not in families_group:
            logger.warning(f"No families found for mesh '{mesh_name}'")
            return fem_sets

        mesh_families = families_group[mesh_name]

        # Extract node sets
        if "NOEUD" in mesh_families:  # NOEUD = nodes in French
            node_families = mesh_families["NOEUD"]
            node_family_map = self._get_node_family_mapping(mesh)

            for family_name in node_families.keys():
                if family_name == "FAMILLE_ZERO":  # Skip default family
                    continue

                family_group = node_families[family_name]
                if "NUM" in family_group.attrs:
                    family_num = family_group.attrs["NUM"]
                    # Find nodes belonging to this family
                    node_ids = self._get_entities_by_family(node_family_map, family_num)
                    if node_ids:
                        # Convert node IDs to Node objects (assuming they exist in self.mesh.nodes)
                        node_members = []
                        for node_id in node_ids:
                            # Find the node by ID - you may need to adjust this based on your Node class
                            node_obj = next((n for n in nodes.identifiers if n == node_id), None)
                            if node_obj is not None:
                                node_members.append(node_obj)

                        if node_members:
                            fem_set = FemSet(name=family_name, members=node_members, set_type="nset")
                            fem_sets[fem_set.name] = fem_set

        # Extract element sets
        if "MAILLE" in mesh_families:  # MAILLE = elements/cells in French
            element_families = mesh_families["MAILLE"]
            element_family_map = self._get_element_family_mapping(mesh)

            for family_name in element_families.keys():
                if family_name == "FAMILLE_ZERO":  # Skip default family
                    continue

                family_group = element_families[family_name]
                if "NUM" in family_group.attrs:
                    family_num = family_group.attrs["NUM"]
                    # Find elements belonging to this family
                    element_ids = self._get_entities_by_family(element_family_map, family_num)
                    if element_ids:
                        # Convert element IDs to Element objects (assuming they exist in self.mesh.elements)
                        element_members = []
                        for elem_id in element_ids:
                            # Find the element by ID - you may need to adjust this based on your Element class
                            elem_obj = next((e for block in elements for e in block.identifiers if e == elem_id), None)
                            if elem_obj is not None:
                                element_members.append(elem_obj)

                        if element_members:
                            fem_set = FemSet(name=family_name, members=element_members, set_type="elset")
                            fem_sets[fem_set.name] = fem_set

        return fem_sets

    def _get_node_family_mapping(self, mesh) -> dict:
        """Get mapping of node indices to family numbers."""
        family_mapping = {}

        if "NOE" in mesh and "FAM" in mesh["NOE"]:
            family_data = mesh["NOE"]["FAM"][()]
            for idx, family_num in enumerate(family_data):
                if family_num != 0:  # Skip default family
                    if family_num not in family_mapping:
                        family_mapping[family_num] = []
                    family_mapping[family_num].append(idx + 1)  # 1-based indexing

        return family_mapping

    def _get_element_family_mapping(self, mesh) -> dict:
        """Get mapping of element indices to family numbers."""
        family_mapping = {}

        if "MAI" in mesh:
            element_offset = 1  # Start element numbering from 1

            for med_cell_type, med_cell_type_group in mesh["MAI"].items():
                if "FAM" in med_cell_type_group:
                    family_data = med_cell_type_group["FAM"][()]
                    n_elements = med_cell_type_group["NOD"].attrs["NBR"]

                    for local_idx, family_num in enumerate(family_data):
                        if family_num != 0:  # Skip default family
                            global_idx = element_offset + local_idx
                            if family_num not in family_mapping:
                                family_mapping[family_num] = []
                            family_mapping[family_num].append(global_idx)

                    element_offset += n_elements

        return family_mapping

    def _get_entities_by_family(self, family_mapping: dict, family_num: int) -> list[int]:
        """Get list of entity IDs for a given family number."""
        return family_mapping.get(family_num, [])
