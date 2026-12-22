"""Photo clean-up logic (aro_studio.imaging.cleanup) with stand-in detector, segmenter and inpainter."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from aro_studio.imaging.cleanup import Box, clean_photo, crop_to_object, pick_subject, subject_phrase

W, H = 200, 120
CAR = Box(40, 30, 160, 100, 0.8, "auto rickshaw.")
DRIVER = Box(70, 35, 100, 95, 0.7, "person.")
WALKER = Box(170, 20, 195, 110, 0.9, "person.")


class StubDetector:
    def __init__(self, boxes):
        self.boxes = boxes

    def detect(self, image, phrases):
        return [b for b in self.boxes if b.label in phrases]


class StubSegmenter:
    """Each box segments to its own rectangle, except the car, whose segment has a hole where the driver sits."""

    def segment(self, image, boxes):
        out = []
        for b in boxes:
            m = np.zeros((H, W), bool)
            m[int(b.y0) : int(b.y1), int(b.x0) : int(b.x1)] = True
            if b is CAR:
                m[35:95, 70:100] = False
                m[35:95, 70:71] = True  # keep the hole open to the outside on no side: it is a true hole
            out.append(m)
        return out


class StubInpainter:
    def __init__(self):
        self.calls = 0

    def inpaint(self, image, mask):
        self.calls += 1
        a = np.asarray(image).copy()
        a[mask] = (0, 255, 0)
        return Image.fromarray(a)


def photo():
    a = np.full((H, W, 3), 128, np.uint8)
    a[30:100, 40:160] = (230, 190, 20)  # yellow body
    a[35:95, 70:100] = (90, 60, 40)  # driver
    return Image.fromarray(a)


def test_subject_phrase():
    assert subject_phrase("Keke Napep") == "keke napep."
    assert subject_phrase(None, "special_vehicle") == "auto rickshaw."
    assert subject_phrase(None, None) == "object."


def test_pick_subject_prefers_big_central_confident():
    small = Box(0, 0, 20, 20, 0.9, "x.")
    assert pick_subject([small, CAR], W, H) is CAR
    assert pick_subject([], W, H) is None


def test_people_inside_are_painted_and_people_outside_dropped():
    ip = StubInpainter()
    r = clean_photo(
        photo(),
        detector=StubDetector([CAR, DRIVER, WALKER]),
        segmenter=StubSegmenter(),
        inpainter=ip,
        category="special_vehicle",
    )
    assert r.people_inside == 1 and r.people_outside == 1
    assert ip.calls == 1
    a = np.asarray(r.rgba)
    # the driver's pixels are now painted (stub paints green) and part of the object
    assert tuple(a[60, 85, :3]) == (0, 255, 0) and a[60, 85, 3] == 255
    # the walker is background: transparent
    assert a[60, 180, 3] == 0
    # the object mask has no hole where the driver sat
    assert r.object_mask[35:95, 70:100].all()
    d = r.to_dict()
    assert d["people_removed"] == 1 and d["painted"] is True and 0 < d["painted_share_of_object"] < 1


def test_no_inpainter_keeps_pixels_and_reports():
    r = clean_photo(
        photo(),
        detector=StubDetector([CAR, DRIVER]),
        segmenter=StubSegmenter(),
        inpainter=None,
        category="special_vehicle",
    )
    assert r.detail["painted"] is False
    assert r.people_mask.any()


def test_no_object_raises():
    with pytest.raises(ValueError):
        clean_photo(photo(), detector=StubDetector([DRIVER]), segmenter=StubSegmenter(), inpainter=None, subject="keke")


def test_crop_to_object():
    r = clean_photo(
        photo(), detector=StubDetector([CAR]), segmenter=StubSegmenter(), inpainter=None, category="special_vehicle"
    )
    c = crop_to_object(r)
    assert c.mode == "RGBA" and c.width < W and c.height <= H
