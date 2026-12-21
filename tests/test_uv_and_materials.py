"""Engineering spec Phase 3 (CPU part): UV quality checks, the validator rules on them, and the added PBR material types."""

from __future__ import annotations

import numpy as np
import pygltflib
import pytest
import trimesh
from PIL import Image

from aro_studio.export.gltf import export_glb
from aro_studio.export.verify import verify_glb
from aro_studio.materials.library import CATEGORY_DEFAULTS, make_material
from aro_studio.scene.model import MaterialCategory, TextureDef
from aro_studio.textures.process import encode
from aro_studio.textures.uv import unwrap_jointly
from aro_studio.textures.uv_quality import coverage_counts, uv_report
from aro_studio.validation.engine import ValidationConfig, run_validation
from tests.conftest import make_scene_from_mesh


def unwrapped(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    return unwrap_jointly({"m": mesh})["m"]


def with_uv(mesh: trimesh.Trimesh, uv: np.ndarray) -> trimesh.Trimesh:
    out = mesh.copy()
    out.visual = trimesh.visual.TextureVisuals(uv=uv)
    return out


def textured_scene(mesh: trimesh.Trimesh, size: int = 1024):
    sc = make_scene_from_mesh(mesh, "body", "prop")
    sc.manifest.textures.append(
        TextureDef(name="bc", file="textures/bc.png", width=size, height=size, sha256="0" * 64, channel="base_color")
    )
    sc.texture_data["textures/bc.png"] = encode(Image.new("RGB", (size, size), (200, 40, 40)))
    sc.manifest.materials[0].textures = {"base_color": "bc"}
    return sc


def check(report: dict, rid: str) -> dict:
    return next(c for c in report["checks"] if c["id"] == rid)


def test_a_clean_unwrap_has_no_overlap_or_stretch_and_reports_texel_density():
    box = trimesh.creation.box(extents=(1.0, 1.0, 1.0))
    r = uv_report(unwrapped(box), resolution=1024)
    assert r.has_uvs and r.overlap_share == 0.0
    assert r.stretch_bad_share < 0.01 and r.anisotropy_bad_share < 0.01
    # a 1 m cube on one 1024 atlas: each face gets well under 1024 px/m, the same on every face
    d = r.texel_density_px_m
    assert 100 < d["median"] < 1024 and d["p90"] / d["p10"] < 1.5


def test_overlapping_islands_are_found():
    m = unwrapped(trimesh.creation.box())
    twice = trimesh.util.concatenate([m, m])  # every island drawn twice on the same texels
    assert uv_report(twice).overlap_share > 0.9


def test_a_squeezed_unwrap_is_reported_as_stretched():
    m = unwrapped(trimesh.creation.box())
    uv = np.asarray(m.visual.uv).copy()
    uv[:, 0] *= 0.1  # every island squeezed 10x along U
    r = uv_report(with_uv(m, uv))
    assert r.anisotropy_bad_share > 0.9


def test_coverage_counts_each_texel_centre_once_for_two_triangles_sharing_an_edge():
    quad = np.array([[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]], [[0.1, 0.1], [0.9, 0.9], [0.1, 0.9]]])
    c = coverage_counts(quad, 64)
    assert c.max() == 1 and (c > 0).mean() > 0.55


def test_no_uvs_is_reported_not_guessed():
    assert not uv_report(trimesh.creation.box()).has_uvs


def test_validator_flags_overlap_and_low_texel_density_on_a_textured_part():
    big = trimesh.creation.box(extents=(4.0, 2.0, 8.0))
    m = unwrapped(big)
    sc = textured_scene(trimesh.util.concatenate([m, m]), size=256)  # overlapping, and 256 px over an 8 m box
    rep = run_validation(sc, category_id="prop", config=ValidationConfig(check_intersections=False))
    assert check(rep, "T007")["status"] == "failed"
    t9 = check(rep, "T009")
    assert t9["status"] == "warning" and t9["details"]["minimum"] == 256.0


def test_validator_passes_a_good_unwrap():
    sc = textured_scene(unwrapped(trimesh.creation.box(extents=(0.5, 0.5, 0.5))), size=1024)
    rep = run_validation(sc, category_id="prop", config=ValidationConfig(check_intersections=False))
    assert check(rep, "T007")["status"] == "passed"
    assert check(rep, "T008")["status"] == "passed"
    assert check(rep, "T009")["status"] == "passed"


def test_uv_rules_do_not_apply_to_flat_colour_assets():
    sc = make_scene_from_mesh(trimesh.creation.box())
    rep = run_validation(sc, category_id="prop", config=ValidationConfig(check_intersections=False))
    assert {check(rep, r)["status"] for r in ("T007", "T008", "T009")} == {"not_applicable"}


def test_every_material_category_has_a_preset():
    assert set(CATEGORY_DEFAULTS) == set(MaterialCategory)
    for spec_type in ("wood", "leather", "fabric", "ceramic", "stone", "concrete", "skin", "water", "translucent"):
        make_material("x", spec_type)


@pytest.mark.parametrize("category, ext", [("water", "KHR_materials_transmission"), ("skin", "KHR_materials_ior")])
def test_transmission_and_ior_reach_the_glb(tmp_path, category, ext):
    sc = make_scene_from_mesh(trimesh.creation.icosphere(2), "ball", "prop")
    sc.manifest.materials[0] = make_material("raw_surface", category)
    data, _ = export_glb(sc)
    assert verify_glb(data, sc)["ok"]
    f = tmp_path / "m.glb"
    f.write_bytes(data)
    gl = pygltflib.GLTF2().load(str(f))
    assert ext in (gl.extensionsUsed or []) and ext in (gl.materials[0].extensions or {})


def test_an_opaque_default_material_adds_no_extensions(tmp_path):
    sc = make_scene_from_mesh(trimesh.creation.icosphere(2), "ball", "prop")
    data, _ = export_glb(sc)
    f = tmp_path / "m.glb"
    f.write_bytes(data)
    gl = pygltflib.GLTF2().load(str(f))
    assert not gl.extensionsUsed
