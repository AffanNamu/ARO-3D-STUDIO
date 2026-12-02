"""Browser: render a real (short, small) showcase film of an automatically rigged car and check the MP4."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.e2e


def _need(ok: bool, why: str) -> None:
    if not ok:
        if os.environ.get("ARO_E2E_REQUIRED") == "1":
            pytest.fail(why)
        pytest.skip(why)


def test_a_rigged_car_becomes_a_film_with_its_label_and_metadata(tmp_path):
    from aro_studio.export.gltf import export_glb
    from aro_studio.vehicles.prepare import prepare_vehicle
    from aro_studio.video import showcase as sv
    from tests.test_autorig import separate_part_car

    _need(shutil.which("ffmpeg") is not None, "FFmpeg is not installed")
    try:
        sv.find_three()
    except sv.VideoError as e:
        _need(False, str(e))
    sc = separate_part_car()
    prepare_vehicle(sc, category="car")
    glb, _ = export_glb(sc)
    model = tmp_path / "car.glb"
    model.write_bytes(glb)
    out = tmp_path / "car.mp4"
    opts = sv.ShowcaseOptions(seconds=1.5, fps=12, width=320, height=240, motion_blur=2, title="Test car")
    rep = sv.render_showcase(model, out, opts)
    assert rep["frames"] == 18 and out.stat().st_size > 5_000 and (tmp_path / "car.jpg").is_file()
    probe = json.loads(
        subprocess.run(  # noqa: S603
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height,nb_frames:format=duration:format_tags=comment",
             "-of", "json", str(out)],
            capture_output=True, check=True, text=True,
        ).stdout
    )  # fmt: skip
    stream = probe["streams"][0]
    assert (stream["codec_name"], stream["width"], stream["height"]) == ("h264", 320, 240)
    assert abs(float(probe["format"]["duration"]) - 1.5) < 0.1
    assert "AI-generated" in probe["format"]["tags"]["comment"]  # the film says what it is


def test_the_road_flows_backwards_under_a_car_driving_forwards(tmp_path):
    """Regression: the road once moved ACROSS the car (sideways). From a fixed camera on the car's left side the front is on the
    screen's left, so the lane markings must travel to the RIGHT, frame after frame."""
    import numpy as np
    from PIL import Image

    from aro_studio.export.gltf import export_glb
    from aro_studio.vehicles.prepare import prepare_vehicle
    from aro_studio.video import showcase as sv
    from tests.test_autorig import separate_part_car

    _need(shutil.which("ffmpeg") is not None, "FFmpeg is not installed")
    try:
        sv.find_three()
    except sv.VideoError as e:
        _need(False, str(e))
    sc = separate_part_car()
    prepare_vehicle(sc, category="car")
    model = tmp_path / "car.glb"
    model.write_bytes(export_glb(sc)[0])
    out = tmp_path / "side.mp4"
    opts = sv.ShowcaseOptions(
        seconds=1.0, fps=24, width=640, height=480, camera="side", motion_blur=1, speed_mps=3.0, title="", label=""
    )
    sv.render_showcase(model, out, opts)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), str(tmp_path / "f%02d.png")], check=True)  # noqa: S603, S607

    def lane_ends(i: int) -> np.ndarray:
        a = np.asarray(Image.open(tmp_path / f"f{i:02d}.png").convert("RGB")).astype(int)
        yellow = (a[..., 0] > 170) & (a[..., 0] - a[..., 2] > 70) & (a[..., 1] > 120)
        cover = yellow.mean(1)
        rows = (cover > 0.05) & (cover < 0.9)  # dash rows only: the warm horizon glow fills whole rows and never moves
        if not rows.any():
            return np.array([], dtype=int)
        col = yellow[rows].any(0).astype(int)
        return np.flatnonzero(np.diff(col) != 0)  # where dashes start and end, left to right

    shifts = []
    for i in range(2, 20):
        e0, e1 = lane_ends(i), lane_ends(i + 1)
        if len(e0) and len(e1):
            deltas = [int(e1[np.argmin(np.abs(e1 - x))] - x) for x in e0]
            near = [d for d in deltas if abs(d) <= 60]
            if near:
                shifts.append(float(np.median(near)))
    assert len(shifts) >= 5, shifts
    # near dashes move ~10-20 px a frame to the right; far ones near the horizon only a pixel or two. Reversed motion would be
    # strongly negative.
    assert np.median(shifts) > 3 and sum(x < -5 for x in shifts) <= 1, shifts
