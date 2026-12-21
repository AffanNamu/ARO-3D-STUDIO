"""REGRESSION (found by the Phase 7 end-to-end dry run, 21 Dec): a textured engine output (TRELLIS.2 returns one) lost its texture.

1. ``scene_from_mesh`` stored the mesh but not its texture image, so the raw version came out untextured and the Studio then
   painted the reference photo (background included) onto the model.
2. The clean-up saw every UV seam as a hole: ``fill_holes`` capped the seams (here 20,803 -> 38,650 faces on the 19 Dec keke) and
   dropped the texture, and smoothing tore the seams open.

Now the raw scene keeps the texture, the clean-up welds across seams, and the bake takes its colour from the raw mesh moved into the
model's frame with its texture intact."""

from __future__ import annotations

import io

import numpy as np
import pytest
import trimesh
from PIL import Image

from aro_studio.app_context import build_context
from aro_studio.config import Settings
from aro_studio.core.enums import Stage
from aro_studio.processing.ai_pipeline import AIPipelineOptions, run_ai_pipeline
from aro_studio.scene.factory import scene_from_mesh
from aro_studio.scene.model import Provenance
from aro_studio.textures.pipeline import part_colours
from tests.support import PlumbingEngine
from tests.test_blender_export import textured_scene


def engine_mesh() -> tuple[trimesh.Trimesh, Image.Image]:
    """A UV-unwrapped, textured mesh (seams split its vertices), as an engine's GLB loads in trimesh."""
    sc = textured_scene()
    m = sc.meshes["ball"]
    mat = sc.manifest.material(sc.manifest.part("ball").material)
    tdef = sc.manifest.texture(mat.textures["base_color"])
    img = Image.open(io.BytesIO(sc.texture_data[tdef.file])).convert("RGB")
    mesh = trimesh.Trimesh(np.asarray(m.vertices), np.asarray(m.faces), process=False)
    mesh.visual = trimesh.visual.TextureVisuals(
        uv=np.asarray(m.visual.uv), material=trimesh.visual.material.PBRMaterial(baseColorTexture=img)
    )
    return mesh, img


def test_scene_from_mesh_keeps_the_engines_texture():
    mesh, img = engine_mesh()
    sc = scene_from_mesh(mesh, "ball", "prop", Provenance(source="ai_reconstruction", engine_id="trellis2"))
    assert sc.manifest.textures and sc.texture_data
    assert part_colours(sc, "Raw_Mesh", probe=True)
    stored = Image.open(io.BytesIO(next(iter(sc.texture_data.values())))).convert("RGB")
    assert stored.size == img.size and np.array_equal(np.asarray(stored), np.asarray(img))


@pytest.fixture
def studio(tmp_path):
    ctx = build_context(Settings(data_dir=tmp_path / "d"), engines=[PlumbingEngine()], start_workers=False)
    yield ctx
    ctx.close()


def test_textured_engine_output_keeps_its_shape_and_colour_through_the_pipeline(studio):
    mesh, img = engine_mesh()
    p = studio.projects.create("textured")
    a = studio.assets.create_asset(p["project_id"], "ball", "prop")
    raw_scene = scene_from_mesh(mesh, "ball", "prop", Provenance(source="ai_reconstruction", engine_id="trellis2"))
    raw = studio.assets.add_version(a["asset_id"], raw_scene, stage=Stage.RAW, operation="generation")
    rep = run_ai_pipeline(
        studio.processing,
        studio.assets,
        raw["version_id"],
        AIPipelineOptions(
            up="+Y", forward="+Z", length_m=4.0, length_supplied=True, smooth_iterations=4, keep_engine_texture=False
        ),  # the clean-up + re-bake route (a finished model takes the keep route: tests/test_finished_textured_model.py)
    )
    assert rep["ok"], [s for s in rep["steps"] if s["status"] != "PASS"]
    names = [s["step"] for s in rep["steps"]]
    assert any("keep the engine's texture" in n for n in names)
    assert not any("project the reference image" in n for n in names)  # nothing painted over the engine's colours
    # the seams were not capped: the cleaned mesh has about as many faces as the engine's (not ~2x)
    cleaned = studio.assets.load_scene(rep["cleaned_version_id"])
    assert cleaned.triangle_count <= len(mesh.faces) * 1.1
    # the final texture carries the engine's colours (a white or flat bake would fail this)
    final = studio.assets.load_scene(rep["final_version_id"])
    assert final.manifest.textures
    tex = np.asarray(
        Image.open(io.BytesIO(final.texture_data[final.manifest.textures[0].file])).convert("RGB"), dtype=float
    )
    used = tex.reshape(-1, 3)
    used = used[used.sum(axis=1) > 30]
    src = np.asarray(img, dtype=float).reshape(-1, 3)
    src = src[src.sum(axis=1) > 30]
    assert np.abs(used.mean(axis=0) - src.mean(axis=0)).max() < 25, (used.mean(axis=0), src.mean(axis=0))
    assert used.std(axis=0).mean() > 0.5 * src.std(axis=0).mean()  # the pattern survived, not one flat colour
