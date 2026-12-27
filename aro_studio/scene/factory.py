"""Build scenes from raw meshes (engine output or imported files)."""

from __future__ import annotations

import trimesh

from aro_studio.materials.library import make_material
from aro_studio.scene.model import PartDef, Provenance, SceneManifest
from aro_studio.scene.store import Scene

RAW_PART = "Raw_Mesh"


def scene_from_mesh(
    mesh: trimesh.Trimesh, name: str, category: str, provenance: Provenance, part_name: str = RAW_PART
) -> Scene:
    """A single-part scene with a neutral material; vertex colours (if any) are kept on the mesh, and so is a base-colour texture
    with its UVs (TRELLIS.2 returns one): it is stored with the scene, so the colour survives into the Studio's versions."""
    import numpy as np

    mat = make_material("raw_surface", "generic", base_color=(1.0, 1.0, 1.0, 1.0), roughness=0.8)
    textures = []
    texture_data: dict[str, bytes] = {}
    vis = mesh.visual
    image = getattr(getattr(vis, "material", None), "baseColorTexture", None)
    if image is None:
        image = getattr(getattr(vis, "material", None), "image", None)  # SimpleMaterial
    uv = getattr(vis, "uv", None)
    if (
        getattr(vis, "kind", None) == "texture"
        and image is not None
        and uv is not None
        and len(uv) == len(mesh.vertices)
    ):
        from aro_studio.assets.importer import _keep_pbr_maps, _keep_texture

        store: dict = {}
        tex = _keep_texture(image, store, texture_data)
        if tex is not None:
            textures.append(tex)
            mat.textures["base_color"] = tex.name
            # a finished engine model (Tripo, Meshy, Rodin...) also carries its normal and metallic-roughness maps: keep them too
            for ch, t in _keep_pbr_maps(getattr(vis, "material", None), store, texture_data).items():
                textures.append(t)
                mat.textures[ch] = t.name
            if mat.textures.keys() & {"roughness", "metallic"}:
                mat.roughness, mat.metallic = 1.0, 1.0  # the maps carry the values (glTF multiplies factor by map)
            mesh = trimesh.Trimesh(np.asarray(mesh.vertices), np.asarray(mesh.faces), process=False)
            mesh.visual = trimesh.visual.TextureVisuals(uv=np.asarray(uv, dtype=np.float64))
    man = SceneManifest(
        name=name,
        category=category,
        parts=[PartDef(name=part_name, component="body", material=mat.name, mesh_file="")],
        materials=[mat],
        textures=textures,
        provenance=provenance,
    )
    sc = Scene(manifest=man, meshes={part_name: mesh}, texture_data=texture_data)
    sc.refresh_counts()
    return sc
