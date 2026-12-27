"""Hand-placed pictures (decals): a person marks a spot, ARO cleans it to the paint around it and lays a sharp picture there.

Dec 22: on our engine's keke, automatic clean-ups painted the red rear lamps yellow and copying the photo smeared the windscreen. These
tests hold the promises the marked route makes: only the marked spots change, a picture reads the right way round from outside, and it
sits on the outer surface even where the model is a closed shell with an inner wall right behind the outer one."""

from __future__ import annotations

import base64
import io

import numpy as np
import pytest
import trimesh
from PIL import Image

from aro_studio.lod.generator import generate_lods
from aro_studio.scene.factory import scene_from_mesh
from aro_studio.scene.model import Provenance
from aro_studio.textures.bake import rasterize_uv_positions_normals
from aro_studio.textures.decals import DECAL_PREFIX, DecalSpot, apply_decals, clean_texels, decal_surface

xatlas = pytest.importorskip("xatlas")

YELLOW, BLACK, RED = (230, 165, 5), (20, 20, 20), (200, 30, 30)
SIZE = 512


def painted_box() -> trimesh.Trimesh:
    """A 2 x 1 x 1 m box, yellow, with a black streak inside the spot on its +X end and a red lamp just outside it."""
    from aro_studio.textures.transfer import unwrap

    box = trimesh.creation.box(extents=(2.0, 1.0, 1.0)).subdivide().subdivide().subdivide()
    m = unwrap(box)
    pos, cov, nrm = rasterize_uv_positions_normals([m], SIZE)
    img = np.zeros((SIZE, SIZE, 3), np.uint8)
    img[:] = YELLOW
    end = nrm[..., 0] > 0.9
    img[end & (np.abs(pos[..., 2]) < 0.1) & (np.abs(pos[..., 1]) < 0.04)] = BLACK
    img[end & (pos[..., 2] > 0.3) & (pos[..., 2] < 0.42) & (np.abs(pos[..., 1]) < 0.1)] = RED
    m.visual = trimesh.visual.TextureVisuals(
        uv=m.visual.uv, material=trimesh.visual.material.PBRMaterial(baseColorTexture=Image.fromarray(img, "RGB"))
    )
    return m


def _facing_in(m: trimesh.Trimesh) -> trimesh.Trimesh:
    return trimesh.Trimesh(m.vertices, np.asarray(m.faces)[:, ::-1], process=False)


def picture() -> Image.Image:
    """Left half red, right half blue: shows which way the picture reads."""
    im = Image.new("RGBA", (64, 32), (0, 0, 255, 255))
    im.paste((255, 0, 0, 255), (0, 0, 32, 32))
    return im


def _scene():
    return scene_from_mesh(painted_box(), "box", "prop", Provenance(source="test"))


def _base_colour(scene) -> np.ndarray:
    mat = scene.manifest.material(scene.manifest.part("Raw_Mesh").material)
    t = scene.manifest.texture(mat.textures["base_color"])
    return np.asarray(Image.open(io.BytesIO(scene.texture_data[t.file])).convert("RGB"))


def test_the_picture_reads_the_right_way_round_from_outside():
    _, n, u, r = DecalSpot("a", (1, 0, 0), (1, 0, 0), 0.4, 0.2).frame()
    assert np.allclose(r, (0, 0, -1))  # standing at +X looking in, your right hand points to -Z
    _, _, _, r = DecalSpot("b", (0, 0, 1), (0, 0, 1), 0.4, 0.2).frame()
    assert np.allclose(r, (1, 0, 0))
    assert np.allclose(u, (0, 1, 0)) and np.allclose(n, (1, 0, 0))


def test_cleaning_removes_a_streak_inside_the_spot_and_leaves_a_lamp_outside_it():
    m = painted_box()
    img = np.asarray(m.visual.material.baseColorTexture)
    pos, cov, nrm = rasterize_uv_positions_normals([m], SIZE)
    spot = DecalSpot("side", (1, 0, 0), (1, 0, 0), 0.4, 0.2, clean_pad_m=0.02)
    new, changed, rep = clean_texels(pos[cov], nrm[cov], img[cov], spot)
    assert rep["paint_rgb"] == list(YELLOW)
    streak = (np.abs(img[cov].astype(int) - BLACK).sum(1) < 10) & changed
    assert streak.sum() > 20
    assert np.abs(new[streak].astype(int) - YELLOW).max() <= 2
    lamp = np.abs(img[cov].astype(int) - RED).sum(1) < 10
    assert lamp.sum() > 20 and not (changed & lamp).any()
    assert np.array_equal(new[~changed], img[cov][~changed])


