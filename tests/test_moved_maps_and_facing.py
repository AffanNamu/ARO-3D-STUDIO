"""Dec 22 fixes found on our own engine's keke (TRELLIS.2 output, 189k triangles, an xatlas layout of 13,627 UV charts):

* the UV-keeping cut joined corners of different charts (1,347 of 40,000 triangles took texture from elsewhere: a damaged windscreen,
  light patches on the roof): the shape is cut instead and the model's own maps are moved onto it texel by texel;
* every LOD stayed at the same size (a fresh layout's seams stop a UV-keeping cut): such a level gets its own lighter shape and maps;
* the model's back was taken as its front: the end the photo shows is found by comparing the model's colours with the photo;
* the cut of the engine's closed surface took 16 minutes: a strict first cut and an estimated first distance."""

from __future__ import annotations

import numpy as np
import pytest
import trimesh
from PIL import Image

from aro_studio.geometry import closed_cut, simplify_uv
from aro_studio.lod.generator import generate_lods
from aro_studio.quality.fidelity import _colour_view, detect_camera_end
from aro_studio.scene.factory import scene_from_mesh
from aro_studio.scene.model import Provenance
from aro_studio.textures.pipeline import transfer_scene_textures
from aro_studio.textures.transfer import uv_chart_crossings

needs_simplifier = pytest.mark.skipif(not simplify_uv.available(), reason="meshoptimizer is not installed")
needs_manifold = pytest.mark.skipif(not closed_cut.available(), reason="manifold3d is not installed")


