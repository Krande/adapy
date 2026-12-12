"""Exact B-reps for faceted solids (layered prisms whose curved bands were tessellated into
short planar facets).

All geometry queries and builders run through :class:`~ada.fem.hexpipe.geom.facade.Kernel`
(no gmsh or direct kernel imports).
"""

from __future__ import annotations

import math

import numpy as np

from ..geom.facade import Kernel

FACET_LO, FACET_HI = 0.3, 15.0
FACET_MIN = 4
FACET_CHAIN = 3
LEVEL_TOL = 2e-6
MAX_LEVELS = 12
CHORD_MOVE = 4.0


def _edge_key(bk, e) -> tuple:
    pts = sorted(tuple(round(float(v) * 1e6) for v in p) for p in bk.vertex_points(e))
    c = bk.center_of_mass(e)
    return tuple(pts) + tuple(round(float(v) * 1e5) for v in c)


def faceted(kernel: Kernel, shape_or_brep) -> dict:
    """Measure faceted chains on a solid (shape handle or BREP text) via ``CadBackend``."""
    bk = kernel.backend
    h = bk.deserialize_brep(shape_or_brep) if isinstance(shape_or_brep, str) else shape_or_brep
    fl = bk.faces(h)
    finfos = bk.face_infos(h)
    nrm: dict[int, np.ndarray] = {}
    types: dict[str, int] = {}
    for idx, (f, fi) in enumerate(zip(fl, finfos)):
        st = str(bk.face_surface_type(f))
        types[st] = types.get(st, 0) + 1
        if fi.kind == "plane" and fi.normal is not None:
            n = np.asarray(fi.normal, float)
            n = n / (np.linalg.norm(n) or 1.0)
            nrm[idx] = n
    # map each edge (by geometry key) to its adjacent planar faces
    edge_faces: dict[tuple, list[tuple[int, object]]] = {}
    for idx in nrm:
        for e in bk.edges(fl[idx]):
            k = _edge_key(bk, e)
            edge_faces.setdefault(k, []).append((idx, e))
    angs: list[float] = []
    lines: dict[tuple, float] = {}
    on_face: dict[int, set[tuple]] = {}
    for entries in edge_faces.values():
        fids = list(dict.fromkeys(i for i, _ in entries))
        if len(fids) != 2:
            continue
        u0, u1 = fids[0], fids[1]
        a = math.degrees(math.acos(min(1.0, abs(float(nrm[u0] @ nrm[u1])))))
        if FACET_LO < a < FACET_HI:
            angs.append(a)
            d = np.cross(nrm[u0], nrm[u1])
            d = d / (np.linalg.norm(d) or 1.0)
            k = int(np.argmax(np.abs(d)))
            d = d if d[k] > 0 else -d
            bb = np.asarray(bk.bbox(entries[0][1]), float)
            p = 0.5 * (bb[:3] + bb[3:])
            key = tuple(np.round(d, 3)) + tuple(np.round(p - float(p @ d) * d, 4))
            lines[key] = a
            on_face.setdefault(u0, set()).add(key)
            on_face.setdefault(u1, set()).add(key)
    par = {k: k for k in lines}

    def find(k):
        while par[k] != k:
            par[k] = par[par[k]]
            k = par[k]
        return k

    for ks in on_face.values():
        ks_s = sorted(ks)
        for k in ks_s[1:]:
            par[find(k)] = find(ks_s[0])
    comp: dict[tuple, list[float]] = {}
    for k in lines:
        comp.setdefault(find(k), []).append(lines[k])
    chain, chain_ang = 0, None
    for av in comp.values():
        av = sorted(av)
        i = 0
        while i < len(av):
            j = i
            while j + 1 < len(av) and av[j + 1] - av[j] <= max(0.15, 0.1 * av[j]):
                j += 1
            if j - i + 1 > chain:
                chain, chain_ang = j - i + 1, float(np.median(av[i : j + 1]))
            i = j + 1
    return {
        "faces": len(fl),
        "surfaces": types,
        "facet_edges": len(angs),
        "knuckle_lines": len(lines),
        "facet_chain": chain,
        "facet_angle_deg": round(chain_ang if chain >= FACET_CHAIN else float(np.median(angs)), 2) if angs else None,
        "faceted": chain >= FACET_CHAIN or (len(angs) >= FACET_MIN and any("spline" in t_.lower() for t_ in types)),
    }


