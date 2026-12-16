"""Spec-level reconstruction snaps and clean-up: orientation snaps, parallel plane snaps,
perpendicular tee projections, vertex snaps, and outline clean-up.

All geometric queries (rotation contact checks) run through
:class:`~ada.fem.hexpipe.geom.facade.Kernel`. No global mutable state: every pass operates on a
:class:`ReconstructState`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np
from shapely.geometry import LineString, Point, Polygon

from ada.geom.booleans import BoolOpEnum

from ..config import HexPipeConfig, ReconstructConfig
from ..geom.facade import Kernel
from ..models import PlateSpec, SolidSpec
from .build import DefeatureOptions, OutlineOptions, build_bodies

EXACT = 1e-9


def short_name(name: str) -> str:
    return name.split("_")[-1]


class PlateFrame:
    """Local 2D/3D frame of a :class:`WorkPlate` or :class:`PlateSpec`."""

    def __init__(self, p: WorkPlate | PlateSpec):
        self.o = np.asarray(p.origin, float)
        self.x = np.asarray(p.xdir, float)
        n = np.asarray(p.normal, float)
        self.n = n / np.linalg.norm(n)
        self.y = np.cross(self.n, self.x)
        self.z0 = float(p.z_offset)
        self.t = float(p.thickness)

    def w(self, u: float, v: float, z: float = 0.0) -> np.ndarray:
        return self.o + float(u) * self.x + float(v) * self.y + (float(z) + self.z0) * self.n

    def uv(self, X) -> np.ndarray:
        d = np.asarray(X, float) - self.o
        return np.array([float(d @ self.x), float(d @ self.y)])

    def planes(self) -> list[tuple[np.ndarray, float]]:
        """The two main face planes as ``(n, d)`` with ``n.X = d``."""
        d0 = float(self.n @ self.o) + self.z0
        return [(self.n, d0), (self.n, d0 + self.t)]


@dataclass
class WorkPlate:
    """Mutable working copy of a :class:`PlateSpec` during spec-level reconstruction."""

    name: str
    origin: tuple[float, float, float]
    xdir: tuple[float, float, float]
    normal: tuple[float, float, float]
    thickness: float
    corners: list[tuple[float, ...]]
    holes: list[list[tuple[float, ...]]] = field(default_factory=list)
    z_offset: float = 0.0
    cutters: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_spec(cls, p: PlateSpec) -> WorkPlate:
        return cls(
            name=p.name,
            origin=tuple(float(v) for v in p.origin),
            xdir=tuple(float(v) for v in p.xdir),
            normal=tuple(float(v) for v in p.normal),
            thickness=float(p.thickness),
            corners=[tuple(float(x) for x in c) for c in p.corners],
            holes=[[tuple(float(x) for x in c) for c in h] for h in p.holes],
            z_offset=float(p.z_offset),
            cutters=list(p.cutters),
            metadata=dict(p.metadata),
        )

    def to_spec(self) -> PlateSpec:
        return PlateSpec(
            name=self.name,
            origin=self.origin,
            xdir=self.xdir,
            normal=self.normal,
            thickness=self.thickness,
            corners=tuple(self.corners),
            holes=tuple(tuple(h) for h in self.holes),
            z_offset=self.z_offset,
            cutters=tuple(self.cutters),
            metadata=dict(self.metadata),
        )


@dataclass
class ReconstructState:
    """Per-call state shared across the reconstruction stages (no module globals)."""

    P: dict[str, WorkPlate]
    P0: dict[str, WorkPlate]
    F: dict[str, PlateFrame]
    names: list[str]
    vol0: dict[str, float]
    adj: list[dict] = field(default_factory=list)
    vetoes: list[tuple[str, ...]] = field(default_factory=list)
    snap_vetoed: list[np.ndarray] = field(default_factory=list)
    aligned: dict[tuple[str, int, int], tuple[np.ndarray, np.ndarray, str]] = field(default_factory=dict)
    zshift: set[str] = field(default_factory=set)
    keep_pts: set[tuple[float, float]] = field(default_factory=set)
    forced_overlaps: set[tuple[str, str]] = field(default_factory=set)
    kink_trims: list[tuple[str, list[float], float, str]] = field(default_factory=list)
    journal_ops: list[dict] = field(default_factory=list)
    journal_done: dict[Any, Any] = field(default_factory=dict)
    journal_body: list[dict] = field(default_factory=list)
    journal_recs: list[dict] = field(default_factory=list)
    journal_planes: list[dict] = field(default_factory=list)
    journal_seconds: float = 0.0

    def is_vetoed(self, kind: str, *bodies: str) -> bool:
        bs = [short_name(b) for b in bodies]
        return any(v[0] == kind and v[1] == bs[0] and (len(v) < 3 or v[2] in bs[1:]) for v in self.vetoes)

    def record_veto(self, kind: str, bodies: Sequence[str], why: str, locator=None) -> None:
        self.adj.append(
            {
                "kind": kind,
                "status": "vetoed",
                "bodies": [short_name(b) for b in bodies],
                "max_move": 0.0,
                "volume_delta": 0.0,
                "locator": locator,
                "why": "vetoed by the user (not applied): " + why,
            }
        )


def footprint(p: WorkPlate | PlateSpec, pad: float = 0.0):
    poly = Polygon([(c[0], c[1]) for c in p.corners])
    if not poly.is_valid:
        poly = poly.buffer(0)
    return poly.buffer(pad) if pad else poly


def keypoints(p: WorkPlate | PlateSpec) -> list[np.ndarray]:
    """Key points of a plate outline (2D): sharp corners and fillet tangent points."""
    cs = p.corners
    out = []
    for i, c in enumerate(cs):
        q = np.array(c[:2], float)
        r = c[2] if len(c) > 2 else 0.0
        if not r:
            out.append(q)
        elif r > 0:
            a = np.array(cs[i - 1][:2], float) - q
            b = np.array(cs[(i + 1) % len(cs)][:2], float) - q
            la, lb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
            if la > 1e-9 and lb > 1e-9:
                ang = float(np.arccos(np.clip(float(a @ b) / (la * lb), -1.0, 1.0)))
                L = r / float(np.tan(ang / 2.0)) if ang > 1e-6 else 0.0
                if 0 < L <= min(la, lb) + 1e-9:
                    out += [q + L * a / la, q + L * b / lb]
    return out


def outline_segments(p: WorkPlate | PlateSpec):
    """Straight outline edges as 3D segments on both faces and the mid-plane: ``(i, j, z, X0, X1)``."""
    f, cs = PlateFrame(p), p.corners
    out = []
    for i in range(len(cs)):
        j = (i + 1) % len(cs)
        for z in (0.0, f.t / 2.0, f.t):
            out.append((i, j, z, f.w(cs[i][0], cs[i][1], z), f.w(cs[j][0], cs[j][1], z)))
    return out


def default_defeature_options(rc: ReconstructConfig) -> DefeatureOptions:
    return DefeatureOptions(
        thickness_min=0.0,
        volume_min=1e-7,
        cutter_extent_min=0.0,
        sliver_face=rc.sliver_face,
        outline=OutlineOptions(
            fillet_min=0.0,
            edge_min=0.02,
            hole_min=0.0,
            negative_radius="center",
            contact_tol=rc.contact,
            gap_min=0.005,
        ),
    )


def _rot_contacts(
    a: str,
    state: ReconstructState,
    kernel: Kernel,
    rc: ReconstructConfig,
    solids: Sequence[SolidSpec],
    cache: dict[str, np.ndarray | None],
    *,
    tiny_rot: bool = False,
):
    bk = kernel.backend
    P, F = state.P, state.F
    fa = F[a]
    reach = max(rc.tol, rc.overlap)

    def spec_box(n: str) -> np.ndarray:
        pts = np.array([F[n].w(c[0], c[1], z) for c in P[n].corners for z in (0.0, F[n].t)])
        return np.concatenate([pts.min(0), pts.max(0)])

    ba = spec_box(a)

    def near(bb: np.ndarray) -> bool:
        return not (np.any(bb[:3] > ba[3:] + reach) or np.any(ba[:3] > bb[3:] + reach))

    so = []
    for s in solids or ():
        if s.name not in cache:
            try:
                cache[s.name] = np.asarray(bk.bbox(bk.deserialize_brep(s.brep)), float)
            except Exception:  # noqa: BLE001
                cache[s.name] = None
        if cache[s.name] is not None and near(cache[s.name]):
            so.append(s)
    try:
        plate_specs = [P[a].to_spec()] + [P[n].to_spec() for n in P if n != a and near(spec_box(n))]
        built = build_bodies(kernel, plate_specs, list(so), default_defeature_options(rc))
        H = {b.name: bk.deserialize_brep(b.shape_brep) for b in built.bodies if b.shape_brep}
    except Exception:  # noqa: BLE001
        return []
    ha = H.get(a)
    if ha is None:
        return []
    va = np.asarray(bk.vertex_points(ha), float).reshape(-1, 3)

    def probe(p: np.ndarray):
        m = np.eye(4)
        m[:3, 3] = np.asarray(p, float)
        return bk.transform(bk.make_box(1e-6, 1e-6, 1e-6), m)

    out = []
    for n, hn in H.items():
        if n == a or float(bk.distance(ha, hn)) > rc.tol:
            continue
        fn = F.get(n)
        tee_ok = fn is not None and abs(float(fa.n @ fn.n)) <= rc.perp
        soft_contact = False
        if tiny_rot:
            if fn is None:
                # Solid end face aligned downstream by align_end_faces_to_neighbors
                soft_contact = True
            else:
                try:
                    # Penetrating design overlap resolved downstream by overlap_cut
                    soft_contact = float(bk.volume(bk.boolean(BoolOpEnum.INTERSECTION, ha, hn))) > 1e-6
                except Exception:  # noqa: BLE001
                    soft_contact = False
        for f in bk.faces(hn):
            if float(bk.distance(f, ha)) > rc.tol:
                continue
            pl = bk.face_plane(f)
            fv = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
            nf = of = None
            if pl is not None:
                of = np.asarray(pl[0], float)
                nf = np.asarray(pl[1], float)
                nf = nf / (np.linalg.norm(nf) or 1.0)
            repair = False
            if tee_ok and nf is not None and fn is not None:
                c_ = abs(float(nf @ fn.n))
                if c_ > 1 - 1e-9:
                    repair = min(abs(float(nq @ of - dq)) for nq, dq in fn.planes()) < 1e-6
                elif c_ < 1e-6 and len(fv):
                    ext = footprint(P[n]).boundary
                    repair = all(ext.distance(Point(*fn.uv(v))) < 1e-5 for v in fv)
            pts = [
                p
                for p in va
                if (nf is None or abs(float(nf @ (p - of))) <= reach) and float(bk.distance(probe(p), f)) <= reach
            ]
            pts += [v for v in fv if float(bk.distance(probe(v), ha)) <= reach]
            allow_tol = rc.tol / 2.0 if repair else (max(rc.rot_open, 0.25 * rc.tol) if soft_contact else rc.rot_open)
            out += [(p, nf, allow_tol, short_name(n)) for p in pts]
    return out


def _rot_pivot(cons, piv0: np.ndarray, k: np.ndarray, ang: float, fa: PlateFrame, rot_open: float):
    X = np.array([c[0] for c in cons], float)
    iso = np.array([c[1] is None for c in cons])
    N = np.array([np.zeros(3) if c[1] is None else c[1] for c in cons], float)
    al = np.array([c[2] for c in cons], float)
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    D = np.sin(ang) * K + (1 - np.cos(ang)) * K @ K

    def moves(piv):
        d = (X - piv) @ D.T
        return np.where(iso, np.linalg.norm(d, axis=1), np.abs(np.einsum("ij,ij->i", d, N)))

    def summary(piv):
        m = moves(piv)
        by: dict[str, list] = {}
        for (_, _, al_, b), m_ in zip(cons, m):
            d = by.setdefault(b, [0, 0.0, False])
            d[0] += 1
            d[1] = max(d[1], float(m_))
            d[2] = d[2] or al_ == rot_open
        return piv, float(np.max(m / al)), by

    if float(np.max(moves(piv0) / al)) <= 1.0:
        return summary(piv0)
    e = np.cross(k, fa.n)
    e /= np.linalg.norm(e)
    s_ = (X - piv0) @ e
    lo, hi = float(s_.min()), float(s_.max())

    def tern(fn, lo_, hi_):
        for _ in range(60):
            m1, m2 = lo_ + (hi_ - lo_) / 3.0, hi_ - (hi_ - lo_) / 3.0
            if fn(m1) < fn(m2):
                hi_ = m2
            else:
                lo_ = m1
        return (lo_ + hi_) / 2.0

    def at(s, h):
        return piv0 + s * e + h * fa.n

    def best_h(s):
        return tern(lambda h: float(np.max(moves(at(s, h)) / al)), -fa.t, fa.t)

    s = tern(lambda s__: float(np.max(moves(at(s__, best_h(s__))) / al)), lo, hi)
    return summary(at(s, best_h(s)))


def orientation_snaps(
    state: ReconstructState,
    kernel: Kernel | None,
    cfg: HexPipeConfig,
    solids: Sequence[SolidSpec] = (),
) -> None:
    """Rotate nearly perpendicular plates (``1e-9 < |nA.nB| <= perp``) to exactly perpendicular."""
    rc = cfg.reconstruct
    P, F, names, vol0 = state.P, state.F, state.names, state.vol0
    frozen: set[str] = set()
    moved_rot: set[str] = set()
    rot_cache: dict[str, np.ndarray | None] = {}

    for a in sorted(names, key=lambda n: vol0[n]):
        if a in frozen:
            continue
        fa = F[a]

        def touch(p: str, q: str):
            fp_, fq_ = F[p], F[q]
            fpq = footprint(P[q], rc.tol)
            out_ = []
            for cc in P[p].corners:
                X = fp_.w(cc[0], cc[1], fp_.t / 2.0)
                if min(abs(float(nq @ X - dq)) for nq, dq in fq_.planes()) <= max(rc.tol, rc.overlap) and fpq.contains(
                    Point(*fq_.uv(X))
                ):
                    out_.append(X)
            return out_

        hits_ = []
        for b in names:
            if b == a or b in moved_rot:
                continue
            if not (1e-9 < abs(float(fa.n @ F[b].n)) <= rc.perp):
                continue
            pts = touch(a, b) + (touch(b, a) if rc.rot_mode != "multi" else [])
            if not pts and rc.rot_mode == "multi":
                pts = touch(b, a)
            if pts:
                hits_.append((b, pts))
        if not hits_:
            continue
        if rc.rot_mode == "multi":
            N = np.array([F[h[0]].n for h in hits_])
            n1 = fa.n - N.T @ np.linalg.solve(N @ N.T, N @ fa.n)
            pts = [p for _, ps in hits_ for p in ps]
            nb = N[0]
            b_label = ",".join(short_name(h[0]) for h in hits_)
        else:
            b_name, pts = max(hits_, key=lambda h: len(h[1]))
            nb = F[b_name].n
            n1 = fa.n - float(fa.n @ nb) * nb
            hits_ = [(b_name, pts)]
            b_label = short_name(b_name)
        n1 /= np.linalg.norm(n1)
        ax = np.cross(fa.n, n1)
        s_ = float(np.linalg.norm(ax))
        if s_ < 1e-12:
            continue
        ang = float(np.arcsin(min(s_, 1.0)))
        k_ = ax / s_
        K = np.array([[0, -k_[2], k_[1]], [k_[2], 0, -k_[0]], [-k_[1], k_[0], 0]])
        R = np.eye(3) + np.sin(ang) * K + (1 - np.cos(ang)) * K @ K
        piv = np.mean(pts, axis=0)
        kept_: Any = {}
        rule_ = "centroid of the partner contact vertices"
        cons_ = (
            _rot_contacts(a, state, kernel, rc, solids, rot_cache, tiny_rot=(np.degrees(ang) <= 0.25))
            if kernel is not None and rc.rot_open >= 0 and ang > 1e-12
            else []
        )
        if cons_:
            piv1, score_, kept_raw = _rot_pivot(cons_, piv, k_, ang, fa, rc.rot_open)
            kept_ = [{"body": b_, "points": v_[0], "move": v_[1], "held": v_[2]} for b_, v_ in sorted(kept_raw.items())]
            if score_ > 1.0:
                worst_ = max(
                    (x_ for x_ in kept_ if x_["held"]),
                    key=lambda x_: x_["move"],
                    default=max(kept_, key=lambda x_: x_["move"]),
                )
                state.adj.append(
                    {
                        "kind": "orientation_snap",
                        "status": "skipped",
                        "bodies": [short_name(a), b_label],
                        "max_move": 0.0,
                        "locator": piv1.tolist(),
                        "pivot": piv1.tolist(),
                        "axis": k_.tolist(),
                        "contacts_kept": kept_,
                        "volume_delta": 0.0,
                        "why": (
                            f"not rotated ({np.degrees(ang):.4f} deg to exactly perpendicular to {b_label}): "
                            f"no pivot keeps its contacts closed - about the best line the contact with "
                            f"{worst_['body']} moves {worst_['move'] * 1e3:.3f} mm across its face "
                            f"(allowed {(rc.rot_open if worst_['held'] else rc.tol / 2) * 1e3:.4f} mm); "
                            "the ends are left to the tee projections"
                        ),
                    }
                )
                continue
            if np.linalg.norm(piv1 - piv) > 1e-9:
                rule_ = (
                    "line that keeps the held contacts closed ("
                    + ", ".join(x_["body"] for x_ in kept_ if x_["held"])
                    + ")"
                )
            piv = piv1
        far = max(float(np.linalg.norm(fa.w(cc[0], cc[1], fa.t / 2.0) - piv)) for cc in P[a].corners)
        if ang * far > rc.rot_max:
            state.adj.append(
                {
                    "kind": "orientation_snap",
                    "status": "skipped",
                    "bodies": [short_name(a), b_label],
                    "max_move": 0.0,
                    "locator": piv.tolist(),
                    "volume_delta": 0.0,
                    "why": f"would rotate {np.degrees(ang):.4f} deg = {ang * far * 1e3:.2f} mm > {rc.rot_max * 1e3:.1f} mm",
                }
            )
            continue
        if state.is_vetoed("orientation_snap", a, *[h[0] for h in hits_]):
            state.record_veto(
                "orientation_snap",
                [a] + [h[0] for h in hits_],
                f"rotation {np.degrees(ang):.4f} deg = {ang * far * 1e3:.2f} mm to exactly perpendicular to {b_label}",
                piv.tolist(),
            )
            continue
        o_new = piv + R @ (fa.o - piv)
        P[a].origin = tuple(float(v) for v in o_new)
        P[a].xdir = tuple(float(v) for v in R @ fa.x)
        P[a].normal = tuple(float(v) for v in R @ fa.n)
        F[a] = PlateFrame(P[a])
        moved_rot.add(a)
        frozen.update(h[0] for h in hits_)
        state.adj.append(
            {
                "kind": "orientation_snap",
                "bodies": [short_name(a)] + [short_name(h[0]) for h in hits_],
                "max_move": float(ang * far),
                "locator": piv.tolist(),
                "volume_delta": 0.0,
                "pivot": piv.tolist(),
                "axis": k_.tolist(),
                "pivot_rule": rule_,
                "contacts_kept": kept_,
                "why": (
                    f"{short_name(a)} rotated {np.degrees(ang):.4f} deg to exactly perpendicular to {b_label} "
                    f"(|n.n| was {abs(float(fa.n @ nb)):.2e})"
                ),
            }
        )


def plane_snaps(state: ReconstructState, cfg: HexPipeConfig, moved: set[str] | None = None) -> set[str]:
    """Shift smaller parallel plates along their normal to close mid-plane / lap gaps within ``tol``."""
    rc = cfg.reconstruct
    P, F, names, vol0 = state.P, state.F, state.names, state.vol0
    moved = moved if moved is not None else set()
    for a in sorted(names, key=lambda n: vol0[n]):
        if a in moved:
            continue
        fa = F[a]
        best = None
        for b in names:
            if b == a:
                continue
            fb = F[b]
            c = float(fa.n @ fb.n)
            if 1.0 - abs(c) > rc.par:
                continue
            alo = float(fa.n @ fa.o) + fa.z0
            ahi = alo + fa.t
            bl = sorted(d * float(np.sign(c)) for _, d in fb.planes())
            opts = [
                ((bl[0] + bl[1]) / 2.0 - (alo + ahi) / 2.0, fa.t / 2.0, "mid-plane"),
                (bl[0] - ahi, fa.t, "lap top"),
                (bl[1] - alo, 0.0, "lap bottom"),
            ]
            for dz, za, what in opts:
                if EXACT < abs(dz) <= rc.tol:
                    pb = Polygon([tuple(fa.uv(fb.w(cc[0], cc[1]))) for cc in P[b].corners]).buffer(rc.tol)
                    if footprint(P[a]).intersects(pb) and (best is None or abs(dz) < abs(best[0])):
                        best = (dz, b, za, what)
        if best:
            dz, b, za, what = best
            if state.is_vetoed("plane_snap", a, b):
                state.record_veto(
                    "plane_snap", [a, b], f"{what} of {short_name(a)} {dz * 1e3:+.3f} mm onto {short_name(b)}"
                )
                continue
            P[a].z_offset += dz
            F[a] = PlateFrame(P[a])
            moved.add(a)
            state.adj.append(
                {
                    "kind": "plane_snap",
                    "bodies": [short_name(a), short_name(b)],
                    "max_move": abs(dz),
                    "locator": F[a].w(*footprint(P[a]).representative_point().coords[0], za).tolist(),
                    "volume_delta": 0.0,
                    "why": f"{what} of {short_name(a)} {dz * 1e3:+.3f} mm onto {short_name(b)}",
                }
            )
    return moved


def tee_projections(state: ReconstructState, cfg: HexPipeConfig, only: set[str] | None = None) -> None:
    """Project outline corners onto perpendicular plates' face planes (gap closure, overlap trim,
    two-plane corner intersection, and collinear edge snap)."""
    rc = cfg.reconstruct
    P, F, names = state.P, state.F, state.names
    for a in names:
        fa, pa = F[a], P[a]
        cands = []
        for b in names:
            if b == a:
                continue
            fb = F[b]
            if abs(float(fa.n @ fb.n)) > rc.perp:
                continue
            fpb = footprint(P[b], rc.tol)
            for k, (nb, db) in enumerate(fb.planes()):
                g = np.array([float(nb @ fa.x), float(nb @ fa.y)])
                gn = float(np.linalg.norm(g))
                if gn < 1e-12:
                    continue
                zm = fa.z0 + fa.t / 2.0
                h = db - float(nb @ fa.o) - zm * float(nb @ fa.n)
                cands.append((b, k, g / gn, h / gn, fb, fpb))
        newc = []
        corners0 = list(pa.corners)
        for ci, c in enumerate(corners0):
            uv = np.array(c[:2], float)
            hits = []
            for b, k, g, h, fb, fpb in cands:
                f_val = float(g @ uv - h)
                other = [cc for cc in cands if cc[0] == b and cc[1] != k][0]
                f2 = float(other[2] @ uv - other[3])
                inside = f_val * f2 < 0
                if abs(f_val) > (rc.overlap if inside else rc.tol) or abs(f_val) > abs(f2):
                    continue
                X = fa.w(uv[0], uv[1], fa.t / 2.0)
                edge = False
                if not fpb.contains(Point(*fb.uv(X))):
                    for cj in ((ci - 1) % len(corners0), (ci + 1) % len(corners0)):
                        uvn = np.array(corners0[cj][:2], float)
                        if (
                            (rc.edge_snap or (only is not None and b in only))
                            and abs(float(g @ uvn - h)) <= rc.tol
                            and np.linalg.norm(uvn - uv) > 1e-6
                            and LineString(
                                [tuple(fb.uv(X)), tuple(fb.uv(fa.w(uvn[0], uvn[1], fa.t / 2.0)))]
                            ).intersects(fpb)
                        ):
                            edge = True
                    if (
                        (rc.edge_snap or (only is not None and b in only))
                        and not edge
                        and abs(f_val) <= rc.tol
                        and any(fpb.contains(Point(*fb.uv(fa.w(uv[0], uv[1], z_)))) for z_ in (0.0, fa.t))
                    ):
                        edge = True
                    if not edge:
                        continue
                hits.append((abs(f_val), b, k, g, h, inside, f_val, edge))
            hits.sort(key=lambda t: t[0])
            new = uv.copy()
            used = []
            if hits:
                h1 = hits[0]
                h2 = next((t for t in hits[1:] if abs(float(t[3] @ np.array([-h1[3][1], h1[3][0]]))) > 0.05), None)
                if h2 is not None:
                    M = np.array([h1[3], h2[3]])
                    new = np.linalg.solve(M, np.array([h1[4], h2[4]]))
                    used = [h1, h2]
                else:
                    new = uv - float(h1[3] @ uv - h1[4]) * h1[3]
                    used = [h1]
            if only is not None and not any(u[1] in only for u in used):
                new, used = uv.copy(), []
            mv = float(np.linalg.norm(new - uv))
            if used and mv > EXACT:
                kind = (
                    "edge_snap"
                    if all(u[7] for u in used)
                    else (
                        "overlap_trim"
                        if any(u[5] for u in used)
                        else ("corner_intersection" if len(used) == 2 else "gap_closure")
                    )
                )
                why = "; ".join(
                    f"{'overlap' if u[5] else 'gap'} {abs(u[6]) * 1e3:.4f} mm to {short_name(u[1])} face {u[2]}"
                    f"{' (outline edge along / flush with the face)' if u[7] else ''}"
                    for u in used
                )
                if state.is_vetoed(kind, a, *[u[1] for u in used]):
                    state.record_veto(kind, [a] + [u[1] for u in used], why, fa.w(uv[0], uv[1], fa.t / 2.0).tolist())
                    new = uv
                else:
                    state.adj.append(
                        {
                            "kind": kind,
                            "bodies": [short_name(a)] + [short_name(u[1]) for u in used],
                            "max_move": mv,
                            "locator": fa.w(new[0], new[1], fa.t / 2.0).tolist(),
                            "vertex": ci,
                            "why": why,
                        }
                    )
            newc.append((float(new[0]), float(new[1])) + tuple(c[2:]))
        pa.corners = newc


def vertex_snaps(state: ReconstructState, cfg: HexPipeConfig) -> None:
    """Slide footprint corners along a perpendicular contact line onto a key point of the partner
    outline or an earlier plate's footprint corner."""
    rc = cfg.reconstruct
    vsnap = rc.vertex_snap
    if vsnap <= 0:
        return
    P, F, names, vol0 = state.P, state.F, state.names, state.vol0
    ends: dict[tuple[str, int], list[tuple[np.ndarray, str]]] = {}
    for a in sorted(names, key=lambda n: (-vol0[n], n)):
        fa, pa = F[a], P[a]
        newc, mine = [], []
        for ci, c in enumerate(pa.corners):
            uv = np.array(c[:2], float)
            X = fa.w(uv[0], uv[1], fa.t / 2.0)
            on = []
            for b in names:
                fb = F[b]
                if b == a or abs(float(fa.n @ fb.n)) > 1e-7:
                    continue
                for k, (nb, db) in enumerate(fb.planes()):
                    if abs(float(nb @ X - db)) < 1e-7 and footprint(P[b], vsnap).contains(Point(*fb.uv(X))):
                        on.append((b, k))
            if len(on) == 1 and not (len(c) > 2 and c[2]):
                b, k = on[0]
                fb = F[b]
                dS = np.array([float(fa.n @ fb.x), float(fa.n @ fb.y)])
                dS /= np.linalg.norm(dS)
                e = np.array([-dS[1], dS[0]])
                s0 = fb.uv(X)
                best = None
                for q, what in [(q, "outline point of " + short_name(b)) for q in keypoints(P[b])] + [
                    (fb.uv(Y), "footprint corner of " + short_name(o_)) for Y, o_ in ends.get((b, k), [])
                ]:
                    dl, tau = float((q - s0) @ e), float((q - s0) @ dS)
                    if (
                        EXACT < abs(dl) <= vsnap
                        and abs(tau) <= fa.t / 2.0 + vsnap
                        and (best is None or abs(dl) < abs(best[0]))
                    ):
                        best = (dl, what)
                if best:
                    ew = best[0] * (e[0] * fb.x + e[1] * fb.y)
                    why = (
                        f"footprint corner of {short_name(a)} on {short_name(b)} face {k} moved "
                        f"{abs(best[0]) * 1e3:.4f} mm along the contact line onto the {best[1]}"
                    )
                    uv1 = uv + np.array([float(ew @ fa.x), float(ew @ fa.y)])

                    def digs(u_):
                        for c_ in names:
                            if c_ in (a, b):
                                continue
                            fc = F[c_]
                            for z_ in (0.0, fa.t / 2.0, fa.t):
                                Y = fa.w(u_[0], u_[1], z_)
                                h_ = float(fc.n @ Y) - (float(fc.n @ fc.o) + fc.z0)
                                if -2 * vsnap < h_ < fc.t + 2 * vsnap and footprint(P[c_], 2 * vsnap).contains(
                                    Point(*fc.uv(Y))
                                ):
                                    return c_
                        return None

                    def leaves():
                        for c_ in names:
                            if c_ in (a, b) or 1.0 - abs(float(F[c_].n @ fa.n)) < rc.par:
                                continue
                            Y0, Y1 = fa.w(uv[0], uv[1], fa.t / 2.0), fa.w(uv1[0], uv1[1], fa.t / 2.0)
                            for nc, dc in F[c_].planes():
                                if (
                                    abs(float(nc @ Y0 - dc)) < 1e-6
                                    and abs(float(nc @ Y1 - dc)) > abs(float(nc @ Y0 - dc)) + 1e-9
                                ):
                                    return c_
                        return None

                    lv = leaves()
                    dg = digs(uv1)
                    if state.is_vetoed("vertex_snap", a, b):
                        state.record_veto("vertex_snap", [a, b], why, X.tolist())
                    elif lv:
                        state.adj.append(
                            {
                                "kind": "vertex_snap",
                                "status": "skipped",
                                "bodies": [short_name(a), short_name(b)],
                                "max_move": 0.0,
                                "locator": X.tolist(),
                                "volume_delta": 0.0,
                                "why": f"not applied (the corner would leave a face plane of {short_name(lv)}): " + why,
                            }
                        )
                    elif dg:
                        state.adj.append(
                            {
                                "kind": "vertex_snap",
                                "status": "skipped",
                                "bodies": [short_name(a), short_name(b)],
                                "max_move": 0.0,
                                "locator": X.tolist(),
                                "volume_delta": 0.0,
                                "why": (
                                    f"not applied (a third plate, {short_name(dg)}, is at the corner: "
                                    "the move could open a gap or an overlap there): " + why
                                ),
                            }
                        )
                    else:
                        uv = uv1
                        X = fa.w(uv[0], uv[1], fa.t / 2.0)
                        state.adj.append(
                            {
                                "kind": "vertex_snap",
                                "bodies": [short_name(a), short_name(b)],
                                "max_move": abs(float(best[0])),
                                "locator": X.tolist(),
                                "vertex": ci,
                                "why": why,
                            }
                        )
            for b, k in on:
                mine += [((b, k), X - fa.t / 2.0 * fa.n), ((b, k), X + fa.t / 2.0 * fa.n)]
            newc.append((float(uv[0]), float(uv[1])) + tuple(c[2:]))
        pa.corners = newc
        for key, Y in mine:
            ends.setdefault(key, []).append((Y, a))


