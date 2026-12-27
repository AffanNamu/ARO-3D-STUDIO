"""Phase 5: the spec's 8-dimension score and the self-correction loop.

PLUMBING TEST: the models are synthetic (an icosphere blob with vertex colours, then damaged on purpose). Nothing here is AI
output; it proves the loop finds the damage, repairs it, keeps a repair only when the score rises, and stops."""

from __future__ import annotations

import numpy as np
import pytest
import trimesh

from aro_studio.app_context import build_context
from aro_studio.config import Settings
from aro_studio.core.enums import Stage
from aro_studio.processing.ai_pipeline import AIPipelineOptions, run_ai_pipeline
from aro_studio.quality import self_correct as sc
from aro_studio.quality.benchmark import CRITICAL_CAP
from aro_studio.quality.spec_score import DIMENSIONS, RULE_DIMENSION, spec_score
from aro_studio.validation.engine import RULES
from tests.support import PlumbingEngine


def _check(rid, status="passed", severity="major"):
    return {"id": rid, "title": rid, "severity": severity, "status": status, "message": ""}


def test_every_validator_rule_belongs_to_one_spec_dimension():
    ids = {r[0] for r in RULES}
    assert ids == set(RULE_DIMENSION), ids ^ set(RULE_DIMENSION)
    assert set(RULE_DIMENSION.values()) <= set(DIMENSIONS)
    # every repair targets real rules
    assert {rid for r in sc.REPAIRS for rid in r.fixes} <= ids


def test_score_weights_come_from_the_profile_and_unmeasured_parts_are_left_out():
    val = {"checks": [_check(rid) for rid in RULE_DIMENSION if not rid.startswith("V")]}
    s = spec_score(val, "prop")
    assert s.total == pytest.approx(100.0) and s.partial  # visual and detail were not measured for a prop
    assert not s.dimensions["visual_quality"].measured and not s.dimensions["detail_completeness"].measured
    assert s.dimensions["proportional_accuracy"].weight == 20.0
    s2 = spec_score(val, "prop", looks=5.0)
    assert s2.dimensions["visual_quality"].score == pytest.approx(50.0) and s2.total < s.total
    # a poor outline against the photo pulls proportions down
    s3 = spec_score(val, "prop", photo_iou=0.70)
    assert s3.dimensions["proportional_accuracy"].score < 60.0


def test_a_critical_failure_caps_the_score_and_weak_parts_are_ranked_by_cost():
    checks = [_check(rid) for rid in RULE_DIMENSION if not rid.startswith("V")]
    checks = [c if c["id"] != "C001" else _check("C001", "failed", "critical") for c in checks]
    checks = [c if c["id"] != "T009" else _check("T009", "warning", "minor") for c in checks]
    s = spec_score({"checks": checks}, "prop")
    assert s.capped and s.total == CRITICAL_CAP and s.critical == ["C001"]
    weak = [d.name for d in s.weak()]
    assert weak[0] == "export_integrity" and "uv_texture_quality" in weak
    rep = sc.plan_repair(s, {"checks": checks}, set(), texture_resolution=1024)
    assert rep is not None and rep.name == "rebuild_collision"
    # nothing to raise when the texture is already at the top step
    assert sc.plan_repair(s, {"checks": checks}, {"rebuild_collision"}, texture_resolution=2048) is None


def test_vehicle_problems_a_person_must_fix_are_said_once():
    checks = [_check("V001", "failed", "critical"), _check("V002", "failed", "critical"), _check("V006", "failed")]
    checks += [_check("U008", "failed")]
    lines = sc.needs_human({"checks": checks})
    assert len(lines) == 3 and any(line.startswith("U008") for line in lines)
    assert not any(line.startswith("V006") for line in lines)


@pytest.fixture
def studio(tmp_path):
    ctx = build_context(Settings(data_dir=tmp_path / "d"), engines=[PlumbingEngine()], start_workers=False)
    yield ctx
    ctx.close()


def _prop_version(studio):
    """A finished prop from the real pipeline (self-correction off), as the starting point."""
    from aro_studio.assets.importer import import_mesh_bytes

    m = trimesh.creation.icosphere(subdivisions=5)
    m.apply_scale([1.0, 0.6, 0.5])
    c = ((m.vertices - m.vertices.min(0)) / np.ptp(m.vertices, axis=0) * 255).astype(np.uint8)
    m.visual = trimesh.visual.ColorVisuals(mesh=m, vertex_colors=np.c_[c, np.full(len(c), 255, np.uint8)])
    p = studio.projects.create("self-correct")
    a = studio.assets.create_asset(p["project_id"], "blob", "prop")
    scene, _ = import_mesh_bytes(m.export(file_type="glb"), "raw.glb", name="blob", category="prop", max_bytes=10**8)
    raw = studio.assets.add_version(a["asset_id"], scene, stage=Stage.RAW, operation="import")
    rep = run_ai_pipeline(
        studio.processing,
        studio.assets,
        raw["version_id"],
        AIPipelineOptions(length_m=1.0, length_supplied=True, self_correct=False),
    )
    assert rep["ok"], [s for s in rep["steps"] if s["status"] != "PASS"]
    return a, rep["final_version_id"]