def _levels(z: np.ndarray) -> list[float]:
    zs = np.sort(z)
    out = [[zs[0]]]
    for v in zs[1:]:
        if v - out[-1][-1] <= LEVEL_TOL:
            out[-1].append(v)
        else:
            out.append([v])
    return [float(np.mean(g)) for g in out]


def _axis(bk, h, V: np.ndarray):
    cands = []
    for f in bk.faces(h):
        p = bk.face_plane(f)
        if p:
            cands.append(np.asarray(p[1], float))
    uniq = []
    for n in cands:
        n = n / np.linalg.norm(n)
        if not any(abs(float(n @ u)) > 1 - 1e-9 for u in uniq):
            uniq.append(n)
    extra = [np.eye(3)[i] for i in range(3)] + list(np.linalg.svd(V - V.mean(0), full_matrices=False)[2])
    for i in range(min(len(uniq), 12)):
        for j in range(i + 1, min(len(uniq), 12)):
            c = np.cross(uniq[i], uniq[j])
            if np.linalg.norm(c) > 1e-3:
                extra.append(c / np.linalg.norm(c))
    best = None
    for n in uniq + extra:
        if best is not None and abs(float(n @ best[1])) > 1 - 1e-9:
            continue
        lv = _levels(V @ n)
        if 2 <= len(lv) <= MAX_LEVELS and (best is None or len(lv) < len(best[0])):
            best = (lv, n)
    return best


def _circle(P: np.ndarray):
    m = P.mean(0)
    Q = P - m
    A = np.c_[2 * Q, np.ones(len(Q))]
    sol = np.linalg.lstsq(A, (Q**2).sum(1), rcond=None)[0]
    c = sol[:2]
    r = math.sqrt(max(float(sol[2] + c @ c), 0.0))
    return c + m, r, float(np.abs(np.linalg.norm(P - (c + m), axis=1) - r).max())


def _line_dist(c: np.ndarray, a: np.ndarray, b: np.ndarray) -> float:
    d = b - a
    return abs(float(d[0] * (c - a)[1] - d[1] * (c - a)[0])) / float(np.linalg.norm(d))


def _circle3(a: np.ndarray, b: np.ndarray, c: np.ndarray):
    A = 2.0 * np.array([b - a, c - a])
    o = np.linalg.solve(A, np.array([float(b @ b - a @ a), float(c @ c - a @ a)]))
    return o, float(np.linalg.norm(a - o))


def _line_circle(a: np.ndarray, b: np.ndarray, c: np.ndarray, r: float):
    d = (b - a) / np.linalg.norm(b - a)
    t = float((c - a) @ d)
    h2 = r * r - float((a + t * d - c) @ (a + t * d - c))
    if h2 < 0:
        return []
    return [a + (t + sg * math.sqrt(h2)) * d for sg in (1.0, -1.0)]


def _circle_circle(c1, c2):
    (a, ra), (b, rb) = c1, c2
    d = float(np.linalg.norm(b - a))
    if d < 1e-12 or d > ra + rb or d < abs(ra - rb):
        return []
    x = (d * d + ra * ra - rb * rb) / (2 * d)
    h = math.sqrt(max(ra * ra - x * x, 0.0))
    u = (b - a) / d
    return [a + x * u + sg * h * np.array([-u[1], u[0]]) for sg in (1.0, -1.0)]


