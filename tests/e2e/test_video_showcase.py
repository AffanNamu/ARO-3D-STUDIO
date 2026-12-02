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
