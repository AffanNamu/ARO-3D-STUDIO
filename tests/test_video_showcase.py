"""ARO Video showcase: option checks and the staging of the page (no browser needed here; tests/e2e renders a real film)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from aro_studio.video import showcase as sv


def test_options_are_checked_before_anything_runs():
    sv.ShowcaseOptions().validate()
    for bad in (
        sv.ShowcaseOptions(motion="fly"),
        sv.ShowcaseOptions(style="neon"),
        sv.ShowcaseOptions(seconds=0.2),
        sv.ShowcaseOptions(width=1281),
        sv.ShowcaseOptions(motion_blur=0),
        sv.ShowcaseOptions(title="x" * 81),
    ):
        with pytest.raises(sv.VideoError):
            bad.validate()


def test_text_can_never_break_out_of_the_page(tmp_path: Path):
    three = sv.find_three() if _has_three() else None
    if three is None:
        pytest.skip("three.js is not installed here (npm ci in apps/web)")
    glb = tmp_path / "m.glb"
    glb.write_bytes(b"glTF" + b"\0" * 16)
    hostile = "</script><script>window.pwned=1</script><img src=x onerror=alert(1)>"
    sv._stage(glb, sv.ShowcaseOptions(title=hostile, subtitle="a & b"), three, tmp_path)
    page = (tmp_path / "index.html").read_text()
    assert "</script><script>window.pwned" not in page  # "<" is escaped inside the JSON block
    block = re.search(r'<script id="aro-config" type="application/json">(.*?)</script>', page, re.S)
    assert block is not None and json.loads(block.group(1))["title"] == hostile  # the text itself arrives intact
    assert "textContent" in page and "innerHTML" not in page  # and the page only ever sets it as text
    for rel in sv.THREE_FILES:
        assert (tmp_path / "three" / rel).is_file()


def test_a_file_that_is_not_a_glb_is_refused(tmp_path: Path):
    bad = tmp_path / "x.glb"
    bad.write_bytes(b"not a model")
    with pytest.raises(sv.VideoError, match="not a GLB"):
        sv.render_showcase(bad, tmp_path / "x.mp4")


def test_missing_three_js_is_explained(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ARO_THREE_DIR", str(tmp_path))
    monkeypatch.setattr(sv, "__file__", str(tmp_path / "a" / "b" / "showcase.py"))
    with pytest.raises(sv.VideoError, match="ARO_THREE_DIR"):
        sv.find_three()


def _has_three() -> bool:
    try:
        sv.find_three()
        return True
    except sv.VideoError:
        return False
