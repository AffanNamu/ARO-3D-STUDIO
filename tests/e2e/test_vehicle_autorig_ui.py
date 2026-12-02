"""Browser: import a hand-made-style car into the Studio and set the vehicle up with one click ("Detect wheels automatically")."""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

import numpy as np
import pytest
import trimesh

pw = pytest.importorskip("playwright.sync_api")
from tests.e2e.browser import launch  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.e2e


def car_glb() -> bytes:
    """Body + 4 tyres + 4 rims as separate nodes with meaningless names, like a model from a 3D tool."""
    sc = trimesh.Scene()
    body = trimesh.creation.box(extents=[1.8, 0.9, 4.4])
    body.apply_translation([0, 0.75, 0])
    sc.add_geometry(body, node_name="pCube1", geom_name="pCube1")
    n = 0
    for z in (1.4, -1.4):
        for x in (0.8, -0.8):
            for r, w in ((0.33, 0.25), (0.22, 0.27)):
                m = trimesh.creation.cylinder(radius=r, height=w, sections=48)
                m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))
                m.apply_translation([x, 0.33, z])
                sc.add_geometry(m, node_name=f"polySurface{n}", geom_name=f"polySurface{n}")
                n += 1
    buf = io.BytesIO()
    sc.export(buf, file_type="glb")
    return buf.getvalue()


def _post_json(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))  # noqa: S310 - local test server


def _post_file(url: str, name: str, data: bytes) -> dict:
    boundary = uuid.uuid4().hex
    body = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
        + data
        + f"\r\n--{boundary}--\r\n".encode()
    )
    req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    return json.load(urllib.request.urlopen(req))  # noqa: S310 - local test server


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    data = tmp_path_factory.mktemp("e2e_autorig")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "ARO_DATA_DIR": str(data), "ARO_LOG_LEVEL": "WARNING"}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(80):
        try:
            urllib.request.urlopen(base + "/api/health", timeout=1)  # noqa: S310
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.25)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield base
    proc.terminate()
    proc.wait(timeout=10)


def test_detect_wheels_automatically_sets_up_an_imported_car(server, tmp_path):
    pid = _post_json(f"{server}/api/projects", {"name": "Cars"})["project_id"]
    aid = _post_json(f"{server}/api/projects/{pid}/assets", {"name": "Test car", "category": "car"})["asset_id"]
    _post_file(f"{server}/api/assets/{aid}/import", "car.glb", car_glb())
    with pw.sync_playwright() as p:
        b = launch(p)
        pg = b.new_page(viewport={"width": 1600, "height": 950})
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        pg.on("console", lambda m: errors.append(f"console.error: {m.text}") if m.type == "error" else None)
        pg.goto(f"{server}/#/studio/{aid}")
        pg.wait_for_selector(".studio")
        pg.wait_for_selector("#vstats", timeout=30_000)
        if pg.locator(".step.open .head:has-text('Vehicle setup')").count() == 0:
            pg.click(".step .head:has-text('Vehicle setup')")
        assert "No vehicle metadata yet" in pg.inner_text(".step.open .body")
        pg.select_option(".step.open select >> nth=0", "all")
        pg.click("button:has-text('Detect wheels automatically')")
        pg.wait_for_function(
            "() => [...document.querySelectorAll('.chip.accent')].some(c => c.textContent.startsWith('v0.2'))",
            timeout=60_000,
        )
        pg.wait_for_selector("#vstats", timeout=30_000)
        time.sleep(0.5)
        if pg.locator(".step.open .head:has-text('Vehicle setup')").count() == 0:
            pg.click(".step .head:has-text('Vehicle setup')")
        body = pg.inner_text(".step.open .body")
        shots = Path(os.environ.get("ARO_E2E_SHOTS", tmp_path))
        shots.mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(shots / "studio_vehicle_autorig.png"))
        b.close()
    assert "4x4" in body and "Detect wheels again" in body, body  # all-wheel drive was chosen in the page
    assert not errors, errors
    detail = json.load(urllib.request.urlopen(f"{server}/api/assets/{aid}"))  # noqa: S310
    latest = detail["versions"][-1]
    assert latest["operation"] == "vehicle" and "4 wheels on 2 axles" in latest["description"]
