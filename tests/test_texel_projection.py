"""Per-texel projection (docs/cto/08-3d-quality-plan.md, phase 1): each texel is looked up in the photo(s) directly.

The photos here are drawn analytically for an axis-aligned box seen square-on, so every texel has an exact right answer:
the camera at azimuth 0 looks at the +Z face with +X to the right and +Y up (fidelity._basis), and the cut-out's tight box is
the face itself.
"""

from __future__ import annotations

import numpy as np
import pytest
import trimesh
from PIL import Image

from aro_studio.core.errors import InvalidInputError
from aro_studio.textures.uv import unwrap_jointly
from aro_studio.texturing.texel_projection import View, project_views_to_texture, rasterize_uv

PHOTO = 600  # photo side in px
MARGIN = 44  # empty border around the cut-out


def unwrapped(*boxes: trimesh.Trimesh) -> trimesh.Trimesh:
    mesh = trimesh.util.concatenate(list(boxes)) if len(boxes) > 1 else boxes[0]
    mesh = mesh.subdivide().subdivide()
    return unwrap_jointly({"m": mesh})["m"]


def photo(pattern) -> Image.Image:
    """RGBA photo whose cut-out spans [MARGIN, PHOTO-MARGIN) both ways; ``pattern(u, v)`` gives RGB for u, v in 0..1 (u right, v up)."""
    img = np.zeros((PHOTO, PHOTO, 4), dtype=np.uint8)
    n = PHOTO - 2 * MARGIN
    u, v = np.meshgrid((np.arange(n) + 0.5) / n, 1.0 - (np.arange(n) + 0.5) / n)
    img[MARGIN:-MARGIN, MARGIN:-MARGIN, :3] = pattern(u, v)
    img[MARGIN:-MARGIN, MARGIN:-MARGIN, 3] = 255
    return Image.fromarray(img, "RGBA")


def solid(rgb):
    return photo(lambda u, v: np.broadcast_to(np.array(rgb, dtype=np.uint8), u.shape + (3,)))


def texels(mesh: trimesh.Trimesh, img: np.ndarray, size: int):
    t = rasterize_uv([mesh], size)
    cov = t["coverage"]
    return t["pos"][cov], t["normal"][cov], img[cov].astype(int)


@pytest.fixture(scope="module")
def cube() -> trimesh.Trimesh:
    return unwrapped(trimesh.creation.box(extents=(1.0, 1.0, 1.0)))


SIDES = {0.0: (220, 30, 30), 90.0: (30, 200, 40), 180.0: (30, 60, 220), 270.0: (230, 210, 20)}


def test_each_side_takes_the_colour_of_the_photo_that_faces_it(cube):
    views = [View(solid(c), camera=(az, 0.0), name=f"az{az:g}") for az, c in SIDES.items()]
    img, rep = project_views_to_texture([cube], views, size=512)
    pos, nrm, col = texels(cube, img, 512)
    for az, c in SIDES.items():
        a = np.radians(az)
        to_cam = np.array([np.sin(a), 0.0, np.cos(a)])
        on_face = (
            (pos @ to_cam > 0.49) & (np.abs(pos @ np.cross(to_cam, [0, 1, 0])) < 0.42) & (np.abs(pos[:, 1]) < 0.42)
        )
        assert on_face.sum() > 500
        ok = np.abs(col[on_face] - np.array(c)).max(axis=1) <= 12
        assert ok.mean() >= 0.98, (az, ok.mean())
    assert 0.5 < rep.observed_share < 0.8  # four of six sides
    assert rep.filled_share > 0.2  # top and bottom: no view saw them
    assert [v.name for v in rep.views] == [f"az{a:g}" for a in SIDES]


def test_a_fine_stripe_in_the_photo_survives_in_the_texture(cube):
    # a 6 px wide black stripe down the middle of a white face: far finer than the mesh's vertex spacing (0.25 here)
    n = PHOTO - 2 * MARGIN
    half = 3.0 / n

    def stripe(u, v):
        out = np.full(u.shape + (3,), 245, dtype=np.uint8)
        out[np.abs(u - 0.5) < half] = 10
        return out

    img, _ = project_views_to_texture([cube], [View(photo(stripe), camera=(0.0, 0.0))], size=1024)
    pos, _, col = texels(cube, img, 1024)
    front = (pos[:, 2] > 0.49) & (np.abs(pos[:, 1]) < 0.4)
    lum = col.mean(axis=1)
    on_stripe = front & (np.abs(pos[:, 0]) < 0.4 * half)
    off_stripe = front & (np.abs(pos[:, 0]) > 3 * half) & (np.abs(pos[:, 0]) < 0.4)
    assert on_stripe.sum() > 50
    assert np.median(lum[on_stripe]) < 60, np.median(lum[on_stripe])
    assert (lum[off_stripe] > 220).mean() > 0.98