def test_the_picture_sits_on_the_outer_wall_of_a_double_wall():
    outer = trimesh.creation.box(extents=(2.0, 1.0, 1.0))
    inner = _facing_in(
        trimesh.creation.box(extents=(1.96, 0.96, 0.96))
    )  # a thin closed shell: the inner wall 2 cm behind
    body = trimesh.util.concatenate([outer, inner])
    mesh, rep = decal_surface(body, DecalSpot("s", (0.99, 0, 0), (1, 0, 0), 0.4, 0.2), cell_m=0.02)
    assert rep["cells_on_surface"] == rep["cells"]
    assert np.allclose(mesh.vertices[:, 0], 1.003, atol=1e-6)
    assert (mesh.face_normals[:, 0] > 0.99).all()


def test_apply_changes_nothing_outside_the_spots_and_adds_the_picture_on_every_lod():
    sc = _scene()
    generate_lods(sc)
    assert sc.manifest.lods
    before = _base_colour(sc)
    spot = DecalSpot("side", (1, 0, 0), (1, 0, 0), 0.4, 0.2, image=picture(), clean_pad_m=0.02)
    rep = apply_decals(sc, [spot])
    after = _base_colour(sc)
    m = rep["maps"]
    assert sum(v["texels_changed"] for v in m.values()) > 20
    assert all(v["texels_changed_outside_spots"] == 0 for v in m.values())
    # outside the cleaned box nothing moved, the lamp included
    pos, cov, nrm = rasterize_uv_positions_normals([sc.meshes["Raw_Mesh"]], SIZE)
    q = pos[..., 2]
    far = cov & ((np.abs(q) > 0.25) | (np.abs(pos[..., 1]) > 0.15) | (nrm[..., 0] < 0.4))
    assert np.array_equal(before[far], after[far])
    name = DECAL_PREFIX + "side"
    assert name in sc.meshes and sc.manifest.part(name) is not None
    for lod in sc.manifest.lods:
        assert name in sc.lod_meshes[lod.level] and any(p.name == name for p in lod.parts)
    d = sc.meshes[name]
    assert np.allclose(d.vertices[:, 0], 1.003, atol=1e-4)
    # the picture's left (red) half is towards +Z: the viewer's left when facing the +X end
    uv = np.asarray(d.visual.uv)
    left = uv[:, 0] < 0.5
    assert d.vertices[left, 2].mean() > 0 > d.vertices[~left, 2].mean()
    assert sc.manifest.material(name).alpha_mode == "MASK"


def test_mirror_flips_the_picture_and_a_second_run_replaces_the_first():
    sc = _scene()
    apply_decals(sc, [DecalSpot("s", (1, 0, 0), (1, 0, 0), 0.4, 0.2, image=picture())])
    apply_decals(sc, [DecalSpot("s", (1, 0, 0), (1, 0, 0), 0.4, 0.2, image=picture(), mirror=True)])
    assert sum(p.name == DECAL_PREFIX + "s" for p in sc.manifest.parts) == 1
    assert sum(m.name == DECAL_PREFIX + "s" for m in sc.manifest.materials) == 1
    d = sc.meshes[DECAL_PREFIX + "s"]
    left = np.asarray(d.visual.uv)[:, 0] < 0.5
    assert d.vertices[left, 2].mean() < 0  # flipped


def test_a_spot_from_the_studio_reads_its_picture():
    buf = io.BytesIO()
    picture().save(buf, "PNG")
    spot = DecalSpot.from_dict(
        {
            "name": "sign",
            "centre": [0, 1.4, 0.7],
            "normal": [0, 0.4, 0.9],
            "width_m": 1.0,
            "height_m": 0.1,
            "image_png_base64": base64.b64encode(buf.getvalue()).decode(),
            "clean": False,
        }
    )
    assert spot.image is not None and spot.image.size == (64, 32) and not spot.clean


def test_bad_spots_are_refused():
    sc = _scene()
    with pytest.raises(ValueError):
        apply_decals(sc, [])
    with pytest.raises(ValueError):
        apply_decals(sc, [DecalSpot("a", (1, 0, 0), (1, 0, 0), 1, 1), DecalSpot("a", (1, 0, 0), (1, 0, 0), 1, 1)])
    with pytest.raises(ValueError):
        DecalSpot("a", (0, 0, 0), (0, 1, 0), 1, 1).frame()


