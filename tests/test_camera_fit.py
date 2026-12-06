"""Phase 2 (docs/cto/08-3d-quality-plan.md): the camera fit handles a photo taken from close by (perspective), and a photo that
does not line up with the model is not projected."""

from __future__ import annotations

import numpy as np
import pytest
import trimesh
from PIL import Image

from aro_studio.core.errors import InvalidInputError
from aro_studio.quality import fidelity as fd
from aro_studio.textures.uv import unwrap_jointly
from aro_studio.texturing import camera as cam
from aro_studio.texturing.texel_projection import View, project_views_to_texture
from aro_studio.utils.render import render_scene
from tests.test_fidelity import truckish


def photo(mesh: trimesh.Trimesh, az: float, el: float, fov: float) -> Image.Image:
    """An independent render (utils.render, perspective) cut out on white: camera at 1.05/tan(fov/2) object radii."""
    img = render_scene(
        [(mesh, (0.8, 0.2, 0.2, 1.0))],
        azimuth_deg=az,
        elevation_deg=el,
        size=640,
        fov_deg=fov,
        background=(255, 255, 255),
        shaded=False,
    ).convert("RGB")
    arr = np.asarray(img)
    alpha = (np.abs(arr.astype(int) - 255).sum(axis=2) > 12).astype(np.uint8) * 255
    return Image.fromarray(np.dstack([arr, alpha]), "RGBA")


def mask(img: Image.Image) -> np.ndarray:
    return np.asarray(img)[..., 3] > 127


@pytest.fixture(scope="module")
def truck() -> trimesh.Trimesh:
    return truckish()


def test_a_close_up_photo_is_fitted_with_a_perspective_camera(truck):
    shot = photo(truck, 35.0, 12.0, fov=40.0)  # about 2.9 radii away: strong perspective
    ortho = fd.best_view(truck, mask(shot))
    fit = cam.fit_camera(truck, mask(shot))
    assert fit.distance is not None, fit
    assert fit.iou > ortho.iou + 0.01, (fit, ortho)
    assert abs(((fit.azimuth_deg - 35.0) + 180) % 360 - 180) <= 6.0
    assert fit.iou >= 0.93


def test_a_far_away_photo_stays_close_to_orthographic(truck):
    shot = photo(truck, 120.0, 8.0, fov=3.0)  # about 40 radii away: practically orthographic
    fit = cam.fit_camera(truck, mask(shot))
    assert fit.distance is None or fit.distance >= 6.0
    assert abs(((fit.azimuth_deg - 120.0) + 180) % 360 - 180) <= 6.0


def test_project_puts_nearer_points_further_from_the_centre():
    c, r = np.zeros(3), 1.0
    near_far = np.array([[0.5, 0.0, 0.5], [0.5, 0.0, -0.5]])  # same sideways offset, one nearer the camera at +Z
    xy = cam.project(near_far, c, r, cam.Camera(0.0, 0.0, 3.0))
    assert abs(xy[0, 0]) > abs(xy[1, 0])
    ortho = cam.project(near_far, c, r, cam.Camera(0.0, 0.0, None))
    assert ortho[0, 0] == pytest.approx(ortho[1, 0])


def test_a_photo_that_does_not_line_up_is_not_projected(truck):
    mesh = unwrap_jointly({"m": truck})["m"]
    blob = np.zeros((400, 400, 4), dtype=np.uint8)
    yy, xx = np.mgrid[:400, :400]
    rr = (yy - 200) ** 2 + (xx - 200) ** 2
    blob[(rr < 170**2) & (rr > 120**2)] = (200, 30, 30, 255)  # a ring: no camera makes a solid object look like it
    bad = View(Image.fromarray(blob, "RGBA"), name="ring")
    with pytest.raises(InvalidInputError, match="lined up"):
        project_views_to_texture([mesh], [bad], size=256)
    good = View(photo(truck, 35.0, 12.0, fov=28.0), name="photo")
    img, rep = project_views_to_texture([mesh], [good, bad], size=256)
    by = {v.name: v for v in rep.views}
    assert by["ring"].rejected and by["ring"].texels_seen == 0
    assert not by["photo"].rejected and by["photo"].texels_seen > 0.1
    assert any("did not line up" in n for n in rep.notes)
