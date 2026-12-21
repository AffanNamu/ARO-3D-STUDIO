"""Cut a TEXTURED mesh to a triangle budget without touching its texture: the UVs ride along with every kept vertex, so the engine's
own maps (base colour, normal, metallic-roughness) stay valid as they are and nothing is re-baked.

Uses meshoptimizer's attribute-aware simplifier (``meshopt_simplifyWithAttributes``, zeux/meshoptimizer, MIT): quadric error on the
positions plus the UVs and normals, so a collapse that would smear the texture or bend the shading costs more. UV seams are kept
consistent by the library (a seam is a run of vertices at the same position with different UVs). It is reached through the
``meshoptimizer`` Python package's bundled library, called here with explicit C types (the package's own wrapper mis-passes a float
argument in 0.2.30a0).

Without the package installed ``available()`` is False and the caller keeps the engine's mesh as it is (a heavier but faithful model)
instead of falling back to a decimator that would destroy the UVs.
"""

from __future__ import annotations

import ctypes
from typing import Any

import numpy as np
import trimesh

from aro_studio.core.errors import InvalidInputError
from aro_studio.geometry.ops import OpReport, _report


def _lib() -> Any | None:
    try:
        from meshoptimizer.simplifier import lib  # type: ignore[import-not-found,unused-ignore]
    except Exception:  # noqa: BLE001 - optional dependency (or a broken build of it): reported by available()
        return None
    fn = getattr(lib, "meshopt_simplifyWithAttributes", None)
    if fn is None:
        return None
    fn.restype = ctypes.c_size_t
    fn.argtypes = [
        ctypes.POINTER(ctypes.c_uint),  # destination
        ctypes.POINTER(ctypes.c_uint),  # indices
        ctypes.c_size_t,  # index_count
        ctypes.POINTER(ctypes.c_float),  # vertex_positions
        ctypes.c_size_t,  # vertex_count
        ctypes.c_size_t,  # vertex_positions_stride
        ctypes.POINTER(ctypes.c_float),  # vertex_attributes
        ctypes.c_size_t,  # vertex_attributes_stride
        ctypes.POINTER(ctypes.c_float),  # attribute_weights
        ctypes.c_size_t,  # attribute_count
        ctypes.POINTER(ctypes.c_ubyte),  # vertex_lock (NULL)
        ctypes.c_size_t,  # target_index_count
        ctypes.c_float,  # target_error
        ctypes.c_uint,  # options
        ctypes.POINTER(ctypes.c_float),  # result_error
    ]
    return lib


def available() -> bool:
    return _lib() is not None


def has_uv(mesh: trimesh.Trimesh) -> bool:
    uv = getattr(mesh.visual, "uv", None)
    return getattr(mesh.visual, "kind", None) == "texture" and uv is not None and len(uv) == len(mesh.vertices)


def simplify_keep_uv(
    mesh: trimesh.Trimesh,
    *,
    target_faces: int,
    uv_weight: float = 1.0,
    normal_weight: float = 0.5,
    max_error: float = 1.0,
) -> tuple[trimesh.Trimesh, OpReport]:
    """Simplify to about ``target_faces`` triangles keeping every surviving vertex's UV exactly (no re-mapping, no re-bake).

    ``max_error`` is the largest allowed error relative to the mesh's size (1.0 = no limit: the triangle target decides).
    The report carries the library's own relative error, the mean and the 99th-percentile surface deviation as a share of the
    model's diagonal, so a caller can refuse a cut that moved the surface too far."""
    if not has_uv(mesh):
        raise InvalidInputError("simplify_keep_uv needs a mesh with UVs (a textured mesh).")
    lib = _lib()
    if lib is None:
        raise InvalidInputError(
            "UV-preserving simplification is not installed (Python package 'meshoptimizer').",
            recommended_action="pip install meshoptimizer, or keep the engine's mesh as it is.",
        )
    target_faces = max(4, int(target_faces))
    n = len(mesh.faces)
    if target_faces >= n:
        return mesh.copy(), _report(
            "simplify_keep_uv", mesh, mesh, target_faces=target_faces, note="already below target"
        )
    pos = np.ascontiguousarray(mesh.vertices, dtype=np.float32)
    idx = np.ascontiguousarray(np.asarray(mesh.faces).ravel(), dtype=np.uint32)
    uv = np.asarray(getattr(mesh.visual, "uv", None), dtype=np.float32)
    nrm = np.asarray(mesh.vertex_normals, dtype=np.float32)
    attrs = np.ascontiguousarray(np.c_[nrm, uv], dtype=np.float32)
    weights = np.array([normal_weight] * 3 + [uv_weight] * 2, dtype=np.float32)
    dst = np.zeros_like(idx)

    def ptr(a: np.ndarray, t: Any) -> Any:
        return a.ctypes.data_as(ctypes.POINTER(t))

    err = ctypes.c_float(0.0)
    count = lib.meshopt_simplifyWithAttributes(
        ptr(dst, ctypes.c_uint),
        ptr(idx, ctypes.c_uint),
        len(idx),
        ptr(pos, ctypes.c_float),
        len(pos),
        12,
        ptr(attrs, ctypes.c_float),
        attrs.shape[1] * 4,
        ptr(weights, ctypes.c_float),
        len(weights),
        ctypes.POINTER(ctypes.c_ubyte)(),
        target_faces * 3,
        float(max_error),
        0,
        ctypes.byref(err),
    )
    faces = dst[: int(count)].reshape(-1, 3).astype(np.int64)
    used, inv = np.unique(faces, return_inverse=True)
    out = trimesh.Trimesh(np.asarray(mesh.vertices)[used], inv.reshape(-1, 3), process=False)
    out.visual = trimesh.visual.TextureVisuals(uv=np.asarray(getattr(mesh.visual, "uv", None), dtype=np.float64)[used])
    out, tidy = tidy_after_cut(out)
    dev = surface_deviation(mesh, out)
    return out, _report(
        "simplify_keep_uv",
        mesh,
        out,
        target_faces=target_faces,
        achieved_ratio=len(out.faces) / n,
        library_error=round(float(err.value), 6),
        **dev,
        tidy=tidy,
    )