def test_a_gap_in_the_outer_wall_shows_the_inner_wall_and_that_gets_cleaned_too():
    from aro_studio.textures.decals import seen_through_holes

    outer = trimesh.creation.box(extents=(2.0, 1.0, 1.0)).subdivide().subdivide().subdivide()
    c = outer.triangles_center
    gap = (c[:, 0] > 0.99) & (np.abs(c[:, 1]) < 0.13) & (np.abs(c[:, 2]) < 0.13)
    outer.update_faces(~gap)
    inner = _facing_in(trimesh.creation.box(extents=(1.998, 0.998, 0.998)))  # 1 mm behind the outer wall
    body = trimesh.util.concatenate([outer, inner])
    spot = DecalSpot("s", (1, 0, 0), (1, 0, 0), 0.4, 0.2)
    pts = np.array([[0.999, 0.0, 0.0], [0.999, 0.0, 0.19]])  # behind the gap / behind intact wall
    nrm = np.array([[-1.0, 0, 0], [-1.0, 0, 0]])
    assert seen_through_holes(body, spot, pts, nrm).tolist() == [True, False]
    mesh, rep = decal_surface(body, spot, cell_m=0.02)
    assert rep["cells_on_surface"] == rep["cells"]  # the picture covers the gap too


def test_a_picked_paint_colour_wins_over_a_trim_that_fills_the_ring():
    rng = np.random.default_rng(1)
    pos = np.c_[np.zeros(4000), rng.uniform(-0.3, 0.3, 4000), rng.uniform(-0.5, 0.5, 4000)]
    nrm = np.tile([1.0, 0, 0], (4000, 1))
    col = np.tile(np.array(YELLOW, np.uint8), (4000, 1))
    col[(pos[:, 1] > 0.016) | (pos[:, 1] < -0.05)] = BLACK  # black trims just above and a little below a thin strip
    col[(np.abs(pos[:, 1]) < 0.01) & (np.abs(pos[:, 2]) < 0.2)] = (90, 70, 20)  # marks in the strip
    strip = DecalSpot("strip", (0, 0, 0), (1, 0, 0), 0.4, 0.02, clean_pad_m=0.005)
    _, _, rep = clean_texels(pos, nrm, col, strip)
    assert rep["paint_rgb"] == list(BLACK)  # what the ring alone suggests: the trim
    strip.paint = YELLOW
    new, changed, rep = clean_texels(pos, nrm, col, strip)
    assert rep["paint_picked"] and np.abs(new[changed].astype(int) - YELLOW).max() <= 2


def test_a_huge_picture_is_refused():
    buf = io.BytesIO()
    Image.new("RGBA", (5000, 8), (0, 0, 0, 0)).save(buf, "PNG")
    with pytest.raises(ValueError):
        DecalSpot.from_dict(
            {
                "name": "a",
                "centre": [0, 0, 0],
                "normal": [1, 0, 0],
                "width_m": 1,
                "height_m": 1,
                "image_png_base64": base64.b64encode(buf.getvalue()).decode(),
            }
        )


def test_the_studio_runs_marked_spots_as_a_textures_job(tmp_path):
    from tests.test_api_integration import make_client, new_asset, wait

    c, ctx = make_client(tmp_path)
    try:
        _, a = new_asset(c, category="prop", name="Painted box")
        glb = painted_box().export(file_type="glb")
        r = c.post(f"/api/assets/{a['asset_id']}/import", files={"file": ("box.glb", glb, "model/gltf-binary")})
        assert r.status_code == 201, r.text
        vid = r.json()["version"]["version_id"]
        buf = io.BytesIO()
        picture().save(buf, "PNG")
        spot = {
            "name": "side",
            "centre": [1, 0, 0],
            "normal": [1, 0, 0],
            "width_m": 0.4,
            "height_m": 0.2,
            "image_png_base64": base64.b64encode(buf.getvalue()).decode(),
        }
        params = {"action": "decals", "spots": [spot]}
        j = c.post(f"/api/versions/{vid}/process", json={"operation": "textures", "params": params}).json()
        done = wait(c, j["job_id"], timeout=120)
        assert done["state"] == "COMPLETED", done.get("error")
        new = c.get(f"/api/versions/{done['result']['version_id']}").json()
        assert any(p["name"] == DECAL_PREFIX + "side" for p in new["scene"]["manifest"]["parts"])
        bad = {"action": "decals", "spots": [{"name": "x"}]}
        j = c.post(f"/api/versions/{vid}/process", json={"operation": "textures", "params": bad}).json()
        assert wait(c, j["job_id"], timeout=60)["state"] == "INVALID_INPUT"
    finally:
        ctx.close()
