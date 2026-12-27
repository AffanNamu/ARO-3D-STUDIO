"""Phase 6: preview and final render qualities, the render routes, and step timings (no Blender needed here; the Cycles
render itself is tested in tests/test_blender_export.py)."""

from __future__ import annotations

import ast
import io
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from aro_studio import rendering
from aro_studio.api.app import create_app
from aro_studio.app_context import build_context
from aro_studio.config import Settings
from aro_studio.core.enums import Stage
from aro_studio.core.errors import InvalidInputError
from aro_studio.processing.ai_pipeline import StepRecord, step_timings
from tests.support import PlumbingEngine


def test_views_match_the_blender_worker():
    src = (Path(rendering.__file__).parent / "export" / "blender_worker.py").read_text()
    node = next(
        n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "VIEWS"
    )
    assert ast.literal_eval(node.value) == rendering.VIEWS


def test_render_requests_are_checked():
    q, views, size = rendering.check_request("final", None, None)
    assert q.samples > 0 and views == list(q.views) and size == 1024
    with pytest.raises(InvalidInputError):
        rendering.check_request("cinema", None, None)
    with pytest.raises(InvalidInputError):
        rendering.check_request("preview", ["underneath"], None)
    with pytest.raises(InvalidInputError):
        rendering.check_request("preview", ["3q"], 4000)


def test_step_timings_put_the_slowest_first():
    t = step_timings([StepRecord("a", "PASS", 1.0), StepRecord("b", "PASS", 3.0), StepRecord("c", "PASS", 0.0)])
    assert t["slowest"] == "b" and t["total_s"] == 4.0 and t["steps"][0]["share"] == 0.75
    assert t["peak_rss_mb"] is None or t["peak_rss_mb"] > 10
    assert step_timings([])["slowest"] is None


@pytest.fixture
def client(tmp_path, monkeypatch):
    for k in ("ARO_BLENDER_PYTHON", "ARO_BLENDER_BIN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: None if name == "blender" else None)
    ctx = build_context(Settings(data_dir=tmp_path / "d"), engines=[PlumbingEngine()], start_workers=False)
    yield TestClient(create_app(ctx)), ctx
    ctx.close()


def _version(ctx):
    from aro_studio.vehicles.keke import build_keke

    p = ctx.projects.create("render")
    a = ctx.assets.create_asset(p["project_id"], "keke", "special_vehicle")
    return ctx.assets.add_version(a["asset_id"], build_keke(), stage=Stage.PROCESSED, operation="template")[
        "version_id"
    ]


def test_preview_route_draws_the_model_and_caches_it(client):
    c, ctx = client
    vid = _version(ctx)
    r = c.get(f"/api/versions/{vid}/render/preview.png", params={"view": "3q", "size": 256})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    img = np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB")).astype(int)
    assert img.shape == (256, 256, 3)
    assert (np.abs(img - np.array([238, 238, 240])).sum(axis=2) > 30).mean() > 0.15  # the keke covers the picture
    assert (ctx.layout.root / "cache" / "renders" / vid / "preview-3q-256.png").exists()
    assert c.get(f"/api/versions/{vid}/render/preview.png", params={"view": "sideways"}).status_code == 400


def test_final_render_says_plainly_when_blender_is_missing(client):
    c, ctx = client
    vid = _version(ctx)
    q = {x["name"]: x for x in c.get("/api/render-qualities").json()["qualities"]}
    assert q["preview"]["available"] is True and q["final"]["available"] is False and q["final"]["how"]
    r = c.post(f"/api/versions/{vid}/render", json={"views": ["3q"]})
    assert r.status_code in (409, 422, 503), r.text
    assert "Blender" in r.json()["error"]["message"]
    assert c.get(f"/api/versions/{vid}/render/final/3q.png").status_code == 404
