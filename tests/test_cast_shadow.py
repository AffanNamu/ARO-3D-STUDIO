"""The studio floor's cast shadow is left out of the cut-out, grey parts of the object stay (Dec 21 keke stood on a plate)."""

import numpy as np
from PIL import Image

from aro_studio.imaging.matting import BorderColorMatte


def _scene() -> Image.Image:
    h, w = 200, 240
    img = np.full((h, w, 3), (206, 208, 213), np.float32)
    yy, xx = np.mgrid[:h, :w]
    shadow = ((xx - 120) / 95.0) ** 2 + ((yy - 162) / 14.0) ** 2 < 1.0
    img[shadow] *= 0.62  # a darker shade of the floor
    img[40:160, 50:190] = (235, 190, 20)  # a yellow body
    img[120:150, 90:150] = (150, 152, 156)  # a grey metal plate on the body, ribbed (textured)
    img[120:150:3, 90:150] = (90, 92, 96)
    return Image.fromarray(img.clip(0, 255).astype(np.uint8))


def test_cast_shadow_is_cut_away_and_grey_parts_stay() -> None:
    img = _scene()
    with_shadow = np.asarray(BorderColorMatte(remove_shadow=False).remove(img))[..., 3] > 128
    cut = BorderColorMatte()
    no_shadow = np.asarray(cut.remove(img))[..., 3] > 128
    assert with_shadow[168:174, 60:180].mean() > 0.9  # the old matte kept the shadow below the body
    assert no_shadow[168:174, 60:180].mean() < 0.05
    assert no_shadow[45:155, 55:185].mean() > 0.99  # the body, its grey plate included, is untouched
    assert 0.0 < cut.last_shadow_share < 0.3


def test_plain_object_without_shadow_is_unchanged() -> None:
    img = np.full((120, 120, 3), 210, np.uint8)
    img[30:90, 30:90] = (40, 120, 200)
    a = np.asarray(BorderColorMatte().remove(Image.fromarray(img)))[..., 3]
    b = np.asarray(BorderColorMatte(remove_shadow=False).remove(Image.fromarray(img)))[..., 3]
    assert np.array_equal(a, b)