def cleanup_outlines(state: ReconstructState, cfg: HexPipeConfig) -> None:
    """Remove coincident (< 1e-6) and near-collinear (< ``reconstruct.collinear``) sharp vertices."""
    rc = cfg.reconstruct
    P, names = state.P, state.names
    for a in names:
        cs = list(P[a].corners)
        changed = True
        while changed and len(cs) > 3:
            changed = False
            for i in range(len(cs)):
                p0, p1, p2 = (np.array(cs[(i + k - 1) % len(cs)][:2], float) for k in range(3))
                r1 = cs[i][2] if len(cs[i]) > 2 else 0.0
                d01 = float(np.linalg.norm(p1 - p0))
                ch = p2 - p0
                off = abs(float(ch[0] * (p1 - p0)[1] - ch[1] * (p1 - p0)[0])) / max(float(np.linalg.norm(ch)), 1e-12)
                inner = 0.0 < float((p1 - p0) @ ch) < float(ch @ ch)
                pt_key = (round(float(cs[i][0]), 9), round(float(cs[i][1]), 9))
                if (d01 < 1e-6 or (not r1 and inner and off < rc.collinear)) and pt_key not in state.keep_pts:
                    kind_ = "vertex_merged" if d01 < 1e-6 else "collinear_removed"
                    if state.is_vetoed(kind_, a):
                        if not any(
                            x["kind"] == kind_ and x.get("status") == "vetoed" and x["bodies"] == [short_name(a)]
                            for x in state.adj
                        ):
                            state.record_veto(kind_, [a], "outline clean-up of " + short_name(a))
                        continue
                    state.adj.append(
                        {
                            "kind": kind_,
                            "bodies": [short_name(a)],
                            "max_move": float(min(d01, off)),
                            "vertex": i,
                            "locator": PlateFrame(P[a]).w(p1[0], p1[1], P[a].thickness / 2.0).tolist(),
                            "why": f"{'coincident' if d01 < 1e-6 else 'collinear'} vertex, off {off * 1e3:.4f} mm",
                        }
                    )
                    cs = cs[:i] + cs[i + 1 :]
                    changed = True
                    break
        P[a].corners = cs