def _damage(studio, asset, version_id, *, hole=True, drop_collision=True):
    scene = studio.assets.load_scene(version_id).copy()
    if hole:
        for mesh in scene.meshes.values():
            keep = np.ones(len(mesh.faces), dtype=bool)
            keep[:40] = False  # punch a hole
            mesh.update_faces(keep)
            mesh.remove_unreferenced_vertices()
    if drop_collision:
        scene.manifest.colliders = []
    return studio.assets.add_version(asset["asset_id"], scene, stage=Stage.PROCESSED, operation="damage")["version_id"]


def test_loop_repairs_a_damaged_model_and_reports_each_round(studio):
    asset, good = _prop_version(studio)
    bad = _damage(studio, asset, good)
    out = sc.run_self_correction(studio.processing, bad, "prop", max_rounds=3)
    assert out["changed"] and out["best_version_id"] != bad
    assert out["after"]["total"] > out["before"]["total"]
    assert {"C001", "G008"} <= set(out["fixed"])  # collision rebuilt, hole closed
    assert all(not r.get("new_problems") for r in out["rounds"] if r["kept"])  # a kept repair adds no new problem
    assert 1 <= len(out["rounds"]) <= 3
    assert all("seconds" in r and "repair" in r for r in out["rounds"])
    # the kept version still has its texture, collision and LODs
    best = studio.assets.load_scene(out["best_version_id"])
    assert best.manifest.textures and best.manifest.colliders and best.manifest.lods
    # nothing was deleted: the damaged version is still in the history
    assert studio.assets.get_version(bad)["version_id"] == bad


def test_a_repair_that_does_not_raise_the_score_is_discarded(studio, monkeypatch):
    asset, good = _prop_version(studio)
    bad = _damage(studio, asset, good, hole=False)
    real = sc.spec_score
    calls = {"n": 0}

    def worse(val, category, **kw):
        s = real(val, category, **kw)
        calls["n"] += 1
        if calls["n"] > 1:  # every re-score after a repair comes out lower
            s.total = s.uncapped = 10.0
        return s

    monkeypatch.setattr(sc, "spec_score", worse)
    out = sc.run_self_correction(studio.processing, bad, "prop", max_rounds=2)
    assert not out["changed"] and out["best_version_id"] == bad
    assert out["rounds"] and all(r["kept"] is False for r in out["rounds"])


def test_clean_model_is_left_alone(studio):
    _, good = _prop_version(studio)
    out = sc.run_self_correction(studio.processing, good, "prop", max_rounds=3)
    assert out["rounds"] == [] or all(not r["kept"] for r in out["rounds"])
    assert out["after"]["total"] >= out["before"]["total"]


def test_pipeline_reports_the_spec_score(studio):
    from aro_studio.assets.importer import import_mesh_bytes

    m = trimesh.creation.icosphere(subdivisions=4)
    p = studio.projects.create("pipe")
    a = studio.assets.create_asset(p["project_id"], "ball", "household_object")
    scene, _ = import_mesh_bytes(
        m.export(file_type="glb"), "raw.glb", name="ball", category="household_object", max_bytes=10**8
    )
    raw = studio.assets.add_version(a["asset_id"], scene, stage=Stage.RAW, operation="import")
    rep = run_ai_pipeline(studio.processing, studio.assets, raw["version_id"], AIPipelineOptions(length_m=0.2))
    assert rep["ok"]
    assert rep["quality_score"] and set(rep["quality_score"]["dimensions"]) == set(DIMENSIONS)
    assert rep["self_correction"]["score_after"] >= rep["self_correction"]["score_before"]
    assert any("quality score (spec, 8 dimensions)" in n for n in rep["needs_human"])


def test_skipped_repairs_are_never_tried_and_a_given_validation_is_reused(studio):
    asset, good = _prop_version(studio)
    bad = _damage(studio, asset, good, hole=False)
    from aro_studio.validation.engine import profile_config

    val = studio.processing.validation.validate_version(bad, profile_config("prop"))
    out = sc.run_self_correction(
        studio.processing, bad, "prop", skip={"rebuild_collision"}, start_validation=val, max_rounds=2
    )
    assert all(r["repair"] != "rebuild_collision" for r in out["rounds"])
    assert "C001" in out["remaining"]
    # an exhausted time budget starts no round at all
    out = sc.run_self_correction(studio.processing, bad, "prop", time_budget_s=-1.0)
    assert out["rounds"] == [] and out["stopped_by_time_budget"]