def _turn(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> float:
    u, v = b - a, c - b
    return math.degrees(math.atan2(float(u[0] * v[1] - u[1] * v[0]), float(u @ v)))


class _Fit:
    def __init__(self, tol: float, min_pts: int):
        self.tol, self.min_pts = tol, min_pts
        self.circles: list[tuple[np.ndarray, float]] = []
        self.apo: list[float] = []
        self.trim = 0.0
        self.dev = 0.0
        self.sag = 0.0
        self.arcs = 0

    def circle(self, P: np.ndarray):
        c, r, res = _circle(P)
        for c0, r0 in self.circles:
            if np.linalg.norm(c - c0) < 1e-5 and abs(r - r0) < 1e-5:
                return c0, r0, float(np.abs(np.linalg.norm(P - c0, axis=1) - r0).max())
        return c, r, res

    def run(self, P: np.ndarray):
        out, i, m = [], 0, len(P) - 1
        while i < m:
            j, got = i + 2, None
            while j <= m:
                t = [_turn(P[k - 1], P[k], P[k + 1]) for k in range(i + 1, j)]
                if not all(FACET_LO * 0.5 < abs(x) < FACET_HI for x in t) or (max(t) > 0) != (min(t) > 0):
                    break
                c, r, res = self.circle(P[i : j + 1])
                if res > self.tol:
                    break
                if j - i + 1 < self.min_pts and not any(c is c0 for c0, _ in self.circles):
                    j += 1
                    continue
                got = (j, c, r, res)
                j += 1
            if got is None:
                out.append(("L", P[i], P[i + 1]))
                i += 1
                continue
            j, c, r, res = got
            if not any(np.linalg.norm(c - c0) < 1e-9 and abs(r - r0) < 1e-9 for c0, r0 in self.circles):
                self.circles.append((c, r))
                self.apo.append(float(np.median([_line_dist(c, P[k], P[k + 1]) for k in range(i, j)])))
            pm = P[(i + j) // 2] if (j - i) % 2 == 0 else 0.5 * (P[(i + j) // 2] + P[(i + j) // 2 + 1])
            mid = c + r * (pm - c) / np.linalg.norm(pm - c)
            out.append(("A", P[i], mid, P[j]))
            self.dev = max(self.dev, res)
            self.sag = max(
                self.sag,
                max(
                    r - math.sqrt(max(r * r - 0.25 * float((P[k + 1] - P[k]) @ (P[k + 1] - P[k])), 0.0))
                    for k in range(i, j)
                ),
            )
            self.arcs += 1
            i = j
        return out

    def loop(self, items):
        n = len(items)
        if n < 3 or all(it[0] != "L" for it in items):
            return items
        start = 0
        for k in range(n):
            a, b = items[k - 1], items[k]
            if a[0] != "L" or b[0] != "L" or abs(_turn(a[1], a[-1], b[-1])) >= FACET_HI:
                start = k
                break
        items = items[start:] + items[:start]
        out, k = [], 0
        while k < n:
            if items[k][0] != "L":
                out.append(items[k])
                k += 1
                continue
            e = k
            while e < n and items[e][0] == "L":
                e += 1
            out += self.run(np.array([items[k][1]] + [it[-1] for it in items[k:e]]))
            k = e
        return self.chords(out)

    def chords(self, items):
        n = len(items)

        def on(it):
            if it[0] != "L" or np.linalg.norm(it[2] - it[1]) < 1e-7:
                return None
            for q, (c, r) in enumerate(self.circles):
                sg = r - self.apo[q]
                if (
                    abs(_line_dist(c, it[1], it[2]) - self.apo[q]) < self.tol
                    and all(-self.tol < r - np.linalg.norm(p - c) < sg + self.tol for p in it[1:])
                    and np.linalg.norm(it[2] - it[1]) < 2 * math.sqrt(max(r * r - self.apo[q] ** 2, 0.0)) + self.tol
                ):
                    return q
            return None

        tag = [on(it) for it in items]
        if n < 3 or all(q is None for q in tag):
            return items
        items = [tuple(it) for it in items]
        out, k = [], 0
        while k < n:
            q = tag[k]
            if q is None:
                out.append(k)
                k += 1
                continue
            e = k
            while e + 1 < n and tag[e + 1] == q:
                e += 1
            c, r = self.circles[q]
            lim = max(CHORD_MOVE * (r - self.apo[q]), self.tol)
            ends, nb, ok = [], [], True
            for p, j, side in ((items[k][1], (k - 1) % n, -1), (items[e][-1], (e + 1) % n, 1)):
                if abs(np.linalg.norm(p - c) - r) < self.tol:
                    ends.append(p)
                    nb.append(None)
                    continue
                o = items[j]
                if tag[j] is not None:
                    ok = False
                    break
                if o[0] == "L":
                    far = o[1] if side < 0 else o[-1]
                    X = _line_circle(far, p, c, r)
                else:
                    X = _circle_circle(_circle3(o[1], o[2], o[3]), (c, r))
                X = sorted(X, key=lambda x: np.linalg.norm(x - p))
                if not X or np.linalg.norm(X[0] - p) > lim:
                    ok = False
                    break
                ends.append(X[0])
                nb.append((j, side))
            if not ok or np.linalg.norm(ends[1] - ends[0]) < 1e-7:
                out += list(range(k, e + 1))
                k = e + 1
                continue
            for p0, p1, m in zip((items[k][1], items[e][-1]), ends, nb):
                if m is not None:
                    j, side = m
                    o = items[j]
                    items[j] = o[:-1] + (p1,) if side < 0 else (o[0], p1) + o[2:]
                    self.trim = max(self.trim, float(np.linalg.norm(p1 - p0)))
            pts = [items[k][1]] + [items[x][-1] for x in range(k, e + 1)]
            pm = pts[len(pts) // 2] if len(pts) % 2 else 0.5 * (pts[len(pts) // 2 - 1] + pts[len(pts) // 2])
            if len(pts) == 2:
                pm = 0.5 * (ends[0] + ends[1])
            items[k] = ("A", ends[0], c + r * (pm - c) / np.linalg.norm(pm - c), ends[1])
            self.arcs += 1
            self.sag = max(self.sag, r - self.apo[q])
            out.append(k)
            k = e + 1
        return [items[x] for x in out]


def _section_loops(kernel: Kernel, face, ex: np.ndarray, ey: np.ndarray, n: np.ndarray):
    """Boundary loops of a section face as ordered 2D items (outer loop first), via ``CadBackend``."""
    bk = kernel.backend
    loops = []
    for w in bk.wires(face):
        items = []
        edges = bk.edges(w)
        einfos = bk.edge_infos(w)
        for e, ei in zip(edges, einfos):
            X = kernel.edge_points(e, 5, axis=n)
            p = np.c_[X @ ex, X @ ey]
            chord = float(np.linalg.norm(p[-1] - p[0]))
            if chord < 1e-9:
                items += [("A", p[0], p[1], p[2]), ("A", p[2], p[3], p[4])]
            elif (
                ei.kind == "line"
                or abs(float((p[2] - p[0])[0] * (p[-1] - p[0])[1] - (p[2] - p[0])[1] * (p[-1] - p[0])[0])) / chord
                < 1e-9
            ):
                items.append(("L", p[0], p[-1]))
            elif ei.kind == "circle":
                items.append(("A", p[0], p[2], p[-1]))
            else:
                raise ValueError(f"section edge of kind {ei.kind}")
        if not items:
            continue
        chain = [items.pop(0)]
        while items:
            end = chain[-1][-1]
            for q, it in enumerate(items):
                if np.linalg.norm(it[1] - end) < 1e-6:
                    chain.append(items.pop(q))
                    break
                if np.linalg.norm(it[-1] - end) < 1e-6:
                    it = items.pop(q)
                    chain.append((it[0],) + tuple(reversed(it[1:])))
                    break
            else:
                raise ValueError("section loop does not close")
        loops.append(chain)

    def area(ch):
        P = np.array([it[1] for it in ch])
        return abs(0.5 * float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])))

    loops.sort(key=area, reverse=True)
    return loops


