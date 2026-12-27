"""Scene-level texture operations."""

from __future__ import annotations

from typing import Any

import trimesh

from aro_studio.core.errors import InvalidInputError
from aro_studio.core.tm import as_mesh, has_vertex_colors
from aro_studio.scene.model import TextureDef
from aro_studio.scene.store import Scene
from aro_studio.textures import process as tp
from aro_studio.textures.bake import ALLOWED_RESOLUTIONS, ColourSource, bake_color_texture, colour_source
from aro_studio.textures.normal_bake import bake_normal_map
from aro_studio.textures.uv import DEFAULT_MAX_FACES, unwrap_jointly

CHART_GAP_TEXELS = 8  # texels between UV charts, so mip-maps down to 1/8 size do not mix neighbouring charts


def _set_texture(scene: Scene, name: str, data: bytes, channel: str, colorspace: str, fmt: str = "png") -> TextureDef:
    im = tp.open_image(data)
    t = TextureDef(
        name=name,
        file=f"textures/{name}.{'jpg' if fmt == 'jpeg' else fmt}",
        width=im.width,
        height=im.height,
        sha256="0" * 64,
        colorspace=colorspace,
        channel=channel,
        format=fmt,
    )
    old = scene.manifest.texture(name)
    if old:
        scene.texture_data.pop(old.file, None)
        scene.manifest.textures.remove(old)
    scene.manifest.textures.append(t)
    scene.texture_data[t.file] = data
    return t


def _project_views(
    targets: list[trimesh.Trimesh], views: list, png: bytes, resolution: int, padding: int, symmetric: bool
) -> tuple[bytes, dict]:
    """The views laid over the vertex-colour bake ``png`` (see texel_projection). On any failure: ``png`` unchanged, and why."""
    import io

    import numpy as np
    from PIL import Image

    try:
        from aro_studio.texturing.texel_projection import project_views_to_texture

        base = np.asarray(Image.open(io.BytesIO(png)).convert("RGB"))
        img, rep = project_views_to_texture(targets, views, resolution, symmetric=symmetric, padding=padding, base=base)
        buf = io.BytesIO()
        Image.fromarray(img, "RGB").save(buf, "PNG", optimize=True)
        return buf.getvalue(), rep.to_dict()
    except Exception as e:  # noqa: BLE001 - the older bake is a complete texture: never lose it to this step
        return png, {"failed": f"{type(e).__name__}: {e}", "kept": "the vertex-colour bake"}


def part_colours(scene: Scene, part: str, probe: bool = False) -> ColourSource | bool | None:
    """What colours the part ``part`` of ``scene`` carries, for baking: its vertex colours, else its own base-colour texture.

    With ``probe`` only whether it has any (True/False), without building the points.
    """
    mesh = scene.meshes[part]
    if has_vertex_colors(mesh):
        return True if probe else colour_source(mesh)
    p = scene.manifest.part(part)
    mat = scene.manifest.material(p.material) if p is not None and p.material else None
    tex_name = (mat.textures or {}).get("base_color") if mat is not None else None
    tex = scene.manifest.texture(tex_name) if tex_name else None
    data = scene.texture_data.get(tex.file) if tex is not None else None
    if data is None or getattr(mesh.visual, "uv", None) is None:
        return False if probe else None
    if probe:
        return True
    return colour_source(mesh, tp.open_image(data))


