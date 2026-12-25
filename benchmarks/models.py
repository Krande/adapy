"""Made-up models of a stated size, built in code. Anything random has a fixed seed."""

import random

import ada

SECTIONS = ("IPE300", "HEB200", "TUB200x10", "BG400x200x12x12", "HP180x8")


def frame_members(n: int):
    """``3n/4`` beams (5 sections) on a 2 m grid and ``n/4`` square plates on its floors."""
    n_beams = n * 3 // 4
    side = max(2, int((n_beams / 3) ** (1 / 3)) + 1)
    beams = []
    for i in range(n_beams):
        cell, axis = divmod(i, 3)
        a = [2.0 * (cell % side), 2.0 * (cell // side % side), 2.0 * (cell // side // side)]
        b = list(a)
        b[axis] += 2.0
        beams.append(ada.Beam(f"bm{i}", a, b, SECTIONS[i % len(SECTIONS)]))
    plates = []
    for j in range(n - n_beams):
        origin = (2.0 * (j % side), 2.0 * (j // side % side), 2.0 * (j // side // side))
        plates.append(ada.Plate(f"pl{j}", [(0, 0), (2, 0), (2, 2), (0, 2)], 0.01, origin=origin))
    return beams, plates


def frame(n: int) -> ada.Assembly:
    part = ada.Part("P")
    beams, plates = frame_members(n)
    for bm in beams:
        part.add_beam(bm)
    for pl in plates:
        part.add_plate(pl)
    return ada.Assembly("A") / part


def stiffened_deck(k: int) -> ada.Assembly:
    """``k x k`` plates of 2 x 2 m in one plane, with ``2 k k`` beams along their edges."""
    part = ada.Part("P")
    for i in range(k):
        for j in range(k):
            part.add_plate(ada.Plate(f"pl{i}_{j}", [(0, 0), (2, 0), (2, 2), (0, 2)], 0.01, origin=(2 * i, 2 * j, 0)))
            part.add_beam(ada.Beam(f"b{i}_{j}", (2 * i, 2 * j, 0), (2 * i + 2, 2 * j, 0), "IPE300"))
            part.add_beam(ada.Beam(f"c{i}_{j}", (2 * i, 2 * j, 0), (2 * i, 2 * j + 2, 0), "HP180x8"))
    return ada.Assembly("A") / part


def meshed_deck(k: int, size: float = 0.2) -> ada.Assembly:
    a = stiffened_deck(k)
    a.parts["P"].fem = a.parts["P"].to_fem_obj(size)
    return a


def patchwork_mesh(k: int, seed: int = 1):
    """``3 k k`` unit panels in three planes, each with a random division of its own, so that nodes of one panel hang
    on the edges of the next."""
    from ada import Node
    from ada.api.containers import Nodes
    from ada.fem import Elem
    from ada.fem.containers import FemElements

    rnd = random.Random(seed)
    fem = ada.Part("P").fem
    nodes, quads = {}, []

    def node(axis, u, v):
        c = [u, v]
        c.insert(axis, 0.0)
        key = tuple(round(x, 6) for x in c)
        if key not in nodes:
            nodes[key] = Node(key, len(nodes) + 1)
        return nodes[key]

    for axis in range(3):
        for i in range(k):
            for j in range(k):
                m = rnd.choice([1, 2, 3, 4, 6])
                for u in range(m):
                    for v in range(m):
                        ring = ((u, v), (u + 1, v), (u + 1, v + 1), (u, v + 1))
                        quads.append([node(axis, i + a / m, j + b / m) for a, b in ring])
    fem.nodes = Nodes(list(nodes.values()), parent=fem)
    fem.elements = FemElements([Elem(i + 1, q, "QUAD") for i, q in enumerate(quads)], fem_obj=fem)
    return fem


def write_frd(path, n_nodes: int, n_blocks: int, seed: int = 0):
    """A CalculiX .frd: nodes, HEX8 elements and ``n_blocks`` nodal results (DISP, STRESS in turn). Returns the values."""
    import numpy as np

    g = np.random.default_rng(seed)
    written = []
    with open(path, "w") as o:
        o.write(f"    1C\n    1UVERSION          Version 2.23\n    2C{n_nodes:30d}{'':37s}1\n")
        for i in range(n_nodes):
            o.write(" -1%10d%12.5E%12.5E%12.5E\n" % (i + 1, i % 100, i // 100 % 100, i // 10000))
        o.write(f" -3\n    3C{n_nodes // 8:30d}{'':37s}1\n")
        for e in range(n_nodes // 8):
            o.write(
                " -1%10d    1    0    1\n -2" % (e + 1) + "".join("%10d" % (e * 8 + j + 1) for j in range(8)) + "\n"
            )
        o.write(" -3\n")
        for b in range(n_blocks):
            name, comps, k = (("DISP", "D1 D2 D3 ALL", 3), ("STRESS", "SXX SYY SZZ SXY SYZ SZX", 6))[b % 2]
            comps = comps.split()
            o.write(f"    1PSTEP{b + 1:26d}{1:12d}{b + 1:12d}\n")
            o.write(
                f"  100CL  101 1.000000000{n_nodes:12d}{'':21s}0{1:5d}{'':11s}1\n -4  {name:8s}{len(comps):5d}    1\n"
            )
            o.writelines(f" -5  {c:8s}    1    2    {j + 1}    0\n" for j, c in enumerate(comps))
            v = g.normal(size=(n_nodes, k)) * 10.0 ** g.integers(-6, 9, (n_nodes, 1))
            row = " -1%10d" + "%12.5E" * k + "\n"
            o.writelines(row % (i + 1, *v[i]) for i in range(n_nodes))
            o.write(" -3\n")
            written.append(v)
        o.write(" 9999\n")
    return written