def test_a_hidden_surface_takes_no_colour_from_the_object_in_front_of_it():
    big = trimesh.creation.box(extents=(1.0, 1.0, 0.4))  # front face at z = +0.2
    small = trimesh.creation.box(extents=(0.5, 0.5, 0.2))
    small.apply_translation((0, 0, -0.5))  # wholly behind the big box: never visible from the front
    mesh = unwrapped(big, small)
    base = np.zeros((512, 512, 3), dtype=np.uint8)
    base[:] = (0, 255, 0)
    img, _ = project_views_to_texture([mesh], [View(solid((255, 0, 0)), camera=(0.0, 0.0))], size=512, base=base)
    pos, _, col = texels(mesh, img, 512)
    big_front = (pos[:, 2] > 0.19) & (pos[:, 2] < 0.21) & (np.abs(pos[:, 0]) < 0.4) & (np.abs(pos[:, 1]) < 0.4)
    small_front = (pos[:, 2] > -0.41) & (pos[:, 2] < -0.39) & (np.abs(pos[:, 0]) < 0.2) & (np.abs(pos[:, 1]) < 0.2)
    assert big_front.sum() > 300 and small_front.sum() > 50
    assert (np.abs(col[big_front] - (255, 0, 0)).max(axis=1) <= 12).mean() > 0.98
    assert (col[small_front] == (0, 255, 0)).all(), "the photo's colour leaked through the box in front"


def test_with_a_base_texture_what_no_view_saw_is_left_exactly_as_it_was(cube):
    rng = np.random.default_rng(3)
    base = rng.integers(0, 256, size=(512, 512, 3), dtype=np.uint8)
    img, rep = project_views_to_texture([cube], [View(solid((200, 100, 50)), camera=(0.0, 0.0))], size=512, base=base)
    t = rasterize_uv([cube], 512)
    cov = t["coverage"]
    back = cov & (t["pos"][..., 2] < -0.49)
    front = cov & (t["pos"][..., 2] > 0.49) & (np.abs(t["pos"][..., 0]) < 0.4) & (np.abs(t["pos"][..., 1]) < 0.4)
    assert (img[back] == base[back]).all()
    assert (np.abs(img[front].astype(int) - (200, 100, 50)).max(axis=1) <= 12).mean() > 0.98
    assert any("kept the base texture" in n for n in rep.notes)


def test_symmetric_objects_mirror_only_what_a_view_really_saw():
    box = trimesh.creation.box(extents=(1.0, 0.6, 2.0))
    mesh = unwrapped(box)
    # seen from the +X side only: the -X side has a mirror image that was observed
    img, rep = project_views_to_texture(
        [mesh], [View(solid((250, 120, 0)), camera=(90.0, 0.0))], size=512, symmetric=True
    )
    pos, _, col = texels(mesh, img, 512)
    far_side = (pos[:, 0] < -0.49) & (np.abs(pos[:, 1]) < 0.25) & (np.abs(pos[:, 2]) < 0.9)
    assert (np.abs(col[far_side] - (250, 120, 0)).max(axis=1) <= 12).mean() > 0.95
    assert rep.mirrored_share > 0.1
    assert any("mirrored" in n for n in rep.notes)


def test_bad_inputs_are_refused(cube):
    with pytest.raises(InvalidInputError):
        project_views_to_texture([cube], [])
    with pytest.raises(InvalidInputError):
        project_views_to_texture(
            [cube], [View(solid((1, 2, 3)), camera=(0, 0))], size=256, base=np.zeros((128, 128, 3), np.uint8)
        )
    with pytest.raises(InvalidInputError):
        project_views_to_texture([trimesh.creation.box()], [View(solid((1, 2, 3)))])  # no UVs


def test_the_bake_keeps_the_vertex_colour_texture_when_the_projection_fails(cube):
    import io

    from aro_studio.textures.pipeline import _project_views

    buf = io.BytesIO()
    Image.new("RGB", (256, 256), (9, 8, 7)).save(buf, "PNG")
    png = buf.getvalue()
    empty = View(Image.new("RGBA", (64, 64), (0, 0, 0, 0)), camera=(0.0, 0.0))
    out, rep = _project_views([cube], [empty], png, 256, 4, False)
    assert out is png and "failed" in rep and "empty" in rep["failed"]
    out, rep = _project_views([cube], [View(solid((200, 30, 30)), camera=(0.0, 0.0))], png, 256, 4, False)
    assert out != png and rep["observed_share"] > 0.1 and rep["size"] == 256
