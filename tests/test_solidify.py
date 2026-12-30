"""The closing step on simple open shells."""

import numpy as np
import pytest
import trimesh

from aro_studio.geometry.solidify import blocked_counts, visible


def _open_back_box() -> trimesh.Trimesh:
    b = trimesh.creation.box((1.0, 0.6, 0.8))
    keep = b.face_normals[:, 2] > -0.9  # take the back wall (-Z) away: the side the picture cannot see
    b.update_faces(keep)
    return b


def test_visible_rays_stop_at_surface():
    occ = np.zeros((5, 5, 5), bool)
    occ[2, 2, 2] = True
    v = visible(occ, (0, 0, 1))
    assert not v[2, 2, 0] and v[2, 2, 3] and v[2, 1, 0]
    assert not visible(occ, (1, 0, 1))[1, 2, 1]


def test_ground_counts_as_closed():
    occ = np.zeros((3, 4, 3), bool)
    assert blocked_counts(occ, ground_axis=1).max() == 1
    assert blocked_counts(occ, ground_axis=None).max() == 0


def test_open_back_box_gets_a_closed_filler():
    pytest.importorskip("skimage")
    from aro_studio.geometry.solidify import filler

    box = _open_back_box()
    fm, rep = filler(box, voxels_long_side=48)
    assert fm is not None and rep["watertight"]
    assert fm.volume > 0.6 * 1.0 * 0.6 * 0.8  # most of the inside is filled
    assert np.all(fm.bounds[0] >= box.bounds[0] - 0.05) and np.all(fm.bounds[1] <= box.bounds[1] + 0.05)


def test_gap_the_camera_sees_stays_empty():
    pytest.importorskip("skimage")
    from aro_studio.geometry.solidify import filler

    # a closed block with a free-standing pillar in front of it: the gap between them is open air the camera sees
    block = trimesh.creation.box((1.0, 1.0, 1.0))
    move = trimesh.transformations.translation_matrix((0.0, 0.0, 0.8))
    pillar = trimesh.creation.box((0.1, 1.0, 0.1), transform=move)
    fm, _ = filler(trimesh.util.concatenate([block, pillar]), voxels_long_side=48)
    assert fm is not None
    assert fm.bounds[1][2] < 0.6  # nothing was filled out to the pillar
