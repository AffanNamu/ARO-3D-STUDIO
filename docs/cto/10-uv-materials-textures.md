# 10 · UV checks and material types (engineering spec Phase 3, CPU part)

Status 2026-12-21: built and tested on CPU. Code: `aro_studio/textures/uv_quality.py`, validator rules T007-T009
(`aro_studio/validation/engine.py`), material types in `aro_studio/scene/model.py` and `aro_studio/materials/library.py`, glTF export
of transmission and IOR in `aro_studio/export/gltf.py`. Tests: `tests/test_uv_and_materials.py`.

## UV checks (spec 2.4)

| Check | Rule | Fails or warns when |
|---|---|---|
| Overlap: share of used UV space covered twice | T007 (major) | over 1% fails, 0.1-1% warns |
| Stretch: UV scale outside 0.5x-2x of the typical, or anisotropy over 3 | T008 (minor) | over 10% of a part's area warns |
| Texel density: px/m at the part's texture size | T009 (minor) | median under `min_texel_density_px_m` (256) or p90/p10 over 4 warns |

Also reported (not rules): used UV space, flipped charts, out-of-range share. Targets come from published guidance: 256-512 px/m for
mobile/VR, 512-1024 for third-person games (strayspark.studio texture resolution guide, read 2026-12-21). The game ships as WebGL, so
the floor is 256 and the target 512 (`ValidationConfig`).

Measured on the keke at 2048 px (21 Dec): as shipped on 19 Dec, 33% of the atlas used, 169 px/m; after the mesh doctor, 49% used,
249 px/m. Both are under the 512 px/m target: a sharper keke needs a 4096 texture or tighter packing.

## Material types (spec 2.3)

Added: wood, leather, fabric, ceramic, stone, concrete, skin, water, translucent (18 types in all). Values from the Physically Based
database (physicallybased.info, data CC0 1.0): concrete, skin (tone IV), water, porcelain (ceramic), marble (stone colour), soda-lime
glass (translucent). Wood colour from Google Filament's material guide. Leather and fabric are estimates: neither source lists them.
New material fields: `transmission` (KHR_materials_transmission) and `ior` (KHR_materials_ior), written to the GLB only when set.
Unity URP ignores transmission; the translucent preset keeps an alpha blend for it.

## Not done yet

* Height/displacement maps: glTF 2.0 has no displacement; would need a normal-map bake from a height map.
* Choosing a material per part automatically on AI meshes (one part today).
* The TRELLIS.2 per-texel bake makes metallic and roughness maps; the Studio keeps base colour only.