def _weld_ids(v: np.ndarray, tol: float = 1e-6) -> np.ndarray:
    q = np.round(np.asarray(v, dtype=np.float64) / tol).astype(np.int64)
    _, inv = np.unique(q, axis=0, return_inverse=True)
    return inv.ravel()


def surface_defects(mesh: trimesh.Trimesh) -> dict[str, int]:
    """Counted on positions WELDED across UV seams (as a mesh checker such as Meshy's sees the model; the seams would hide them):
    collapsed triangles, edges shared by 3+ triangles, open edges, and duplicate triangles."""
    v, f = np.asarray(mesh.vertices), np.asarray(mesh.faces)
    if len(f) == 0:
        return {"collapsed": 0, "non_manifold_edges": 0, "open_edges": 0, "duplicate_triangles": 0}
    fw = _weld_ids(v)[f]
    area = trimesh.triangles.area(v[f])
    bad = (fw[:, 0] == fw[:, 1]) | (fw[:, 1] == fw[:, 2]) | (fw[:, 0] == fw[:, 2]) | (area <= 1e-14)
    g = fw[~bad]
    e = np.sort(np.r_[g[:, [0, 1]], g[:, [1, 2]], g[:, [2, 0]]], axis=1)
    _, c = np.unique(e, axis=0, return_counts=True)
    return {
        "collapsed": int(bad.sum()),
        "non_manifold_edges": int((c > 2).sum()),
        "open_edges": int((c == 1).sum()),
        "duplicate_triangles": int(len(g) - len(np.unique(np.sort(g, axis=1), axis=0))),
    }


