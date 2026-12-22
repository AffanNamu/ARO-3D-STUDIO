"""The ARO KEKE template: a clean, hand-built auto rickshaw that a photo can colour and the person can size."""

from __future__ import annotations

import numpy as np
from PIL import Image

from aro_studio.vehicles.keke import SPEC_HEIGHT, SPEC_LENGTH, SPEC_WIDTH, KekeParams, build_keke, colours_from_photo


def _extent(scene):
    lo = np.min([m.bounds[0] for m in scene.meshes.values()], axis=0)
    hi = np.max([m.bounds[1] for m in scene.meshes.values()], axis=0)
    return hi - lo


def test_keke_template_is_a_labelled_three_wheeler_of_real_size():
    s = build_keke()
    ext = _extent(s)
    assert abs(ext[1] - SPEC_HEIGHT) < 0.01
    assert abs(ext[2] - SPEC_LENGTH) < 0.08 and abs(ext[0] - SPEC_WIDTH) < 0.10
    v = s.manifest.vehicle
    assert [w.side for w in v.wheels] == ["center", "left", "right"]
    assert sum(w.steering for w in v.wheels) == 1 and sum(w.driven for w in v.wheels) == 2
    assert s.manifest.provenance.source == "procedural_reference" and "Not AI" in s.manifest.provenance.note
    assert all(m.is_watertight or m.is_volume or len(m.faces) > 0 for m in s.meshes.values())
    for role in ("body", "wheel", "tire", "window", "headlight", "taillight", "interior"):
        assert v.components.get(role), role
    assert {p.material for p in s.manifest.parts} <= {m.name for m in s.manifest.materials}


def test_keke_template_takes_size_and_photo_colours():
    s = build_keke(params=KekeParams(length=3.0, width=1.5, height=1.9))
    ext = _extent(s)
    assert abs(ext[1] - 1.9) < 0.01 and abs(ext[2] - 3.0 * (_extent(build_keke())[2] / SPEC_LENGTH)) < 0.01
    tyre = s.meshes["Tire_RL"]
    assert abs(tyre.bounds[0][1]) < 1e-6  # wheels still on the ground

    # a red keke with a black canvas top, on a transparent background
    a = np.zeros((200, 200, 4), np.uint8)
    a[60:190, 20:180] = (200, 30, 25, 255)
    a[20:60, 30:170] = (40, 40, 42, 255)
    c = colours_from_photo(Image.fromarray(a, "RGBA"))
    assert c.body[0] > 0.7 and c.body[1] < 0.25
    assert max(c.canopy) < 0.25
    paint = next(m for m in build_keke(params=KekeParams(colours=c)).manifest.materials if m.name == "keke_paint")
    assert paint.base_color[0] > 0.7


def test_photo_without_a_clear_body_colour_keeps_the_default_scheme():
    grey = Image.new("RGBA", (64, 64), (128, 128, 128, 255))
    assert colours_from_photo(grey).body == KekeParams().colours.body
