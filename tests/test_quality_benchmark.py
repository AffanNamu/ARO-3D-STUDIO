"""Phase 0 (docs/cto/08-3d-quality-plan.md): the 0-100 quality score and its gates."""

from __future__ import annotations

import pytest
import trimesh
from PIL import Image

from aro_studio.quality.benchmark import (
    ObjectScore,
    floating_pieces,
    score_object,
    silhouette_points,
    summarise,
)
from aro_studio.textures.uv import unwrap_jointly
from aro_studio.utils.render import render_textured


def textured(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    m = unwrap_jointly({"m": mesh})["m"]
    tex = Image.new("RGB", (64, 64), (200, 60, 40))
    m.visual = trimesh.visual.TextureVisuals(
        uv=m.visual.uv, material=trimesh.visual.material.PBRMaterial(baseColorTexture=tex, metallicFactor=0.0)
    )
    return m


def glb(mesh: trimesh.Trimesh, path):
    scene = trimesh.Scene()
    scene.add_geometry(mesh, node_name="Raw_Mesh_LOD0", geom_name="Raw_Mesh_LOD0")
    path.write_bytes(scene.export(file_type="glb"))
    return path


def photo_of(mesh: trimesh.Trimesh, az=40.0, el=10.0) -> Image.Image:
    return render_textured(
        mesh,
        mesh.visual.material.baseColorTexture,
        azimuth_deg=az,
        elevation_deg=el,
        size=512,
        background=(255, 255, 255),
    )


def test_silhouette_points_scale_from_0_70_to_0_95():
    assert silhouette_points(0.6) == 0 and silhouette_points(0.70) == 0
    assert silhouette_points(0.825) == pytest.approx(7.5)
    assert silhouette_points(0.95) == 15 and silhouette_points(1.0) == 15


def test_a_floating_piece_is_found_and_touching_pieces_are_not():
    body = trimesh.creation.box(extents=(2, 1, 4))
    touching = trimesh.creation.box(extents=(0.5, 0.5, 0.5))
    touching.apply_translation((1.25, 0, 0))  # shares the face x = 1
    floating = trimesh.creation.box(extents=(0.5, 0.5, 0.5))
    floating.apply_translation((0, 3, 0))
    assert floating_pieces(trimesh.util.concatenate([body, touching])) == 0
    assert floating_pieces(trimesh.util.concatenate([body, touching, floating])) == 1


def test_a_clean_object_scores_well_and_a_ground_disc_costs_points(tmp_path):
    body = trimesh.creation.box(extents=(1.6, 1.2, 3.0)).subdivide().subdivide()
    body.apply_translation((0, 0.6, 0))
    clean = textured(body)
    report = {"validation": {"overall": 90.0}}
    s = score_object(
        "box", glb(clean, tmp_path / "a.glb"), photo_of(clean), category="furniture", report=report, looks=8
    )
    assert not s.partial
    assert s.silhouette >= 12, s
    assert s.clean_geometry == 15 and s.game_ready == pytest.approx(13.5)
    assert s.looks == 32
    assert 0.15 < s.detail["observed_share"] < 0.7
    assert s.total > 70

    disc = trimesh.creation.box(extents=(3.0, 0.04, 4.4))
    disc.apply_translation((0, -0.02, 0))
    with_disc = textured(trimesh.util.concatenate([body, disc]))
    s2 = score_object(
        "box+disc", glb(with_disc, tmp_path / "b.glb"), photo_of(clean), category="furniture", report=report, looks=8
    )
    assert s2.detail["geometry_checks"]["no_ground_layer"] is False
    assert s2.clean_geometry == 10


def test_without_a_judge_or_a_report_the_score_is_partial_and_scaled(tmp_path):
    body = textured(trimesh.creation.box(extents=(1.6, 1.2, 3.0)).subdivide())
    s = score_object("box", glb(body, tmp_path / "a.glb"), photo_of(body), category="furniture")
    assert s.partial and s.looks is None and s.game_ready is None
    measured = s.silhouette + s.coverage + s.clean_geometry
    assert s.total == pytest.approx(100 * measured / 45, abs=0.2)


def _s(total, partial=False):
    return ObjectScore("x", "other", None, 0, 0, 0, None, total, partial)


def test_summary_gates_and_never_mixes_partial_with_full_scores():
    ok = summarise([_s(75), _s(72), _s(68)])
    assert ok["mean"] == pytest.approx(71.7) and ok["min"] == 68 and ok["passes_gates"]
    low = summarise([_s(90), _s(90), _s(45)])
    assert not low["passes_gates"]  # one object under 50
    mixed = summarise([_s(80), _s(30, partial=True)])
    assert mixed["mean"] == 80 and mixed["partial_mean"] == 30 and not mixed["passes_gates"]


def test_a_photo_whose_background_was_never_removed_earns_no_outline_or_coverage(tmp_path):
    # a busy street photo with no matting model: the engine models the whole frame as a box with the photo on it, and an outline
    # check against that same uncut frame would pass it. The score must not reward it.
    import numpy as np

    rng = np.random.default_rng(0)
    busy = Image.fromarray(rng.integers(0, 255, (512, 768, 3), dtype=np.uint8))
    board = textured(trimesh.creation.box(extents=(3.0, 2.0, 0.2)).subdivide())
    s = score_object("street", glb(board, tmp_path / "b.glb"), busy, category="special_vehicle")
    assert s.detail.get("background_not_removed") is True
    assert s.silhouette == 0 and s.coverage == 0
