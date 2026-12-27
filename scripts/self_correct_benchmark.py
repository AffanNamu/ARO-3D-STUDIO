"""Phase 5 benchmark: run the self-correction loop on saved models and draw before/after (CPU only, no model runs).

    python scripts/self_correct_benchmark.py OUT_DIR [--keke PATH_TO_GLB]

Inputs: a synthetic prop damaged on purpose (a hole, no collision), the hand-built keke template (should be left alone), and,
when given, a saved keke GLB (LOD0 is taken; it enters as an imported version, size 2.65 m). Writes results.json and one sheet
per model: defect map before and after (grey = fine, orange = loose pieces, magenta = faces crossing, red = hole edges) and the
eight spec dimensions as bars.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mesh_doctor_benchmark import defect_colours, lod0  # noqa: E402

from aro_studio.app_context import build_context  # noqa: E402
from aro_studio.assets.importer import import_mesh_bytes  # noqa: E402
from aro_studio.config import Settings  # noqa: E402
from aro_studio.core.enums import Stage  # noqa: E402
from aro_studio.processing.ai_pipeline import AIPipelineOptions, run_ai_pipeline  # noqa: E402
from aro_studio.quality.self_correct import run_self_correction  # noqa: E402
from aro_studio.quality.spec_score import DIMENSIONS, LABELS  # noqa: E402
from aro_studio.utils.render import render_scene  # noqa: E402

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    try:
        return ImageFont.truetype(FONT_B if bold else FONT, size)
    except OSError:
        return ImageFont.load_default()


def _import(ctx, mesh: trimesh.Trimesh, name: str, category: str) -> tuple[dict, str]:
    p = ctx.projects.create(f"phase5-{name}")
    a = ctx.assets.create_asset(p["project_id"], name, category)
    scene, _ = import_mesh_bytes(
        mesh.export(file_type="glb"), f"{name}.glb", name=name, category=category, max_bytes=10**9
    )
    return a, ctx.assets.add_version(a["asset_id"], scene, stage=Stage.RAW, operation="import")["version_id"]


def damaged_prop(ctx) -> tuple[str, str]:
    m = trimesh.creation.icosphere(subdivisions=5)
    m.apply_scale([1.0, 0.6, 0.5])
    c = ((m.vertices - m.vertices.min(0)) / np.ptp(m.vertices, axis=0) * 255).astype(np.uint8)
    m.visual = trimesh.visual.ColorVisuals(mesh=m, vertex_colors=np.c_[c, np.full(len(c), 255, np.uint8)])
    a, raw = _import(ctx, m, "blob", "prop")
    rep = run_ai_pipeline(
        ctx.processing, ctx.assets, raw, AIPipelineOptions(length_m=1.0, length_supplied=True, self_correct=False)
    )
    scene = ctx.assets.load_scene(rep["final_version_id"]).copy()
    for mesh in scene.meshes.values():
        keep = np.ones(len(mesh.faces), dtype=bool)
        keep[:60] = False
        mesh.update_faces(keep)
        mesh.remove_unreferenced_vertices()
    scene.manifest.colliders = []
    v = ctx.assets.add_version(a["asset_id"], scene, stage=Stage.PROCESSED, operation="damage")
    return v["version_id"], "prop"


def keke_template(ctx) -> tuple[str, str]:
    from aro_studio.vehicles.keke import build_keke

    scene = build_keke()
    p = ctx.projects.create("phase5-keke-template")
    a = ctx.assets.create_asset(p["project_id"], "keke_template", "special_vehicle")
    return ctx.assets.add_version(a["asset_id"], scene, stage=Stage.PROCESSED, operation="template")["version_id"], (
        "special_vehicle"
    )


def saved_keke(ctx, path: Path) -> tuple[str, str]:
    m = lod0(path)
    a, raw = _import(ctx, m, "keke_saved", "special_vehicle")
    return raw, "special_vehicle"


def render_items(ctx, vid: str) -> list:
    """One merged mesh in defect colours; a hand-built model of many parts is drawn in its own material colours instead (its
    parts are separate and touch on purpose, which a defect map would show as loose pieces and crossing faces)."""
    scene = ctx.assets.load_scene(vid)
    if len(scene.meshes) <= 3:
        return [defect_colours(scene.combined())]
    items = []
    for part in scene.manifest.parts:
        mat = scene.manifest.material(part.material)
        colour = tuple(mat.base_color) if mat is not None else (0.7, 0.7, 0.7, 1.0)
        if part.name in scene.meshes:
            items.append((scene.meshes[part.name], colour))
    return items


def sheet(name: str, before: list, after: list, out: dict, path: Path) -> None:
    s = 280
    views = [(35, 15), (215, 15), (35, -55)]
    W = s * 3 + 560
    img = Image.new("RGB", (W, 2 * (s + 40) + 120), (250, 250, 247))
    d = ImageDraw.Draw(img)
    d.text(
        (14, 12),
        f"{name}: score {out['before']['total']} -> {out['after']['total']}"
        + (
            f" (held at 49 by: {', '.join(out['after']['critical'])}; before the cap {out['before']['uncapped']} -> "
            f"{out['after']['uncapped']})"
            if out["after"]["capped"]
            else ""
        ),
        font=_font(22, True),
        fill=(20, 20, 20),
    )
    tried = (
        ", ".join(f"{r['repair']} ({'kept' if r.get('kept') else 'discarded'})" for r in out["rounds"])
        or "nothing to repair"
    )
    d.text((14, 48), f"repairs: {tried}", font=_font(17), fill=(80, 80, 80))
    for row, (label, items) in enumerate((("before", before), ("after", after))):
        y = 84 + row * (s + 40)
        d.text((14, y), label, font=_font(20, True), fill=(30, 30, 30))
        for i, (az, el) in enumerate(views):
            img.paste(render_scene(items, azimuth_deg=az, elevation_deg=el, size=s), (i * s, y + 28))
    # dimension bars
    x0, y0, bw = s * 3 + 30, 100, 300
    d.text((x0, 76), "spec dimensions (0-100)", font=_font(19, True), fill=(30, 30, 30))
    for i, dim in enumerate(DIMENSIONS):
        b = out["before"]["dimensions"][dim]
        a = out["after"]["dimensions"][dim]
        y = y0 + i * 62
        d.text((x0, y), f"{LABELS[dim]} (weight {a['weight']:.0f})", font=_font(17), fill=(30, 30, 30))
        if not a["measured"]:
            d.text((x0, y + 24), "not measured", font=_font(16), fill=(150, 150, 150))
            continue
        for j, (sc, colr) in enumerate(((b["score"], (180, 180, 180)), (a["score"], (46, 125, 50)))):
            yy = y + 22 + j * 16
            d.rectangle([x0, yy, x0 + int(bw * (sc or 0) / 100), yy + 12], fill=colr)
            d.text((x0 + bw + 8, yy - 3), f"{sc:.0f}", font=_font(14), fill=(30, 30, 30))
    d.text((x0, y0 + 8 * 62 + 4), "grey = before, green = after", font=_font(15), fill=(90, 90, 90))
    img.save(path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--keke", type=Path)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    ctx = build_context(Settings(data_dir=Path(tempfile.mkdtemp()) / "d"), start_workers=False)
    results = {}
    try:
        cases = [("damaged_prop", damaged_prop), ("keke_template", keke_template)]
        if args.keke:
            cases.append(("keke_dec19_as_shipped", lambda c: saved_keke(c, args.keke)))
        for name, make in cases:
            vid, cat = make(ctx)
            t = time.perf_counter()
            out = run_self_correction(ctx.processing, vid, cat, progress=lambda m: print("  ", m, flush=True))
            secs = round(time.perf_counter() - t, 1)
            print(
                name, out["before"]["total"], "->", out["after"]["total"], f"{secs}s", "fixed", out["fixed"], flush=True
            )
            sheet(
                name, render_items(ctx, vid), render_items(ctx, out["best_version_id"]), out, args.out / f"{name}.png"
            )
            results[name] = {k: v for k, v in out.items() if k != "validation"} | {"seconds": secs}
        (args.out / "results.json").write_text(json.dumps(results, indent=2, default=str))
    finally:
        ctx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