def bake_scene_textures(
    scene: Scene,
    *,
    resolution: int = 1024,
    parts: list[str] | None = None,
    source: Scene | None = None,
    padding: int = 4,
    max_faces: int = DEFAULT_MAX_FACES,
    bake_normals: bool = False,
    views: list | None = None,
    symmetric: bool = False,
) -> dict:
    """Unwrap parts (grouped by material → one atlas each) and bake vertex colours into base-colour textures.

    ``source`` (typically the full-resolution mesh the budget mesh was decimated from, in the same frame) supplies the colours to project;
    without it the scene's own vertex colours are used. With ``bake_normals`` the source's fine surface detail is also baked into a
    tangent-space normal map, when the source has at least twice the triangles of the targets (otherwise there is no detail to transfer).

    ``views`` (``aro_studio.texturing.texel_projection.View``: the reference photo, later also generated views) are then projected
    texel by texel over that vertex-colour bake, so what a photo shows is as sharp as the photo; what no photo shows keeps the bake.
    If the projection fails for any reason, the vertex-colour bake is kept and the failure is reported, never raised.
    """
    if resolution not in ALLOWED_RESOLUTIONS:
        raise InvalidInputError(f"Resolution must be one of {ALLOWED_RESOLUTIONS}.")
    man = scene.manifest
    names = parts or [p.name for p in man.parts]
    src_scene = source or scene
    groups: dict[str, list[str]] = {}
    for n in names:
        p = man.part(n)
        if p is None:
            raise InvalidInputError(f"Unknown part '{n}'.")
        groups.setdefault(p.material or "unassigned", []).append(n)
    report: dict = {"groups": [], "skipped": []}
    for gi, (mat_name, members) in enumerate(groups.items()):
        src_names = [m for m in (members if source is None else src_scene.meshes) if m in src_scene.meshes]
        found = [cs for m in src_names if isinstance(cs := part_colours(src_scene, m), ColourSource)]
        if not found:
            report["skipped"].append({"material": mat_name, "reason": "no vertex colours or colour texture to bake"})
            continue
        source_colours = ColourSource.concat(found) if len(found) > 1 else found[0]
        coloured = [src_scene.meshes[m] for m in src_names if part_colours(src_scene, m, probe=True)]
        source_mesh = as_mesh(trimesh.util.concatenate(coloured)) if len(coloured) > 1 else coloured[0]
        unwrapped = unwrap_jointly(
            {m: scene.meshes[m] for m in members},
            max_faces=max_faces,
            resolution=resolution,
            padding=max(2 * padding, CHART_GAP_TEXELS),
        )
        png, stats = bake_color_texture(list(unwrapped.values()), source_colours, resolution, padding)
        if views:
            png, stats["texel_projection"] = _project_views(
                list(unwrapped.values()), views, png, resolution, padding, symmetric
            )
        normal_png: bytes | None = None
        target_faces = sum(len(m.faces) for m in unwrapped.values())
        if bake_normals and len(source_mesh.faces) >= 2 * target_faces:
            normal_png, normal_stats = bake_normal_map(list(unwrapped.values()), source_mesh, resolution, padding)
            stats = {**stats, "normal_map": normal_stats}
        elif bake_normals:
            stats = {
                **stats,
                "normal_map": {
                    "skipped": "the source has fewer than twice the triangles of the target: no detail to transfer"
                },
            }
        tex_name = f"{mat_name}_basecolor" if mat_name != "unassigned" else f"baked_{gi}_basecolor"
        _set_texture(scene, tex_name, png, "base_color", "srgb")
        base = man.material(mat_name)
        baked_name = f"{mat_name}_baked" if mat_name != "unassigned" else f"baked_{gi}"
        if base:
            mat = base.model_copy(
                deep=True, update={"name": baked_name, "base_color": (1.0, 1.0, 1.0, base.base_color[3])}
            )
        else:
            from aro_studio.materials.library import make_material

            mat = make_material(baked_name, "generic", base_color=(1.0, 1.0, 1.0, 1.0))
        mat.textures = {**mat.textures, "base_color": tex_name}
        if normal_png is not None:
            normal_name = f"{baked_name}_normal"
            _set_texture(scene, normal_name, normal_png, "normal", "linear")
            mat.textures["normal"] = normal_name
        man.materials = [m for m in man.materials if m.name != baked_name] + [mat]
        for m in members:
            scene.meshes[m] = unwrapped[m]
            man.part(m).material = baked_name  # type: ignore[union-attr]
        report["groups"].append(
            {"material": mat_name, "baked_material": baked_name, "texture": tex_name, "parts": members, **stats}
        )
    scene.refresh_counts()
    # drop materials/textures no part references any more
    used = {p.material for p in man.parts}
    man.materials = [
        m for m in man.materials if m.name in used or m.name in {p.material for lod in man.lods for p in lod.parts}
    ]
    return report


