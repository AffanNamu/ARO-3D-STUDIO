"""After gen_raw.py, on the pod: the ARO Studio keep route on the raw TRELLIS.2 model, Blender renders of raw and finished, defect counts,
and one small comparison sheet (raw | after ARO | Tripo | Meshy) as JPEG for the base64 trip out. Usage: python post.py /w/out /w/tiles"""

import json
import subprocess
import sys
from pathlib import Path

import trimesh
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, "/w/aro")
from aro_studio.geometry.simplify_uv import surface_defects  # noqa: E402

out, tiles = Path(sys.argv[1]), Path(sys.argv[2])
BW = ["/w/vt/bin/python", "/w/aro/aro_studio/export/blender_worker.py", "render"]
env = {"ARO_BLENDER_PYTHON": "/w/vt/bin/python", "PATH": "/w/vt/bin:/usr/bin:/bin"}
# 1. the Studio, exactly as on the CPU here: replay the raw model through /api/convert (keep route), final renders
subprocess.run(
    ["/w/vt/bin/python", "/w/aro/scripts/e2e_photo_to_model.py", str(out / "e2e"), "--photo", "/w/in/keke.png",
     "--category", "special_vehicle", "--length", "2.65", "--replay-glb", str(out / "raw.glb")],
    cwd="/w/aro", env=env, check=False, stdout=open(out / "e2e.log", "w"), stderr=subprocess.STDOUT,
)
# 2. the raw model rendered the same way, before any Studio step
subprocess.run([*BW, "--in", str(out / "raw.glb"), "--out-dir", str(out / "raw_r"), "--views", "3q,side,3q-rear",
                "--size", "768", "--samples", "48", "--preset", "final"], env=env, check=False,
               stdout=open(out / "raw_render.log", "w"), stderr=subprocess.STDOUT)
facts = {}
for name, p in (("raw", out / "raw.glb"), ("finished", out / "e2e" / "studio-model.glb")):
    if p.exists():
        sc = trimesh.load(p, force="scene")
        m = max(sc.geometry.values(), key=lambda g: len(g.faces)) if name == "raw" else next(
            (g for n, g in sc.geometry.items() if "LOD0" in n and "Raw" in n), max(sc.geometry.values(), key=lambda g: len(g.faces)))
        facts[name] = {"triangles": len(m.faces), "bytes": p.stat().st_size, **surface_defects(m)}
summ = out / "e2e" / "e2e-summary.json"
if summ.exists():
    s = json.loads(summ.read_text())
    facts["studio"] = {k: s.get(k) for k in ("validation", "spec_score", "model", "convert_seconds")}
    facts["needs_human"] = s.get("needs_human")
(out / "facts.json").write_text(json.dumps(facts, indent=1, default=str))
# 3. the sheet
S, H = 300, 30
rows = [
    ("Our engine (TRELLIS.2), raw", [out / "raw_r" / f"blender-{v}.png" for v in ("3q", "side", "3q-rear")]),
    ("Our engine after ARO", [out / "e2e" / "renders" / f"final-{v}.png" for v in ("3q", "side", "3q-rear")]),
    ("Tripo (free test)", [tiles / f"tripo_{i}.jpg" for i in range(3)]),
    ("Meshy", [tiles / f"meshy_{i}.jpg" for i in range(3)]),
]
W = Image.new("RGB", (3 * S, len(rows) * (S + H)), "white")
d = ImageDraw.Draw(W)
try:
    f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 18)
except OSError:
    f = ImageFont.load_default()
for r, (title, ims) in enumerate(rows):
    d.text((8, r * (S + H) + 6), title, fill=(0, 0, 0), font=f)
    for i, p in enumerate(ims):
        if Path(p).exists():
            im = Image.open(p).convert("RGB")
            im.thumbnail((S, S))
            W.paste(im, (i * S + (S - im.width) // 2, r * (S + H) + H + (S - im.height) // 2))
W.save(out / "sheet.jpg", quality=72)
print("POST_DONE", json.dumps(facts, default=str)[:3000])
