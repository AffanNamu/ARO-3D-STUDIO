"""Put pictures (a sign, a stripe) on spots that a person marked on a textured model.

Automatic routes failed on our engine's Dec 22 keke: copying the photo needs the model to line up with the photo (it doesn't closely
enough: the windscreen came out smeared), and guessing which dark marks are streaks painted the red rear lamps yellow. Here a person
marks each spot (a point on the surface, which way the picture faces, its size), so nothing is guessed:

1. ``clean``: inside the spot (plus a small margin) the base colour becomes the paint around it, so the engine's streaks there go.
   Only texels facing the spot's way are touched; everything outside the spots stays exactly as it was (the report counts it).
2. the picture goes on a thin piece of surface of its own (``Decal_<name>``), laid on the model a few millimetres above it and
   following its curve, with its own sharp texture and see-through background. So it is sharp whatever the model's texture size
   (our keke's maps give about 230 texels a metre: a 10 cm high sign would be 23 texels tall), and the model's shine stays.

The picture reads the right way round seen from outside: its right-hand side is on the viewer's right when looking at the spot.
``mirror`` flips it, for the far side of a vehicle where a stripe should point the same way relative to the front."""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import trimesh
from PIL import Image
from scipy.spatial import cKDTree

from aro_studio.core.tm import as_mesh

# how squarely a surface must face the spot's way to count as part of it: the engine's surface is a fine staircase where a panel
# creases, so a crease's steps face well off the panel's way (on the Dec 22 keke a streak along the side crease faced 0.0-0.5 off)
FACING = 0.15
MAX_PICTURE_SIDE = 4096
MAX_PICTURE_BYTES = 16_000_000


