"""Mesh doctor: inspect, repair, re-check (engineering spec sections 2.2 and 6).

The Studio already finds defects (``inspect_mesh``, the validator). Until now it reported them and exported the mesh anyway. The doctor
closes that loop for ONE part mesh:

1. ``diagnose``: a ranked defect list. Each defect says what can be done about it: a named repair, a closed-shell rebuild, or nothing
   automatic (``needs_user``).
2. ``light_repair``: the cheap, shape-preserving fixes the Studio already has (duplicates, degenerates, over-shared edges, small holes,
   winding).
3. ``rebuild_closed_shell``: for AI meshes made of open, doubled sheets (TRELLIS.2, single-view engines) the light fixes cannot close the
   surface or stop faces crossing each other. The surface is voxelised, its inside filled, re-meshed with marching cubes, pulled back onto
   the original surface, and simplified with manifold3d, whose simplification keeps the surface closed. Measured on the Dec 19 keke
   (23,349 triangles): 142 pieces, 150 holes and 12,383 crossing face pairs became one closed piece with no holes and 4 crossing pairs,
   while the surface moved about 1 cm on average.
4. ``run_doctor``: inspect, repair, inspect again, at most ``max_rounds`` rounds. A round is kept only if it lowers the defect score; a
   rebuild is kept only if the surface moved less than ``max_shape_change`` of the model's size. Every round is reported.

Colours are not carried by the rebuilt mesh: in the AI pipeline the texture is baked afterwards from the cleaned full-resolution version,
which the rebuild stays close to. Called on its own, use ``textures.bake.bake_color_texture`` with ``colour_source`` of the original.

Licences: scikit-image (BSD-3-Clause), scipy (BSD-3-Clause), manifold3d (Apache-2.0). Both optional at import: without them the rebuild
is reported as unavailable and only light repairs run.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import trimesh
from scipy import ndimage
from scipy.spatial import cKDTree

from aro_studio.core.enums import Severity
from aro_studio.geometry import ops
from aro_studio.geometry.inspect import inspect_mesh

# What each inspect issue costs in the defect score, and what fixes it. Issues not listed (scale, orientation, pivot, polycount) belong
# to other pipeline steps and are not the doctor's to fix.
_WEIGHT = {
    Severity.CRITICAL.value: 100.0,
    Severity.MAJOR.value: 10.0,
    Severity.MINOR.value: 1.0,
    Severity.INFO.value: 0.0,
}
_ACTION = {
    "empty_mesh": "needs_user",
    "nan_vertices": "light_repair",
    "degenerate_faces": "light_repair",
    "duplicate_faces": "light_repair",
    "invalid_normals": "light_repair",
    "inconsistent_winding": "light_repair",
    "inverted": "light_repair",
    "non_manifold": "light_repair",
    "holes": "light_repair",
    "disconnected_components": "rebuild",
    "self_intersections": "rebuild",
}
_RANK = {"critical": 0, "major": 1, "minor": 2, "info": 3}
# ``inspect_mesh`` rates self-intersections minor whatever their number. On AI meshes they are the main defect: when a large share of the
# faces cut through other faces the "surface" is a pile of sheets. Rated by share here (the quality score uses the same limits).
CROSSING_MAJOR = 0.002
CROSSING_CRITICAL = 0.05


@dataclass
class Defect:
    id: str
    severity: str
    count: int
    message: str
    action: str  # light_repair | rebuild | needs_user

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Diagnosis:
    defects: list[Defect]
    score: float  # weighted defect score, 0 = clean (lower is better)
    summary: dict[str, Any]

    @property
    def clean(self) -> bool:
        return not any(d.severity in ("critical", "major") for d in self.defects)

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "clean": self.clean,
            "summary": self.summary,
            "defects": [d.to_dict() for d in self.defects],
        }


@dataclass
class DoctorRound:
    round: int
    action: str
    kept: bool
    score_before: float
    score_after: float
    seconds: float
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class DoctorResult:
    mesh: trimesh.Trimesh
    before: Diagnosis
    after: Diagnosis
    rounds: list[DoctorRound]
    status: str  # clean | improved | unchanged
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "rounds": [asdict(r) for r in self.rounds],
            "notes": self.notes,
        }


def _welded(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """Geometry only, vertices welded by position: UV and normal seams must not count as holes or loose pieces."""
    w = trimesh.Trimesh(
        np.asarray(mesh.vertices, dtype=np.float64), np.asarray(mesh.faces, dtype=np.int64), process=False
    )
    w.merge_vertices()
    return w


def diagnose(mesh: trimesh.Trimesh, *, intersection_budget_s: float = 30.0) -> Diagnosis:
    """Ranked geometry defects of one part mesh, worst first."""
    rep = inspect_mesh(_welded(mesh), check_intersections=True, intersection_budget_s=intersection_budget_s)
    defects: list[Defect] = []
    for issue in rep.issues:
        if issue.id not in _ACTION:
            continue
        sev = issue.severity.value if hasattr(issue.severity, "value") else str(issue.severity)
        if issue.id == "self_intersections":
            share = issue.count / max(rep.face_count, 1)
            sev = "critical" if share > CROSSING_CRITICAL else ("major" if share > CROSSING_MAJOR else sev)
        defects.append(Defect(issue.id, sev, int(issue.count), issue.message, _ACTION[issue.id]))
    defects.sort(key=lambda d: (_RANK.get(d.severity, 9), -d.count))
    faces = max(rep.face_count, 1)
    si = rep.self_intersections or {}
    # The score grows with how MUCH is wrong, not only what kind: 3 holes are better than 150.
    score = sum(_WEIGHT.get(d.severity, 0.0) * (1.0 + np.log10(max(d.count, 1))) for d in defects)
    summary = {
        "faces": rep.face_count,
        "pieces": rep.component_count,
        "holes": rep.hole_count,
        "open_edges": rep.boundary_edges,
        "non_manifold_edges": rep.nonmanifold_edges,
        "watertight": rep.is_watertight,
        "winding_consistent": rep.is_winding_consistent,
        "crossing_pairs": si.get("intersecting_pairs"),
        "crossing_share": round(float(si.get("intersecting_pairs") or 0) / faces, 4),
        "intersections_checked": si.get("status"),
    }
    return Diagnosis(defects, round(float(score), 2), summary)


def light_repair(mesh: trimesh.Trimesh, *, max_hole_edges: int = 60) -> tuple[trimesh.Trimesh, list[dict]]:
    """Shape-preserving fixes: invalid and duplicate geometry, over-shared edges, small holes, winding."""
    out = mesh
    reports = []
    for fn, kw in (
        (ops.remove_invalid, {}),
        (ops.remove_degenerate, {}),
        (ops.remove_duplicate_faces, {}),
        (ops.remove_non_manifold, {}),
        (ops.fill_holes, {"max_hole_edges": max_hole_edges}),
        (ops.fix_normals, {}),
    ):
        out, r = fn(out, **kw)
        reports.append({"op": r.op, "faces_before": r.faces_before, "faces_after": r.faces_after, **r.details})
    return out, reports


def rebuild_available() -> tuple[bool, str]:
    try:
        import manifold3d  # noqa: F401
        import skimage.measure  # noqa: F401
    except ImportError as e:  # pragma: no cover - depends on the install
        return False, f"closed-shell rebuild needs scikit-image and manifold3d ({e.name} is not installed)"
    return True, ""


def _surface_kdtree(mesh: trimesh.Trimesh, spacing: float) -> cKDTree:
    """Dense points on the original surface, for pulling the rebuilt surface back onto it. Points, not triangles, keep memory flat."""
    n = int(np.clip(mesh.area / max(spacing, 1e-6) ** 2, 50_000, 1_500_000))
    pts, _ = trimesh.sample.sample_surface(mesh, n, seed=7)
    return cKDTree(np.vstack([pts, np.asarray(mesh.vertices)]))


def rebuild_closed_shell(
    mesh: trimesh.Trimesh,
    *,
    target_faces: int,
    voxels_long_side: int = 260,
    sigma: float = 1.0,
    snap_voxels: float = 2.5,
    smooth_iterations: int = 3,
) -> tuple[trimesh.Trimesh, dict[str, Any]]:
    """One closed, consistently wound surface around the mesh, at about ``target_faces`` triangles.

    ``voxels_long_side`` sets the grid: 260 gives 1 cm voxels on a 2.6 m keke (about 45 s and under 2 GB on CPU). The surface is grown by
    one voxel so thin sheets close, filled, smoothed (``sigma`` voxels), re-meshed, then each vertex is pulled back onto the original
    surface when it is within ``snap_voxels`` voxels of it, so the growth does not thicken the model.
    """
    import manifold3d as mf
    from skimage import measure

    t0 = time.perf_counter()
    w = _welded(mesh)
    pitch = float(max(w.extents)) / float(voxels_long_side)
    grid = w.voxelized(pitch)
    pad = 3
    shell = np.pad(ndimage.binary_dilation(grid.matrix, iterations=1), pad)
    solid = ndimage.binary_fill_holes(shell)
    field_ = ndimage.gaussian_filter(solid.astype(np.float32), sigma)
    verts, faces, _, _ = measure.marching_cubes(field_, 0.5)
    origin = np.asarray(grid.transform)[:3, 3]
    dense = trimesh.Trimesh((verts - pad) * pitch + origin, faces, process=True)
    dense, _ = ops.remove_small_components(dense, 0.01)
    dense_faces = len(dense.faces)
    # pull back onto the original surface (fade out with distance, so far-off parts of the shell are left where they are)
    tree = _surface_kdtree(w, pitch / 3.0)
    dist, idx = tree.query(dense.vertices)
    weight = np.clip(1.0 - dist / (snap_voxels * pitch), 0.0, 1.0)[:, None]
    dense.vertices = dense.vertices + weight * (tree.data[idx] - dense.vertices)

    man = mf.Manifold(
        mf.Mesh(vert_properties=np.asarray(dense.vertices, np.float32), tri_verts=np.asarray(dense.faces, np.uint32))
    )
    if man.num_tri() == 0:
        raise ValueError(f"the re-meshed surface was not accepted as closed by manifold3d ({man.status()})")
    lo, hi, tol, simple = 1e-5 * pitch, 5.0 * pitch, 0.0, man
    for _ in range(24):  # tolerance search for the triangle budget
        tol = float(np.sqrt(lo * hi))
        simple = man.simplify(tol)
        n = simple.num_tri()
        if abs(n - target_faces) <= 0.05 * target_faces:
            break
        lo, hi = (tol, hi) if n > target_faces else (lo, tol)
    mm = simple.to_mesh()
    out = trimesh.Trimesh(
        np.asarray(mm.vert_properties, dtype=np.float64)[:, :3], np.asarray(mm.tri_verts), process=False
    )
    out, _ = ops.remove_small_components(out, 0.01)  # specks of shell the simplification split off
    if smooth_iterations:
        out, _ = ops.smooth(out, iterations=smooth_iterations, protect_thin=True)
    out, _ = ops.fix_normals(out)
    return out, {
        "voxel_m": round(pitch, 4),
        "dense_faces": dense_faces,
        "faces": len(out.faces),
        "simplify_tolerance_m": round(tol, 4),
        "genus": int(simple.genus()),
        "seconds": round(time.perf_counter() - t0, 1),
    }


def shape_change(a: trimesh.Trimesh, b: trimesh.Trimesh, samples: int = 20_000) -> dict[str, float]:
    """How far surface ``a`` lies from surface ``b`` (metres): mean, 95th percentile, max, both ways, sampled points to the other surface."""
    pa, _ = trimesh.sample.sample_surface(a, samples, seed=3)
    pb, _ = trimesh.sample.sample_surface(b, samples, seed=4)
    _, da, _ = trimesh.proximity.closest_point(
        b, pa
    )  # point to surface, not point to point: sampling gaps are not shape change
    _, db, _ = trimesh.proximity.closest_point(a, pb)
    d = np.concatenate([da, db])
    return {
        "mean_m": round(float(d.mean()), 4),
        "p95_m": round(float(np.percentile(d, 95)), 4),
        "max_m": round(float(d.max()), 4),
    }


def run_doctor(
    mesh: trimesh.Trimesh,
    *,
    max_rounds: int = 3,
    target_faces: int | None = None,
    allow_rebuild: bool = True,
    max_shape_change: float = 0.015,
    rebuild_min_crossing_share: float = 0.002,
    intersection_budget_s: float = 30.0,
) -> DoctorResult:
    """Inspect, repair, re-inspect, at most ``max_rounds`` rounds (1 to 5). Never makes the mesh worse: a round that does not lower the
    defect score is discarded, and a rebuild that moves the surface more than ``max_shape_change`` x the model's longest side (95th
    percentile) is discarded too."""
    max_rounds = int(np.clip(max_rounds, 1, 5))
    notes: list[str] = []
    before = diagnose(mesh, intersection_budget_s=intersection_budget_s)
    cur, cur_diag = mesh, before
    rounds: list[DoctorRound] = []
    tried: set[str] = set()
    size = float(max(_welded(mesh).extents)) if len(mesh.faces) else 0.0
    for i in range(1, max_rounds + 1):
        if cur_diag.clean:
            break
        wants_rebuild = any(d.action == "rebuild" for d in cur_diag.defects) or (
            (cur_diag.summary.get("crossing_share") or 0) > rebuild_min_crossing_share
        )
        if "light_repair" not in tried:
            action = "light_repair"
        elif wants_rebuild and allow_rebuild and "rebuild" not in tried:
            ok, why = rebuild_available()
            if not ok:
                notes.append(why)
                break
            action = "rebuild"
        else:
            break
        tried.add(action)
        if action == "rebuild":
            tried.discard("light_repair")  # a rebuilt surface gets its own light repair round
        t0 = time.perf_counter()
        details: dict[str, Any] = {}
        try:
            if action == "light_repair":
                cand, details["ops"] = light_repair(cur)
            else:
                cand, details["rebuild"] = rebuild_closed_shell(cur, target_faces=int(target_faces or len(cur.faces)))
                change = shape_change(cand, cur)
                details["shape_change"] = change
                if size and change["p95_m"] > max_shape_change * size:
                    rounds.append(
                        DoctorRound(
                            i,
                            action,
                            False,
                            cur_diag.score,
                            cur_diag.score,
                            round(time.perf_counter() - t0, 1),
                            details,
                        )
                    )
                    notes.append(
                        f"rebuild discarded: the surface moved {change['p95_m'] * 100:.1f} cm (95th percentile), more than "
                        f"{max_shape_change:.1%} of the model's size; this mesh needs a different method (regenerate, or a person)"
                    )
                    continue
        except Exception as e:  # a failed repair must never cost the user the model
            rounds.append(
                DoctorRound(
                    i,
                    action,
                    False,
                    cur_diag.score,
                    cur_diag.score,
                    round(time.perf_counter() - t0, 1),
                    {"error": str(e)},
                )
            )
            notes.append(f"{action} failed: {e}")
            continue
        cand_diag = diagnose(cand, intersection_budget_s=intersection_budget_s)
        kept = cand_diag.score < cur_diag.score
        rounds.append(
            DoctorRound(i, action, kept, cur_diag.score, cand_diag.score, round(time.perf_counter() - t0, 1), details)
        )
        if kept:
            cur, cur_diag = cand, cand_diag
    status = "clean" if cur_diag.clean else ("improved" if cur_diag.score < before.score else "unchanged")
    for d in cur_diag.defects:
        if d.severity in ("critical", "major"):
            notes.append(f"still there after repair: {d.id} ({d.count}), {d.message}")
    return DoctorResult(cur, before, cur_diag, rounds, status, notes)


def doctor_op(mesh: trimesh.Trimesh, **params: Any) -> tuple[trimesh.Trimesh, ops.OpReport]:
    """Pipeline operation wrapper (``geometry.pipeline.PART_OPS``): same contract as the other ops."""
    allowed = {"max_rounds", "target_faces", "allow_rebuild", "max_shape_change"}
    res = run_doctor(mesh, **{k: v for k, v in params.items() if k in allowed})
    d = res.to_dict()
    return res.mesh, ops._report(
        "mesh_doctor",
        mesh,
        res.mesh,
        status=d["status"],
        diagnosis_before=d["before"],
        diagnosis_after=d["after"],
        rounds=d["rounds"],
        warnings=list(res.notes),
    )
