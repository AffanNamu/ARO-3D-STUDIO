"""Phase 6 pictures: preview vs final renders of saved models, and where a pipeline run's time goes (CPU only).

    ARO_BLENDER_PYTHON=/path/to/python-with-bpy python scripts/render_showcase.py OUT_DIR [--glb NAME=PATH ...] [--template]

For each model: the preview render (Studio CPU rasteriser) and the final renders (Blender Cycles, studio preset), with the seconds
each took, and one sheet per model.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aro_studio import rendering  # noqa: E402
from aro_studio.app_context import build_context  # noqa: E402
from aro_studio.assets.importer import import_mesh_bytes  # noqa: E402
from aro_studio.config import Settings  # noqa: E402

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def font(size: int, bold: bool = False):
    try:
        return ImageFont.truetype(FONT_B if bold else FONT, size)
    except OSError:
        return ImageFont.load_default()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--glb", action="append", default=[], help="NAME=PATH of a GLB to render")
    ap.add_argument("--template", action="store_true", help="also render the hand-built keke template")
    ap.add_argument("--size", type=int, default=1024)
    ap.add_argument("--samples", type=int, default=64)
    ap.add_argument("--views", default="3q,front,side,rear,3q-rear")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    views = [v for v in a.views.split(",") if v]
    ctx = build_context(Settings(data_dir=Path(tempfile.mkdtemp()) / "d"), start_workers=False)
    results = {}
    try:
        models = []
        if a.template:
            from aro_studio.vehicles.keke import build_keke

            models.append(("keke_template", build_keke()))
        for item in a.glb:
            name, path = item.split("=", 1)
            scene, _ = import_mesh_bytes(
                Path(path).read_bytes(), Path(path).name, name=name, category="special_vehicle", max_bytes=10**9
            )
            models.append((name, scene))
        for name, scene in models:
            t = time.perf_counter()
            prev = Image.open(io.BytesIO(rendering.render_preview(scene, "3q", 768)))
            prev_s = time.perf_counter() - t
            prev.save(a.out / f"{name}-preview-3q.png")
            out = rendering.render_final(
                scene, a.out / name, ctx.exports.blender, views=views, size=a.size, samples=a.samples
            )
            results[name] = {"preview_seconds": round(prev_s, 2), **out}
            print(
                name, "preview", round(prev_s, 2), "s; final", out["seconds"], "s for", len(views), "views", flush=True
            )
            sheet(name, prev, a.out / name, views, prev_s, out["seconds"], a.out / f"{name}-sheet.png")
        (a.out / "render-results.json").write_text(json.dumps(results, indent=2))
    finally:
        ctx.close()
    return 0


def sheet(
    name: str, prev: Image.Image, folder: Path, views: list[str], prev_s: float, final_s: float, path: Path
) -> None:
    """Left: the preview, and under it four more final views. Right: the first final view, large."""
    s = 420
    top = 96
    img = Image.new("RGB", (3 * s + 30, top + 2 * s + 10), (250, 250, 247))
    d = ImageDraw.Draw(img)
    d.text((14, 12), f"{name}: preview vs final render", font=font(28, True), fill=(20, 20, 20))
    d.text((14, 56), f"preview, Studio CPU renderer: {prev_s:.1f} s", font=font(18), fill=(60, 60, 60))
    per_view = final_s / max(len(views), 1)
    d.text(
        (s + 24, 56),
        f"final, Blender Cycles on CPU, studio lights, denoised: {per_view:.0f} s a view",
        font=font(18),
        fill=(60, 60, 60),
    )
    img.paste(prev.convert("RGB").resize((s, s), Image.Resampling.LANCZOS), (10, top))
    h = s // 2
    for k, v in enumerate(views[1:5]):
        im = Image.open(folder / f"final-{v}.png").convert("RGB").resize((h - 4, h - 4), Image.Resampling.LANCZOS)
        img.paste(im, (10 + (k % 2) * h, top + s + 4 + (k // 2) * h))
    big = Image.open(folder / f"final-{views[0]}.png").convert("RGB").resize((2 * s, 2 * s), Image.Resampling.LANCZOS)
    img.paste(big, (s + 20, top))
    img.save(path)


if __name__ == "__main__":
    raise SystemExit(main())
