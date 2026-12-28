"""Browser, on a phone: mark spots on a model by tapping it, give one a picture, apply, and get a new version.

The Mark spots screen is the phone front end of the textures action "decals" (aro_studio/textures/decals.py): a short tap places
a spot where the finger lands, a drag turns the model, and Apply sends every spot as one new version."""

from __future__ import annotations

import io
import json
import os
import time
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import trimesh
from PIL import Image, ImageDraw

from tests.e2e.test_access_lock_ui import PHONE
from tests.e2e.test_vehicle_autorig_ui import _post_file, _post_json, server  # noqa: F401  (fixture)

pw = pytest.importorskip("playwright.sync_api")
from tests.e2e.browser import launch  # noqa: E402

pytestmark = pytest.mark.e2e


def textured_box_glb() -> bytes:
    """A box with a yellow colour map and a dark streak painted near one edge: something worth cleaning."""
    box = trimesh.creation.box(extents=[1.6, 1.2, 2.4])
    box.apply_translation([0, 0.6, 0])
    tex = Image.new("RGB", (256, 256), (231, 164, 3))
    ImageDraw.Draw(tex).rectangle([60, 6, 200, 18], fill=(60, 45, 20))  # near one edge: the middle stays yellow
    uv = np.c_[(box.vertices[:, 0] + 0.8) / 1.6, (box.vertices[:, 1]) / 1.2]
    box.visual = trimesh.visual.TextureVisuals(uv=uv, image=tex)
    buf = io.BytesIO()
    trimesh.Scene({"body": box}).export(buf, file_type="glb")
    return buf.getvalue()


def sign_png(path: Path) -> Path:
    im = Image.new("RGBA", (400, 100), (20, 26, 52, 255))
    ImageDraw.Draw(im).text((20, 35), "ARO TEST SIGN", fill=(255, 255, 255, 255))
    im.save(path)
    return path


def test_on_a_phone_a_tap_marks_a_spot_and_apply_makes_a_new_version(server, tmp_path):  # noqa: F811
    pid = _post_json(f"{server}/api/projects", {"name": "Marks"})["project_id"]
    aid = _post_json(f"{server}/api/projects/{pid}/assets", {"name": "Painted box", "category": "prop"})["asset_id"]
    vid = _post_file(f"{server}/api/assets/{aid}/import", "box.glb", textured_box_glb())["version"]["version_id"]
    shots = Path(os.environ.get("ARO_E2E_SHOTS", tmp_path))
    shots.mkdir(parents=True, exist_ok=True)
    with pw.sync_playwright() as p:
        b = launch(p)
        pg = b.new_page(viewport=PHONE, has_touch=True, is_mobile=True, device_scale_factor=2)
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        pg.on("console", lambda m: errors.append(f"console.error: {m.text}") if m.type == "error" else None)
        try:
            pg.goto(f"{server}/#/mark/{aid}/{vid}")
            pg.wait_for_selector(".markpage canvas.viewer")
            pg.wait_for_function(
                "() => document.querySelector('.mark-hint')?.textContent.startsWith('Tap the model')", timeout=30_000
            )
            pg.screenshot(path=str(shots / "phone_mark_1_open.png"))

            # a short tap in the middle of the model (the front view looks straight at the +Z face) places a picture spot
            box = pg.locator(".mark-stage canvas").bounding_box()
            assert box
            cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            pg.touchscreen.tap(cx, cy)
            pg.wait_for_selector(".mark-edit")
            spots = pg.evaluate("() => window.__aroMark.spots()")
            assert len(spots) == 1 and spots[0]["name"] == "spot_1"
            n = spots[0]["normal"]
            assert n[2] > 0.9, n  # the outward normal of the face that was tapped, pointing at the person
            assert abs(spots[0]["centre"][2] - 1.2) < 0.02, spots[0]["centre"]  # on the front face of the 2.4 m box

            # give it a picture: its shape sets the height, and the preview shows it on the model
            pg.set_input_files(".mark-edit input[type=file]", str(sign_png(tmp_path / "sign.png")))
            pg.wait_for_selector(".mark-thumb")
            s = pg.evaluate("() => window.__aroMark.spots()[0]")
            assert s["image_png_base64"] and abs(s["height_m"] / s["width_m"] - 0.25) < 0.02
            pg.screenshot(path=str(shots / "phone_mark_2_picture.png"))

            # a second spot that only cleans the paint, with a colour picked by tapping the model
            pg.click(".mark-chips button:has-text('+ New spot')")
            pg.click(".seg button:has-text('Clean paint')")
            pg.touchscreen.tap(cx, cy + box["height"] * 0.12)
            pg.wait_for_function("() => window.__aroMark.spots().length === 2")
            pg.uncheck(".mark-edit input[type=checkbox]")  # Automatic paint off
            pg.click("button:has-text('Pick from model')")
            assert "Tap the paint colour" in pg.inner_text(".mark-hint")
            pg.touchscreen.tap(cx + box["width"] * 0.2, cy)
            pg.wait_for_function("() => window.__aroMark.spots()[1].paint_rgb")
            picked = pg.evaluate("() => window.__aroMark.spots()[1].paint_rgb")
            assert picked[0] > 180 and picked[1] > 120 and picked[2] < 60, (
                picked
            )  # the box's yellow, not the dark streak
            pg.screenshot(path=str(shots / "phone_mark_3_two_spots.png"))

            # a drag turns the model and places nothing
            pg.mouse.move(cx, cy)
            pg.mouse.down()
            pg.mouse.move(cx + 80, cy + 10, steps=8)
            pg.mouse.up()
            assert len(pg.evaluate("() => window.__aroMark.spots()")) == 2

            pg.click("button:has-text('Apply 2 spots')")
            pg.wait_for_function("() => location.hash.startsWith('#/studio/')", timeout=90_000)
            pg.wait_for_selector("#vstats", timeout=30_000)
            time.sleep(0.5)
            pg.screenshot(path=str(shots / "phone_mark_4_applied.png"))
        except Exception:
            pg.screenshot(path=str(shots / "phone_mark_0_failed.png"))  # what the page showed when it failed
            raise
        b.close()
    assert not errors, errors
    detail = json.load(urllib.request.urlopen(f"{server}/api/assets/{aid}"))  # noqa: S310
    latest = detail["versions"][-1]
    assert latest["operation"] == "textures" and "2 marked spot(s)" in latest["description"], latest
