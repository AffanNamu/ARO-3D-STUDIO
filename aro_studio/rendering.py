"""Two render qualities (engineering spec section 9): a fast preview and a final product shot.

* ``preview``: the Studio's own CPU renderer (``utils.render``), in-process, about a second a view at 768 px. Base-colour textures
  sampled per triangle, one light, smooth shading. For checking shape and colour while working; always available.
* ``final``: Blender Cycles on the CPU (``export.blender_worker``, preset ``final``): soft key, fill and rim lights, a floor that
  only catches the contact shadow, OpenImageDenoise, the model framed to fill the picture, real textures and the normal map.
  Tens of seconds a view; needs Blender (``ARO_BLENDER_PYTHON`` or ``ARO_BLENDER_BIN``). An HDRI can replace the studio world.

Neither uses a GPU. Renders are cached per version under ``cache/renders/<version_id>/``.
"""

from __future__ import annotations

import io
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from aro_studio.core.errors import InvalidInputError

# name -> (azimuth, elevation), the Studio convention; must match export.blender_worker.VIEWS (a test checks)
VIEWS: dict[str, tuple[float, float]] = {
    "front": (0.0, 5.0),
    "side": (90.0, 5.0),
    "rear": (180.0, 5.0),
    "top": (0.0, 85.0),
    "3q": (40.0, 18.0),
    "3q-rear": (220.0, 18.0),
}


@dataclass(frozen=True)
class RenderQuality:
    name: str
    engine: str
    size: int
    samples: int  # path-tracing samples per pixel (0 for the preview rasteriser)
    views: tuple[str, ...]
    max_size: int

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["views"] = list(self.views)
        return d


QUALITIES: dict[str, RenderQuality] = {
    "preview": RenderQuality("preview", "Studio CPU rasteriser", 768, 0, ("3q",), 1536),
    "final": RenderQuality("final", "Blender Cycles (CPU)", 1024, 64, ("3q", "front", "side", "rear", "3q-rear"), 2048),
}


def check_request(quality: str, views: list[str] | None, size: int | None) -> tuple[RenderQuality, list[str], int]:
    q = QUALITIES.get(quality)
    if q is None:
        raise InvalidInputError(
            f"Unknown render quality '{quality}'.", recommended_action=f"Use one of {list(QUALITIES)}."
        )
    vs = list(views or q.views)
    bad = [v for v in vs if v not in VIEWS]
    if bad or not vs or len(vs) > len(VIEWS):
        raise InvalidInputError(
            f"Unknown or too many views: {bad or vs}.", recommended_action=f"Use some of {list(VIEWS)}."
        )
    sz = int(size or q.size)
    if not 128 <= sz <= q.max_size:
        raise InvalidInputError(f"Render size must be 128 to {q.max_size} px for {quality}.")
    return q, vs, sz


def render_preview(scene: Any, view: str, size: int = 768) -> bytes:
    """One preview view as PNG bytes."""
    from aro_studio.utils.render import render_asset_scene

    az, el = VIEWS[view]
    img = render_asset_scene(
        scene, azimuth_deg=az, elevation_deg=el, size=size, smooth_shading=True, background=(238, 238, 240)
    )
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def render_final(
    scene: Any,
    out_dir: Path,
    blender: Any,
    *,
    views: list[str],
    size: int,
    samples: int,
    hdri: Path | None = None,
) -> dict[str, Any]:
    """Final renders through Blender. Writes ``final-<view>.png`` in ``out_dir`` and returns what was made and how long it took."""
    from aro_studio.export.gltf import ExportOptions, export_glb

    out_dir.mkdir(parents=True, exist_ok=True)
    work = out_dir / ".work"
    work.mkdir(exist_ok=True)
    src = work / "model.glb"
    data, _ = export_glb(scene, ExportOptions())
    src.write_bytes(data)
    t0 = time.perf_counter()
    paths = blender.render(src, work, views=tuple(views), size=size, samples=samples, preset="final", hdri=hdri)
    seconds = time.perf_counter() - t0
    made = []
    for view, p in zip(views, paths, strict=True):
        dst = out_dir / f"final-{view}.png"
        Path(p).replace(dst)
        made.append({"view": view, "file": dst.name})
    src.unlink(missing_ok=True)
    return {"quality": "final", "images": made, "seconds": round(seconds, 1), "size": size, "samples": samples}