@dataclass
class DecalSpot:
    name: str
    centre: tuple[float, float, float]
    normal: tuple[float, float, float]  # outward, the way the picture faces
    width_m: float
    height_m: float
    up: tuple[float, float, float] = (0.0, 1.0, 0.0)
    image: Image.Image | None = None  # RGBA; None = clean only
    mirror: bool = False
    clean: bool = True
    clean_pad_m: float = 0.03  # cleaned beyond the picture on each side
    depth_m: float = 0.08  # how far in front of / behind the spot's plane the surface may lie
    offset_m: float = 0.003  # the picture's surface floats this far above the model
    paint: tuple[int, int, int] | None = (
        None  # the paint colour, picked by the person; None = the ring's most common colour
    )
    extra: dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> DecalSpot:
        img = d.get("image_png_base64")
        image = None
        if img:
            raw = base64.b64decode(img, validate=True)
            if len(raw) > MAX_PICTURE_BYTES:
                raise ValueError(
                    f"the picture is {len(raw) / 1e6:.1f} MB; the limit is {MAX_PICTURE_BYTES / 1e6:.0f} MB"
                )
            with Image.open(io.BytesIO(raw)) as probe:  # size check before decoding the pixels
                if max(probe.size) > MAX_PICTURE_SIDE:
                    raise ValueError(
                        f"the picture is {probe.size[0]}x{probe.size[1]}; the limit is {MAX_PICTURE_SIDE} a side"
                    )
            image = Image.open(io.BytesIO(raw)).convert("RGBA")
        return DecalSpot(
            name=str(d["name"]),
            centre=tuple(float(x) for x in d["centre"]),  # type: ignore[arg-type]
            normal=tuple(float(x) for x in d["normal"]),  # type: ignore[arg-type]
            width_m=float(d["width_m"]),
            height_m=float(d["height_m"]),
            up=tuple(float(x) for x in d.get("up", (0.0, 1.0, 0.0))),  # type: ignore[arg-type]
            image=image,
            mirror=bool(d.get("mirror", False)),
            clean=bool(d.get("clean", True)),
            clean_pad_m=float(d.get("clean_pad_m", 0.03)),
            depth_m=float(d.get("depth_m", 0.08)),
            offset_m=float(d.get("offset_m", 0.003)),
            paint=tuple(int(x) for x in d["paint_rgb"]) if d.get("paint_rgb") else None,  # type: ignore[arg-type]
        )

    def frame(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """(centre, outward normal, up, right) with right = the viewer's right when looking at the spot from outside."""
        c = np.asarray(self.centre, dtype=np.float64)
        n = np.asarray(self.normal, dtype=np.float64)
        n /= np.linalg.norm(n)
        u = np.asarray(self.up, dtype=np.float64)
        u = u - (u @ n) * n
        if np.linalg.norm(u) < 1e-6:
            raise ValueError(f"spot {self.name}: 'up' is along the normal")
        u /= np.linalg.norm(u)
        r = np.cross(-n, u)
        return c, n, u, r


def _local(spot: DecalSpot, pos: np.ndarray) -> np.ndarray:
    c, n, u, r = spot.frame()
    d = pos - c
    return np.stack([d @ r, d @ u, d @ n], axis=1)


def spot_mask(spot: DecalSpot, pos: np.ndarray, nrm: np.ndarray, pad: float = 0.0) -> np.ndarray:
    """Surface points (``pos``, normals ``nrm``) inside the spot's box, ``pad`` metres beyond it, facing the spot's way."""
    q = _local(spot, pos)
    _, n, _, _ = spot.frame()
    return (
        (np.abs(q[:, 0]) <= spot.width_m / 2 + pad)
        & (np.abs(q[:, 1]) <= spot.height_m / 2 + pad)
        & (np.abs(q[:, 2]) <= spot.depth_m)
        & (nrm @ n > FACING)
    )


def seen_through_holes(
    body: trimesh.Trimesh, spot: DecalSpot, pos: np.ndarray, nrm: np.ndarray, gap_m: float = 0.003
) -> np.ndarray:
    """Texels in the spot's box on walls that face away from the spot but show from outside anyway: the engine's closed shell has an
    inner wall a millimetre behind the outer one, and where the outer wall has a gap the inner one shows (on the Dec 22 keke a streak
    stayed on the left side this way). A texel counts when the first surface met coming in from outside is within ``gap_m`` of it."""
    _, n, _, _ = spot.frame()
    cand = np.nonzero(spot_mask(spot, pos, -nrm, spot.clean_pad_m))[0]
    out = np.zeros(len(pos), bool)
    if not len(cand):
        return out
    origins = pos[cand] + n * (2 * spot.depth_m)
    hit, ray, tri = body.ray.intersects_location(origins, np.repeat(-n[None], len(cand), axis=0), multiple_hits=False)
    if len(ray):
        ray = np.asarray(ray)
        # the first surface met must itself face away (the inner wall, seen through the gap); met an outer wall first, the texel
        # is hidden behind it, however close
        away = np.asarray(body.face_normals)[np.asarray(tri)] @ n < 0
        near = (np.linalg.norm(hit - pos[cand][ray], axis=1) <= gap_m) & away
        out[cand[ray[near]]] = True
    return out


def clean_texels(
    pos: np.ndarray,
    nrm: np.ndarray,
    colours: np.ndarray,
    spot: DecalSpot,
    ring_m: float = 0.06,
    k: int = 32,
    also: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Colours with the spot (plus its margin) repainted from the paint around it: the texels in a ring outside the spot that are
    close to the ring's main colour, averaged over the ``k`` nearest in 3D, so the fill follows the paint's own gentle shading.
    ``also`` marks more texels to repaint (see :func:`seen_through_holes`). Returns (new colours, mask of the texels changed, report)."""
    inside = spot_mask(spot, pos, nrm, spot.clean_pad_m)
    if also is not None:
        inside = inside | also
    ring = spot_mask(spot, pos, nrm, spot.clean_pad_m + ring_m) & ~inside
    rep: dict[str, Any] = {"texels_in_spot": int(inside.sum()), "texels_in_ring": int(ring.sum())}
    if not inside.any() or ring.sum() < k:
        rep["skipped"] = "the spot or the paint around it is not on the model's surface"
        return colours, np.zeros(len(colours), bool), rep
    rc = colours[ring].astype(np.float64)
    # the paint is the ring's most common colour (coarse bins): a per-channel median lands between paint and the black trims and
    # shadows that a ring often crosses, which gives a colour that is on neither
    # (a thin strip beside a black trim has more trim than paint around it: there the person picks the paint)
    if spot.paint is not None:
        main = np.asarray(spot.paint, dtype=np.float64)
    else:
        bins = (rc // 32).astype(np.int64)
        _, inv, counts = np.unique(bins, axis=0, return_inverse=True, return_counts=True)
        main = np.median(rc[np.asarray(inv).ravel() == int(np.argmax(counts))], axis=0)
    paint = np.linalg.norm(rc - main, axis=1) < 0.15 * 255
    if paint.sum() < k:
        rep["skipped"] = "no clear paint colour around the spot"
        return colours, np.zeros(len(colours), bool), rep
    src_pos, src_col = pos[ring][paint], rc[paint]
    _, j = cKDTree(src_pos).query(pos[inside], k=k)
    new = colours.copy()
    new[inside] = np.clip(np.rint(src_col[j].mean(axis=1)), 0, 255).astype(colours.dtype)
    rep.update(
        paint_rgb=[int(x) for x in np.rint(main)],
        paint_picked=spot.paint is not None,
        ring_paint_share=round(float(paint.mean()), 3),
    )
    return new, inside, rep


def decal_surface(
    body: trimesh.Trimesh, spot: DecalSpot, cell_m: float = 0.01
) -> tuple[trimesh.Trimesh, dict[str, Any]]:
    """A thin piece of surface for the spot's picture: a grid over the spot laid onto ``body`` (the first surface met coming in from
    outside, within ``depth_m`` of the spot's plane either way), lifted ``offset_m`` along the surface, with UVs over the picture. Cells whose corners miss the surface are left out."""
    c, n, u, r = spot.frame()
    nx = max(4, int(np.ceil(spot.width_m / cell_m)))
    ny = max(2, int(np.ceil(spot.height_m / cell_m)))
    gx, gy = np.meshgrid(np.linspace(-0.5, 0.5, nx + 1), np.linspace(-0.5, 0.5, ny + 1))
    plane = c + np.outer(gx.ravel() * spot.width_m, r) + np.outer(gy.ravel() * spot.height_m, u)
    # shoot each grid point in from outside and keep the first surface it meets: a closed shell has an inner wall right behind the
    # outer one (thin parts are double walls), and the nearest point is often on the inner wall, which faces the wrong way
    origins = plane + n * spot.depth_m
    hit, ray, tri = body.ray.intersects_location(
        origins, np.repeat(-n[None], len(origins), axis=0), multiple_hits=False
    )
    closest = plane.copy()
    fn = np.zeros_like(plane)
    ok = np.zeros(len(plane), bool)
    if len(ray):
        ray = np.asarray(ray)
        closest[ray] = hit
        fn[ray] = np.asarray(body.face_normals)[np.asarray(tri)]
        depth = (origins[ray] - hit) @ n
        # the first surface met from outside is the one that shows, whichever way it faces: where the engine's outer wall has a gap,
        # the inner wall behind it (facing in) shows, and the picture must cover it too
        ok[ray] = depth <= 2 * spot.depth_m
    # lift along the spot's way, more where the surface slants away from it, so the gap to the surface is offset_m everywhere
    lifted = closest + np.outer(spot.offset_m / np.clip(np.abs(fn @ n), 0.25, 1.0), n)
    idx = np.arange((nx + 1) * (ny + 1)).reshape(ny + 1, nx + 1)
    a, b, cc, d = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel(), idx[1:, 1:].ravel(), idx[1:, :-1].ravel()
    keep = ok[a] & ok[b] & ok[cc] & ok[d]
    faces = np.concatenate([np.c_[a, b, cc][keep], np.c_[a, cc, d][keep]])
    uu = gx.ravel() + 0.5
    if spot.mirror:
        uu = 1.0 - uu
    uv = np.c_[uu, gy.ravel() + 0.5]  # v up: the picture's top is on the spot's up side
    used = np.unique(faces) if len(faces) else np.zeros(0, int)
    remap = np.zeros(len(uv), int)
    remap[used] = np.arange(len(used))
    mesh = trimesh.Trimesh(lifted[used], remap[faces] if len(faces) else faces, process=False)
    if len(mesh.faces) and float(np.mean(mesh.face_normals @ n)) < 0:
        mesh.faces = mesh.faces[:, ::-1]
    mesh.visual = trimesh.visual.TextureVisuals(uv=uv[used])
    return mesh, {"cells": int(nx * ny), "cells_on_surface": int(keep.sum()), "triangles": int(len(mesh.faces))}


DECAL_PREFIX = "Decal_"


def _texel_points(
    meshes: list[trimesh.Trimesh], size: int, pad_texels: int = 8
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Surface point and normal of every texel of a map shared by ``meshes``, and which texels the meshes reach. Texels just outside
    the UV charts (the padding that keeps mip-maps from mixing charts) take their nearest chart texel's point, so a clean spot near a
    chart's edge is clean in the padding too."""
    from scipy import ndimage

    from aro_studio.textures.bake import rasterize_uv_positions_normals

    pos, cov, nrm = rasterize_uv_positions_normals(meshes, size)
    dist, (iy, ix) = ndimage.distance_transform_edt(~cov, return_indices=True)
    near = (~cov) & (dist <= pad_texels)
    pos[near] = pos[iy[near], ix[near]]
    nrm[near] = nrm[iy[near], ix[near]]
    return pos, nrm, cov | near


def _levels(scene: Any) -> list[tuple[int, dict[str, trimesh.Trimesh], list[Any]]]:
    out = [(0, scene.meshes, scene.manifest.parts)]
    for lod in sorted(scene.manifest.lods, key=lambda x: x.level):
        if lod.level > 0 and lod.level in scene.lod_meshes:
            out.append((lod.level, scene.lod_meshes[lod.level], lod.parts))
    return out


def apply_decals(scene: Any, spots: list[DecalSpot], *, alpha_mode: str = "MASK") -> dict[str, Any]:
    """Clean each marked spot on the model's colour maps, then lay each spot's picture on every LOD as a part of its own.

    Pictures from an earlier run with the same spot name are replaced. The report counts, per colour map, the texels that changed
    and the texels that changed outside every spot's box (always 0: the check is made on the saved maps, so it would show a fault)."""
    from aro_studio.scene.model import MaterialCategory, MaterialDef, PartDef
    from aro_studio.textures import process as tp
    from aro_studio.textures.pipeline import _set_texture

    if not spots:
        raise ValueError("No spots were given.")
    if alpha_mode not in ("MASK", "BLEND"):
        raise ValueError("alpha_mode must be MASK or BLEND")
    names = [s.name for s in spots]
    if len(set(names)) != len(names):
        raise ValueError("Each spot needs its own name.")
    report: dict[str, Any] = {"spots": {s.name: {} for s in spots}, "maps": {}, "warnings": []}

    # drop pictures left by an earlier run for these spots
    for s in spots:
        part = DECAL_PREFIX + s.name
        for _, meshes, parts in _levels(scene):
            meshes.pop(part, None)
            parts[:] = [p for p in parts if p.name != part]
        scene.manifest.materials = [m for m in scene.manifest.materials if m.name != part]

    # 1. clean: per colour map, every mesh (any LOD) that paints it
    users: dict[str, list[tuple[int, trimesh.Trimesh]]] = {}
    for level, meshes, parts in _levels(scene):
        for p in parts:
            mat = scene.manifest.material(p.material)
            tex = mat.textures.get("base_color") if mat else None
            if tex and p.name in meshes and getattr(meshes[p.name].visual, "uv", None) is not None:
                users.setdefault(tex, []).append((level, meshes[p.name]))
    cleaning = [s for s in spots if s.clean]
    for tex_name, ms in users.items() if cleaning else []:
        t = scene.manifest.texture(tex_name)
        img = np.asarray(tp.open_image(scene.texture_data[t.file]).convert("RGBA")).copy()
        size = img.shape[0]
        if img.shape[1] != size:
            report["warnings"].append(f"{tex_name}: map is not square, left as it was")
            continue
        ms = sorted(ms, key=lambda x: -x[0])  # LOD0 last, so its surface wins where layouts overlap
        pos, nrm, reach = _texel_points([m for _, m in ms], size)
        flat = np.nonzero(reach.ravel())[0]
        P, N = pos.reshape(-1, 3)[flat], nrm.reshape(-1, 3)[flat]
        before = img.reshape(-1, 4).copy()
        cols = before[flat, :3].copy()
        allowed = np.zeros(len(flat), bool)
        top = min(lv for lv, _ in ms)  # its surface is the one the texels' points come from where levels share texels
        level_body = as_mesh(
            trimesh.util.concatenate(
                [
                    m
                    for lv, meshes, _ in _levels(scene)
                    if lv == top
                    for k, m in meshes.items()
                    if not k.startswith(DECAL_PREFIX)
                ]
            )
        )
        for s in cleaning:
            cols, changed, rep = clean_texels(P, N, cols, s, also=seen_through_holes(level_body, s, P, N))
            allowed |= changed
            if changed.any():
                report["spots"][s.name].setdefault("clean", {})[tex_name] = rep
        if not allowed.any():
            continue
        out = before.copy()
        out[flat, :3] = cols
        buf = io.BytesIO()
        Image.fromarray(out.reshape(img.shape)).save(buf, "PNG", optimize=True)
        _set_texture(scene, tex_name, buf.getvalue(), "base_color", t.colorspace)
        saved = np.asarray(
            tp.open_image(scene.texture_data[scene.manifest.texture(tex_name).file]).convert("RGBA")
        ).reshape(-1, 4)
        diff = np.any(saved != before, axis=1)
        ok = np.zeros(len(before), bool)
        ok[flat[allowed]] = True
        report["maps"][tex_name] = {
            "texels_changed": int(diff.sum()),
            "texels_changed_outside_spots": int((diff & ~ok).sum()),
            "levels": sorted({lv for lv, _ in ms}),
        }

    # 2. pictures
    for s in spots:
        if s.image is None:
            continue
        part = DECAL_PREFIX + s.name
        buf = io.BytesIO()
        s.image.convert("RGBA").save(buf, "PNG", optimize=True)
        tex = _set_texture(scene, f"decal_{s.name}_basecolor", buf.getvalue(), "base_color", "srgb")
        scene.manifest.materials.append(
            MaterialDef(
                name=part,
                category=MaterialCategory.PAINT,
                base_color=(1.0, 1.0, 1.0, 1.0),
                roughness=0.45,
                alpha_mode=alpha_mode,
                alpha_cutoff=0.5,
                textures={"base_color": tex.name},
            )
        )
        per_level = {}
        for level, meshes, parts in _levels(scene):
            body = [m for k, m in meshes.items() if not k.startswith(DECAL_PREFIX) and len(m.faces)]
            if not body:
                continue
            surface = as_mesh(trimesh.util.concatenate(body))
            mesh, rep = decal_surface(surface, s, cell_m=0.01 * (2 ** min(level, 2)))
            if not len(mesh.faces):
                report["warnings"].append(f"{s.name}: the spot is not on the model's surface at LOD{level}")
                continue
            meshes[part] = mesh
            parts.append(PartDef(name=part, component="body", material=part, mesh_file="", has_uv=True))
            per_level[f"LOD{level}"] = rep
        report["spots"][s.name]["picture"] = per_level
        cover = [r["cells_on_surface"] / max(1, r["cells"]) for r in per_level.values()]
        if cover and min(cover) < 0.9:
            report["warnings"].append(
                f"{s.name}: part of the picture missed the surface (lowest cover {min(cover):.0%})"
            )
    from aro_studio.textures.pipeline import _drop_unused_textures

    _drop_unused_textures(scene)
    scene.refresh_counts()
    return report
