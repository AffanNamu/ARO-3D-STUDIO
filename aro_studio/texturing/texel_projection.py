"""Colour a UV-unwrapped mesh straight from one or more photos, texel by texel (docs/cto/08-3d-quality-plan.md, phase 1).

The older path (``projection.py`` → vertex colours → ``textures/bake.py`` nearest-vertex bake) can never be sharper than the vertex
spacing, and each texel takes the colour of one nearby vertex, so plates, text, headlights and decals are lost even where the photo
shows them clearly. Here every texel of the final texture is looked up in the photo(s) directly:

1. **Texel samples.** Every triangle is rasterised in UV space: each covered texel gets its 3D position, its interpolated normal and
   the triangle it belongs to.
2. **Camera per view.** The camera whose silhouette best matches the view's cut-out (``camera.fit_camera``: orthographic or
   perspective at a few distances, refined to 1°; or a given camera / a hint that limits the search), then the silhouette's tight
   box fitted onto the cut-out's tight box (as ``projection.py``). A view whose best overlap is under ``camera.MIN_IOU`` is not
   projected at all: a photo that does not line up smears.
3. **Visibility on surfaces, not points.** The mesh is drawn into a face-index buffer in the photo's pixel space, nearest triangle
   last. A texel is visible when the triangle drawn at its pixel is its own, or lies no more than a small tolerance in front of it.
4. **Weighted sampling.** Bilinear colour from the photo, weighted by how squarely the surface faces the camera, by the distance from
   the cut-out's edge (the matte fringe and dark outlines are the main source of smears), and by the view's own weight (the user's
   photo outranks a generated view).
5. **Blend.** Where one view clearly dominates a texel (3×), it is used alone so detail is not averaged away; otherwise the weighted
   mean.
6. **What no view saw.** Mirrored across the left-right plane for symmetric objects (only from texels a view really saw), then filled
   from the nearest coloured texels *in 3D* (so UV seams cannot leak colour between unrelated parts).

The report says, per texel, how much was observed, mirrored and filled. Nothing here generates content.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, cast

import numpy as np
import trimesh
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.spatial import cKDTree

from aro_studio.core.errors import InvalidInputError
from aro_studio.texturing import camera as cam

EDGE_NO_WEIGHT_PX = 3.0  # texels that land this close to the cut-out's edge get no weight
EDGE_FULL_WEIGHT_PX = 14.0  # ... and full weight from here inwards
FACING_MIN = 0.12
DOMINANT = 3.0
VIS_MAX_SIDE = 1400  # the face-index buffer's longest side (the photo is sampled at full resolution)
FILL_NEIGHBOURS = 32  # coloured texels consulted when filling a texel no view saw
BASE_FULL_TRUST = (
    0.35  # with a base texture: a texel whose summed view weight reaches this takes the views' colour alone
)


@dataclass
class View:
    """One image of the object: RGBA with the cut-out in alpha."""

    image: Image.Image
    weight: float = 1.0
    camera: tuple | None = (
        None  # (azimuth, elevation[, distance in object radii]) if known; distance None = orthographic
    )
    azimuth_hint_deg: float | None = None  # search around this azimuth (generated views)
    name: str = "photo"


@dataclass
class ViewReport:
    name: str
    azimuth_deg: float
    elevation_deg: float
    silhouette_iou: float
    texels_seen: float
    camera_distance: float | None = None  # in object radii; None = orthographic
    rejected: bool = False  # the photo did not line up with the model (overlap under camera.MIN_IOU): not projected


@dataclass
class TexelProjectionReport:
    size: int
    coverage: float  # share of the texture covered by triangles
    observed_share: float  # of covered texels: coloured from at least one view
    mirrored_share: float
    filled_share: float
    views: list[ViewReport] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------------------------------------------------
# UV-space rasterisation


def rasterize_uv(meshes: list[trimesh.Trimesh], size: int) -> dict[str, np.ndarray]:
    """For every texel covered by a triangle: 3D position, unit normal, global face index. V is flipped (glTF: v=0 is the top row)."""
    pos = np.zeros((size, size, 3), dtype=np.float64)
    nrm = np.zeros((size, size, 3), dtype=np.float64)
    fid = np.full((size, size), -1, dtype=np.int64)
    base = 0
    for mesh in meshes:
        uv = getattr(mesh.visual, "uv", None)
        if uv is None or len(uv) != len(mesh.vertices):
            raise InvalidInputError("Texel projection needs UVs: unwrap the mesh first.")
        px = np.stack([np.asarray(uv)[:, 0] * size, (1.0 - np.asarray(uv)[:, 1]) * size], axis=1)
        verts = np.asarray(mesh.vertices, dtype=np.float64)
        vn = np.asarray(mesh.vertex_normals, dtype=np.float64)
        faces = np.asarray(mesh.faces)
        for i, f in enumerate(faces):
            p0, p1, p2 = px[f[0]], px[f[1]], px[f[2]]
            x0 = int(max(0, np.floor(min(p0[0], p1[0], p2[0]))))
            x1 = int(min(size - 1, np.ceil(max(p0[0], p1[0], p2[0]))))
            y0 = int(max(0, np.floor(min(p0[1], p1[1], p2[1]))))
            y1 = int(min(size - 1, np.ceil(max(p0[1], p1[1], p2[1]))))
            if x1 < x0 or y1 < y0:
                continue
            den = (p1[1] - p2[1]) * (p0[0] - p2[0]) + (p2[0] - p1[0]) * (p0[1] - p2[1])
            if abs(den) < 1e-12:
                continue
            xs, ys = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
            a = ((p1[1] - p2[1]) * (xs - p2[0]) + (p2[0] - p1[0]) * (ys - p2[1])) / den
            b = ((p2[1] - p0[1]) * (xs - p2[0]) + (p0[0] - p2[0]) * (ys - p2[1])) / den
            c = 1.0 - a - b
            inside = (a >= -1e-6) & (b >= -1e-6) & (c >= -1e-6)
            if not inside.any():
                continue
            sl = (slice(y0, y1 + 1), slice(x0, x1 + 1))
            a, b, c = a[inside][:, None], b[inside][:, None], c[inside][:, None]
            pos[sl][inside] = a * verts[f[0]] + b * verts[f[1]] + c * verts[f[2]]
            nrm[sl][inside] = a * vn[f[0]] + b * vn[f[1]] + c * vn[f[2]]
            fid[sl][inside] = base + i
        base += len(faces)
    cov = fid >= 0
    ln = np.linalg.norm(nrm, axis=-1, keepdims=True)
    nrm = np.where(ln > 0, nrm / np.where(ln == 0, 1, ln), 0)
    return {"pos": pos, "normal": nrm, "face": fid, "coverage": cov}


# ---------------------------------------------------------------------------------------------------------------------
# One view


def _camera_for(mesh: trimesh.Trimesh, alpha: np.ndarray, view: View) -> cam.Camera:
    if view.camera is not None:
        c = tuple(view.camera)
        return cam.Camera(float(c[0]), float(c[1]), (float(c[2]) if len(c) > 2 and c[2] is not None else None))
    # a generated view: search only near the azimuth it was asked for (a symmetric object matches its mirror view equally well)
    return cam.fit_camera(mesh, alpha, azimuth_hint_deg=view.azimuth_hint_deg)


def _face_index_buffer(
    mesh: trimesh.Trimesh, xy: np.ndarray, depth: np.ndarray, to_px, w: int, h: int, scale: float
) -> np.ndarray:
    """Face index drawn at each pixel (-1 = none), nearest triangle drawn last (painter's algorithm, no anti-aliasing).
    ``xy`` are the vertices' image-plane coordinates, ``depth`` their nearness to the camera (larger = nearer)."""
    faces = np.asarray(mesh.faces)
    px, py = to_px(xy)
    px, py = px * scale, py * scale
    order = np.argsort(depth[faces].mean(axis=1))
    img = Image.new("RGB", (max(1, int(round(w * scale))), max(1, int(round(h * scale)))), (0, 0, 0))
    d = ImageDraw.Draw(img)
    for i in order:
        f = faces[i]
        k = int(i) + 1
        d.polygon(
            [(px[f[0]], py[f[0]]), (px[f[1]], py[f[1]]), (px[f[2]], py[f[2]])],
            fill=(k & 255, (k >> 8) & 255, (k >> 16) & 255),
        )
    a = np.asarray(img, dtype=np.int64)
    return (a[..., 0] | (a[..., 1] << 8) | (a[..., 2] << 16)) - 1


def _project_view(
    mesh: trimesh.Trimesh, tex: dict[str, np.ndarray], view: View
) -> tuple[np.ndarray, np.ndarray, ViewReport]:
    """Per covered texel: colour (n,3) and weight (n,) from this view. A fitted camera whose silhouette overlap is under
    ``camera.MIN_IOU`` gives no weight at all (the view is reported as rejected)."""
    rgba = np.asarray(view.image.convert("RGBA"))
    alpha = rgba[..., 3] > 127
    if alpha.sum() < 100:
        raise InvalidInputError(f"The cut-out of view '{view.name}' is empty.")
    rgb = rgba[..., :3].astype(np.float32)
    h, w = alpha.shape
    ys, xs = np.where(alpha)
    x0, x1, y0, y1 = float(xs.min()), float(xs.max()), float(ys.min()), float(ys.max())

    camera = _camera_for(mesh, alpha, view)
    cov = tex["coverage"]
    pos = tex["pos"][cov]
    if camera.iou == camera.iou and camera.iou < cam.MIN_IOU:
        rep = ViewReport(
            view.name, camera.azimuth_deg, camera.elevation_deg, camera.iou, 0.0, camera.distance, rejected=True
        )
        return np.zeros((len(pos), 3), np.float32), np.zeros(len(pos)), rep

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    centre, radius = cam.frame(verts)
    vxy = cam.project(verts, centre, radius, camera)
    lo, hi = vxy.min(axis=0), vxy.max(axis=0)
    span = np.maximum(hi - lo, 1e-12)

    def to_px(xy: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return x0 + (xy[:, 0] - lo[0]) / span[0] * (x1 - x0), y1 - (xy[:, 1] - lo[1]) / span[1] * (y1 - y0)

    nrm = tex["normal"][cov]
    face = tex["face"][cov]
    px, py = to_px(cam.project(pos, centre, radius, camera))
    toward = cam.view_direction(camera.azimuth_deg, camera.elevation_deg)
    eye = cam.eye(centre, radius, camera)
    if eye is None:
        to_cam = np.broadcast_to(toward, pos.shape)  # orthographic: one direction for every texel
        vdepth = verts @ toward
    else:
        to_cam = eye - pos
        to_cam = to_cam / np.linalg.norm(to_cam, axis=1, keepdims=True)
        vdepth = -np.linalg.norm(verts - eye, axis=1)

    # visibility: the triangle drawn at the texel's pixel is its own, or not meaningfully in front of it
    scale = min(1.0, VIS_MAX_SIDE / max(w, h))
    fib = _face_index_buffer(mesh, vxy, vdepth, to_px, w, h, scale)
    bx = np.clip((px * scale).astype(int), 0, fib.shape[1] - 1)
    by = np.clip((py * scale).astype(int), 0, fib.shape[0] - 1)
    front = fib[by, bx]
    tri = verts[np.asarray(mesh.faces)]
    diag = 2.0 * radius
    visible = front == face
    other = (~visible) & (front >= 0)
    if other.any():
        # the ray from the texel towards the camera: where does it meet the front triangle's plane?
        fn = mesh.face_normals[front[other]]
        c0 = tri[front[other], 0]
        denom = np.einsum("nd,nd->n", fn, to_cam[other])
        ok = np.abs(denom) > 1e-6
        t = np.where(ok, ((c0 - pos[other]) * fn).sum(axis=1) / np.where(ok, denom, 1), 0.0)
        visible[other] = t <= 0.006 * diag
    facing = (np.einsum("nd,nd->n", nrm, to_cam) - FACING_MIN) / (1.0 - FACING_MIN)
    inside = ndimage.distance_transform_edt(alpha)
    pxi = np.clip(np.round(px).astype(int), 0, w - 1)
    pyi = np.clip(np.round(py).astype(int), 0, h - 1)
    edge = np.clip((inside[pyi, pxi] - EDGE_NO_WEIGHT_PX) / (EDGE_FULL_WEIGHT_PX - EDGE_NO_WEIGHT_PX), 0, 1)
    weight = np.where(visible, np.clip(facing, 0, 1) ** 2 * edge * float(view.weight), 0.0)

    colour = np.zeros((len(pos), 3), dtype=np.float32)
    use = weight > 0
    if use.any():
        colour[use] = np.stack(
            [ndimage.map_coordinates(rgb[..., c], [py[use], px[use]], order=1, mode="nearest") for c in range(3)],
            axis=1,
        )
    iou = camera.iou
    rep = ViewReport(
        view.name,
        camera.azimuth_deg,
        camera.elevation_deg,
        round(float(iou), 4) if iou == iou else -1.0,
        round(float(use.mean()), 4),
        camera.distance,
    )
    return colour, weight, rep


# ---------------------------------------------------------------------------------------------------------------------
# All views


def project_views_to_texture(
    meshes: list[trimesh.Trimesh],
    views: list[View],
    size: int = 1024,
    *,
    symmetric: bool = False,
    padding: int = 4,
    fallback_color: tuple[int, int, int] = (128, 128, 128),
    base: np.ndarray | None = None,
) -> tuple[np.ndarray, TexelProjectionReport]:
    """The base-colour texture (size, size, 3) uint8 for UV-unwrapped ``meshes`` (one atlas), coloured from ``views``.

    ``base`` is an existing texture on the same UVs (the older vertex-colour bake). When given, the views are laid over it: a texel a
    view saw squarely takes the view's colour, one seen at a grazing angle or near the cut-out's edge is blended with ``base``, and a
    texel no view saw (nor its mirror image) keeps ``base`` unchanged. The result is then never worse than ``base`` where the photos
    say nothing, and sharper wherever they do.
    """
    if not views:
        raise InvalidInputError("Texel projection needs at least one view.")
    if base is not None and base.shape[:2] != (size, size):
        raise InvalidInputError(f"The base texture is {base.shape[1]}x{base.shape[0]}, not {size}x{size}.")
    whole = cast(trimesh.Trimesh, trimesh.util.concatenate(meshes)) if len(meshes) > 1 else meshes[0]
    tex = rasterize_uv(meshes, size)
    cov = tex["coverage"]
    n = int(cov.sum())
    img = np.empty((size, size, 3), dtype=np.uint8)
    img[:] = fallback_color
    report = TexelProjectionReport(
        size=size, coverage=round(float(cov.mean()), 4), observed_share=0, mirrored_share=0, filled_share=0
    )
    if n == 0:
        return img, report

    acc = np.zeros((n, 3), dtype=np.float64)
    wsum = np.zeros(n, dtype=np.float64)
    best_w = np.zeros(n, dtype=np.float64)
    best_c = np.zeros((n, 3), dtype=np.float32)
    for v in views:
        c, w, rep = _project_view(whole, tex, v)
        report.views.append(rep)
        acc += c * w[:, None]
        wsum += w
        better = w > best_w
        best_w[better] = w[better]
        best_c[better] = c[better]
    rejected = [r.name for r in report.views if r.rejected]
    if len(rejected) == len(views):
        raise InvalidInputError(
            f"No view lined up with the model (best silhouette overlap under {cam.MIN_IOU:.2f}): nothing was projected."
        )
    if rejected:
        report.notes.append(f"views that did not line up with the model were not projected: {', '.join(rejected)}")
    seen = wsum > 1e-6
    colours = np.zeros((n, 3), dtype=np.float32)
    mean = acc[seen] / wsum[seen, None]
    dominant = best_w[seen] >= DOMINANT * (wsum[seen] - best_w[seen])
    colours[seen] = np.where(dominant[:, None], best_c[seen], mean)
    known = seen.copy()

    pos = tex["pos"][cov]
    diag = float(np.linalg.norm(np.ptp(pos, axis=0)))
    # how much each texel trusts the views over ``base``: full from a modest weight up (a squarely seen texel well inside the cut-out)
    trust = np.clip(wsum / BASE_FULL_TRUST, 0.0, 1.0)
    mirrored = np.zeros(n, dtype=bool)
    if symmetric and seen.any() and (~known).any():
        cx = float((pos[:, 0].min() + pos[:, 0].max()) / 2.0)
        mirror = pos[~known].copy()
        mirror[:, 0] = 2.0 * cx - mirror[:, 0]
        # bounded search: a texel with no seen texel near its mirror point stops early instead of searching the whole tree
        # (unbounded, this query was two thirds of a 2048 px bake on CPU)
        reach = 0.015 * diag
        dist, idx = cKDTree(pos[seen]).query(mirror, distance_upper_bound=reach, workers=-1)
        ok = dist < reach
        todo = np.where(~known)[0][ok]
        src = np.where(seen)[0][idx[ok]]
        colours[todo] = colours[src]
        trust[todo] = trust[src]
        mirrored[todo] = True
        known[todo] = True
        report.notes.append("texels no view saw were mirrored from the opposite side (an inference, not observed)")

    filled = ~known
    if base is not None:
        b = base[cov][:, :3].astype(np.float32)
        colours = b + (colours - b) * trust[:, None]
        if filled.any():
            report.notes.append("texels seen from no view (and not mirrored) kept the base texture")
    elif filled.any() and known.any():
        # nearest coloured surface IN 3D that faces the same way: a back panel must not take the colour of the cabin interior
        # just in front of it, nor a roof the colour of a seat under it
        nrm = tex["normal"][cov]
        known_idx = np.where(known)[0]
        k = min(FILL_NEIGHBOURS, len(known_idx))
        tree = cKDTree(pos[known])
        todo = np.where(filled)[0]
        for start in range(0, len(todo), 200_000):
            part = todo[start : start + 200_000]
            dist, idx = tree.query(pos[part], k=k)
            dist = np.asarray(dist).reshape(len(part), -1)
            idx = np.asarray(idx).reshape(len(part), -1)
            agree = np.einsum("nd,nkd->nk", nrm[part], nrm[known_idx[idx]])
            wts = (np.clip(agree, 0, 1) + 0.02) ** 3 / np.maximum(dist, 1e-6)
            src = colours[known_idx]
            colours[part] = (src[idx] * wts[..., None]).sum(axis=1) / wts.sum(axis=1, keepdims=True)
        report.notes.append(
            "texels seen from no view (and not mirrored) were filled from the nearest coloured surface facing the same way"
        )
    elif filled.any():
        colours[filled] = fallback_color

    img[cov] = np.clip(colours, 0, 255).round().astype(np.uint8)
    from aro_studio.textures.bake import dilate

    img = dilate(img, cov, padding)
    report.observed_share = round(float(seen.mean()), 4)
    report.mirrored_share = round(float(mirrored.mean()), 4)
    report.filled_share = round(float(filled.mean()), 4)
    return img, report
