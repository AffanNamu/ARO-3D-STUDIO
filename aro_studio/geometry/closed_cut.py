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
    grow: float = 1.6,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Return (vertices, faces, report). Raises ValueError when the input is not a closed manifold (the caller keeps its own cut)."""
    import manifold3d as m3

    t0 = time.perf_counter()
    v = np.ascontiguousarray(vertices, dtype=np.float32)
    f = np.ascontiguousarray(faces, dtype=np.uint32)
    diag = float(np.linalg.norm(v.max(0) - v.min(0)))
    try:
        man = m3.Manifold(m3.Mesh(vert_properties=v, tri_verts=f))
    except Exception as e:  # noqa: BLE001 - manifold3d raises its own error for an open or self-touching surface
        raise ValueError(f"not a closed manifold surface ({e})") from e
    if man.num_tri() == 0 or man.status() != m3.Error.NoError:
        raise ValueError(f"not a closed manifold surface ({man.status()})")
    tol, steps = start_share * diag, 0
    while man.num_tri() > target_faces * slack and tol <= max_share * diag:
        man = man.simplify(tol)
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
            "faces_in": int(len(f)),
            "faces_out": int(len(tidy.faces)),
            "target_faces": int(target_faces),
            "met_budget": bool(len(tidy.faces) <= target_faces * slack),
            "last_distance_share": round(tol / grow / diag, 6) if steps else 0.0,
            "steps": steps,
            "seconds": round(time.perf_counter() - t0, 1),
            "defects": surface_defects(tidy),
            "tidy": {k: rep[k] for k in ("triangles_dropped", "holes_closed")},
        },
    )
