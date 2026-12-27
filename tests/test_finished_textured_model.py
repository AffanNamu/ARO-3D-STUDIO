"""A FINISHED textured model from a strong engine (Tripo, Meshy, Rodin...) must come out of the Studio looking as it went in.

Found on 21 Dec with a Tripo keke (502k triangles, 4K base colour + normal + metallic-roughness): the clean-up / decimate / re-bake route
painted the photo's background onto its back, dropped the normal and metallic-roughness maps and blurred the colour. The keep route
moves it into the game frame, cuts its triangles keeping the UVs (so its own maps stay valid), and re-bakes nothing."""

from __future__ import annotations

import io

import numpy as np
import pytest
import trimesh
from PIL import Image

from aro_studio.app_context import build_context
from aro_studio.assets.importer import import_mesh_bytes
from aro_studio.config import Settings
from aro_studio.core.enums import Stage
from aro_studio.geometry import simplify_uv
from aro_studio.processing.ai_pipeline import AIPipelineOptions, run_ai_pipeline
from aro_studio.scene.factory import scene_from_mesh
from aro_studio.scene.model import Provenance
from tests.support import PlumbingEngine

needs_simplifier = pytest.mark.skipif(not simplify_uv.available(), reason="meshoptimizer is not installed")


def finished_model(subdivisions: int = 4) -> trimesh.Trimesh:
    """An engine-style textured model: dense, UV-mapped, with base colour, normal and packed metallic-roughness maps."""
    m = trimesh.creation.icosphere(subdivisions=subdivisions)
    m.apply_scale([2.0, 0.8, 1.0])
    v = np.asarray(m.vertices) / np.linalg.norm(m.vertices, axis=1, keepdims=True)
    uv = np.c_[np.arctan2(v[:, 0], v[:, 2]) / (2 * np.pi) + 0.5, np.arcsin(np.clip(v[:, 1], -1, 1)) / np.pi + 0.5]
    yy, xx = np.mgrid[0:256, 0:256]
    base = np.stack([(xx // 32 % 2) * 200 + 40, np.full_like(xx, 170), (yy // 32 % 2) * 180 + 30], -1).astype(np.uint8)
    normal = np.zeros((128, 128, 3), np.uint8) + np.array([128, 128, 255], np.uint8)
    mr = np.zeros((128, 128, 3), np.uint8) + np.array([255, 90, 230], np.uint8)  # R occlusion, G roughness, B metallic
    out = trimesh.Trimesh(m.vertices, m.faces, process=False)
    out.visual = trimesh.visual.TextureVisuals(
        uv=uv,
        material=trimesh.visual.material.PBRMaterial(
            baseColorTexture=Image.fromarray(base, "RGB"),
            normalTexture=Image.fromarray(normal, "RGB"),
            metallicRoughnessTexture=Image.fromarray(mr, "RGB"),
        ),
    )
    return out


def test_import_keeps_the_normal_and_metallic_roughness_maps():
    glb = trimesh.Scene(finished_model(3)).export(file_type="glb")
    sc, rep = import_mesh_bytes(glb, "finished.glb", name="f", category="prop", max_bytes=50_000_000)
    mat = sc.manifest.materials[0]
    assert set(mat.textures) == {"base_color", "normal", "roughness", "metallic"}, mat.textures
    # glTF: no factor means 1.0, so the maps carry the values
    assert mat.metallic == 1.0 and mat.roughness == 1.0
    chans = {t.channel: t for t in sc.manifest.textures}
    assert chans["normal"].colorspace == "linear" and chans["roughness"].colorspace == "linear"
    rough = np.asarray(Image.open(io.BytesIO(sc.texture_data[chans["roughness"].file])))
    metal = np.asarray(Image.open(io.BytesIO(sc.texture_data[chans["metallic"].file])))
    assert rough.ndim == 2 and abs(int(rough.mean()) - 90) <= 1  # the G channel
    assert metal.ndim == 2 and abs(int(metal.mean()) - 230) <= 1  # the B channel


def test_engine_output_keeps_all_its_maps():
    sc = scene_from_mesh(finished_model(3), "f", "prop", Provenance(source="ai_reconstruction", engine_id="tripo"))
    assert set(sc.manifest.materials[0].textures) == {"base_color", "normal", "roughness", "metallic"}


@needs_simplifier
def test_simplify_keeps_every_uv_and_the_shape():
    m = finished_model(5)  # 20,480 triangles
    low, rep = simplify_uv.simplify_keep_uv(m, target_faces=2_000)
    assert len(low.faces) <= 2_000 and len(low.faces) > 1_500
    # each kept vertex keeps its own UV exactly: the same (position, uv) pair exists in the input
    src = {(tuple(np.round(p, 6)), tuple(np.round(t, 6))) for p, t in zip(m.vertices, m.visual.uv, strict=True)}
    kept = {(tuple(np.round(p, 6)), tuple(np.round(t, 6))) for p, t in zip(low.vertices, low.visual.uv, strict=True)}
    assert kept <= src
    assert rep.details["deviation_p99_share"] < 0.01
    assert rep.details["tidy"]["defects_after"]["collapsed"] == 0


def test_tidy_drops_collapsed_and_folded_triangles_and_keeps_uvs():
    m = finished_model(2)
    v, f = np.asarray(m.vertices), np.asarray(m.faces)
    a, b, c = f[0]
    # a folded pair (same three corners, opposite winding) and a collapsed triangle (two corners at one position, other UV copy)
    v2 = np.r_[v, v[[a]]]
    uv2 = np.r_[np.asarray(m.visual.uv), [[0.9, 0.9]]]
    f2 = np.r_[f, [[a, c, b], [a, len(v), b]]]
    bad = trimesh.Trimesh(v2, f2, process=False)
    bad.visual = trimesh.visual.TextureVisuals(uv=uv2)
    before = simplify_uv.surface_defects(bad)
    assert before["collapsed"] == 1 and before["duplicate_triangles"] == 1 and before["non_manifold_edges"] > 0
    out, rep = simplify_uv.tidy_after_cut(bad)
    after = rep["defects_after"]
    assert after == {"collapsed": 0, "non_manifold_edges": 0, "open_edges": 0, "duplicate_triangles": 0}, after
    assert len(out.visual.uv) == len(out.vertices)


@pytest.fixture
def studio(tmp_path):
    ctx = build_context(Settings(data_dir=tmp_path / "d"), engines=[PlumbingEngine()], start_workers=False)
    yield ctx
    ctx.close()


def _raw(studio, mesh):
    p = studio.projects.create("finished")
    a = studio.assets.create_asset(p["project_id"], "finished", "prop")
    sc = scene_from_mesh(mesh, "finished", "prop", Provenance(source="ai_reconstruction", engine_id="tripo"))
    return studio.assets.add_version(a["asset_id"], sc, stage=Stage.RAW, operation="generation")["version_id"], sc


def _opts(**kw):
    return AIPipelineOptions(up="+Y", forward="+Z", length_m=2.0, length_supplied=True, target_triangles=2_000, **kw)


@needs_simplifier
def test_a_finished_model_keeps_its_maps_and_only_loses_triangles(studio):
    mesh = finished_model(5)
    raw_id, raw = _raw(studio, mesh)
    rep = run_ai_pipeline(studio.processing, studio.assets, raw_id, _opts())
    assert rep["ok"], [s for s in rep["steps"] if s["status"] != "PASS"]
    names = [s["step"] for s in rep["steps"]]
    assert any("cut triangles keeping the UVs" in n for n in names)
    for gone in ("decimate for texturing", "unwrap + bake", "project the reference image", "fill holes + smooth"):
        assert not any(gone in n for n in names), gone
    final = studio.assets.load_scene(rep["final_version_id"])
    assert final.triangle_count <= 2_000
    # the maps are the engine's own, byte for byte
    assert {t.sha256 for t in final.manifest.textures} == {t.sha256 for t in raw.manifest.textures}
    assert set(final.manifest.materials[0].textures) == {"base_color", "normal", "roughness", "metallic"}
    # every LOD still carries UVs, so it shows the same texture
    for level, meshes in final.lod_meshes.items():
        for m in meshes.values():
            assert simplify_uv.has_uv(m), level


def test_without_the_simplifier_the_full_mesh_is_kept_not_broken(studio, monkeypatch):
    monkeypatch.setattr(simplify_uv, "available", lambda: False)
    mesh = finished_model(4)
    raw_id, raw = _raw(studio, mesh)
    rep = run_ai_pipeline(studio.processing, studio.assets, raw_id, _opts(lod=False))
    assert rep["ok"]
    assert studio.assets.load_scene(rep["final_version_id"]).triangle_count == len(mesh.faces)
    assert any("not installed" in n for n in rep["needs_human"])


@needs_simplifier
def test_a_cut_that_moves_the_surface_too_far_is_refused(studio):
    mesh = finished_model(5)
    raw_id, _ = _raw(studio, mesh)
    rep = run_ai_pipeline(studio.processing, studio.assets, raw_id, _opts(lod=False, max_simplify_deviation=1e-9))
    assert rep["ok"]
    cut = next(s for s in rep["steps"] if "cut triangles" in s["step"])
    assert cut["status"] == "SKIPPED"
    assert studio.assets.load_scene(rep["final_version_id"]).triangle_count == len(mesh.faces)


def _on_a_plate(body: trimesh.Trimesh) -> trimesh.Trimesh:
    """The body (long side on Z) standing on a thin, wide, diagonal plate, as our engine built the photo's floor shadow on Dec 21."""
    plate = trimesh.creation.cylinder(radius=1.0, height=0.02, sections=48)
    plate.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))  # flat on the ground (+Y up)
    plate.apply_scale([3.4, 1.0, 1.4])  # wider and longer than the body (4 x 2): it would set the turn and the length
    plate.apply_transform(trimesh.transformations.rotation_matrix(np.radians(45), [0, 1, 0]))
    plate.apply_translation([0, body.bounds[0][1] - 0.01, 0])
    v = np.r_[body.vertices, plate.vertices]
    f = np.r_[body.faces, plate.faces + len(body.vertices)]
    uv = np.r_[body.visual.uv, np.full((len(plate.vertices), 2), 0.5)]
    out = trimesh.Trimesh(v, f, process=False)
    out.visual = trimesh.visual.TextureVisuals(uv=uv, material=body.visual.material)
    return out


@needs_simplifier
def test_a_ground_plate_is_cut_off_before_the_turn_and_the_maps_stay(studio):
    body = finished_model(5)
    body.apply_transform(
        trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0])
    )  # long side on Z, as the frame wants
    raw_id, raw = _raw(studio, _on_a_plate(body))
    opts = AIPipelineOptions(up="+Y", length_m=2.0, length_supplied=True, target_triangles=2_000, lod=False)
    rep = run_ai_pipeline(studio.processing, studio.assets, raw_id, opts)
    assert rep["ok"], [s for s in rep["steps"] if s["status"] != "PASS"]
    final = studio.assets.load_scene(rep["final_version_id"])
    v = np.concatenate([np.asarray(m.vertices) for m in final.meshes.values()])
    ext = v.max(0) - v.min(0)
    # the plate is gone and the body was not turned: its long side is still on Z and sets the 2 m length
    assert ext[2] == pytest.approx(2.0, rel=0.02) and ext[0] == pytest.approx(1.0, rel=0.05), ext.round(3)
    assert {t.sha256 for t in final.manifest.textures} == {t.sha256 for t in raw.manifest.textures}
