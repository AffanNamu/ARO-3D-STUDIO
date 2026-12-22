"""Run the Studio's whole "Convert to 3D" pipeline headlessly: image bytes in, prepared GLB + raw GLB + thumbnail + report out.

This is the existing, tested Studio pipeline (matting -> engine -> orientation/scale -> mesh preparation -> UVs and texture projection ->
validation -> export), driven through its own HTTP app in memory. No new geometry logic lives here.
"""

from __future__ import annotations

import io
import json
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aro_studio.api.app import create_app
from aro_studio.app_context import build_context
from aro_studio.config import Settings
from aro_worker.engines.base import WorkerEngine
from aro_worker.inprocess import InProcessEngine

TERMINAL = {
    "COMPLETED",
    "FAILED",
    "CANCELLED",
    "TIMEOUT",
    "INVALID_INPUT",
    "MODEL_ERROR",
    "RESOURCE_LIMIT",
    "NEEDS_HUMAN",
}


class PipelineError(Exception):
    """The Studio pipeline stopped. ``code`` is the Studio's stable error code, ``state`` its job state."""

    def __init__(self, code: str, message: str, state: str, recommended_action: str | None = None):
        super().__init__(message)
        self.code, self.message, self.state, self.recommended_action = code, message, state, recommended_action


@dataclass
class PipelineOutput:
    prepared_glb: bytes
    raw_glb: bytes
    thumbnail_png: bytes | None
    report: dict[str, Any]
    seconds: float
    stages: list[dict[str, Any]] = field(default_factory=list)
    views_png: bytes | None = None  # 2x2 sheet: front, right, back, left (textured)


def run_pipeline(
    engine: WorkerEngine,
    image: bytes,
    *,
    filename: str,
    category: str,
    preset: str,
    seed: int | None,
    target_triangles: int,
    texture_resolution: int,
    length_m: float | None,
    verified_licenses: str,
    timeout_s: int,
    progress: Callable[[float, str], None] | None = None,
    workdir: Path | None = None,
    width_m: float | None = None,
    height_m: float | None = None,
) -> PipelineOutput:
    from fastapi.testclient import TestClient

    root = Path(tempfile.mkdtemp(prefix="aro_job_", dir=str(workdir) if workdir else None))
    settings = Settings(
        data_dir=root / "data",
        verified_model_licenses=verified_licenses,
        default_engine=engine.id,
        job_timeout_s=timeout_s,
        max_upload_mb=10,
        access_token=None,  # called in memory, never served: a password meant for a public Studio must not stop the worker's own calls
    )
    ctx = build_context(settings, engines=[InProcessEngine(engine)])
    t0 = time.time()
    try:
        client = TestClient(create_app(ctx), raise_server_exceptions=False)
        form: dict[str, str] = {
            "category": category,
            "preset": preset,
            "engine_id": engine.id,
            "name": "generation",
            "formats": "glb",
            "target_triangles": str(target_triangles),
            "texture_resolution": str(texture_resolution),
            "settings_json": json.dumps({"seed": seed} if seed is not None else {}),
        }
        for key, value in (("length_m", length_m), ("width_m", width_m), ("height_m", height_m)):
            if value:
                form[key] = str(value)
        r = client.post("/api/convert", files={"file": (filename, image, "application/octet-stream")}, data=form)
        if r.status_code >= 400:
            err = _error_of(r)
            raise PipelineError(err["code"], err["message"], "REJECTED", err.get("recommended_action"))
        job_id = r.json()["job"]["job_id"]
        last = ""
        while True:
            j = client.get(f"/api/jobs/{job_id}").json()
            if progress and f"{j.get('progress', 0):.2f}{j.get('message', '')}" != last:
                last = f"{j.get('progress', 0):.2f}{j.get('message', '')}"
                progress(float(j.get("progress", 0)), str(j.get("message", "")))
            if j["state"] in TERMINAL:
                break
            time.sleep(0.5)
        if j["state"] != "COMPLETED":
            err = j.get("error") or {}
            raise PipelineError(
                str(err.get("code") or j["state"]),
                str(err.get("message") or f"The pipeline ended in state {j['state']}."),
                j["state"],
                err.get("recommended_action"),
            )
        res = j["result"]
        prepared = client.get(res["download"]).content
        raws = sorted(ctx.layout.root.rglob("raw_output.glb"))
        if not raws:
            raise PipelineError("RAW_MISSING", "The engine's raw output was not kept by the pipeline.", "FAILED")
        raw = raws[0].read_bytes()
        stages = list(res.get("stages", []))
        report = {
            "validation": res.get("validation"),
            "needs_human": res.get("needs_human", []),
            "final_extents_m": res.get("final_extents_m"),
            "photo_camera": res.get("photo_camera"),
            "preparation_steps": res.get("preparation_steps", []),
            "stages": stages,
            "engine": res.get("engine"),
            "device": res.get("device"),
            "model_ran": res.get("model_ran"),
        }
        thumb, views = _previews(prepared, root, res.get("photo_camera"))
        return PipelineOutput(prepared, raw, thumb, report, time.time() - t0, stages, views)
    finally:
        ctx.close()
        shutil.rmtree(root, ignore_errors=True)


