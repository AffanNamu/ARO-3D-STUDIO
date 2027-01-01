"""Put separately built parts back together where the picture shows them (any-picture plan, stage E; first version).

Each part of a busy picture (house, waterfall, fountain, car) is built on its own, so it comes back at its own size, standing in its
own pose. This puts them back in one scene:

1. Drop crumbs: small pieces that float apart (lamps, specks), found on vertices merged by position, because a textured mesh has
   its vertices split at every texture seam.
2. Turn each part about the vertical axis so its front outline matches its picture (``part_check.best_turn``): the engine builds
   an object in its own upright pose, not turned the way the picture shows it.
3. Size every part with the biggest part's metres per picture pixel (from its box width), place it left or right from the box
   centres, and nearer or further from how low its base sits in the picture (a lower base is nearer, times ``foreshorten``).
4. Stand every part on the ground (y = 0) and add a flat ground slab under all of them.

Measured Dec 31 on the mansion (4 parts built on an A40): outline match after turning, house 0.80 -> 0.83, waterfall 0.63 -> 0.85,
fountain 0.57 -> 0.73, car 0.61 -> 0.84. Still open: parts keep small gaps between them (the waterfall stands a little apart from
the house), the size of small parts is only as good as their box. Lab code: aro-lab/parts-gpu-2026-12-31.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from aro_studio.quality.part_check import best_turn

MIN_PIECE = 0.003  # pieces smaller than this share of a part's surface are dropped
FORESHORTEN = 2.5  # a pixel of height on the ground covers more depth than a pixel of width (first guess, Dec 31)


@dataclass
class BuiltPart:
    name: str
    meshes: list[trimesh.Trimesh]  # as built (glTF axes: +Y up, +Z towards the camera); textures kept
    box_px: tuple[int, int, int, int]  # x0, y0, x1, y1 of the part in the picture
    share_of_subject: float
    alpha: np.ndarray | None = None  # the part's cut-out mask, for the turn
    report: dict[str, Any] = field(default_factory=dict)


def drop_crumbs(mesh: trimesh.Trimesh, min_share: float = MIN_PIECE) -> trimesh.Trimesh:
    """Drop the pieces smaller than ``min_share`` of the mesh's surface; texture islands are not pieces."""
    if len(mesh.faces) == 0:
        return mesh
    q = np.round(np.asarray(mesh.vertices) / max(float(mesh.scale) * 1e-6, 1e-12)).astype(np.int64)
    _, inv = np.unique(q, axis=0, return_inverse=True)
    f = inv.reshape(-1)[np.asarray(mesh.faces)]
    a = np.concatenate([f[:, 0], f[:, 1]])
    b = np.concatenate([f[:, 1], f[:, 2]])
    nv = int(inv.max()) + 1
    n, vlab = connected_components(coo_matrix((np.ones(len(a)), (a, b)), shape=(nv, nv)), directed=False)
    lab = vlab[f[:, 0]]
    area = np.bincount(lab, weights=mesh.area_faces, minlength=n)
    keep = area[lab] >= min_share * area.sum()
    out = mesh.copy()
    out.update_faces(keep)
    out.remove_unreferenced_vertices()
    return out


def _joined(meshes: list[trimesh.Trimesh]) -> trimesh.Trimesh:
    one = trimesh.util.concatenate([trimesh.Trimesh(m.vertices, m.faces, process=False) for m in meshes])
    assert isinstance(one, trimesh.Trimesh)
    return one


def _apply(meshes: list[trimesh.Trimesh], matrix: np.ndarray) -> None:
    for m in meshes:
        m.apply_transform(matrix)


def assemble(
    parts: list[BuiltPart], foreshorten: float = FORESHORTEN, ground: bool = True
) -> trimesh.Scene:
    """One scene with every part placed as in the picture, standing on y = 0; each part's report gets its turn and scale."""
    if not parts:
        raise ValueError("no parts to assemble")
    for p in parts:
        p.meshes = [drop_crumbs(m) for m in p.meshes]
        if p.alpha is not None:
            deg, iou, iou0 = best_turn(_joined(p.meshes), p.alpha)
            p.report.update(turn_deg=deg, outline_match=round(iou, 3), outline_match_unturned=round(iou0, 3))
            if deg:
                _apply(p.meshes, trimesh.transformations.rotation_matrix(np.radians(deg), [0.0, 1.0, 0.0]))
    main = max(parts, key=lambda p: p.share_of_subject)
    mb = _joined(main.meshes).bounds
    mx0, _, mx1, main_base = main.box_px
    m_per_px = float(mb[1][0] - mb[0][0]) / max(mx1 - mx0, 1)
    main_cx = (mx0 + mx1) / 2
    main_depth = float(mb[1][2] - mb[0][2])
    scene = trimesh.Scene()
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for p in parts:
        b = _joined(p.meshes).bounds
        x0, _, x1, base = p.box_px
        if p is main:
            s, tx, tz = 1.0, -(b[0][0] + b[1][0]) / 2, -(b[0][2] + b[1][2]) / 2
        else:
            s = (x1 - x0) * m_per_px / max(float(b[1][0] - b[0][0]), 1e-9)
            tx = ((x0 + x1) / 2 - main_cx) * m_per_px - s * (b[0][0] + b[1][0]) / 2
            tz = (base - main_base) * m_per_px * foreshorten - s * (b[0][2] + b[1][2]) / 2 + main_depth / 2
        mat = np.diag([s, s, s, 1.0])
        mat[:3, 3] = [tx, -s * b[0][1], tz]
        p.report.update(scale=round(s, 4))
        for i, m in enumerate(p.meshes):
            g = m.copy()
            g.apply_transform(mat)
            scene.add_geometry(g, node_name=f"ARO_{p.name}_{i}", geom_name=f"{p.name}_{i}")
            lo, hi = np.minimum(lo, g.bounds[0]), np.maximum(hi, g.bounds[1])
    if ground:
        span = float((hi - lo).max())
        pad = 0.08 * span
        slab = trimesh.creation.box((hi[0] - lo[0] + 2 * pad, 0.01 * span, hi[2] - lo[2] + 2 * pad))
        slab.apply_translation([(lo[0] + hi[0]) / 2, -0.005 * span, (lo[2] + hi[2]) / 2])
        slab.visual = trimesh.visual.ColorVisuals(slab, face_colors=[150, 150, 145, 255])
        scene.add_geometry(slab, node_name="ARO_ground", geom_name="ground")
    return scene
