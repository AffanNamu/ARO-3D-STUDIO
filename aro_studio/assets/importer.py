"""Import existing meshes (GLB / glTF / OBJ / PLY / STL, or a zip) as a RAW version (spec §35)."""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

import numpy as np
import trimesh

from aro_studio.core.errors import InvalidInputError
from aro_studio.core.tm import vertex_colors
from aro_studio.materials.library import make_material
from aro_studio.scene.model import PartDef, Provenance, SceneManifest, TextureDef
from aro_studio.scene.store import Scene
from aro_studio.security.archives import safe_extract_zip
from aro_studio.security.filenames import sanitize_filename
from aro_studio.security.uploads import MESH_EXTENSIONS, looks_like_text_mesh, sniff


def _unique(name: str, used: set[str]) -> str:
    base = sanitize_filename(name, default="Part").rsplit(".", 1)[0][:48] or "Part"
    cand, i = base, 1
    while cand in used:
        i += 1
        cand = f"{base}_{i}"
    used.add(cand)
    return cand


def import_mesh_bytes(
    data: bytes,
    filename: str,
    *,
    name: str,
    category: str,
    max_bytes: int,
    max_archive_members: int = 2000,
    max_archive_mb: int = 1000,
    tmp_root: Path | None = None,
) -> tuple[Scene, dict]:
    if not data:
        raise InvalidInputError("The uploaded file is empty.")
    if len(data) > max_bytes:
        raise InvalidInputError(f"File is {len(data) / 1e6:.1f} MB; the import limit is {max_bytes / 1e6:.0f} MB.")
    ext = Path(sanitize_filename(filename, default="mesh.glb")).suffix.lower()
    kind = sniff(data).kind
    report: dict = {"source_filename": sanitize_filename(filename), "warnings": []}
    with tempfile.TemporaryDirectory(prefix="import_", dir=tmp_root) as td:
        work = Path(td)
        if kind == "zip":
            extracted = safe_extract_zip(
                _write(work / "in.zip", data),
                work / "x",
                max_members=max_archive_members,
                max_uncompressed=max_archive_mb * 1_000_000,
            )
            cands = [p for p in extracted if p.suffix.lower() in MESH_EXTENSIONS]
            if not cands:
                raise InvalidInputError(
                    "The archive contains no supported mesh file.",
                    recommended_action="Include a .glb, .obj, .ply or .stl file.",
                )
            target = sorted(cands, key=lambda p: p.stat().st_size, reverse=True)[0]
            if len(cands) > 1:
                report["warnings"].append(f"Archive had {len(cands)} meshes; imported the largest ({target.name}).")
            ftype = target.suffix.lower().lstrip(".")
            payload = target
        else:
            if ext not in MESH_EXTENSIONS:
                raise InvalidInputError(
                    f"Unsupported mesh type '{ext or 'unknown'}'.",
                    recommended_action="Use .glb, .gltf, .obj, .ply or .stl.",
                )
            if kind == "glb" and ext != ".glb":
                ext = ".glb"
            if kind not in ("glb", "unknown") and kind != "zip":
                raise InvalidInputError("The file content does not match a mesh format.")
            if ext in (".obj", ".gltf") and not looks_like_text_mesh(data):
                raise InvalidInputError("The file is not a valid text mesh.")
            if ext == ".glb" and kind != "glb":
                raise InvalidInputError("The file is not a valid GLB (bad magic header).")
            ftype = ext.lstrip(".")
            payload = _write(work / f"in{ext}", data)
        try:
            loaded = trimesh.load(str(payload), file_type=ftype, process=False, force="scene")
        except Exception as e:  # noqa: BLE001
            raise InvalidInputError(
                f"The mesh could not be parsed: {type(e).__name__}.",
                recommended_action="Re-export the model and try again.",
            ) from e
    parts: list[PartDef] = []
    meshes: dict[str, trimesh.Trimesh] = {}
    used: set[str] = set()
    mats: dict[str, object] = {}
    textures: dict[str, TextureDef] = {}  # by image hash: one copy of an image however many parts use it
    texture_data: dict[str, bytes] = {}
    dumped = loaded.dump(concatenate=False) if isinstance(loaded, trimesh.Scene) else [loaded]
    for m in dumped:
        if not isinstance(m, trimesh.Trimesh) or len(m.faces) == 0:
            continue
        pname = _unique(str(m.metadata.get("name") or m.metadata.get("node") or "Part"), used)
        mat_name = None
        vis = m.visual
        mat = getattr(vis, "material", None)
        factor = getattr(mat, "baseColorFactor", None) if mat is not None else None
        if mat is not None and (factor is not None or getattr(mat, "baseColorTexture", None) is not None):
            # a textured material with no colour factor is white (glTF's default), so the texture shows as authored
            col = (
                tuple(float(x) / 255.0 for x in np.asarray(factor)[:4]) if factor is not None else (1.0, 1.0, 1.0, 1.0)
            )
            mat_name = _unique(str(getattr(mat, "name", None) or f"{pname}_mat"), set(mats))
            mats[mat_name] = make_material(
                mat_name,
                "generic",
                base_color=col,
                metallic=float(getattr(mat, "metallicFactor", 0.0) or 0.0),
                roughness=float(
                    getattr(mat, "roughnessFactor", 0.6) if getattr(mat, "roughnessFactor", None) is not None else 0.6
                ),
            )
        mesh = trimesh.Trimesh(np.asarray(m.vertices, dtype=np.float64), np.asarray(m.faces), process=False)
        image = getattr(mat, "baseColorTexture", None) if mat is not None else None
        uv = getattr(vis, "uv", None)
        if image is not None and mat_name and uv is not None and len(uv) == len(m.vertices):
            # keep the model's own colour texture and UVs: a textured model must not come out of the Studio untextured
            tex = _keep_texture(image, textures, texture_data)
            if tex is None:
                report["warnings"].append(
                    f"The texture on '{pname}' could not be read; the part keeps its base colour only."
                )
            else:
                mesh.visual = trimesh.visual.TextureVisuals(uv=np.asarray(uv, dtype=np.float64))
                mats[mat_name].textures["base_color"] = tex.name  # type: ignore[attr-defined]
                kept = _keep_pbr_maps(mat, textures, texture_data)
                for ch, t in kept.items():
                    mats[mat_name].textures[ch] = t.name  # type: ignore[attr-defined]
                if kept.keys() & {"roughness", "metallic"}:
                    # glTF: a missing factor is 1.0, and the map's value is multiplied by it
                    mf, rf = getattr(mat, "metallicFactor", None), getattr(mat, "roughnessFactor", None)
                    mats[mat_name].metallic = 1.0 if mf is None else float(mf)  # type: ignore[attr-defined]
                    mats[mat_name].roughness = 1.0 if rf is None else float(rf)  # type: ignore[attr-defined]
        elif (vc := vertex_colors(m)) is not None:
            mesh.visual = trimesh.visual.ColorVisuals(mesh=mesh, vertex_colors=vc)
        meshes[pname] = mesh
        parts.append(PartDef(name=pname, component="body", material=mat_name, mesh_file=""))
    if not meshes:
        raise InvalidInputError("The file contains no triangle geometry.")
    if len(meshes) > 400:
        raise InvalidInputError(f"The file has {len(meshes)} parts; the limit is 400.")
    default = make_material("raw_surface", "generic", base_color=(1.0, 1.0, 1.0, 1.0), roughness=0.8)
    materials = list(mats.values())
    if any(p.material is None for p in parts):
        materials.append(default)
        for p in parts:
            p.material = p.material or default.name
    man = SceneManifest(
        name=name,
        category=category,
        parts=parts,
        materials=materials,
        textures=list(textures.values()),
        provenance=Provenance(source="import", note=f"Imported from {sanitize_filename(filename)}"),
    )
    sc = Scene(manifest=man, meshes=meshes, texture_data=texture_data)
    sc.refresh_counts()
    report.update(parts=len(meshes), triangles=sc.triangle_count, vertices=sc.vertex_count, textures_kept=len(textures))
    return sc, report


