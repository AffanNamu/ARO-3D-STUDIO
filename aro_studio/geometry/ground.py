"""Ground clean-up and thin-part protection for AI-generated meshes (docs/cto/08-3d-quality-plan.md, phase 4).

**Ground layer.** Single-image engines (TripoSG, TRELLIS, Hunyuan) often add a thin ground disc or plate under the object, even
when the photo shows no floor. Sometimes it is a separate piece, sometimes it is fused to the wheels, legs or base. It is found
from how full each thin horizontal slice of the model is, seen from above:

* a ground layer is a slice at the very bottom that covers a large part of the footprint, **with the slices just above it
  much emptier** (wheels or legs, then air);
* a real flat base (a crate, a cabinet, a building) has walls rising from it, so the slices above stay full and nothing is cut;
* a flat object (a rug, a manhole cover) is skipped altogether.

Everything below the layer's top is removed, together with any loose piece left at ground level. The callers skip categories
whose base is real (buildings, roads, bridges).

**Thin parts.** Taubin smoothing at 40 iterations rounds off and shrinks rods: mirror stalks, handlebars, poles and chair
legs. ``thin_part_weights`` finds rod-like vertices (the far side is close behind them, and the surface wraps around them),
so smoothing can be applied less there. Thin flat panels are left at full smoothing.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import trimesh
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.spatial import cKDTree

SLICE = 0.01  # slice thickness, as a share of the object's height
MAX_LAYER = 0.06  # a ground layer is at most this thick (share of height)
MIN_LAYER_COVER = 0.25  # ... and covers at least this share of the footprint box
EMPTY_ABOVE = 0.4  # the slices above the layer are at most this full, relative to the layer
ABOVE_SLICES = 4  # how many slices above the layer must stay that empty
FLAT_OBJECT = 0.15  # height below this share of the longest horizontal side: a flat object, never cut
GRID = 160


@dataclass
class GroundLayer:
    found: bool
    cut_height: float | None = None  # absolute height on the up axis; everything below it is ground
    layer_cover: float = 0.0  # share of the footprint box the layer covers
    above_cover: float = 0.0  # fullness of the slices above it, relative to the layer
    reason: str = ""
    profile: list[float] = field(
        default_factory=list
    )  # fullness per slice from the bottom (share of the footprint box)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _slice_cover(xz: np.ndarray, tris: np.ndarray, lo: np.ndarray, cell: float, shape: tuple[int, int]) -> np.ndarray:
    """Filled top-down coverage mask of the triangles ``tris`` (indices into ``xz``)."""
    img = Image.new("L", (shape[1], shape[0]), 0)
    d = ImageDraw.Draw(img)
    p = (xz - lo) / cell
    for t in tris:
        pts = [tuple(p[i]) for i in t]
        d.polygon(pts, fill=1, outline=1)
    return ndimage.binary_fill_holes(np.asarray(img, dtype=bool))


def find_ground_layer(meshes: list[trimesh.Trimesh], up: int = 1) -> GroundLayer:
    """Where a ground layer under the object ends, if there is one (see the module docstring)."""
    verts = [np.asarray(m.vertices, dtype=np.float64) for m in meshes if len(m.faces)]
    if not verts:
        return GroundLayer(False, reason="no geometry")
    allv = np.concatenate(verts)
    y = allv[:, up]
    y0, h = float(y.min()), float(np.ptp(y))
    hz = [a for a in range(3) if a != up]
    ext = np.ptp(allv[:, hz], axis=0)
    if h <= 0 or ext.max() <= 0:
        return GroundLayer(False, reason="degenerate bounds")
    if h < FLAT_OBJECT * ext.max():
        return GroundLayer(False, reason="flat object: its base is the object")
    lo = allv[:, hz].min(axis=0)
    cell = float(ext.max()) / GRID
    shape = (int(np.ceil(ext[1] / cell)) + 2, int(np.ceil(ext[0] / cell)) + 2)
    box_cells = float(np.ceil(ext[0] / cell) * np.ceil(ext[1] / cell))

    n_slices = int(round((MAX_LAYER + SLICE * (ABOVE_SLICES + 1)) / SLICE)) + 1
    top = y0 + n_slices * SLICE * h
    per_mesh = []
    for m in meshes:
        if not len(m.faces):
            continue
        fy = np.asarray(m.vertices)[np.asarray(m.faces)][:, :, up]
        low = np.where(fy.min(axis=1) <= top)[0]
        per_mesh.append(
            (np.asarray(m.vertices)[:, hz], np.asarray(m.faces)[low], fy.min(axis=1)[low], fy.max(axis=1)[low])
        )
    cover = []
    for k in range(n_slices):
        a, b = y0 + k * SLICE * h, y0 + (k + 1) * SLICE * h
        mask = np.zeros(shape, dtype=bool)
        for xz, faces, fmin, fmax in per_mesh:
            hit = faces[(fmax >= a) & (fmin <= b)]
            if len(hit):
                mask |= _slice_cover(xz, hit, lo, cell, shape)
        cover.append(float(mask.sum()) / box_cells)
    profile = [round(c, 3) for c in cover]
    layer_slices = int(round(MAX_LAYER / SLICE))
    layer = max(cover[:layer_slices])
    if layer < MIN_LAYER_COVER:
        return GroundLayer(False, layer_cover=round(layer, 3), reason="nothing broad at the bottom", profile=profile)
    for k in range(1, layer_slices + 1):
        above = cover[k : k + ABOVE_SLICES]
        if len(above) == ABOVE_SLICES and max(above) <= EMPTY_ABOVE * layer:
            return GroundLayer(
                True,
                cut_height=y0 + (k + 0.5) * SLICE * h,
                layer_cover=round(layer, 3),
                above_cover=round(max(above) / layer, 3),
                reason="a thin, broad layer at the bottom with little above it: ground, not object",
                profile=profile,
            )
    return GroundLayer(
        False, layer_cover=round(layer, 3), reason="the object rises from its base: a real base, kept", profile=profile
    )


def cut_below(
    mesh: trimesh.Trimesh, height: float, up: int = 1, debris_height: float | None = None
) -> tuple[trimesh.Trimesh, int]:
    """Drop every triangle wholly below ``height``, then any loose piece that lies wholly below ``debris_height``
    (and is not the largest piece). Returns (new mesh, triangles removed)."""
    v = np.asarray(mesh.vertices)
    fy = v[np.asarray(mesh.faces)][:, :, up]
    keep = fy.max(axis=1) > height
    if debris_height is not None and keep.any():
        sub = np.where(keep)[0]
        merged = mesh.copy()  # raw engine output may not share vertices yet: join them so pieces are found correctly
        merged.merge_vertices()
        adj = merged.face_adjacency
        adj = adj[keep[adj[:, 0]] & keep[adj[:, 1]]]
        comps = trimesh.graph.connected_components(adj, nodes=sub, min_len=1)
        if len(comps) > 1:
            biggest = max(range(len(comps)), key=lambda i: len(comps[i]))
            for i, c in enumerate(comps):
                if i != biggest and fy[c].max() <= debris_height:
                    keep[c] = False
    removed = int((~keep).sum())
    if not removed:
        return mesh.copy(), 0
    out = mesh.copy()
    out.update_faces(keep)
    out.remove_unreferenced_vertices()
    return out, removed


def thin_part_weights(mesh: trimesh.Trimesh, *, thickness: float = 0.012, floor: float = 0.2) -> np.ndarray:
    """Per vertex, how much smoothing to apply (``floor``..1). Low on rod-like parts thinner than ``thickness`` × the
    object's diagonal: mirrors' stalks, poles, legs, handles. Thin flat panels keep full smoothing (it does not shrink them)."""
    v = np.asarray(mesh.vertices, dtype=np.float64)
    n = len(v)
    if n == 0:
        return np.ones(0)
    nrm = np.asarray(mesh.vertex_normals, dtype=np.float64)
    diag = float(np.linalg.norm(np.ptp(v, axis=0)))
    r = thickness * diag
    tree = cKDTree(v)
    thin = np.zeros(n, dtype=bool)
    half = np.zeros(n)  # about half the local thickness, where thin
    # 1. thin: probe straight inwards. In a thin part, a point a little way in is already nearer the far side (whose normal
    #    faces the other way) than the near one. Independent of how densely the surface is sampled.
    for depth in (0.35 * r, 0.7 * r, r):
        dist, j = tree.query(v - nrm * depth, k=1)
        hit = (~thin) & (np.einsum("nd,nd->n", nrm, nrm[j]) < -0.3) & (dist < 0.9 * depth)
        half[hit] = depth / 2
        thin |= hit
    # 2. rod-like, not a sheet: from the middle of the part, step sideways in 8 directions. Inside a rod (mirror stalk,
    #    handlebar, pole, leg) some step meets the surface that wraps round it, facing sideways; inside a panel every step
    #    meets the panel's own faces, facing up or down. Panels hardly shrink under Taubin smoothing; rods do.
    idx = np.where(thin)[0]
    if len(idx):
        pn = nrm[idx]
        helper = np.where(np.abs(pn[:, :1]) < 0.9, np.array([[1.0, 0, 0]]), np.array([[0, 1.0, 0]]))
        t1 = np.cross(pn, helper)
        t1 /= np.linalg.norm(t1, axis=1, keepdims=True)
        t2 = np.cross(pn, t1)
        centre = v[idx] - pn * half[idx][:, None]
        rod = np.zeros(len(idx), dtype=bool)
        for ang in np.radians(np.arange(0, 360, 45)):
            d = np.cos(ang) * t1 + np.sin(ang) * t2
            _, j = tree.query(centre + d * (1.6 * half[idx])[:, None], k=1)
            rod |= np.abs(np.einsum("nd,nd->n", nrm[j], pn)) < 0.5
        thin[idx[~rod]] = False
    w = np.where(thin, floor, 1.0)
    # average over the mesh's edges: no crease where smoothing stops, and isolated specks on a panel fade out
    edges = np.asarray(mesh.edges_unique)
    if len(edges):
        for _ in range(2):
            s = np.zeros(n)
            c = np.zeros(n)
            np.add.at(s, edges[:, 0], w[edges[:, 1]])
            np.add.at(s, edges[:, 1], w[edges[:, 0]])
            np.add.at(c, edges[:, 0], 1)
            np.add.at(c, edges[:, 1], 1)
            w = np.where(c > 0, (s + w) / (c + 1), w)
    return np.clip(w, floor, 1.0)
