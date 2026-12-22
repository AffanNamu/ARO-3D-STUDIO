"""Move a finished model's own texture onto a new, lighter mesh of the same shape (a high-to-low bake from the model itself).

Cutting a textured engine model while keeping its UVs fails when its atlas is made of thousands of small charts (TRELLIS.2's xatlas
layout: 13,627 charts on the Dec 22 keke): the cut joins corners from different charts, and 1,347 of 40,000 triangles then showed
texture from somewhere else (orange and red patches on the windscreen, light patches on the roof). Here the new mesh gets its own UV
layout, and each of its texels takes the colour of the closest point of the original surface that faces the same way, so a texel on
the outside of a thin panel never takes the colour of the panel's inside. No photo is involved."""

from __future__ import annotations

from typing import Any

import numpy as np
import trimesh
from PIL import Image
from scipy.spatial import cKDTree

from aro_studio.textures.bake import dilate, rasterize_uv_positions_normals


def _closest_on_triangles(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Closest point of each triangle (a,b,c) to p, all (..., 3), and its barycentric weights (..., 3) (Ericson, RTCD 5.1.5)."""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = (ab * ap).sum(-1), (ac * ap).sum(-1)
    bp = p - b
    d3, d4 = (ab * bp).sum(-1), (ac * bp).sum(-1)
    cp = p - c
    d5, d6 = (ab * cp).sum(-1), (ac * cp).sum(-1)
    va = d3 * d6 - d5 * d4
    vb = d5 * d2 - d1 * d6
    vc = d1 * d4 - d3 * d2
    with np.errstate(divide="ignore", invalid="ignore"):
        denom = va + vb + vc
        v = np.where(denom != 0, vb / denom, 0.0)
        w = np.where(denom != 0, vc / denom, 0.0)
        bary = np.stack([1 - v - w, v, w], -1)
        # vertex and edge regions
        e_ab = np.where(d1 - d3 != 0, d1 / (d1 - d3), 0.0)
        e_ac = np.where(d2 - d6 != 0, d2 / (d2 - d6), 0.0)
        e_bc = np.where((d4 - d3) + (d5 - d6) != 0, (d4 - d3) / ((d4 - d3) + (d5 - d6)), 0.0)
    cases = [
        ((d1 <= 0) & (d2 <= 0), np.stack([np.ones_like(d1), 0 * d1, 0 * d1], -1)),
        ((d3 >= 0) & (d4 <= d3), np.stack([0 * d1, np.ones_like(d1), 0 * d1], -1)),
        ((d6 >= 0) & (d5 <= d6), np.stack([0 * d1, 0 * d1, np.ones_like(d1)], -1)),
        ((vc <= 0) & (d1 >= 0) & (d3 <= 0), np.stack([1 - e_ab, e_ab, 0 * d1], -1)),
        ((vb <= 0) & (d2 >= 0) & (d6 <= 0), np.stack([1 - e_ac, 0 * d1, e_ac], -1)),
        ((va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0), np.stack([0 * d1, 1 - e_bc, e_bc], -1)),
    ]
    done = np.zeros(d1.shape, dtype=bool)
    for mask, val in cases:
        m = mask & ~done
        bary[m] = val[m]
        done |= m
    q = bary[..., :1] * a + bary[..., 1:2] * b + bary[..., 2:] * c
    return q, bary


def _sample_bilinear(img: np.ndarray, uv: np.ndarray) -> np.ndarray:
    h, w = img.shape[:2]
    x = np.clip(uv[:, 0] % 1.0 * w - 0.5, 0, w - 1)
    y = np.clip((1.0 - uv[:, 1] % 1.0) * h - 0.5, 0, h - 1)
    x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
    x1, y1 = np.minimum(x0 + 1, w - 1), np.minimum(y0 + 1, h - 1)
    fx, fy = (x - x0)[:, None], (y - y0)[:, None]
    im = img.astype(np.float32)
    im = im[..., None] if im.ndim == 2 else im
    top = im[y0, x0] * (1 - fx) + im[y0, x1] * fx
    bot = im[y1, x0] * (1 - fx) + im[y1, x1] * fx
    return top * (1 - fy) + bot * fy


def source_images(mesh: trimesh.Trimesh) -> dict[str, np.ndarray]:
    """The model's own maps as arrays: base colour (RGB[A]) and, when present, the packed metallic-roughness map."""
    mat = getattr(mesh.visual, "material", None)
    out: dict[str, np.ndarray] = {}
    base = getattr(mat, "baseColorTexture", None) or getattr(mat, "image", None)
    if base is not None:
        out["base_color"] = np.asarray(base.convert("RGBA"))
    mr = getattr(mat, "metallicRoughnessTexture", None)
    if mr is not None:
        out["metallic_roughness"] = np.asarray(mr.convert("RGB"))
    return out


def transfer_maps(
    src: trimesh.Trimesh,
    dst: trimesh.Trimesh,
    size: int,
    *,
    images: dict[str, np.ndarray] | None = None,
    k: int = 16,
    chunk: int = 200_000,
    padding: int = 8,
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """Maps for ``dst``'s own UV layout, each texel sampled from ``src``'s maps (``images``, default: its material's) at the closest
    outward-agreeing point of ``src``."""
    images = source_images(src) if images is None else images
    if not images:
        raise ValueError("the source model has no texture to transfer")
    sv, sf = np.asarray(src.vertices, dtype=np.float64), np.asarray(src.faces)
    suv = np.asarray(getattr(src.visual, "uv", None), dtype=np.float64)
    fn = np.asarray(src.face_normals, dtype=np.float64)
    tri = sv[sf]
    tree = cKDTree(tri.mean(axis=1))
    pos, cov, nrm = rasterize_uv_positions_normals([dst], size)
    p_all, n_all = pos[cov], nrm[cov]
    vals: dict[str, list[np.ndarray]] = {name: [] for name in images}
    flipped = 0
    bad_parts: list[np.ndarray] = []
    for i in range(0, len(p_all), chunk):
        p, n = p_all[i : i + chunk], n_all[i : i + chunk]
        _, cand = tree.query(p, k=k)
        t = tri[cand]
        q, bary = _closest_on_triangles(p[:, None, :], t[:, :, 0], t[:, :, 1], t[:, :, 2])
        d = np.linalg.norm(q - p[:, None, :], axis=-1)
        facing = (fn[cand] * n[:, None, :]).sum(-1)
        cost = d + np.where(facing < 0, 1e3, 0.0)  # a face that looks the other way is the inside of a panel
        best = np.argmin(cost, axis=1)
        rows = np.arange(len(p))
        bad = facing[rows, best] < 0
        flipped += int(bad.sum())
        bad_parts.append(bad)
        f = cand[rows, best]
        uv = (bary[rows, best][:, :, None] * suv[sf[f]]).sum(axis=1)
        for name, img in images.items():
            vals[name].append(_sample_bilinear(img, uv))
    bad_all = np.concatenate(bad_parts) if bad_parts else np.zeros(0, bool)
    good_idx = np.flatnonzero(~bad_all)
    take = None
    if bad_all.any() and len(good_idx):
        # no outward-facing source face nearby (the inside of a panel, a pinched corner): such a texel takes the colour of the
        # closest texel in 3D that found one, instead of the inside's (seen as light specks on the Dec 22 keke's canopy)
        _, j = cKDTree(p_all[good_idx]).query(p_all[bad_all])
        take = good_idx[j]
    maps: dict[str, np.ndarray] = {}
    for name, parts in vals.items():
        v = np.concatenate(parts)
        if take is not None:
            v[bad_all] = v[take]
        img = np.zeros((size, size, v.shape[1]), dtype=np.uint8)
        img[cov] = np.clip(np.rint(v), 0, 255).astype(np.uint8)
        maps[name] = dilate(img, cov, padding)
    return maps, {"size": size, "coverage": float(cov.mean()), "texels": int(cov.sum()), "no_outward_match": flipped}


def with_transferred_texture(
    src: trimesh.Trimesh, dst: trimesh.Trimesh, size: int
) -> tuple[trimesh.Trimesh, dict[str, Any]]:
    """``dst`` with a fresh UV layout (xatlas, MIT) and ``src``'s look baked onto it; the material keeps ``src``'s factors."""
    import xatlas

    vmap, faces, uv = xatlas.parametrize(
        np.asarray(dst.vertices, dtype=np.float32), np.asarray(dst.faces, dtype=np.uint32)
    )
    out = trimesh.Trimesh(np.asarray(dst.vertices)[vmap], faces, process=False)
    out.visual = trimesh.visual.TextureVisuals(uv=uv)
    maps, stats = transfer_maps(src, out, size)
    mat = getattr(src.visual, "material", None)
    kw: dict[str, Any] = {"baseColorTexture": Image.fromarray(maps["base_color"])}
    if "metallic_roughness" in maps:
        kw["metallicRoughnessTexture"] = Image.fromarray(maps["metallic_roughness"])
    for attr in ("metallicFactor", "roughnessFactor", "baseColorFactor", "name"):
        if getattr(mat, attr, None) is not None:
            kw[attr] = getattr(mat, attr)
    out.visual = trimesh.visual.TextureVisuals(uv=uv, material=trimesh.visual.material.PBRMaterial(**kw))
    stats["charts_uv_vertices"] = len(vmap)
    return out, stats


def unwrap(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """``mesh`` with its own UV layout (xatlas, MIT); seam vertices are split, positions unchanged."""
    import xatlas

    vmap, faces, uv = xatlas.parametrize(
        np.asarray(mesh.vertices, dtype=np.float32), np.asarray(mesh.faces, dtype=np.uint32)
    )
    out = trimesh.Trimesh(np.asarray(mesh.vertices)[vmap], faces, process=False)
    out.visual = trimesh.visual.TextureVisuals(uv=uv)
    return out


def uv_chart_crossings(src: trimesh.Trimesh, cut: trimesh.Trimesh) -> int:
    """Triangles of ``cut`` (a UV-keeping cut of ``src``) whose corners come from different UV charts of ``src``: each one shows texture
    from another part of the model. Corners are matched to ``src`` by position and UV; unmatched corners are not counted."""
    import scipy.sparse as sp
    from scipy.sparse.csgraph import connected_components

    f = np.asarray(src.faces)
    n = len(src.vertices)
    r, c = np.r_[f[:, 0], f[:, 1], f[:, 2]], np.r_[f[:, 1], f[:, 2], f[:, 0]]
    _, chart = connected_components(sp.coo_matrix((np.ones(len(r)), (r, c)), shape=(n, n)), directed=False)
    key = np.c_[np.asarray(src.vertices), np.asarray(getattr(src.visual, "uv", None))].round(7)
    lookup = {tuple(row): i for i, row in enumerate(key.tolist())}
    ckey = np.c_[np.asarray(cut.vertices), np.asarray(getattr(cut.visual, "uv", None))].round(7)
    idx = np.array([lookup.get(tuple(row), -1) for row in ckey.tolist()], dtype=np.int64)
    fl = idx[np.asarray(cut.faces)]
    ok = (fl >= 0).all(axis=1)
    lab = chart[fl[ok]]
    return int(((lab[:, 0] != lab[:, 1]) | (lab[:, 1] != lab[:, 2])).sum())


def cut_shape(
    mesh: trimesh.Trimesh, target_faces: int, max_share: float = 0.008
) -> tuple[trimesh.Trimesh, dict[str, Any]]:
    """The shape of ``mesh`` (positions welded across UV seams) cut towards ``target_faces``: Manifold's cut, which never merges the
    two walls of a thin part, as far as it can go within ``max_share`` of the diagonal; meshoptimizer's plain cut plus the tidy step
    when Manifold refuses the surface. The result has no UVs."""
    from aro_studio.geometry import closed_cut
    from aro_studio.geometry.simplify_uv import _weld_ids, tidy_after_cut

    v = np.asarray(mesh.vertices)
    w = _weld_ids(v)
    _, first = np.unique(w, return_index=True)
    vw, fw = v[first], w[np.asarray(mesh.faces)]
    if closed_cut.available():
        try:
            a, b, rep = closed_cut.cut_closed_surface(vw, fw, target_faces, max_share=max_share)
            return trimesh.Trimesh(a, b, process=False), {"method": "manifold", **rep}
        except ValueError as e:
            note = str(e)
    else:
        note = "manifold3d is not installed"
    import ctypes

    from aro_studio.geometry.simplify_uv import _lib

    if _lib() is None:
        raise ValueError(f"no shape cut available ({note}; meshoptimizer is not installed)")
    from meshoptimizer.simplifier import lib  # type: ignore[import-not-found,unused-ignore]

    fn = lib.meshopt_simplify
    fn.restype = ctypes.c_size_t
    fn.argtypes = [
        ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint), ctypes.c_size_t, ctypes.POINTER(ctypes.c_float),
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_float, ctypes.c_uint, ctypes.POINTER(ctypes.c_float),
    ]  # fmt: skip
    ib = np.ascontiguousarray(fw.ravel(), dtype=np.uint32)
    vb = np.ascontiguousarray(vw, dtype=np.float32)
    dst = np.empty_like(ib)
    err = ctypes.c_float(0.0)

    def ptr(a: np.ndarray, t: Any) -> Any:
        return a.ctypes.data_as(ctypes.POINTER(t))

    n = fn(ptr(dst, ctypes.c_uint), ptr(ib, ctypes.c_uint), ib.size, ptr(vb, ctypes.c_float), len(vb), 12, target_faces * 3, 1.0, 0,
           ctypes.byref(err))  # fmt: skip
    out = trimesh.Trimesh(vw, dst[: int(n)].reshape(-1, 3).astype(np.int64), process=False)
    out.remove_unreferenced_vertices()
    out.visual = trimesh.visual.TextureVisuals(uv=np.zeros((len(out.vertices), 2)))
    out, tidy = tidy_after_cut(out)
    return trimesh.Trimesh(out.vertices, out.faces, process=False), {
        "method": "meshoptimizer",
        "manifold_refused": note,
        **tidy,
    }
