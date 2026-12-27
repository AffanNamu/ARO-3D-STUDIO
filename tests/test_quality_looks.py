"""Automatic looks score (aro_studio.quality.looks) with a stand-in embedder."""

from __future__ import annotations

import numpy as np
import pytest
import trimesh
from PIL import Image

from aro_studio.quality.looks import Reference, colour_similarity, looks_score, on_background, render_rgba


class MeanColourEmbedder:
    """Embeds an image as its mean colour (enough to tell a yellow box from a blue one)."""

    def embed(self, images):
        v = np.array([np.asarray(im.convert("RGB"), dtype=np.float64).reshape(-1, 3).mean(0) + 1.0 for im in images])
        return v / np.linalg.norm(v, axis=1, keepdims=True)


def box_with_texture(rgb):
    m = trimesh.creation.box(extents=(1.0, 0.6, 2.0))
    m = m.unwrap() if hasattr(m, "unwrap") else m
    tex = Image.new("RGB", (64, 64), rgb)
    return m, tex


def photo_of(mesh, tex, az, el=15.0):
    return render_rgba(mesh, tex, az, el, size=256)


def test_on_background_centres_and_scales():
    im = Image.new("RGBA", (100, 50), (0, 0, 0, 0))
    im.paste(Image.new("RGBA", (10, 10), (255, 0, 0, 255)), (80, 30))
    out = on_background(im, size=64)
    a = np.asarray(out)
    assert out.size == (64, 64) and a[32, 32, 0] > 200


def test_colour_similarity_same_and_different():
    a = Image.new("RGB", (32, 32), (230, 190, 20))
    b = Image.new("RGB", (32, 32), (20, 60, 230))
    m = np.ones((32, 32), bool)
    assert colour_similarity(a, a, m, m) == pytest.approx(1.0)
    assert colour_similarity(a, b, m, m) < 0.1


@pytest.mark.skipif(not hasattr(trimesh.Trimesh, "unwrap"), reason="trimesh without xatlas unwrap")
def test_right_colour_scores_higher_than_wrong_colour():
    mesh, yellow = box_with_texture((230, 190, 20))
    _, blue = box_with_texture((20, 60, 230))
    refs = [
        Reference(photo_of(mesh, yellow, 40.0), "photo"),
        Reference(photo_of(mesh, yellow, 200.0), "back", held_out=True),
    ]
    good = looks_score(mesh, yellow, refs, MeanColourEmbedder(), render_size=256)
    bad = looks_score(mesh, blue, refs, MeanColourEmbedder(), render_size=256)
    assert good.points > bad.points + 10
    assert good.seen is not None and good.held_out is not None
    assert len(good.renders) == 2 and good.to_dict()["views"][1]["held_out"] is True


def test_needs_a_reference():
    mesh, tex = box_with_texture((200, 200, 200))
    with pytest.raises(ValueError):
        looks_score(mesh, tex, [], MeanColourEmbedder())
