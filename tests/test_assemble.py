"""Putting separately built parts back together, on simple shapes."""

import numpy as np
import trimesh

from aro_studio.geometry.assemble import BuiltPart, assemble, drop_crumbs
from aro_studio.quality.part_check import turned


def _alpha(w: int, h: int, size: int = 200) -> np.ndarray:
    a = np.zeros((size, size))
    a[size - h - 10 : size - 10, 20 : 20 + w] = 1.0
    return a


def test_crumbs_go_but_texture_islands_stay():
    box = trimesh.creation.box((1.0, 1.0, 1.0))
    split = trimesh.Trimesh(box.vertices[box.faces].reshape(-1, 3), np.arange(36).reshape(-1, 3), process=False)
    crumb = trimesh.creation.box((0.02, 0.02, 0.02))
    crumb.apply_translation([3.0, 0, 0])
    both = trimesh.util.concatenate([split, crumb])
    out = drop_crumbs(both)
    assert len(out.faces) == 12  # every face of the box (each its own island) stays, the crumb goes


def test_parts_are_turned_sized_placed_and_stand_on_the_ground():
    house = trimesh.creation.box((4.0, 2.0, 2.0))
    house.apply_translation([0, 5.0, 0])  # built somewhere in the air
    car = turned(trimesh.creation.box((1.0, 0.5, 0.3)), 90)  # built facing the camera with its short end
    car.apply_scale(7.0)  # and at its own size
    parts = [
        BuiltPart("house", [house], (0, 0, 400, 200), 0.8, _alpha(160, 80)),
        BuiltPart("car", [car], (500, 300, 600, 350), 0.1, _alpha(160, 80)),
    ]
    scene = assemble(parts)
    g = {n: scene.geometry[n] for n in scene.geometry}
    assert parts[1].report["turn_deg"] in (90, 270)
    c = g["car_0"].bounds
    # long side to the front, 1 m wide like 100 px at 1 cm per px
    assert np.allclose(c[1] - c[0], [1.0, 0.5, 0.3], atol=0.02)
    assert abs((c[0][0] + c[1][0]) / 2 - 3.5) < 0.02  # 350 px right of the house centre
    assert c[0][2] > g["house_0"].bounds[1][2]  # its base sits lower in the picture, so it stands in front
    for n in ("house_0", "car_0"):
        assert abs(g[n].bounds[0][1]) < 1e-6  # on the ground
    assert "ground" in g
