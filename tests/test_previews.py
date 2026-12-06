"""Phase 5 (docs/cto/08-3d-quality-plan.md): the thumbnail and the 4-view sheet show the model WITH its texture, from the
photo's camera when it is known."""

from __future__ import annotations

import io

import numpy as np
import trimesh
from PIL import Image

from aro_studio.textures.uv import unwrap_jointly
from aro_studio.utils.render import render_textured
from aro_worker.headless import _previews


def textured_box_glb(rgb=(220, 30, 30)) -> bytes:
    box = unwrap_jointly({"m": trimesh.creation.box(extents=(1.0, 0.6, 2.0)).subdivide()})["m"]
    tex = Image.new("RGB", (64, 64), rgb)
    box.visual = trimesh.visual.TextureVisuals(
        uv=box.visual.uv, material=trimesh.visual.material.PBRMaterial(baseColorTexture=tex, metallicFactor=0.0)
    )
    scene = trimesh.Scene()
    scene.add_geometry(box, node_name="Raw_Mesh_LOD0", geom_name="Raw_Mesh_LOD0")
    return scene.export(file_type="glb")


def object_pixels(png: bytes) -> np.ndarray:
    a = np.asarray(Image.open(io.BytesIO(png)).convert("RGB")).astype(int)
    return a[np.abs(a - 238).sum(axis=2) > 30]  # not the background


def test_the_thumbnail_and_sheet_show_the_texture(tmp_path):
    thumb, sheet = _previews(textured_box_glb(), tmp_path, {"azimuth_deg": 46.0, "elevation_deg": 11.0})
    assert thumb and sheet
    assert Image.open(io.BytesIO(thumb)).size == (512, 512)
    assert Image.open(io.BytesIO(sheet)).size == (1024, 1024)
    px = object_pixels(thumb)
    assert len(px) > 5000
    red = (px[:, 0] > 2 * px[:, 1]) & (px[:, 0] > 2 * px[:, 2])
    assert red.mean() > 0.9, "the box is drawn in its texture's colour, not grey"


def test_the_thumbnail_follows_the_photo_camera(tmp_path):
    glb = textured_box_glb()
    side, _ = _previews(glb, tmp_path, {"azimuth_deg": 90.0, "elevation_deg": 0.0})
    front, _ = _previews(glb, tmp_path, {"azimuth_deg": 0.0, "elevation_deg": 0.0})

    # the box is 2 m long on Z and 1 m wide on X: from the side (az 90) it looks about twice as wide as from the front
    def width(png):
        a = np.asarray(Image.open(io.BytesIO(png)).convert("RGB")).astype(int)
        cols = np.where((np.abs(a - 238).sum(axis=2) > 30).any(axis=0))[0]
        return cols.max() - cols.min()

    assert width(side) > 1.6 * width(front)


def test_a_broken_file_gives_no_preview_and_never_raises(tmp_path):
    assert _previews(b"not a glb", tmp_path, None) == (None, None)


def test_untextured_meshes_render_grey():
    img = render_textured(trimesh.creation.box(), None, size=128)
    a = np.asarray(img).astype(int)
    obj = a[np.abs(a - 238).sum(axis=2) > 30]
    assert len(obj) > 500
    assert (np.abs(obj[:, 0] - obj[:, 2]) < 25).all()  # grey, not coloured
