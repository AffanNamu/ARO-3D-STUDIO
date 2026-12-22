"""Cut a closed engine surface down to a triangle budget without making edges shared by 3+ triangles.

Our engine rebuilds its output as one closed shell in a narrow band around the AI's surface (dual contouring, one voxel each side), so
every thin part (a roof sheet, a seat back, a mirror) becomes two walls a voxel or two apart. A plain quadric edge collapse, as the
GPU cut does, freely merges those walls: on the Dec 21 keke that left 6,709 edges shared by 3+ triangles and 2,546 folded duplicate
triangles (counted on welded positions), which mesh checkers such as Meshy's report as non-manifold. A stand-in on the CPU (the same
narrow-band shell built around Tripo's keke, cut 1.66M -> 200k) shows the same fault: 260 and 192.

Manifold's simplify (manifold3d, Apache-2.0) only makes collapses that keep the surface a closed 2-manifold, so walls are never
merged. Its budget is a distance, not a count, so the distance grows step by step until the budget is met; the cut is refused if it
would move the surface more than ``max_share`` of the diagonal. What is left is passed through the same tidy step as the UV-keeping
cut (drop collapsed and folded triangles, close tiny holes)."""

from __future__ import annotations

import time
from typing import Any

import numpy as np
import trimesh

from aro_studio.geometry.simplify_uv import surface_defects, tidy_after_cut


def available() -> bool:
    try:
        import manifold3d  # noqa: F401
    except Exception:  # noqa: BLE001 - optional dependency
        return False
    return True