def _keep_pbr_maps(mat: object, textures: dict[str, TextureDef], data: dict[str, bytes]) -> dict[str, TextureDef]:
    """The rest of a glTF material's maps besides base colour: the normal map, and the packed metallic-roughness (and occlusion) image
    split into single channels (glTF packs G = roughness, B = metallic, R = occlusion; the Studio stores them apart and the exporter
    packs them again). Without these an engine's finished model loses its shine and its fine detail."""
    from PIL import Image

    out: dict[str, TextureDef] = {}
    normal = getattr(mat, "normalTexture", None)
    if isinstance(normal, Image.Image) and (
        t := _keep_texture(normal.convert("RGB"), textures, data, channel="normal", colorspace="linear")
    ):
        out["normal"] = t
    mr = getattr(mat, "metallicRoughnessTexture", None)
    if isinstance(mr, Image.Image) and mr.mode in ("RGB", "RGBA"):
        rgb = mr.convert("RGB")
        for ch, band in (("roughness", 1), ("metallic", 2)):
            if t := _keep_texture(rgb.getchannel(band), textures, data, channel=ch, colorspace="linear"):
                out[ch] = t
    occ = getattr(mat, "occlusionTexture", None)
    if isinstance(occ, Image.Image) and (
        t := _keep_texture(occ.convert("RGB").getchannel(0), textures, data, channel="occlusion", colorspace="linear")
    ):
        out["occlusion"] = t
    return out


MAX_TEXTURE_PX = 8192


def _keep_texture(
    image: object,
    textures: dict[str, TextureDef],
    data: dict[str, bytes],
    *,
    channel: str = "base_color",
    colorspace: str = "srgb",
) -> TextureDef | None:
    """Store a decoded texture image once (keyed by its pixels' hash and channel). JPEG sources stay JPEG; everything else becomes PNG.
    A single-channel map (roughness, metallic, occlusion) is kept as a greyscale image."""
    import hashlib

    from PIL import Image

    if not isinstance(image, Image.Image):
        return None
    if max(image.size) > MAX_TEXTURE_PX:
        return None
    rgba = image.convert("RGBA") if image.mode not in ("L", "RGB", "RGBA") else image
    digest = hashlib.sha256(rgba.tobytes() + repr(rgba.size).encode() + channel.encode()).hexdigest()
    if digest in textures:
        return textures[digest]
    buf = io.BytesIO()
    jpeg = (image.format or "").upper() == "JPEG" and rgba.mode == "RGB"
    if jpeg:
        rgba.save(buf, "JPEG", quality=95)
    else:
        rgba.save(buf, "PNG")
    fmt = "jpg" if jpeg else "png"
    blob = buf.getvalue()
    tex = TextureDef(
        name=f"imported_{digest[:12]}",
        file=f"textures/imported_{digest[:12]}.{fmt}",
        width=rgba.size[0],
        height=rgba.size[1],
        sha256=hashlib.sha256(blob).hexdigest(),
        colorspace="linear" if colorspace == "linear" else "srgb",
        channel=channel,
        format=fmt,
    )
    textures[digest], data[tex.file] = tex, blob
    return tex


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


_ = io
