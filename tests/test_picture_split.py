"""The picture splitter's own logic, on made-up cut-outs and depth maps (no models needed)."""

import numpy as np
from PIL import Image

from aro_studio.imaging.split import part_pictures, split_labels


def _scene():
    h, w = 200, 300
    alpha = np.zeros((h, w))
    depth = np.full((h, w), 0.1)
    alpha[20:150, 30:200] = 1.0  # a house, far
    depth[20:150, 30:200] = 0.3
    alpha[110:180, 210:280] = 1.0  # a car in front, separate island, near
    depth[110:180, 210:280] = 0.7
    alpha[100:150, 60:110] = 1.0  # a fountain standing in front of the house, nearer than the house
    depth[100:150, 60:110] = 0.6
    return alpha, depth


def test_parts_split_on_islands_and_depth_jumps():
    alpha, depth = _scene()
    lab = split_labels(alpha, depth, trust_alpha=True)
    assert lab.max() == 3
    house, fountain, car = lab[40, 150], lab[125, 85], lab[150, 245]
    assert len({house, fountain, car}) == 3
    assert (lab == house).sum() > (lab == fountain).sum()  # biggest part is numbered first
    assert house == 1


def test_one_object_stays_one_part():
    alpha = np.zeros((120, 120))
    alpha[20:100, 30:90] = 1.0
    depth = np.where(alpha > 0, 0.5, 0.1)
    assert split_labels(alpha, depth, trust_alpha=True).max() == 1


def test_small_part_inside_a_bigger_one_joins_it():
    alpha = np.zeros((200, 200))
    alpha[20:180, 20:180] = 1.0
    depth = np.where(alpha > 0, 0.6, 0.05)
    depth[90:105, 90:105] = 0.2  # a dark seat seen through a door: far, small, inside the outline
    lab = split_labels(alpha, depth, trust_alpha=True)
    assert lab[97, 97] == lab[40, 40]


def test_ground_strip_is_not_added_back():
    h, w = 200, 300
    alpha = np.zeros((h, w))
    alpha[30:150, 100:200] = 1.0
    depth = np.full((h, w), 0.05)
    depth[30:150, 100:200] = 0.5
    depth[175:200, :] = 0.5  # a road at the bottom of the picture at the subject's depth
    lab = split_labels(alpha, depth, trust_alpha=False)
    assert lab[190, 150] == 0


def test_part_pictures_hide_the_other_parts():
    alpha, depth = _scene()
    lab = split_labels(alpha, depth, trust_alpha=True)
    im = Image.fromarray(np.full((200, 300, 3), 128, np.uint8))
    out = part_pictures(im, alpha, lab, depth)
    assert len(out) == 3
    part, pic = out[0]
    assert pic.mode == "RGBA" and pic.size[0] == pic.size[1]
    a = np.asarray(pic)[..., 3]
    assert a.max() == 255 and (a == 0).any()
    assert 0.0 < part.share_of_subject <= 1.0
