"""Close a model that is an open shell (any-picture plan, stage D; first version).

The engine leaves the sides the picture cannot show as an open shell: on the Dec 27 mansion the back and the bottom were open and the
inside could be seen. Meshy closes those sides with straight walls and a flat base. This makes the matching *filler*: a closed solid
that fills the inside, kept just under the model's own surface, so the two together read as one solid block.

1. Voxelise the surface (``voxels_long_side`` along the longest side) and seal pinholes one voxel wide.
2. A voxel is inside when 5 of its 6 axis directions hit surface; looking down always counts (the model stands on a ground). One
   open side (the unseen back, a broken side) is allowed, so it closes with a straight wall.
3. Never fill space the picture's camera could see: every voxel visible from the front (+Z, glTF), from above (+Y) or along the front
   and top diagonals is left empty, so porches, arches and windows keep their depth.
4. Keep the filled block that touches the model, shrink it by one voxel, smooth it and turn it into a closed surface (marching
   cubes, scikit-image).

Measured Dec 28 on the mansion (house only, 256 voxels): open edges 1,551 -> 0 and loose pieces 88 -> 3 after joining the filler
and the model into one surface (Blender voxel remesh at 900, in the lab). Lab code: aro-lab/closing-2026-12-28.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import trimesh
from scipy import ndimage

FRONT_AND_TOP = [(0, 0, 1), (0, 1, 0), (1, 0, 1), (-1, 0, 1), (0, 1, 1), (1, 1, 1), (-1, 1, 1), (1, 1, 0), (-1, 1, 0)]


def surface_voxels(v: np.ndarray, f: np.ndarray, lo: np.ndarray, size: float, n: tuple[int, int, int]) -> np.ndarray:
    v2, f2 = trimesh.remesh.subdivide_to_size(v, f, max_edge=size * 0.5, max_iter=20)
    pts = np.concatenate([v2, v2[f2].mean(1)])
    ijk = np.clip(np.floor((pts - lo) / size).astype(int), 0, np.array(n) - 1)
    occ = np.zeros(n, bool)
    occ[ijk[:, 0], ijk[:, 1], ijk[:, 2]] = True
    return occ


def blocked_counts(occ: np.ndarray, ground_axis: int | None = 1) -> np.ndarray:
    """How many of the 6 axis directions hit surface from each voxel; looking down ``ground_axis`` always counts."""
    cnt = np.zeros(occ.shape, np.uint8)
    for ax in range(3):
        down = np.logical_or.accumulate(occ, axis=ax)
        up = np.flip(np.logical_or.accumulate(np.flip(occ, ax), axis=ax), ax)
        cnt += up.astype(np.uint8)
        cnt += 1 if ground_axis == ax else down.astype(np.uint8)
    return cnt


def visible(occ: np.ndarray, d: tuple[int, int, int]) -> np.ndarray:
    """Voxels from which a straight ray along ``d`` (steps of -1, 0, 1) leaves the grid without hitting ``occ``."""
    n = occ.shape
    ax = int(np.argmax(np.abs(d) * np.array([1, 1.0001, 1.0002])))
    vis = np.zeros(n, bool)
    order = range(n[ax] - 1, -1, -1) if d[ax] > 0 else range(n[ax])
    prev = None
    rest = [dd for k, dd in enumerate(d) if k != ax]
    for i in order:
        cur = np.take(occ, i, axis=ax)
        if prev is None:
            v = ~cur
        else:
            nxt = np.ones_like(prev)
            a0: list[slice] = [slice(None)] * 2
            b0: list[slice] = [slice(None)] * 2
            for k, dd in enumerate(rest):
                if dd > 0:
                    a0[k], b0[k] = slice(0, -1), slice(1, None)
                elif dd < 0:
                    a0[k], b0[k] = slice(1, None), slice(0, -1)
            nxt[tuple(a0)] = prev[tuple(b0)]
            v = ~cur & nxt
        idx: list[Any] = [slice(None)] * 3
        idx[ax] = i
        vis[tuple(idx)] = v
        prev = v
    return vis


def filler(mesh: trimesh.Trimesh, *, voxels_long_side: int = 256) -> tuple[trimesh.Trimesh | None, dict[str, Any]]:
    """The closed solid that fills an open model's inside (glTF axes: +Y up, +Z towards the picture's camera)."""
    from skimage import measure

    v = np.asarray(mesh.vertices, float)
    f = np.asarray(mesh.faces, np.int64)
    lo, hi = v.min(0), v.max(0)
    size = float((hi - lo).max()) / voxels_long_side
    lo = lo - 2 * size
    nx, ny, nz = (int(x) for x in np.ceil((hi - lo) / size).astype(int) + 3)
    n = (nx, ny, nz)
    occ = ndimage.binary_closing(surface_voxels(v, f, lo, size, n), iterations=1)
    inside = occ | (blocked_counts(occ) >= 5)
    seen = np.zeros(n, bool)
    for d in FRONT_AND_TOP:
        seen |= visible(occ, d)
    fill = ndimage.binary_opening(inside & ~seen, iterations=1) | occ
    lab, _ = ndimage.label(fill)
    ids = np.unique(lab[occ])
    solid = ndimage.binary_fill_holes(np.isin(lab, ids[ids > 0]))
    inner = ndimage.binary_erosion(solid, iterations=1)
    report = {
        "voxel": round(size, 5),
        "grid": list(n),
        "solid_voxels": int(solid.sum()),
        "filler_voxels": int(inner.sum()),
    }
    if inner.sum() < 8:
        return None, report
    field_ = ndimage.gaussian_filter(np.pad(inner, 1).astype(np.float32), 0.8)
    verts, faces, _, _ = measure.marching_cubes(field_, 0.5)
    out = trimesh.Trimesh((verts - 1) * size + lo, faces, process=True)
    parts = out.split(only_watertight=False)
    if len(parts):
        out = max(parts, key=lambda p: p.area)
    if out.volume < 0:  # marching cubes may wind the faces inwards: turn them so the normals point out
        out.invert()
    report.update(faces=len(out.faces), watertight=bool(out.is_watertight))
    return out, report
