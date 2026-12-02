"""Make a vehicle model game-ready in one step: find its wheels, rig them, add collision and detail levels, check it, export it.

    python -m aro_studio.vehicles.prepare car.glb --category car --out car_ready/ [--drive rear|front|all] [--unity]

Input: a GLB/glTF/OBJ/FBX-converted model whose wheels are separate geometry (a part each, or separate pieces inside a part) - the
usual case for hand-made and store-bought models. Output in ``--out``:

* ``<name>_rigged.glb``   the model with a rig hierarchy (Vehicle_Root > Susp_<axle> > Steer_<wheel> > Spin_<wheel> > tyre + rim),
                           a vehicle collider plus one collider per wheel, and LOD1-3;
* ``vehicle_report.json`` what was found (wheels, axles, which part is which) and what was ASSUMED (front, steering, drive);
* ``checks.json``         the Studio's game-ready checks;
* ``<name>_rig.png``      side and top views with the detected wheels and axles drawn on;
* ``<name>-Unity.zip``    with ``--unity``: the Unity package (prefab-ready hierarchy, material hints, import notes).

Nothing here uses an AI model or the network: it is geometry and bookkeeping on the file you give it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

from aro_studio.animation.rig import build_rig
from aro_studio.collision.generate import generate_collision
from aro_studio.lod.generator import generate_lods
from aro_studio.scene.store import Scene
from aro_studio.validation.engine import run_validation
from aro_studio.vehicles.autorig import auto_configure_vehicle


def prepare_vehicle(scene: Scene, *, category: str, drive: str = "rear") -> dict[str, Any]:
    """Configure, rig, collide and LOD ``scene`` in place. Returns {vehicle, collision, lods, rig_nodes, validation}."""
    scene.manifest.category = category
    vehicle = auto_configure_vehicle(scene, drive=drive)
    collision = generate_collision(scene, kind="vehicle", wheel_colliders=True)
    lods = [r.to_dict() for r in generate_lods(scene, is_vehicle=True)]
    rig = build_rig(scene)
    validation = run_validation(scene, category)
    return {
        "vehicle": vehicle,
        "collision": collision,
        "lods": lods,
        "rig_nodes": len(rig.nodes),
        "validation": validation,
    }


def rig_overview(scene: Scene, path: Path, size: int = 900) -> None:
    """Side and top silhouettes with the detected wheels (circles), axles (lines) and centre of mass (cross) drawn on."""
    from PIL import Image, ImageDraw

    v = scene.manifest.vehicle
    meshes = [m for m in scene.meshes.values() if len(m.faces)]
    lo = np.min([m.bounds[0] for m in meshes], axis=0)
    hi = np.max([m.bounds[1] for m in meshes], axis=0)
    pad = 0.08 * float(max(hi - lo))
    lo, hi = lo - pad, hi + pad
    panels = []
    for title, ax_h, ax_v in (("side (front to the right)", 2, 1), ("top (front to the right)", 2, 0)):
        span_h, span_v = hi[ax_h] - lo[ax_h], hi[ax_v] - lo[ax_v]
        s = size / span_h
        w, h = size, int(span_v * s) + 30
        img = Image.new("RGB", (w, h), (246, 247, 249))
        d = ImageDraw.Draw(img)

        def px(p: Any, ax_h: int = ax_h, ax_v: int = ax_v, s: float = s, h: int = h) -> tuple[float, float]:
            return ((p[ax_h] - lo[ax_h]) * s, h - 30 - (p[ax_v] - lo[ax_v]) * s)

        for m in meshes:
            tri = np.asarray(m.vertices)[np.asarray(m.faces)]
            step = max(1, len(tri) // 6000)
            for t in tri[::step]:
                d.polygon([px(q) for q in t], fill=(186, 191, 201))
        if v is not None:
            for a in v.axles:
                ws = [w_ for w_ in v.wheels if w_.axle == a.name]
                if ax_v == 0 and ws:  # top view: axle line across the wheels
                    xs = [w_.position[0] for w_ in ws]
                    d.line(
                        [px((min(xs), 0, a.position[2])), px((max(xs), 0, a.position[2]))], fill=(40, 90, 200), width=3
                    )
            for w_ in v.wheels:
                cx, cy = px(w_.position)
                if ax_v == 1:
                    r = w_.radius * s
                    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(220, 60, 50), width=3)
                else:
                    hw, hr = w_.width / 2 * s, w_.radius * s
                    d.rectangle([cx - hr, cy - hw, cx + hr, cy + hw], outline=(220, 60, 50), width=3)
                if ax_v == 0 or w_.side == "left":  # from the side, left and right wheels overlap: label once
                    label = w_.name.replace("Wheel_", "")
                    d.text((cx + 4, cy + 4), label if ax_v == 0 else label.replace("_L", ""), fill=(150, 30, 20))
            if v.center_of_mass is not None:
                cx, cy = px(v.center_of_mass)
                d.line([cx - 9, cy, cx + 9, cy], fill=(20, 140, 70), width=3)
                d.line([cx, cy - 9, cx, cy + 9], fill=(20, 140, 70), width=3)
        d.text((8, h - 24), title, fill=(60, 60, 70))
        panels.append(img)
    out = Image.new("RGB", (size, sum(p.height for p in panels) + 10), (255, 255, 255))
    y = 0
    for p in panels:
        out.paste(p, (0, y))
        y += p.height + 10
    out.save(path)


def main(argv: list[str] | None = None) -> int:
    from aro_studio.assets.importer import import_mesh_bytes
    from aro_studio.export.gltf import export_glb

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", type=Path, help="GLB / glTF / OBJ / PLY / STL / zip")
    ap.add_argument("--category", default="car", help="vehicle category, e.g. car, suv, pickup, bus, heavy_truck")
    ap.add_argument(
        "--drive", default="rear", choices=["rear", "front", "all"], help="which axles are driven (an assumption)"
    )
    ap.add_argument("--out", type=Path, default=Path("vehicle_ready"))
    ap.add_argument("--unity", action="store_true", help="also write the Unity package")
    a = ap.parse_args(argv)

    name = a.model.stem
    scene, imported = import_mesh_bytes(
        a.model.read_bytes(), a.model.name, name=name, category=a.category, max_bytes=500_000_000
    )
    res = prepare_vehicle(scene, category=a.category, drive=a.drive)
    a.out.mkdir(parents=True, exist_ok=True)
    glb, export_rep = export_glb(scene)
    (a.out / f"{name}_rigged.glb").write_bytes(glb)
    (a.out / "vehicle_report.json").write_text(
        json.dumps(
            {"import": imported, **{k: res[k] for k in ("vehicle", "collision", "lods", "rig_nodes")}},
            indent=2,
            default=str,
        )
    )
    (a.out / "checks.json").write_text(json.dumps(res["validation"], indent=2, default=str))
    rig_overview(scene, a.out / f"{name}_rig.png")
    if a.unity:
        from aro_studio.export.unity import build_unity_package

        build_unity_package(
            scene,
            a.out,
            asset_id="local",
            version_id="local",
            version_label="v1",
            stage="final",
            validation_summary={k: res["validation"][k] for k in ("status", "overall")},
        )
    veh, val = res["vehicle"], res["validation"]
    print(
        f"{veh['wheels']} wheels on {veh['axles']} axles ({veh['drive_configuration']}); rig nodes {res['rig_nodes']}"
    )
    for w in veh["wheels_found"]:
        print(
            f"  {w['name']:14s} tyre {w['tire_part']!s:18s} rim {w['part']!s:18s} r={w['radius']:.3f} m at {w['position']}"
        )
    print("assumed:", *veh["assumptions"], sep="\n  - ")
    print(
        f"checks: {val['status']} {val['overall']}% ({val['critical_failures']} critical, {val['major_failures']} major)"
    )
    for c in val["checks"]:
        if c["status"] == "failed":
            print(f"  FAILED {c['id']} {c['title']}: {c['message']}")
    print(f"written to {a.out}/ ({len(glb) / 1e6:.2f} MB GLB, {export_rep.get('nodes', '?')} nodes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