def resize_scene_textures(scene: Scene, max_size: int) -> list[dict]:
    if max_size not in ALLOWED_RESOLUTIONS:
        raise InvalidInputError(f"Resolution must be one of {ALLOWED_RESOLUTIONS}.")
    out = []
    for t in scene.manifest.textures:
        data = scene.texture_data[t.file]
        new = tp.resize_texture(data, max_size)
        if new is not data:
            im = tp.open_image(new)
            scene.texture_data[t.file] = new
            out.append({"texture": t.name, "from": [t.width, t.height], "to": [im.width, im.height]})
            t.width, t.height = im.width, im.height
    return out


def compress_scene_textures(scene: Scene, fmt: str = "jpeg", quality: int = 88) -> list[dict]:
    """Re-encode opaque colour textures (JPEG is smaller; never applied to normal/data maps or alpha)."""
    out = []
    for t in list(scene.manifest.textures):
        if t.channel not in ("base_color", "emission") or t.format == fmt:
            continue
        im = tp.open_image(scene.texture_data[t.file])
        if im.mode in ("RGBA", "LA") and fmt == "jpeg":
            continue
        before = len(scene.texture_data[t.file])
        data = tp.encode(im, fmt, quality)
        new_file = f"textures/{t.name}.{'jpg' if fmt == 'jpeg' else fmt}"
        scene.texture_data.pop(t.file, None)
        scene.texture_data[new_file] = data
        t.file, t.format = new_file, fmt
        out.append({"texture": t.name, "bytes_before": before, "bytes_after": len(data)})
    return out


def unity_texture_settings(scene: Scene) -> list[dict]:
    """Per-texture Unity TextureImporter hints (consumed by the generated Editor importer)."""
    out = []
    for t in scene.manifest.textures:
        out.append(
            {
                "texture": t.name,
                "file": t.file,
                "sRGB": t.colorspace == "srgb",
                "generateMipMaps": True,
                "maxTextureSize": max(t.width, t.height),
                "isNormalMap": t.channel == "normal",
                "compression": "NormalQuality",
                "mipChainTexels": sum(w * h for w, h in tp.mip_chain(t.width, t.height)),
            }
        )
    return out


def _material_images(scene: Scene, mat) -> tuple[dict, dict, list[str]]:
    """A material's maps as arrays by channel (colour RGBA, the rest single-channel), their definitions, and the channels that cannot
    be moved onto another UV layout (a tangent-space normal map: its frame belongs to the old layout)."""
    import numpy as np

    images: dict[str, np.ndarray] = {}
    meta: dict[str, TextureDef] = {}
    dropped: list[str] = []
    for channel, tex_name in mat.textures.items():
        t = scene.manifest.texture(tex_name)
        if t is None:
            continue
        if channel == "normal":
            dropped.append(tex_name)
            continue
        im = tp.open_image(scene.texture_data[t.file])
        images[channel] = np.asarray(im.convert("RGBA" if channel in ("base_color", "emission") else "L"))
        meta[channel] = t
    return images, meta, dropped


def _save_maps(scene: Scene, maps: dict, meta: dict, prefix: str) -> dict[str, str]:
    import io

    from PIL import Image

    names: dict[str, str] = {}
    for channel, arr in maps.items():
        arr = arr[..., 0] if arr.shape[-1] == 1 else arr
        buf = io.BytesIO()
        Image.fromarray(arr).save(buf, "PNG", optimize=True)
        names[channel] = _set_texture(
            scene, f"{prefix}_{channel}", buf.getvalue(), channel, meta[channel].colorspace
        ).name
    return names