def _loop_to_3d(items, origin: np.ndarray, ex: np.ndarray, ey: np.ndarray) -> list:
    def pt(q):
        v = origin + float(q[0]) * ex + float(q[1]) * ey
        return (float(v[0]), float(v[1]), float(v[2]))

    out = []
    for it in items:
        if it[0] == "L":
            out.append((pt(it[1]), pt(it[2])))
        else:
            out.append((pt(it[1]), pt(it[2]), pt(it[3])))
    return out


def fit_exact(
    kernel: Kernel, brep: str, name: str = "", tol: float = 1e-5, min_pts: int = 4, vol_rtol: float = 5e-3
) -> tuple[str | None, dict]:
    """Replace circular facet chains on a layered prism with exact circular arcs."""
    bk = kernel.backend
    rec: dict = {
        "kind": "arc_reconstructed",
        "bodies": [name.split("_")[-1]] if name else [],
        "max_move": 0.0,
        "volume_delta": 0.0,
    }

    def fail(why: str):
        rec.update(status="failed", why=why)
        return None, rec

    try:
        h = bk.deserialize_brep(brep)
        V = np.asarray(bk.vertex_points(h), float).reshape(-1, 3)
        v0, f0 = float(bk.volume(h)), len(bk.faces(h))
        rec["locator"] = [float(x) for x in bk.center_of_mass(h)]
        ax = _axis(bk, h, V)
        if ax is None:
            return fail(f"not a layered prism: no direction with at most {MAX_LEVELS} vertex levels")
        lv, n = ax
        ex = np.cross(n, [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0])
        ex /= np.linalg.norm(ex)
        ey = np.cross(n, ex)
        fit = _Fit(tol, min_pts)
        raw = [
            (
                z0,
                z1,
                [
                    _section_loops(kernel, sf, ex, ey, n)
                    for sf in bk.plane_section(h, (n * 0.5 * (z0 + z1)).tolist(), n.tolist()).faces
                ],
            )
            for z0, z1 in zip(lv[:-1], lv[1:])
        ]
        for _, _, secs in raw:
            for loops in secs:
                for lp in loops:
                    fit.loop(lp)
        fit.dev = fit.sag = fit.trim = 0.0
        fit.arcs = 0
        parts = []
        for z0, z1, secs in raw:
            for loops in secs:
                if not loops:
                    continue
                loops_f = [fit.loop(lp) for lp in loops]
                origin = n * z0
                loops3d = [_loop_to_3d(lp, origin, ex, ey) for lp in loops_f]
                face = bk.face_from_loops(loops3d)
                p_ = bk.extrude(face, (n * float(z1 - z0)).tolist())
                if float(bk.volume(p_)) < 1e-6 * v0:
                    rec["slivers_dropped"] = rec.get("slivers_dropped", 0) + 1
                    continue
                parts.append(p_)
        if not fit.arcs or not parts:
            return fail("no facet chain lies on a circle (nothing to fit)")
        out = parts[0]
        todo = parts[1:]
        while todo:
            for q, p in enumerate(todo):
                u = bk.fuse_unify(out, p)
                if u is not None and len(bk.solids(u)) == 1:
                    out = u
                    todo.pop(q)
                    break
            else:
                return fail(f"the bands do not fuse into one solid ({len(todo)} of {len(parts)} pieces left)")
        sol = bk.solids(out)
        v1 = float(bk.volume(out))
        rec.update(
            max_move=float(fit.dev),
            max_sagitta=float(fit.sag),
            volume_delta=float(v1 - v0),
            arcs=fit.arcs,
            radii=sorted({round(float(r), 5) for _, r in fit.circles}),
            faces=[f0, len(bk.faces(out))],
            max_vertex_trim=float(fit.trim),
            axis=[round(float(x), 6) for x in n],
            levels=len(lv),
            max_tolerance=float(bk.max_tolerance(out)),
        )
        if len(sol) != 1 or not bk.is_valid(out) or not bk.shell_closed(sol[0]):
            return fail(f"fitted body is not one valid closed solid (solids {len(sol)}, valid {bk.is_valid(out)})")
        if abs(v1 - v0) > vol_rtol * v0:
            return fail(f"volume differs by {(v1 - v0) / v0 * 100:+.3f} % (limit {vol_rtol * 100:g} %)")
        rec["why"] = (
            f"{fit.arcs} facet chains -> circular arcs (radii {rec['radii']} m), faces {f0} -> {rec['faces'][1]}, "
            f"facet vertices {fit.dev * 1e6:.2f} um off the arcs, chord sagitta {fit.sag * 1e3:.3f} mm, "
            f"dV {(v1 - v0) / v0 * 100:+.4f} %"
        )
        return bk.serialize(sol[0]), rec
    except Exception as exc:  # noqa: BLE001 - never fails the caller
        return fail(f"{type(exc).__name__}: {exc}"[:160])