def cut_closed_surface(
    vertices: np.ndarray,
    faces: np.ndarray,
    target_faces: int,
    *,
    slack: float = 1.15,
    start_share: float = 2e-4,
    max_share: float = 4e-3,
    grow: float = 1.25,
    pre_cut: bool = True,
    lost_distance_share: float = 5e-3,
    max_lost_share: float = 1e-3,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Return (vertices, faces, report). Raises ValueError when the input is not a closed manifold (the caller keeps its own cut).

    Speed (the Dec 22 GPU run spent 16 of its 21 minutes here): most of the time goes into Manifold's first passes over the full
    surface. So (1) a far larger surface is first thinned by meshoptimizer within a quarter of its mean edge length, too little to
    join two walls a voxel apart, and (2) the first distance is estimated from the surface area and the budget (measured: about
    0.08 x area / distance^2 triangles are left) instead of climbing to it from a tiny one. On the 7.5M-triangle stand-in: 69 s -> 17 s,
    same result (2 edges shared by 3+ triangles, surface within 0.07% of its size for 99% of points).

    Lost parts: Manifold's distance is not a limit on how far the surface moves. Past a point it deletes thin or small parts outright
    (the Dec 22 keke cut to 24k lost its number plate and most of its rear bumper: 2% of the surface ended up more than 0.6% of the
    model's size from the cut). So after every step the cut is checked against points spread over the ORIGINAL surface; when more
    than ``max_lost_share`` of them are farther than ``lost_distance_share`` of the diagonal from it, that step is undone and the cut
    stops there, over budget if need be (``stopped_to_keep_parts``)."""
    import manifold3d as m3

    t0 = time.perf_counter()
    v = np.ascontiguousarray(vertices, dtype=np.float32)
    f = np.ascontiguousarray(faces, dtype=np.uint32)
    diag = float(np.linalg.norm(v.max(0) - v.min(0)))
    faces_in = len(f)
    probe = trimesh.sample.sample_surface(trimesh.Trimesh(v, f, process=False), 20_000, seed=0)[0]
    pre: dict[str, Any] = {}
    v0, f0 = v, f
    if pre_cut and len(f) > 4 * target_faces:
        v2, f2, pre = _thin(v, f, diag)
        if len(f2) < len(f):
            # a quarter of an edge is too little to join two walls only when edges are short next to the gap between them (the
            # GPU's millions of triangles); on a coarser surface (the 189k-triangle keke) it merges them: then it is not used
            before = surface_defects(trimesh.Trimesh(v, f, process=False))["non_manifold_edges"]
            after = surface_defects(trimesh.Trimesh(v2, f2, process=False))["non_manifold_edges"]
            pre["non_manifold_edges_added"] = int(after - before)
            _, dist, _ = trimesh.proximity.closest_point(trimesh.Trimesh(v2, f2, process=False), probe)
            pre_lost = float((np.asarray(dist) > lost_distance_share * diag).mean())
            pre["lost_share"] = round(pre_lost, 5)
            # a quarter of the MEAN edge is a lot for a small part made of short edges: it can shrink a plate to nothing
            if after - before <= max(10, len(f2) // 10_000) and pre_lost <= max_lost_share:
                v, f = v2, f2
            else:
                pre["used"] = False
    guard = max_lost_share < 1.0  # 1.0: no guard (a distant LOD may lose small parts; the check costs seconds a step)

    def build(vv: np.ndarray, ff: np.ndarray) -> Any:
        try:
            mm = m3.Manifold(m3.Mesh(vert_properties=vv, tri_verts=ff))
        except Exception as e:  # noqa: BLE001 - manifold3d raises its own error for an open or self-touching surface
            raise ValueError(f"not a closed manifold surface ({e})") from e
        if mm.num_tri() == 0 or mm.status() != m3.Error.NoError:
            raise ValueError(f"not a closed manifold surface ({mm.status()})")
        return mm

    man = build(v, f)
    lost = lost_share(man, probe, lost_distance_share * diag) if guard else 0.0
    if guard and lost > max_lost_share and f is not f0:
        # Manifold can drop a piece of the thinned surface that it reads as broken: start again from the full surface
        v, f = v0, f0
        pre["used"] = False
        man = build(v, f)
        lost = lost_share(man, probe, lost_distance_share * diag)
    area = float(trimesh.Trimesh(v, f, process=False).area)
    tol, steps = min(max(start_share * diag, float(np.sqrt(0.06 * area / max(target_faces, 1)))), max_share * diag), 0
    stopped = False
    while man.num_tri() > target_faces * slack and tol <= max_share * diag:
        nxt = man.simplify(tol)
        nxt_lost = lost_share(nxt, probe, lost_distance_share * diag) if guard else 0.0
        if nxt_lost > max(max_lost_share, lost):
            stopped = True
            break
        man, lost = nxt, nxt_lost
        steps += 1
        tol *= grow
    m = man.to_mesh()
    out = trimesh.Trimesh(
        np.asarray(m.vert_properties[:, :3], dtype=np.float64), np.asarray(m.tri_verts, dtype=np.int64), process=False
    )
    tidy, rep = tidy_after_cut(out)
    return (
        np.asarray(tidy.vertices),
        np.asarray(tidy.faces),
        {
            "faces_in": int(faces_in),
            "pre_cut": pre,
            "faces_out": int(len(tidy.faces)),
            "target_faces": int(target_faces),
            "met_budget": bool(len(tidy.faces) <= target_faces * slack),
            "stopped_to_keep_parts": stopped,
            "lost_share": round(lost, 5),
            "last_distance_share": round(tol / grow / diag, 6) if steps else 0.0,
            "steps": steps,
            "seconds": round(time.perf_counter() - t0, 1),
            "defects": surface_defects(tidy),
            "tidy": {k: rep[k] for k in ("triangles_dropped", "holes_closed")},
        },
    )


def lost_share(man: Any, probe: np.ndarray, distance: float) -> float:
    """Share of ``probe`` points (spread over the original surface) farther than ``distance`` from the Manifold ``man``: parts that
    the cut deleted or moved far."""
    m = man.to_mesh()
    cut = trimesh.Trimesh(
        np.asarray(m.vert_properties[:, :3], dtype=np.float64), np.asarray(m.tri_verts), process=False
    )
    if len(cut.faces) == 0:
        return 1.0
    _, d, _ = trimesh.proximity.closest_point(cut, probe)
    return float((np.asarray(d) > distance).mean())


def _thin(v: np.ndarray, f: np.ndarray, diag: float) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """meshoptimizer's plain cut, limited to a quarter of the mean edge length; unchanged when meshoptimizer is not installed."""
    import ctypes

    from aro_studio.geometry.simplify_uv import _lib

    if _lib() is None:
        return v, f, {"skipped": "meshoptimizer is not installed"}
    from meshoptimizer.simplifier import lib  # type: ignore[import-not-found,unused-ignore]

    t0 = time.perf_counter()
    e = v[f[:, [1, 2, 0]]] - v[f]
    mean_edge = float(np.linalg.norm(e.reshape(-1, 3), axis=1).mean())
    fn = lib.meshopt_simplify
    fn.restype = ctypes.c_size_t
    fn.argtypes = [
        ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint), ctypes.c_size_t, ctypes.POINTER(ctypes.c_float),
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_float, ctypes.c_uint, ctypes.POINTER(ctypes.c_float),
    ]  # fmt: skip
    ib = np.ascontiguousarray(f.ravel(), dtype=np.uint32)
    dst = np.empty_like(ib)
    err = ctypes.c_float(0.0)

    def ptr(a: np.ndarray, t: Any) -> Any:
        return a.ctypes.data_as(ctypes.POINTER(t))

    n = fn(ptr(dst, ctypes.c_uint), ptr(ib, ctypes.c_uint), ib.size, ptr(v, ctypes.c_float), len(v), 12, 0,
           0.25 * mean_edge / max(diag, 1e-12), 0, ctypes.byref(err))  # fmt: skip
    out = dst[: int(n)].reshape(-1, 3)
    used, inv = np.unique(out, return_inverse=True)
    return (
        np.ascontiguousarray(v[used]),
        np.ascontiguousarray(inv.reshape(-1, 3), dtype=np.uint32),
        {"faces_after": int(len(out)), "seconds": round(time.perf_counter() - t0, 1)},
    )
