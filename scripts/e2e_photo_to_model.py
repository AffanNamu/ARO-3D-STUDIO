"""End to end, photo in to finished model out, through the Studio's real /api/convert path (CPU), then final renders and a sheet.

    ARO_BLENDER_PYTHON=... python scripts/e2e_photo_to_model.py OUT_DIR --photo PHOTO --category special_vehicle --length 2.65 \
        --replay-glb ENGINE_OUTPUT.glb [--meshy-dir DIR]

``--replay-glb``: a DRY RUN. The AI step is replaced by a stand-in that hands back a mesh an AI engine made earlier (its LOD0 with its
texture). Everything after it is the real Studio: cut-out, orientation, scaling, clean-up, decimation, mesh doctor, colour bake with
the photo projected texel by texel, collision, LODs, validation, self-correction, export, then Blender final renders. The sheet says
"dry run" so the picture is never taken for a new AI result.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

import trimesh
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

from fastapi.testclient import TestClient  # noqa: E402

from aro_studio import rendering  # noqa: E402
from aro_studio.api.app import create_app  # noqa: E402
from aro_studio.app_context import build_context  # noqa: E402
from aro_studio.config import Settings  # noqa: E402
from aro_studio.engines.base import GenerationOutput, GenerationRequest  # noqa: E402
from tests.support import PlumbingEngine  # noqa: E402

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def font(size: int, bold: bool = False):
    try:
        return ImageFont.truetype(FONT_B if bold else FONT, size)
    except OSError:
        return ImageFont.load_default()


def lod0(path: Path) -> trimesh.Trimesh:
    sc = trimesh.load(path, force="scene")
    for name, g in sc.geometry.items():
        if "LOD0" in name:
            return g
    return max(sc.geometry.values(), key=lambda g: len(g.faces))


class ReplayEngine(PlumbingEngine):
    """Hands back a mesh an AI engine made earlier. NOT AI: a dry-run stand-in for the GPU step."""

    info = PlumbingEngine.info.__class__(
        **{
            **PlumbingEngine.info.__dict__,
            "id": "replay_saved_output",
            "name": "Replay of a saved engine output (NOT AI)",
        }
    )

    def __init__(self, glb: Path) -> None:
        super().__init__()
        self.mesh = lod0(glb)

    def generate(self, request: GenerationRequest) -> GenerationOutput:
        t0 = time.perf_counter()
        request.workdir.mkdir(parents=True, exist_ok=True)
        f = request.workdir / "raw_output.glb"
        self.mesh.export(f)
        return GenerationOutput(
            f, "glb", self.mesh, "cpu", time.perf_counter() - t0, {"test_double": True, "pbr": True}
        )


def wait(c: TestClient, jid: str, timeout: float = 3600) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        j = c.get(f"/api/jobs/{jid}").json()
        if j["state"] in (
            "COMPLETED",
            "FAILED",
            "CANCELLED",
            "TIMEOUT",
            "RESOURCE_LIMIT",
            "MODEL_ERROR",
            "INVALID_INPUT",
        ):
            return j
        time.sleep(2)
    raise TimeoutError(jid)


def meshy_views(folder: Path) -> list[Image.Image]:
    out = []
    for n in (9, 6, 8):  # front three-quarter, side, rear three-quarter in the user's screenshots
        p = folder / f"meshy-{n}.png"
        if p.exists():
            out.append(Image.open(p).convert("RGB").crop((0, 650, 828, 1250)))
    return out


def tile(im: Image.Image, s: int, bg=(238, 238, 240)) -> Image.Image:
    im = im.copy()
    im.thumbnail((s, s))
    t = Image.new("RGB", (s, s), bg)
    t.paste(im, ((s - im.width) // 2, (s - im.height) // 2))
    return t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--photo", type=Path, required=True)
    ap.add_argument("--category", default="special_vehicle")
    ap.add_argument("--length", type=float, default=None)
    ap.add_argument("--replay-glb", type=Path, required=True)
    ap.add_argument("--meshy-dir", type=Path)
    ap.add_argument(
        "--label", default="DRY RUN: the AI step replays a saved model; everything after it is the real Studio"
    )
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    engine = ReplayEngine(a.replay_glb)
    s = Settings(
        data_dir=Path(tempfile.mkdtemp()) / "d",
        verified_model_licenses=engine.info.id,
        default_engine=engine.info.id,
        job_timeout_s=3600,
    )
    ctx = build_context(s, engines=[engine])
    c = TestClient(create_app(ctx))
    try:
        t0 = time.time()
        data = {"category": a.category}
        if a.length:
            data["length_m"] = str(a.length)
        r = c.post("/api/convert", files={"file": (a.photo.name, a.photo.read_bytes(), "image/png")}, data=data)
        r.raise_for_status()
        done = wait(c, r.json()["job"]["job_id"])
        secs = round(time.time() - t0, 1)
        print("convert", done["state"], secs, "s", flush=True)
        if done["state"] != "COMPLETED":
            print(json.dumps(done.get("error"), indent=2)[:3000])
            return 1
        res = done["result"]
        final_vid = res["final_version_id"]
        job = c.get(f"/api/jobs/{r.json()['job']['job_id']}").json()
        scene = ctx.assets.load_scene(final_vid)
        glb = c.get(res["download"]).content
        (a.out / "studio-model.glb").write_bytes(glb)
        rend = rendering.render_final(
            scene, a.out / "renders", ctx.exports.blender, views=["3q", "side", "3q-rear"], size=768, samples=48
        )
        summary = {
            "convert_seconds": secs,
            "final_renders_seconds": rend["seconds"],
            "needs_human": res["needs_human"],
            "validation": (res.get("validation") or {}).get("status"),
            "stages": res.get("stages"),
            "label": a.label,
        }
        auto = job.get("result") or {}
        summary["preparation_steps"] = res.get("preparation_steps")
        from aro_studio.quality.spec_score import spec_score

        if res.get("validation"):
            sc = spec_score(res["validation"], str(scene.manifest.category)).to_dict()
            summary["spec_score"] = {k: sc.get(k) for k in ("total", "uncapped", "capped", "critical", "dimensions")}
        summary["model"] = {
            "lod0_triangles": scene.triangle_count,
            "lods": {
                lod.level: sum(len(m.faces) for m in scene.lod_meshes.get(lod.level, {}).values())
                for lod in scene.manifest.lods
            },
            "textures": [{"channel": t.channel, "px": t.width} for t in scene.manifest.textures],
            "glb_bytes": len(glb),
        }
        (a.out / "e2e-summary.json").write_text(json.dumps(summary, indent=2, default=str))
        quality = next((n for n in res["needs_human"] if n.startswith("quality score")), "")
        print(quality, flush=True)
        sheet(a, rend, quality, secs, auto)
    finally:
        ctx.close()
    return 0


def sheet(a, rend: dict, quality: str, secs: float, _auto: dict) -> None:
    S = 380
    meshy = meshy_views(a.meshy_dir) if a.meshy_dir else []
    rows = 1 + (1 if meshy else 0)
    W = Image.new("RGB", (4 * S + 50, 110 + rows * (S + 40)), (250, 250, 247))
    d = ImageDraw.Draw(W)
    d.text((14, 10), "Photo in, finished model out: the whole ARO 3D Studio", font=font(28, True), fill=(20, 20, 20))
    d.text((14, 50), a.label, font=font(18, True), fill=(190, 60, 20))
    d.text(
        (14, 76),
        f"{quality}   |   Studio steps {secs:.0f} s on CPU, final renders {rend['seconds']:.0f} s",
        font=font(16),
        fill=(70, 70, 70),
    )
    y = 110
    d.text((14, y), "photo", font=font(18, True), fill=(30, 30, 30))
    W.paste(tile(Image.open(a.photo).convert("RGB"), S), (10, y + 28))
    d.text((S + 30, y), "ARO 3D Studio (final render, Blender on CPU)", font=font(18, True), fill=(30, 30, 30))
    for i, v in enumerate(("3q", "side", "3q-rear")):
        W.paste(
            tile(Image.open(a.out / "renders" / f"final-{v}.png").convert("RGB"), S), (S + 20 + i * (S + 10), y + 28)
        )
    if meshy:
        y2 = y + S + 40
        d.text((S + 30, y2), "Meshy (your screenshots, 20 Dec)", font=font(18, True), fill=(30, 30, 30))
        for i, im in enumerate(meshy):
            W.paste(tile(im, S, bg=(40, 40, 44)), (S + 20 + i * (S + 10), y2 + 28))
    W.save(a.out / "photo-to-model-sheet.png")


if __name__ == "__main__":
    raise SystemExit(main())