def split_up_model(subdivisions: int = 5) -> trimesh.Trimesh:
    """A textured model whose UV layout is split into one chart per triangle (the worst case of an engine's atlas): colour follows the
    position (red along x, blue along z), so a texel that takes colour from the wrong place shows it."""
    m = trimesh.creation.icosphere(subdivisions=subdivisions)
    m.apply_scale([2.0, 0.8, 1.0])
    f = np.asarray(m.faces)
    n = len(f)
    side = int(np.ceil(np.sqrt(n)))
    cell = 1.0 / side
    i = np.arange(n)
    ox, oy = (i % side) * cell, (i // side) * cell
    corner = np.array([[0.15, 0.15], [0.85, 0.15], [0.15, 0.85]]) * cell
    uv = (np.stack([ox, oy], -1)[:, None, :] + corner[None]).reshape(-1, 2)
    verts = np.asarray(m.vertices)[f].reshape(-1, 3)
    out = trimesh.Trimesh(verts, np.arange(n * 3).reshape(-1, 3), process=False)
    size = 512
    img = np.zeros((size, size, 3), np.uint8)
    centres = verts.reshape(-1, 3, 3).mean(1)
    col = np.c_[(centres[:, 0] / 4 + 0.5) * 255, np.full(n, 120), (centres[:, 2] / 2 + 0.5) * 255].astype(np.uint8)
    px = np.clip(((ox + cell / 2) * size).astype(int), 0, size - 1)
    py = np.clip(((1 - oy - cell / 2) * size).astype(int), 0, size - 1)
    r = max(1, int(cell * size / 2))
    for k in range(n):
        img[max(0, py[k] - r) : py[k] + r + 1, max(0, px[k] - r) : px[k] + r + 1] = col[k]
    out.visual = trimesh.visual.TextureVisuals(
        uv=uv, material=trimesh.visual.material.PBRMaterial(baseColorTexture=Image.fromarray(img, "RGB"))
    )
    return out


def _colour_error(mesh: trimesh.Trimesh, base: np.ndarray) -> float:
    """Mean distance between each triangle's baked colour (at its centre) and the colour its position should have."""
    from aro_studio.textures.transfer import _sample_bilinear

    f = np.asarray(mesh.faces)
    c = np.asarray(mesh.vertices)[f].mean(1)
    uv = np.asarray(mesh.visual.uv)[f].mean(1)
    got = _sample_bilinear(base, uv)[:, :3]
    want = np.c_[(c[:, 0] / 4 + 0.5) * 255, np.full(len(c), 120), (c[:, 2] / 2 + 0.5) * 255]
    return float(np.abs(got - want).mean())


@needs_simplifier
def test_a_uv_keeping_cut_of_a_split_up_layout_takes_texture_from_elsewhere():
    m = split_up_model(4)
    low, _ = simplify_uv.simplify_keep_uv(m, target_faces=len(m.faces) // 4)
    # one chart per triangle: the cut cannot merge anything without joining charts, so it barely cuts (or joins them)
    assert len(low.faces) > len(m.faces) // 2 or uv_chart_crossings(m, low) > 0


@needs_manifold
def test_moved_maps_show_the_right_colour_everywhere():
    m = split_up_model(4)
    sc = scene_from_mesh(m, "f", "prop", Provenance(source="ai_reconstruction", engine_id="trellis2"))
    rep = transfer_scene_textures(sc, target_faces=1_200)
    (part,) = rep["parts"].values()
    assert part["faces_after"] <= 1_200 * 1.15
    new = next(iter(sc.meshes.values()))
    mat = sc.manifest.materials[0]
    tex = sc.manifest.texture(mat.textures["base_color"])
    import io

    base = np.asarray(Image.open(io.BytesIO(sc.texture_data[tex.file])).convert("RGB"))
    assert _colour_error(new, base) < 12  # out of 255: right colour, no patches from elsewhere


def test_the_photo_end_is_found_from_the_models_colours():
    # a long box, bright at +Z and dark at -Z; a "photo" of it seen from the +Z end three-quarters on
    m = trimesh.creation.box(extents=[1.0, 0.8, 2.4]).subdivide().subdivide().subdivide()
    z = np.asarray(m.vertices)[:, 2]
    shade = ((z / 2.4 + 0.5) ** 2 * 230 + 20).astype(np.uint8)
    m.visual = trimesh.visual.ColorVisuals(m, vertex_colors=np.c_[shade, shade, shade, np.full_like(shade, 255)])
    pts, fi = trimesh.sample.sample_surface(m, 60_000, seed=3)
    cols = np.asarray(m.visual.face_colors)[fi][:, :3].astype(float)
    img, mask = _colour_view(pts, cols, 35.0, 12.0, 160)
    photo = np.zeros((*mask.shape, 4), np.uint8)
    photo[..., :3] = np.clip(img, 0, 255).astype(np.uint8)
    photo[..., 3] = mask * 255
    det = detect_camera_end(m, photo, "+Y", points=60_000)
    assert det is not None and det["camera_end"] == "+Z" and det["confident"], det
    turned = m.copy()
    turned.apply_transform(trimesh.transformations.rotation_matrix(np.pi, [0, 1, 0]))
    det = detect_camera_end(turned, photo, "+Y", points=60_000)
    assert det is not None and det["camera_end"] == "-Z", det


def test_no_colours_means_no_guess():
    m = trimesh.creation.box(extents=[1.0, 0.8, 2.4])
    photo = np.zeros((64, 64, 4), np.uint8)
    photo[10:50, 10:50] = 200
    assert detect_camera_end(m, photo, "+Y") is None


@needs_simplifier
@needs_manifold
def test_every_lod_gets_lighter_and_keeps_the_right_colours():
    m = split_up_model(4)
    sc = scene_from_mesh(m, "f", "prop", Provenance(source="ai_reconstruction", engine_id="trellis2"))
    transfer_scene_textures(sc, target_faces=2_400)
    res = generate_lods(sc)
    tris = [r.triangles for r in res]
    assert all(b < a for a, b in zip([sc.triangle_count, *tris], tris, strict=False)), tris
    import io

    for lod in sc.manifest.lods:
        for p in lod.parts:
            mesh = sc.lod_meshes[lod.level][p.name]
            mat = sc.manifest.material(p.material)
            assert mat is not None
            tex = sc.manifest.texture(mat.textures["base_color"])
            base = np.asarray(Image.open(io.BytesIO(sc.texture_data[tex.file])).convert("RGB"))
            assert _colour_error(mesh, base) < 25, (lod.level, p.name, p.material)
    # a second run replaces, not adds, the levels' own maps
    n_tex = len(sc.manifest.textures)
    generate_lods(sc)
    assert len(sc.manifest.textures) == n_tex


@needs_manifold
def test_the_closed_cut_reports_its_first_cut():
    m = trimesh.creation.icosphere(subdivisions=6)  # 81,920 triangles, closed
    v, f, rep = closed_cut.cut_closed_surface(m.vertices, m.faces, 4_000)
    assert len(f) <= 4_000 * 1.15
    assert rep["defects"]["non_manifold_edges"] == 0 and rep["defects"]["open_edges"] == 0
    assert "pre_cut" in rep and rep["steps"] <= 6


def body_with_plate() -> trimesh.Trimesh:
    """A closed body with a thin, separate plate in front of it (a number plate): the kind of part a cut deleted on Dec 22."""
    body = trimesh.creation.icosphere(subdivisions=5)
    body.apply_scale([1.0, 0.6, 2.0])
    plate = trimesh.creation.box(extents=[0.4, 0.2, 0.012])
    plate = plate.subdivide().subdivide().subdivide()
    plate.apply_translation([0.0, 0.0, 2.08])
    return trimesh.util.concatenate([body, plate])


def _near(mesh: trimesh.Trimesh, point: list[float], radius: float) -> int:
    return int((np.linalg.norm(np.asarray(mesh.vertices) - np.asarray(point), axis=1) < radius).sum())


@needs_manifold
def test_the_closed_cut_stops_before_it_deletes_a_thin_part():
    m = body_with_plate()
    v, f, rep = closed_cut.cut_closed_surface(m.vertices, m.faces, 300, max_share=0.05)
    cut = trimesh.Trimesh(v, f, process=False)
    assert _near(cut, [0.0, 0.0, 2.08], 0.15) > 0, "the plate was deleted"
    assert rep["lost_share"] <= 1e-3
    # and without the guard the same cut does delete it, so the guard is what keeps it
    v2, f2, _ = closed_cut.cut_closed_surface(m.vertices, m.faces, 300, max_share=0.05, max_lost_share=1.0)
    assert _near(trimesh.Trimesh(v2, f2, process=False), [0.0, 0.0, 2.08], 0.15) == 0 or len(f2) < len(f)


def test_the_lost_part_check_sees_a_missing_plate():
    from aro_studio.textures.transfer import surface_lost_share

    m = body_with_plate()
    body_only = trimesh.creation.icosphere(subdivisions=5)
    body_only.apply_scale([1.0, 0.6, 2.0])
    assert surface_lost_share(m, m) == 0.0
    assert surface_lost_share(m, body_only) > 0.005  # the plate's share of the surface, all of it far from the result


def test_a_weld_joins_copies_that_rounding_would_split():
    from aro_studio.textures.transfer import weld_close

    v = np.array([[0.0, 0.0, 0.0], [0.4999999, 0.0, 0.0], [0.5000001, 0.0, 0.0], [1.0, 1.0, 1.0]])
    ids = weld_close(v, 1e-6)
    assert ids[1] == ids[2] and len(set(ids.tolist())) == 3
