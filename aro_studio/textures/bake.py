"""Texture projection and baking (spec §15): rasterise UV space and project colour from a source mesh."""

from __future__ import annotations

import io
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import trimesh
from PIL import Image
from scipy import ndimage
from scipy.spatial import cKDTree

from aro_studio.core.errors import InvalidInputError
from aro_studio.core.tm import vertex_colors

ALLOWED_RESOLUTIONS = (512, 1024, 2048, 4096)


NEIGHBOURS = 8  # source vertices considered per texel when matching the facing direction
FACING_MIN_COS = (
    0.2  # a source vertex "faces the same way" when the angle between the normals is under about 78 degrees
)


def rasterize_uv_positions(meshes: list[trimesh.Trimesh], size: int) -> tuple[np.ndarray, np.ndarray]:
    """For every texel covered by a triangle, return the interpolated 3D position.

    Returns (positions[size,size,3], coverage[size,size] bool). V is flipped so the image origin is
    top-left as glTF expects (v=0 is the top row).
    """
    pos, cov, _ = rasterize_uv_positions_normals(meshes, size)
    return pos, cov


RASTER_CHUNK_TEXELS = 4_000_000  # texel tests per vectorised batch: bounds the memory of one batch to some hundred MB


def rasterize_uv_positions_normals(
    meshes: list[trimesh.Trimesh], size: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """As :func:`rasterize_uv_positions`, plus the normal of the triangle that covers each texel (size,size,3).

    Triangles are tested in batches of similar bounding-box size, all texels of a batch at once, so a 200k-triangle mesh at 4096 px
    takes seconds rather than the minutes of a per-triangle loop. A texel's centre is inside a triangle when all three barycentric
    coordinates are >= 0 (tiny tolerance), as before; where UV islands overlap, the triangle that comes later wins.
    """
    pos = np.zeros((size, size, 3), dtype=np.float64)
    nrm = np.zeros((size, size, 3), dtype=np.float64)
    cov = np.zeros((size, size), dtype=bool)
    order = np.zeros((size, size), dtype=np.int64) - 1  # global triangle number that painted each texel
    base = 0
    for mesh in meshes:
        uv = getattr(mesh.visual, "uv", None)
        if uv is None:
            raise InvalidInputError("Baking needs UVs: unwrap the mesh first.")
        uv = np.asarray(uv, dtype=np.float64)
        faces = np.asarray(mesh.faces, dtype=np.int64)
        if len(faces) == 0:
            continue
        px = np.stack([uv[:, 0] * size, (1.0 - uv[:, 1]) * size], axis=1)  # pixel coords, y down
        verts = np.asarray(mesh.vertices, dtype=np.float64)
        face_normals = np.asarray(mesh.face_normals, dtype=np.float64)
        tri = px[faces]  # (F,3,2)
        lo = np.floor(tri.min(1)).astype(np.int64)
        hi = np.ceil(tri.max(1)).astype(np.int64)
        lo = np.clip(lo, 0, size - 1)
        hi = np.clip(hi, 0, size - 1)
        w = hi[:, 0] - lo[:, 0] + 1
        h = hi[:, 1] - lo[:, 1] + 1
        p0, p1, p2 = tri[:, 0], tri[:, 1], tri[:, 2]
        den = (p1[:, 1] - p2[:, 1]) * (p0[:, 0] - p2[:, 0]) + (p2[:, 0] - p1[:, 0]) * (p0[:, 1] - p2[:, 1])
        ok = (np.abs(den) >= 1e-12) & (hi[:, 0] >= lo[:, 0]) & (hi[:, 1] >= lo[:, 1])
        idx = np.nonzero(ok)[0]
        # batch triangles by box size rounded up to a power of two, so padding a box to its batch's size at most quadruples it
        bucket_w = 1 << np.ceil(np.log2(np.maximum(w, 1))).astype(np.int64)
        bucket_h = 1 << np.ceil(np.log2(np.maximum(h, 1))).astype(np.int64)
        batches = []
        for bw_, bh_ in sorted({(int(x), int(y)) for x, y in zip(bucket_w[idx], bucket_h[idx], strict=True)}):
            sel = idx[(bucket_w[idx] == bw_) & (bucket_h[idx] == bh_)]
            step = max(1, RASTER_CHUNK_TEXELS // (bw_ * bh_))
            batches += [(sel[k : k + step], bw_, bh_) for k in range(0, len(sel), step)]
        for b, bw, bh in batches:
            xs = lo[b, 0][:, None, None] + np.arange(bw)[None, None, :] + 0.5  # (B,1,bw)
            ys = lo[b, 1][:, None, None] + np.arange(bh)[None, :, None] + 0.5  # (B,bh,1)
            q0, q1, q2, dd = p0[b], p1[b], p2[b], den[b]
            a = (
                (q1[:, 1] - q2[:, 1])[:, None, None] * (xs - q2[:, 0][:, None, None])
                + (q2[:, 0] - q1[:, 0])[:, None, None] * (ys - q2[:, 1][:, None, None])
            ) / dd[:, None, None]
            c1 = (
                (q2[:, 1] - q0[:, 1])[:, None, None] * (xs - q2[:, 0][:, None, None])
                + (q0[:, 0] - q2[:, 0])[:, None, None] * (ys - q2[:, 1][:, None, None])
            ) / dd[:, None, None]
            c2 = 1.0 - a - c1
            xi = np.broadcast_to(xs - 0.5, a.shape).astype(np.int64)
            yi = np.broadcast_to(ys - 0.5, a.shape).astype(np.int64)
            inside = (a >= -1e-6) & (c1 >= -1e-6) & (c2 >= -1e-6) & (xi <= size - 1) & (yi <= size - 1)
            inside &= (xi <= hi[b, 0][:, None, None]) & (yi <= hi[b, 1][:, None, None])
            bi, ri, ci = np.nonzero(inside)
            if len(bi) == 0:
                continue
            fb = faces[b]
            fa, fc1, fc2 = a[bi, ri, ci], c1[bi, ri, ci], c2[bi, ri, ci]
            P = fa[:, None] * verts[fb[bi, 0]] + fc1[:, None] * verts[fb[bi, 1]] + fc2[:, None] * verts[fb[bi, 2]]
            ty, tx = yi[bi, ri, ci], xi[bi, ri, ci]
            gid = base + b[bi]
            # later triangles win where UV islands overlap: keep, per texel, the write with the highest triangle number
            srt = np.argsort(gid, kind="stable")
            ty, tx, gid, P, fn = ty[srt], tx[srt], gid[srt], P[srt], face_normals[b[bi]][srt]
            flat = ty * size + tx
            _, last = np.unique(flat[::-1], return_index=True)  # one write per texel: its highest triangle number
            keep = len(flat) - 1 - last
            ty, tx, gid, P, fn = ty[keep], tx[keep], gid[keep], P[keep], fn[keep]
            newer = gid > order[ty, tx]
            ty, tx, gid, P, fn = ty[newer], tx[newer], gid[newer], P[newer], fn[newer]
            pos[ty, tx] = P
            nrm[ty, tx] = fn
            order[ty, tx] = gid
            cov[ty, tx] = True
        base += len(faces)
    return pos, cov, nrm


def dilate(image: np.ndarray, coverage: np.ndarray, padding: int) -> np.ndarray:
    """Bleed covered texel colours outward by ``padding`` px to hide seams under mip-mapping."""
    if padding <= 0 or coverage.all():
        return image
    dist, (iy, ix) = ndimage.distance_transform_edt(~coverage, return_indices=True)
    out = image.copy()
    fill = (~coverage) & (dist <= padding)
    out[fill] = image[iy[fill], ix[fill]]
    return out


BLEND_RADIUS = 2.0  # neighbours up to this many times the nearest agreeing one's distance are blended


@dataclass(frozen=True)
class ColourSource:
    """Coloured points on a source surface to bake from: positions (N,3), unit normals (N,3) and RGB colours (N,3) uint8."""

    points: np.ndarray
    normals: np.ndarray
    colours: np.ndarray

    @staticmethod
    def concat(sources: list[ColourSource]) -> ColourSource:
        return ColourSource(
            np.concatenate([s.points for s in sources]),
            np.concatenate([s.normals for s in sources]),
            np.concatenate([s.colours for s in sources]),
        )


TEXTURE_SOURCE_MAX_PX = (
    2048  # a textured source is sampled at up to this resolution (~1-3M points: seconds, and some hundred MB)
)


def colour_source(mesh: trimesh.Trimesh, image: Image.Image | np.ndarray | None = None) -> ColourSource:
    """The colours a source part carries, as points: its vertex colours, or with ``image`` one point per covered texel of its texture.

    A textured source (a model whose colour lives in an image, like TRELLIS.2's per-texel bake or an uploaded textured model) keeps
    its detail this way: the target bake blends texel-sized samples instead of a few colours at the corners of large triangles.
    """
    if image is None:
        vc = vertex_colors(mesh)
        if vc is None:
            raise InvalidInputError("The source mesh has no vertex colours to bake.")
        return ColourSource(
            np.asarray(mesh.vertices, dtype=np.float64), np.asarray(mesh.vertex_normals, dtype=np.float64), vc[:, :3]
        )
    img = image if isinstance(image, Image.Image) else Image.fromarray(np.asarray(image))
    size = min(TEXTURE_SOURCE_MAX_PX, max(img.size))
    rgb = np.asarray(img.convert("RGB").resize((size, size), Image.Resampling.LANCZOS))
    pos, cov, nrm = rasterize_uv_positions_normals([mesh], size)
    return ColourSource(pos[cov], nrm[cov], rgb[cov])


def bake_color_texture(
    targets: list[trimesh.Trimesh],
    source: trimesh.Trimesh | ColourSource,
    size: int = 1024,
    padding: int = 4,
    fallback_color: tuple[int, int, int] = (128, 128, 128),
) -> tuple[bytes, dict]:
    """Project vertex colours from ``source`` onto the UV space of ``targets``: a blend of the nearest source vertices that face the same way.

    The facing check matters for thin parts (a canopy, a seat back, a mudguard): there the nearest vertex is often on the other side
    of the sheet, whose colour (usually a dark inside) would otherwise blot the outside. Among the ``NEIGHBOURS`` nearest source
    vertices the closest one whose normal agrees with the texel's surface is used; the plain nearest one when none agrees.

    Returns (png_bytes, stats). ``source`` is a mesh with vertex colours, or a :class:`ColourSource` (see :func:`colour_source`).
    """
    if size not in ALLOWED_RESOLUTIONS:
        raise InvalidInputError(f"Texture resolution must be one of {ALLOWED_RESOLUTIONS}.")
    src = source if isinstance(source, ColourSource) else colour_source(source)
    colors = src.colours
    pos, cov, nrm = rasterize_uv_positions_normals(targets, size)
    img = np.empty((size, size, 3), dtype=np.uint8)
    img[:] = fallback_color
    facing_fixed = 0.0
    if cov.any():
        tree = cKDTree(src.points)
        k = min(NEIGHBOURS, len(src.points))
        dist, idx = tree.query(pos[cov], k=k)
        if k == 1:
            dist, idx = dist[:, None], idx[:, None]
        agree = (src.normals[idx] * nrm[cov][:, None, :]).sum(-1) > FACING_MIN_COS
        first = np.where(agree.any(1), agree.argmax(1), 0)  # neighbours come nearest first
        rows = np.arange(len(idx))
        # Blend the neighbours that face the same way, weighted by inverse distance, instead of copying the single nearest one:
        # one colour per nearest vertex paints the surface in Voronoi cells (the "blotchy" hexagon pattern seen on the keke's back
        # on Dec 20), and loses the detail that lies between the source vertices. Only neighbours about as close as the nearest
        # agreeing one take part, so a colour from across an edge or a thin sheet does not bleed in.
        use = agree.copy()
        use[rows, first] = True
        d0 = dist[rows, first][:, None]
        use &= dist <= d0 * BLEND_RADIUS + 1e-9
        w = np.where(use, 1.0 / np.maximum(dist, 1e-9) ** 2, 0.0)
        w /= w.sum(1, keepdims=True)
        blended = (colors[idx].astype(np.float64) * w[..., None]).sum(1)
        img[cov] = np.clip(np.rint(blended), 0, 255).astype(np.uint8)
        max_dist = float(dist[rows, first].max())
        facing_fixed = float((first > 0).mean())
    else:
        max_dist = 0.0
    img = dilate(img, cov, padding)
    buf = io.BytesIO()
    Image.fromarray(img, "RGB").save(buf, "PNG", optimize=True)
    return buf.getvalue(), {
        "size": size,
        "coverage": float(cov.mean()),
        "max_projection_distance": max_dist,
        "padding": padding,
        "facing_fixed_share": facing_fixed,
    }


def bake_attribute_maps(
    mesh: trimesh.Trimesh,
    sample: Callable[[np.ndarray], dict[str, np.ndarray]],
    size: int,
    padding: int = 8,
) -> tuple[dict[str, np.ndarray], dict]:
    """Texture maps of ``mesh``'s UV layout, filled texel by texel from a function of the 3D point.

    ``sample(points (N,3))`` returns named attributes in 0..1, each (N,C) or (N,), such as a generator's colour field (TRELLIS.2's voxel
    attributes). Every texel covered by a triangle is sampled at its own 3D point, so the maps hold as much detail as the field has, not
    one value per vertex. Uncovered texels near a chart take its edge colour (``padding`` px), so mip-mapping shows no dark seams.
    Returns ({name: uint8 (size,size,C)}, stats).
    """
    pos, cov, _ = rasterize_uv_positions_normals([mesh], size)
    attrs = sample(pos[cov]) if cov.any() else {}
    maps: dict[str, np.ndarray] = {}
    for name, val in attrs.items():
        val = np.asarray(val, dtype=np.float64)
        val = val[:, None] if val.ndim == 1 else val
        img = np.zeros((size, size, val.shape[1]), dtype=np.uint8)
        img[cov] = np.clip(np.rint(val * 255.0), 0, 255).astype(np.uint8)
        maps[name] = dilate(img, cov, padding)
    return maps, {"size": size, "coverage": float(cov.mean()), "texels": int(cov.sum()), "padding": padding}