def tidy_after_cut(
    mesh: trimesh.Trimesh, max_hole_edges: int = 16, rounds: int = 5, trim_shared_edges: bool = False
) -> tuple[trimesh.Trimesh, dict[str, Any]]:
    """Repair what cutting a thin, double-walled engine surface leaves (measured on a Tripo keke at 24k: 58 collapsed triangles, 60
    folded duplicate pairs, ~160 edges shared by 3+ triangles), keeping every UV:

    1. drop collapsed triangles (two corners at one position: zero area, invisible) and folded duplicate pairs (two triangles on the
       same three positions: a zero-thickness fin);
    2. only with ``trim_shared_edges``: on an edge still shared by 3+ triangles keep the two biggest and drop the rest. Off by default:
       on the Tripo keke it cleared every such edge but opened 42 small holes, and closing those made new problems, so the edges where
       two thin sheets were merged are left (they are invisible; a mesh checker reports them);
    3. close the small holes left by step 1 with a fan of new triangles over the existing corners (their UVs are the corners' own).
    Counts before and after are in the report; positions are welded across UV seams for the counting only."""
    v = np.asarray(mesh.vertices)
    f = np.asarray(mesh.faces)
    before = surface_defects(mesh)
    wid = _weld_ids(v)
    fw = wid[f]
    area = trimesh.triangles.area(v[f])
    keep = ~((fw[:, 0] == fw[:, 1]) | (fw[:, 1] == fw[:, 2]) | (fw[:, 0] == fw[:, 2]) | (area <= 1e-14))
    _, ix, cnt = np.unique(np.sort(fw, axis=1), axis=0, return_inverse=True, return_counts=True)
    keep &= cnt[ix.ravel()] == 1
    for _ in range(rounds if trim_shared_edges else 0):
        idx = np.flatnonzero(keep)
        g = fw[idx]
        e = np.sort(np.r_[g[:, [0, 1]], g[:, [1, 2]], g[:, [2, 0]]], axis=1)
        owner = np.r_[idx, idx, idx]
        _, einv, ec = np.unique(e, axis=0, return_inverse=True, return_counts=True)
        einv = einv.ravel()
        over = np.flatnonzero(ec > 2)
        if not len(over):
            break
        order = np.argsort(einv, kind="stable")
        starts = np.r_[0, np.cumsum(ec)[:-1]]
        for b in over:
            fs = owner[order[starts[b] : starts[b] + ec[b]]]
            keep[fs[np.argsort(-area[fs])][2:]] = False
    faces = f[keep]
    # close the small holes left behind: follow each loop of open edges (reversed, so the new triangles face the same way)
    fwk = wid[faces]
    de = np.r_[fwk[:, [0, 1]], fwk[:, [1, 2]], fwk[:, [2, 0]]]
    di = np.r_[faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]
    _, inv, c = np.unique(np.sort(de, axis=1), axis=0, return_inverse=True, return_counts=True)
    open_mask = c[inv.ravel()] == 1
    nxt: dict[int, int] = {}
    corner: dict[int, int] = {}
    for (a, b), (ia, ib) in zip(de[open_mask], di[open_mask], strict=True):
        nxt[int(b)] = int(a)
        corner.setdefault(int(a), int(ia))
        corner.setdefault(int(b), int(ib))
    seen: set[int] = set()
    new: list[list[int]] = []
    filled = 0
    for start in list(nxt):
        if start in seen:
            continue
        loop = [start]
        seen.add(start)
        cur = nxt.get(start)
        while cur is not None and cur != start and cur not in seen and len(loop) <= max_hole_edges:
            loop.append(cur)
            seen.add(cur)
            cur = nxt.get(cur)
        if cur != start or len(loop) < 3 or len(loop) > max_hole_edges:
            continue
        ids = [corner[w] for w in loop]
        new += [[ids[0], ids[i], ids[i + 1]] for i in range(1, len(ids) - 1)]
        filled += 1
    if new:
        faces = np.r_[faces, np.asarray(new, dtype=faces.dtype)]
    out = trimesh.Trimesh(v, faces, process=False)
    out.visual = trimesh.visual.TextureVisuals(uv=np.asarray(getattr(mesh.visual, "uv", None), dtype=np.float64))
    return out, {
        "defects_before": before,
        "defects_after": surface_defects(out),
        "triangles_dropped": int((~keep).sum()),
        "holes_closed": filled,
    }


def surface_deviation(
    ref: trimesh.Trimesh, test: trimesh.Trimesh, samples: int = 20_000, seed: int = 0
) -> dict[str, float]:
    """How far ``test`` strays from ``ref``: distances from points on ``ref`` to the nearest point sampled densely on ``test``, as a
    share of ``ref``'s bounding-box diagonal (mean and 99th percentile)."""
    from scipy.spatial import cKDTree

    diag = float(np.linalg.norm(np.ptp(np.asarray(ref.vertices), axis=0))) or 1.0
    a, _ = trimesh.sample.sample_surface(ref, samples, seed=seed)
    b, _ = trimesh.sample.sample_surface(test, samples * 10, seed=seed + 1)
    d, _ = cKDTree(np.r_[b, np.asarray(test.vertices)]).query(a)
    return {
        "deviation_mean_share": round(float(d.mean()) / diag, 6),
        "deviation_p99_share": round(float(np.percentile(d, 99)) / diag, 6),
    }


def simplify_keep_uv_op(mesh: trimesh.Trimesh, **params: Any) -> tuple[trimesh.Trimesh, OpReport]:
    """Geometry-pipeline step: a mesh without UVs is left as it is (this step is only for textured engine output)."""
    if not has_uv(mesh):
        return mesh.copy(), OpReport(
            "simplify_keep_uv",
            len(mesh.faces),
            len(mesh.faces),
            len(mesh.vertices),
            len(mesh.vertices),
            False,
            {"skipped": "no UVs"},
        )
    return simplify_keep_uv(mesh, **params)


__all__ = [
    "available",
    "has_uv",
    "simplify_keep_uv",
    "simplify_keep_uv_op",
    "surface_defects",
    "surface_deviation",
    "tidy_after_cut",
]
