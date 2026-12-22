"""After gen_raw.py on the pod: the ARO Studio keep route on the raw model, Blender renders of raw and finished, defect counts."""
import json, os, subprocess, sys
from pathlib import Path
import trimesh
sys.path.insert(0, "/w/aro")
from aro_studio.geometry.simplify_uv import surface_defects  # noqa: E402

out = Path(sys.argv[1])
env = dict(os.environ, ARO_BLENDER_PYTHON="/w/vt/bin/python", PYTHONPATH="/w/bpy", PATH="/w/vt/bin:" + os.environ.get("PATH", "/usr/bin:/bin"))
BW = ["/w/vt/bin/python", "/w/aro/aro_studio/export/blender_worker.py", "render"]
raw_render = subprocess.Popen([*BW, "--in", str(out / "raw.glb"), "--out-dir", str(out / "raw_r"), "--views", "3q,side,3q-rear",
                               "--size", "768", "--samples", "48", "--preset", "final"], env=env,
                              stdout=open(out / "raw_render.log", "w"), stderr=subprocess.STDOUT)
subprocess.run(["/w/vt/bin/python", "/w/aro/scripts/e2e_photo_to_model.py", str(out / "e2e"), "--photo", "/w/in/keke.png",
                "--category", "special_vehicle", "--length", "2.65", "--replay-glb", str(out / "raw.glb")],
               cwd="/w/aro", env=env, check=False, stdout=open(out / "e2e.log", "w"), stderr=subprocess.STDOUT)
raw_render.wait()
facts = {}
for name, p in (("raw", out / "raw.glb"), ("finished", out / "e2e" / "studio-model.glb")):
    if p.exists():
        sc = trimesh.load(p, force="scene")
        geo = sc.geometry
        m = next((g for n, g in geo.items() if "LOD0" in n), None) if name == "finished" else None
        m = m or max(geo.values(), key=lambda g: len(g.faces))
        facts[name] = {"triangles": len(m.faces), "bytes": p.stat().st_size, **surface_defects(m)}
summ = out / "e2e" / "e2e-summary.json"
if summ.exists():
    s = json.loads(summ.read_text())
    facts["studio"] = {k: s.get(k) for k in ("validation", "spec_score", "model", "convert_seconds")}
    facts["needs_human"] = s.get("needs_human")
(out / "facts.json").write_text(json.dumps(facts, indent=1, default=str))
print(json.dumps(facts, default=str))