def _error_of(r: Any) -> dict[str, Any]:
    try:
        body = r.json()
    except ValueError:
        return {"code": f"HTTP_{r.status_code}", "message": "The pipeline refused the request."}
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        return {
            "code": str(err.get("code", f"HTTP_{r.status_code}")),
            "message": str(err.get("message", "")),
            "recommended_action": err.get("recommended_action"),
        }
    return {"code": f"HTTP_{r.status_code}", "message": "The pipeline refused the request."}


def _previews(glb: bytes, root: Path, camera: dict[str, Any] | None) -> tuple[bytes | None, bytes | None]:
    """The thumbnail (512 px) and a 2x2 sheet of front, right, back and left (1024 px), both rendered from LOD0 **with its
    texture**, so the Library card and CoreBridge's review see the model as it will look. The thumbnail is taken from the
    camera the photo was matched at, when known, so it can be compared with the photo directly. A preview must never fail a
    good model, so any error means none."""
    try:
        from aro_studio.quality.report import load_lod0

        path = root / "prepared_for_thumbnail.glb"
        path.write_bytes(glb)
        mesh = load_lod0(path)
        colour = _texture_of(mesh)
        az, el = 35.0, 15.0
        if camera and camera.get("azimuth_deg") is not None:
            az, el = float(camera["azimuth_deg"]), float(camera.get("elevation_deg") or 15.0)
        thumb = _png(_render(mesh, colour, az, el, 512))
    except Exception:  # noqa: BLE001
        return None, None
    try:
        from PIL import Image

        sheet = Image.new("RGB", (1024, 1024), (238, 238, 238))
        for i, a in enumerate((0.0, 90.0, 180.0, 270.0)):
            sheet.paste(_render(mesh, colour, a, 15.0, 512), ((i % 2) * 512, (i // 2) * 512))
        return thumb, _png(sheet)
    except Exception:  # noqa: BLE001
        return thumb, None


def _texture_of(mesh: Any) -> Any:
    """The mesh's base-colour texture (PIL image), tinted by its base-colour factor when that is not white; None if untextured."""
    mat = getattr(getattr(mesh, "visual", None), "material", None)
    tex = getattr(mat, "baseColorTexture", None) if mat is not None else None
    if tex is None:
        return None
    factor = getattr(mat, "baseColorFactor", None)
    if factor is not None:
        import numpy as np
        from PIL import Image

        f = np.asarray(factor[:3], dtype=np.float32)
        f = f / 255.0 if f.max() > 1 else f
        if (f < 0.999).any():
            arr = np.asarray(tex.convert("RGB"), dtype=np.float32) * f
            tex = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")
    return tex


def _render(mesh: Any, texture: Any, az: float, el: float, size: int) -> Any:
    from aro_studio.utils.render import render_textured

    return render_textured(mesh, texture, azimuth_deg=az, elevation_deg=el, size=size)


def _png(img: Any) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
