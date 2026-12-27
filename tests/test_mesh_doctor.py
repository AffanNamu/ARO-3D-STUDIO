"""Mesh doctor (geometry/doctor.py): inspect, repair, re-check, bounded rounds, never worse."""

from __future__ import annotations

import json

import numpy as np
import pytest
import trimesh

from aro_studio.geometry.doctor import diagnose, doctor_op, rebuild_available, run_doctor, shape_change
from aro_studio.geometry.pipeline import known_operations

needs_rebuild = pytest.mark.skipif(
    not rebuild_available()[0], reason="scikit-image and manifold3d are needed for the rebuild"
)


def box(extents=(2.0, 1.0, 4.0)) -> trimesh.Trimesh:
    return trimesh.creation.box(extents=extents).subdivide().subdivide()


def doubled_sheets() -> trimesh.Trimesh:
    """What single-view AI engines return: an open shell plus a second, slightly turned copy cutting through it."""
    a = box()
    a.update_faces(a.face_normals[:, 1] < 0.9)  # no roof: open
    a.remove_unreferenced_vertices()
    b = a.copy()
    b.apply_transform(trimesh.transformations.rotation_matrix(np.radians(1.0), (0, 1, 0)))
    b.apply_scale(1.005)
    return trimesh.util.concatenate([a, b])


def test_a_clean_closed_box_is_left_alone():
    m = box()
    res = run_doctor(m)
    assert res.before.clean and res.status == "clean"
    assert res.rounds == []
    assert res.mesh is m


def test_the_defect_list_is_ranked_worst_first_and_says_what_fixes_each():
    d = diagnose(doubled_sheets())
    sev = [x.severity for x in d.defects]
    order = {"critical": 0, "major": 1, "minor": 2, "info": 3}
    assert sev == sorted(sev, key=order.__getitem__)
    assert {x.action for x in d.defects} <= {"light_repair", "rebuild", "needs_user"}
    assert d.summary["crossing_pairs"] > 0 and not d.clean


def test_light_repair_fixes_flipped_and_duplicated_faces_without_moving_the_surface():
    m = box()
    faces = np.asarray(m.faces).copy()
    faces[:10] = faces[:10, ::-1]  # flip 10 triangles
    broken = trimesh.Trimesh(m.vertices, np.vstack([faces, faces[:5]]), process=False)  # and duplicate 5
    res = run_doctor(broken, allow_rebuild=False)
    assert res.status == "clean", res.to_dict()
    assert res.after.summary["watertight"] and res.after.summary["winding_consistent"]
    assert shape_change(res.mesh, m)["max_m"] < 1e-6


@needs_rebuild
def test_doubled_open_sheets_are_rebuilt_into_one_closed_surface_close_to_the_original():
    src = doubled_sheets()
    res = run_doctor(src, target_faces=4000)
    s = res.after.summary
    assert res.status in ("clean", "improved")
    assert s["pieces"] == 1 and s["holes"] == 0 and s["watertight"]
    assert s["crossing_pairs"] < res.before.summary["crossing_pairs"]
    assert any(r.action == "rebuild" and r.kept for r in res.rounds)
    # every part of the original surface is still there (one way: closing the open roof adds surface on purpose)
    pts, _ = trimesh.sample.sample_surface(src, 5000, seed=1)
    _, dist, _ = trimesh.proximity.closest_point(res.mesh, pts)
    assert np.percentile(dist, 95) < 0.015 * 4.0
    assert len(res.rounds) <= 3


@needs_rebuild
def test_a_rebuild_that_moves_the_surface_too_far_is_discarded_and_reported():
    src = doubled_sheets()
    res = run_doctor(src, target_faces=4000, max_shape_change=1e-6)
    assert not any(r.action == "rebuild" and r.kept for r in res.rounds)
    assert any("needs a different method" in n for n in res.notes)
    assert res.after.score <= res.before.score  # never worse


def test_rounds_are_bounded():
    res = run_doctor(doubled_sheets(), max_rounds=1, target_faces=4000)
    assert len(res.rounds) <= 1


def test_the_pipeline_operation_reports_like_the_other_operations():
    assert "mesh_doctor" in known_operations()
    out, rep = doctor_op(box(), max_rounds=2, ignored_param=1)
    d = rep.to_dict()
    assert d["op"] == "mesh_doctor" and d["details"]["status"] == "clean"
    json.dumps(d)  # stored in the step report