def _drop_unused_textures(scene: Scene) -> None:
    used = {n for m in scene.manifest.materials for n in m.textures.values()}
    for t in [t for t in scene.manifest.textures if t.name not in used]:
        scene.texture_data.pop(t.file, None)
        scene.manifest.textures.remove(t)


def lod_with_moved_maps(scene: Scene, part_name: str, target_faces: int, level: int) -> tuple[Any, str | None, dict]:
    """A lighter copy of LOD0 part ``part_name`` for LOD ``level`` when its UV layout is too split up to cut while keeping UVs: the shape
    is cut (``textures.transfer.cut_shape``), unwrapped afresh, and the part's maps are moved onto it at a smaller size (halved per
    level, at least 256 px) under a material of its own (``<part>_<material>_LOD<level>``). Returns (mesh, material name, report)."""
    from aro_studio.textures.transfer import cut_shape, transfer_maps, unwrap

    mesh = scene.meshes[part_name]
    part = next(p for p in scene.manifest.parts if p.name == part_name)
    mat = scene.manifest.material(part.material)
    if mat is None or not mat.textures:
        raise ValueError("the part has no textured material")
    images, meta, _ = _material_images(scene, mat)
    if not images:
        raise ValueError("the part's material has no maps that can be moved")
    # a distant level may lose small parts, and finishes with a cut that can merge thin walls where Manifold stalls
    shape, cut = cut_shape(mesh, target_faces, max_share=0.02, max_lost_share=1.0, finish_with_merge=True)
    new = unwrap(shape)
    size = max(256, max(t.width for t in meta.values()) >> level)
    maps, stats = transfer_maps(mesh, new, size, images=images)
    name = f"{part_name}_{mat.name}_LOD{level}"  # per part: two parts may share the LOD0 material
    old = scene.manifest.material(name)
    if old is not None:
        scene.manifest.materials.remove(old)
    lod_mat = mat.model_copy(deep=True)
    lod_mat.name = name
    lod_mat.textures = _save_maps(scene, maps, meta, f"{part_name}_LOD{level}")
    scene.manifest.materials.append(lod_mat)
    return new, name, {"cut": cut, "bake": stats, "texture_px": size}


def transfer_scene_textures(scene: Scene, target_faces: int, *, max_share: float = 0.008) -> dict:
    """For each textured LOD0 part: cut its shape (never merging thin walls), give it a fresh UV layout and move its own maps onto it
    (``textures.transfer``). For an engine model whose UV atlas is too fragmented to cut while keeping UVs. A tangent-space normal map
    cannot be moved this way (its frame belongs to the old layout): it is dropped and reported. LODs must be generated afterwards."""
    from aro_studio.textures.transfer import cut_shape, surface_lost_share, transfer_maps, unwrap

    total = sum(len(m.faces) for m in scene.meshes.values()) or 1
    report: dict = {"parts": {}, "dropped_maps": []}
    for part in scene.manifest.parts:
        mesh = scene.meshes.get(part.name)
        mat = scene.manifest.material(part.material)
        if mesh is None or mat is None or not mat.textures or getattr(mesh.visual, "uv", None) is None:
            continue
        images, meta, dropped = _material_images(scene, mat)
        report["dropped_maps"] += [f"{part.name}: {n}" for n in dropped]
        if not images:
            continue
        share = max(64, int(target_faces * len(mesh.faces) / total))
        shape, cut = cut_shape(mesh, share, max_share=max_share)
        new = unwrap(shape)
        size = max(t.width for t in meta.values())
        maps, stats = transfer_maps(mesh, new, size, images=images)
        mat.textures = _save_maps(scene, maps, meta, f"{part.name}_moved")
        _drop_unused_textures(scene)
        scene.meshes[part.name] = new
        report["parts"][part.name] = {
            "faces_before": len(mesh.faces),
            "faces_after": len(new.faces),
            "lost_share": round(surface_lost_share(mesh, new), 5),
            "cut": cut,
            "bake": stats,
        }
    return report
