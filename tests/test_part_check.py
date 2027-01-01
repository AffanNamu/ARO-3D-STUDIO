"""The broken-part check on simple shapes."""

import numpy as np
import trimesh

from aro_studio.quality.part_check import check_part, drop_loose_bits, outline_iou, stand_on_ground, turned


def _alpha_of_box(w: int, h: int, size: int = 200) -> np.ndarray:
    a = np.zeros((size, size))
    a[size - h - 10 : size - 10, 20 : 20 + w] = 1.0
    return a


def test_clean_box_is_kept():
    box = trimesh.creation.box((2.0, 1.0, 1.0))
    box.apply_translation([0, 0.5, 0])  # stands on y = 0
    r = check_part("box", box, _alpha_of_box(160, 80), ground_y=0.0)
    assert r.verdict == "keep", r
    assert r.measures["outline_iou"] > 0.9


def test_squashed_part_is_built_again_then_reported_weak():
    flat = trimesh.creation.box((2.0, 0.2, 1.0))  # the picture shows a tall box, the model is flat
    alpha = _alpha_of_box(80, 160)
    first = check_part("car", flat, alpha, tries=1, max_tries=2)
    assert first.verdict == "rebuild" and "outline" in first.reasons[0]
    second = check_part("car", flat, alpha, tries=2, max_tries=2)
    assert second.verdict == "weak"


def test_floating_part_and_crumbs_are_repaired():
    box = trimesh.creation.box((1.0, 1.0, 1.0))
    box.apply_translation([0, 2.0, 0])  # hangs 1.5 above the ground
    crumb = trimesh.creation.box((0.2, 0.2, 0.2))
    crumb.apply_translation([3.0, 2.0, 0])
    m = trimesh.util.concatenate([box, crumb])
    r = check_part("fountain", m, ground_y=0.0)
    assert r.verdict == "repair"
    assert "stand it on the ground" in r.next_step and "drop loose bits" in r.next_step
    fixed = stand_on_ground(drop_loose_bits(m), 0.0)
    again = check_part("fountain", fixed, ground_y=0.0)
    assert again.verdict == "keep", again


def test_open_shell_needs_closing():
    box = trimesh.creation.box((1.0, 1.0, 1.0))
    box.update_faces(box.face_normals[:, 2] > -0.9)
    r = check_part("house", box)
    assert r.verdict == "repair" and "close the shell" in r.next_step


def test_outline_iou_is_scale_free():
    box = trimesh.creation.box((4.0, 2.0, 1.0))
    assert outline_iou(box, _alpha_of_box(160, 80)) > 0.9


def test_split_check_flags_upright_things_left_out_but_not_the_floor():
    from aro_studio.quality.part_check import check_split

    h, w = 200, 200
    labels = np.zeros((h, w), np.int32)
    labels[20:120, 50:150] = 1  # the subject, far
    rows = np.linspace(0.1, 0.9, h)[:, None] * np.ones((1, w))  # a floor: nearer going down
    depth = rows.copy()
    depth[20:120, 50:150] = 0.3
    assert check_split(labels, depth)["left_out_note"] == ""
    depth[130:190, 10:60] = 0.8  # a gate pillar standing in front, same depth top to bottom
    r = check_split(labels, depth)
    assert r["left_out_note"] and r["left_out_upright_share"] > 0.02
    assert check_split(labels, depth, cut_out_given=True)["left_out_note"] == ""


def test_part_built_facing_another_way_is_turned_not_rebuilt():
    box = trimesh.creation.box((2.0, 1.0, 0.6))  # long side to the front, as in the picture
    box.apply_translation([0, 0.5, 0])
    side_on = turned(box, 90)  # built facing the camera with its short end
    alpha = _alpha_of_box(160, 80)
    assert outline_iou(side_on, alpha) < 0.6  # judged unturned, it would be built again
    r = check_part("car", side_on, alpha, ground_y=0.0)
    assert r.verdict == "repair", r
    assert r.measures["turn_deg"] in (90, 270) and r.measures["outline_iou"] > 0.9
    assert "turn it" in r.next_step
    again = check_part("car", turned(side_on, r.measures["turn_deg"]), alpha, ground_y=0.0)
    assert again.verdict == "keep" and again.measures["turn_deg"] == 0
