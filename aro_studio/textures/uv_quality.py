"""UV quality checks (engineering spec 2.4): overlap, stretch, texel density, flipped charts, space used.

All measured on the mesh's own UVs, on CPU, without a texture:

* **overlap**: share of the used UV space that two or more triangles cover. A baked texture puts one colour per texel, so overlapping
  triangles show each other's colour (unless the overlap is a deliberate mirror, which the Studio's bakes never use).
* **stretch**: each triangle's UV scale against the model's typical scale (area-weighted median). Outside 0.5x-2x the texture looks
  blurred or squeezed there. ``anisotropy`` is how unevenly one triangle is stretched (largest over smallest singular value of its
  3D-to-UV map); over 3 shows as smeared stripes.
* **texel density**: texels per metre at a given texture size (area-weighted median, 10th and 90th percentile). Published guidance for
  third-person games is 512-1024 px/m, mobile and VR 256-512 px/m (strayspark.studio texture resolution guide, read 2026-12-21).
* **flipped**: share of UV area whose triangles are mirrored relative to the rest.
* **used space**: share of the 0..1 square covered by at least one triangle.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import trimesh


@dataclass
class UVReport:
    has_uvs: bool
    faces: int
    used_space: float
    overlap_share: float
    stretch_bad_share: float  # area share outside 0.5x-2x of the typical scale
    anisotropy_bad_share: float  # area share with anisotropy > 3
    flipped_share: float
    out_of_range_share: float
    texel_density_px_m: dict[str, float]  # p10, median, p90 at ``resolution``
    resolution: int
    grid: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _weighted_quantile(values: np.ndarray, weights: np.ndarray, q: float) -> float:
    order = np.argsort(values)
    v, w = values[order], weights[order]
    c = np.cumsum(w)
    if c[-1] <= 0:
        return float("nan")
    return float(np.interp(q * c[-1], c, v))


def coverage_counts(uv_tris: np.ndarray, grid: int) -> np.ndarray:
    """How many triangles cover each texel centre of a ``grid`` x ``grid`` raster of the 0..1 square."""
    counts = np.zeros((grid, grid), dtype=np.uint16)
    p = np.clip(uv_tris, 0.0, 1.0) * grid  # texel units
    lo = np.floor(p.min(axis=1) - 0.5).astype(int)
    hi = np.ceil(p.max(axis=1) - 0.5).astype(int)
    a, b, c = p[:, 0], p[:, 1], p[:, 2]
    den = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
    for i in np.flatnonzero(np.abs(den) > 1e-12):
        x0, y0 = max(lo[i, 0], 0), max(lo[i, 1], 0)
        x1, y1 = min(hi[i, 0], grid - 1), min(hi[i, 1], grid - 1)
        if x1 < x0 or y1 < y0:
            continue
        xs = np.arange(x0, x1 + 1) + 0.5
        ys = np.arange(y0, y1 + 1) + 0.5
        X, Y = np.meshgrid(xs, ys)
        w0 = ((b[i, 1] - c[i, 1]) * (X - c[i, 0]) + (c[i, 0] - b[i, 0]) * (Y - c[i, 1])) / den[i]
        w1 = ((c[i, 1] - a[i, 1]) * (X - c[i, 0]) + (a[i, 0] - c[i, 0]) * (Y - c[i, 1])) / den[i]
        inside = (w0 > 1e-9) & (w1 > 1e-9) & (1.0 - w0 - w1 > 1e-9)
        counts[y0 : y1 + 1, x0 : x1 + 1] += inside.astype(np.uint16)
    return counts


def uv_report(mesh: trimesh.Trimesh, *, resolution: int = 2048, grid: int = 1024) -> UVReport:
    """UV quality of one part mesh. ``resolution`` is the texture size the texel density is reported for."""
    uv = getattr(mesh.visual, "uv", None)
    faces = np.asarray(mesh.faces)
    if uv is None or len(uv) != len(mesh.vertices) or not len(faces):
        return UVReport(False, len(faces), 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, {}, resolution, grid)
    uv = np.asarray(uv, dtype=np.float64)
    v = np.asarray(mesh.vertices, dtype=np.float64)
    t3 = v[faces]
    t2 = uv[faces]
    area3 = 0.5 * np.linalg.norm(np.cross(t3[:, 1] - t3[:, 0], t3[:, 2] - t3[:, 0]), axis=1)
    e1, e2 = t2[:, 1] - t2[:, 0], t2[:, 2] - t2[:, 0]
    signed = 0.5 * (e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
    area2 = np.abs(signed)
    ok = (area3 > 1e-12) & (area2 > 1e-14) & np.isfinite(area2)
    out_of_range = float(((t2 < -1e-4) | (t2 > 1 + 1e-4)).any(axis=(1, 2)).mean())

    # scale: UV units per metre for each triangle
    scale = np.zeros(len(faces))
    scale[ok] = np.sqrt(area2[ok] / area3[ok])
    w = np.where(ok, area3, 0.0)
    typical = _weighted_quantile(scale[ok], w[ok], 0.5) if ok.any() else 0.0
    rel = np.where(ok, scale / max(typical, 1e-12), 0.0)
    bad_stretch = ok & ((rel < 0.5) | (rel > 2.0))
    stretch_bad_share = float(w[bad_stretch].sum()) / max(float(w.sum()), 1e-12)

    # anisotropy: singular values of the 2x2 map from a local 3D frame of the triangle to UV
    aniso_bad = np.zeros(len(faces), dtype=bool)
    if ok.any():
        idx = np.flatnonzero(ok)
        d1 = t3[idx, 1] - t3[idx, 0]
        d2 = t3[idx, 2] - t3[idx, 0]
        ex = d1 / np.linalg.norm(d1, axis=1, keepdims=True)
        n = np.cross(d1, d2)
        ey = np.cross(n / np.linalg.norm(n, axis=1, keepdims=True), ex)
        P = np.stack(
            [
                np.stack([np.einsum("ij,ij->i", d1, ex), np.einsum("ij,ij->i", d1, ey)], 1),
                np.stack([np.einsum("ij,ij->i", d2, ex), np.einsum("ij,ij->i", d2, ey)], 1),
            ],
            1,
        )  # (k,2,2) rows: edges in 3D frame
        Q = np.stack([e1[idx], e2[idx]], 1)  # (k,2,2) rows: same edges in UV
        J = np.linalg.solve(P, Q)  # maps the 3D frame to UV
        s = np.linalg.svd(J, compute_uv=False)
        aniso = s[:, 0] / np.maximum(s[:, 1], 1e-12)
        aniso_bad[idx] = aniso > 3.0
    anisotropy_bad_share = float(w[aniso_bad].sum()) / max(float(w.sum()), 1e-12)

    # flipped: the minority winding by UV area
    pos, neg = area2[signed > 0].sum(), area2[signed < 0].sum()
    flipped_share = float(min(pos, neg) / max(pos + neg, 1e-12))

    counts = coverage_counts(t2[ok], grid)
    used = counts > 0
    used_space = float(used.mean())
    overlap_share = float((counts > 1).sum()) / max(float(used.sum()), 1.0)

    density = {}
    if ok.any():
        px = scale[ok] * resolution
        density = {
            "p10": round(_weighted_quantile(px, w[ok], 0.1), 1),
            "median": round(_weighted_quantile(px, w[ok], 0.5), 1),
            "p90": round(_weighted_quantile(px, w[ok], 0.9), 1),
        }
    return UVReport(
        True,
        len(faces),
        round(used_space, 4),
        round(overlap_share, 4),
        round(stretch_bad_share, 4),
        round(anisotropy_bad_share, 4),
        round(flipped_share, 4),
        round(out_of_range, 4),
        density,
        resolution,
        grid,
    )
