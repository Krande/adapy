"""Made-up B-spline surfaces, and the nearest point on one found without any short cut."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from ada.geom.bspline_surface import _basis


def surface(poles, u_degree, v_degree, u_knots=None, v_knots=None, weights=None):
    """Knots are ``(values, multiplicities)``, evenly spread where there are none."""
    poles = np.asarray(poles, dtype=float)
    ku, kv = (
        knots or (list(np.linspace(0.0, 1.0, n - deg + 1)), [deg + 1, *[1] * (n - deg - 1), deg + 1])
        for knots, n, deg in ((u_knots, poles.shape[0], u_degree), (v_knots, poles.shape[1], v_degree))
    )
    return SimpleNamespace(
        control_points_list=poles.tolist(),
        weights_data=weights,
        u_degree=u_degree,
        v_degree=v_degree,
        u_knots=ku[0],
        u_multiplicities=ku[1],
        v_knots=kv[0],
        v_multiplicities=kv[1],
    )


def wavy(nu, nv, height=0.05, size=1.0, origin=(0.0, 0.0, 0.0)):
    x, y = np.meshgrid(np.linspace(0, 1, nu), np.linspace(0, 1, nv), indexing="ij")
    return np.stack([x, y, height * np.sin(5 * x) * np.cos(4 * y)], axis=-1) * size + origin


def cylinder():
    """A whole turn round z, radius 1 and height 2: closed in u, with its seam at (1, 0)."""
    ring = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1), (1, 0)]
    weights = [[w] * 3 for w in [1.0, 0.5**0.5] * 4 + [1.0]]
    knots = [0.0, 0.25, 0.5, 0.75, 1.0], [3, 2, 2, 2, 3]
    return surface([[(x, y, z) for z in (0, 1, 2)] for x, y in ring], 2, 2, knots, weights=weights)


SURFACES = {
    "flat": lambda: surface(wavy(5, 5, 0.0), 3, 3),
    "curved": lambda: surface(wavy(7, 6), 3, 2),
    "one span, rational": lambda: surface(
        wavy(3, 4, 0.2), 2, 3, weights=[[1.0, 1.0, 1.0, 1.0], [0.5, 0.7, 0.9, 1.2], [1.0, 1.0, 1.0, 1.0]]
    ),
    "closed, rational": cylinder,
    "repeated knots": lambda: surface(
        wavy(8, 7, 0.2), 3, 3, ([0.0, 0.4, 1.0], [4, 4, 4]), ([0.0, 0.3, 0.7, 1.0], [4, 2, 1, 4])
    ),
    "far from the origin": lambda: surface(wavy(12, 9, 0.05, 30.0, (1e4, -2e4, 300.0)), 3, 3),
    "40 x 40 spans": lambda: surface(wavy(43, 43), 3, 3),
}


class PlainSearch:
    """Every sample tried for every point, and all points stepped until none gets nearer."""

    def __init__(self, s):
        poles = np.asarray(s.control_points_list, dtype=float)
        poles = np.array([[[float(c) for c in list(p)[:3]] for p in row] for row in poles])
        weights = getattr(s, "weights_data", None)
        w = np.asarray(weights, dtype=float) if weights else np.ones(poles.shape[:2])
        self.net = np.concatenate([poles * w[..., None], w[..., None]], axis=2)
        self.deg = s.u_degree, s.v_degree
        self.knots = np.repeat(s.u_knots, s.u_multiplicities), np.repeat(s.v_knots, s.v_multiplicities)
        self.lo, self.hi = (np.array([k[at] for k in self.knots], dtype=float) for at in (0, -1))
        self.size = float(np.linalg.norm(np.ptp(poles.reshape(-1, 3), axis=0)))
        self.uv = self.grid(8)
        self.samples = np.concatenate([self.jet(uv)[0] for uv in np.array_split(self.uv, 1 + len(self.uv) // 5000)])

    def jet(self, uv):
        (bu, du), (bv, dv) = (_basis(k, d, uv[:, i]) for i, (k, d) in enumerate(zip(self.knots, self.deg)))
        h, hu, hv = (
            np.einsum("ni,nik->nk", a, np.tensordot(b, self.net, axes=(1, 1)))
            for a, b in ((bu, bv), (du, bv), (bu, dv))
        )
        on, w = h[:, :3] / h[:, 3:], h[:, 3:]
        return on, (hu[:, :3] - on * hu[:, 3:]) / w, (hv[:, :3] - on * hv[:, 3:]) / w

    def grid(self, per_span):
        sides = [
            np.unique(np.concatenate([np.linspace(a, b, per_span + 1) for a, b in zip(k, k[1:])]))
            for k in map(np.unique, self.knots)
        ]
        return np.stack(np.meshgrid(*sides, indexing="ij"), axis=-1).reshape(-1, 2)

    def nearest(self, pts):
        pts = np.asarray(pts, dtype=float)
        first = []
        for p in pts:
            gap = np.linalg.norm(self.samples - p, axis=1)
            first.append(int(np.argmax(gap <= gap.min() + 1e-13 * (gap.min() + self.size))))
        uv = self.uv[first]
        on, du, dv = self.jet(uv)
        off = np.linalg.norm(on - pts, axis=1)
        for _ in range(20):
            r = pts - on
            a, b, c, p, q = (np.sum(x * y, axis=1) for x, y in ((du, du), (du, dv), (dv, dv), (du, r), (dv, r)))
            det = a * c - b * b
            ok = det > 1e-12 * np.maximum(a * c, 1e-300)
            step = np.stack([c * p - b * q, a * q - b * p], axis=1) * (ok / np.where(ok, det, 1.0))[:, None]
            to = np.clip(uv + step, self.lo, self.hi)
            stepped = np.linalg.norm(self.jet(to)[0] - pts, axis=1)
            better = stepped < off - 1e-13
            if not better.any():
                break
            uv, off = np.where(better[:, None], to, uv), np.where(better, stepped, off)
            on, du, dv = self.jet(uv)
        return uv, off

    def least_distance(self, p):
        """By ever finer grids round the nearest place of the one before, without any derivative."""
        uv = self.grid(24)
        width = 2.0 * (self.hi - self.lo) / 24
        for _ in range(28):
            gap = np.linalg.norm(self.jet(uv)[0] - p, axis=1)
            best, least = uv[np.argmin(gap)], gap.min()
            at = np.linspace(-1.0, 1.0, 9)
            uv = np.clip(best + np.stack(np.meshgrid(at, at), axis=-1).reshape(-1, 2) * width, self.lo, self.hi)
            width = width / 2
        return float(least)
