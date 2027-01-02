"""Usfos ``MISOIEP`` material density formatting preserves tiny densities in scientific notation."""

import pytest

import ada
from ada.fem import Elem, FemSection, FemSet
from ada.fem.formats.usfos.write.writer import materials_str
from ada.materials.metals import CarbonSteel


def _part_with_density(rho: float) -> ada.Part:
    part = ada.Part("p")
    n1 = part.fem.nodes.add(ada.Node((0, 0, 0), 1))
    n2 = part.fem.nodes.add(ada.Node((1, 0, 0), 2))
    elem = part.fem.add_elem(Elem(1, [n1, n2], "LINE"))
    elset = part.fem.add_set(FemSet("e1", [elem], "elset"))
    sec = part.add_section(ada.Section("s", "IPE", h=0.2, w_top=0.1, w_btn=0.1, t_w=0.005, t_ftop=0.008, t_fbtn=0.008))
    mat = part.add_material(ada.Material("S355", mat_model=CarbonSteel("S355", rho=rho)))
    part.fem.add_section(FemSection("fs1", "line", elset, mat, sec, local_z=(0, 0, 1)))
    return part


@pytest.mark.parametrize("rho", [7850.0, 7.85e-6, 7.85e-9])
def test_usfos_misoiep_preserves_density_precision(rho: float):
    part = _part_with_density(rho)
    out = materials_str(part)
    misoiep_lines = [line for line in out.splitlines() if line.strip().startswith("MISOIEP")]
    assert len(misoiep_lines) == 1
    fields = misoiep_lines[0].split()
    # MISOIEP, MatID, E-mod, Poiss, Yield, Density, ThermX
    assert len(fields) == 7
    assert float(fields[5]) == pytest.approx(rho, rel=1e-6)
    assert float(fields[5]) > 0.0
