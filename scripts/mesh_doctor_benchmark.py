"""Fixed benchmark for the mesh doctor (engineering spec section 15): the same meshes, every time, so each change can be compared.

The set:
* synthetic meshes broken on purpose (built here, deterministic): flipped and duplicated faces, small holes, a loose speck,
  doubled open sheets (what single-view AI engines return)
* the two procedural reference vehicles (TITAN 480 truck, ARO KEKE template): already clean, so the doctor must leave them alone
* any GLB you pass with --glb name=path (models are not committed to the repository; the LOD0 node is used)

Usage:
    python scripts/mesh_doctor_benchmark.py OUT_DIR [--glb keke=path/to/model.glb ...] [--target-faces 23000]

Writes OUT_DIR/results.json (defects before and after, rounds, shape change, seconds) and OUT_DIR/<name>_before_after.png (defect maps:
red = open edges, orange = loose pieces, magenta = faces crossing other faces).
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image, ImageDraw

from aro_studio.geometry.doctor import _welded, run_doctor, shape_change
from aro_studio.geometry.selfintersect import find_self_intersections
from aro_studio.utils.render import render_scene


def _box() -> trimesh.Trimesh:
    return trimesh.creation.box(extents=(2.0, 1.0, 4.0)).subdivide().subdivide()


def synthetic() -> dict[str, trimesh.Trimesh]:
    out: dict[str, trimesh.Trimesh] = {}
    m = _box()
    f = np.asarray(m.faces).copy()
    f[:12] = f[:12, ::-1]
    out["flipped_and_duplicated"] = trimesh.Trimesh(m.vertices, np.vstack([f, f[:6]]), process=False)
    m = _box()
    keep = np.ones(len(m.faces), dtype=bool)
    keep[[3, 40, 77]] = False
    holed = m.copy()
    holed.update_faces(keep)
    speck = trimesh.creation.icosphere(1, 0.03)
    speck.apply_translation((0, 1.5, 0))
    out["holes_and_loose_speck"] = trimesh.util.concatenate([holed, speck])
    a = _box()
    a.update_faces(a.face_normals[:, 1] < 0.9)
    a.remove_unreferenced_vertices()
    b = a.copy()
    b.apply_transform(trimesh.transformations.rotation_matrix(np.radians(1.0), (0, 1, 0)))
    b.apply_scale(1.005)
    out["doubled_open_sheets"] = trimesh.util.concatenate([a, b])
    return out


def procedural() -> dict[str, list[trimesh.Trimesh]]:
    from aro_studio.vehicles.keke import build_keke
    from aro_studio.vehicles.titan480 import build_titan480

    return {
        "titan480_truck": list(build_titan480().meshes.values()),
        "keke_template": list(build_keke().meshes.values()),
    }


def lod0(path: Path) -> trimesh.Trimesh:
    sc = trimesh.load(path, force="scene")
    for name, g in sc.geometry.items():
        if "LOD0" in name:
            return g
    return max(sc.geometry.values(), key=lambda g: len(g.faces))


def defect_colours(mesh: trimesh.Trimesh) -> np.ndarray:
    m = _welded(mesh)
    n = len(m.faces)
    col = np.tile(np.array([0.78, 0.78, 0.80, 1.0]), (n, 1))
    lab = trimesh.graph.connected_component_labels(m.face_adjacency, node_count=n)
    col[lab != np.bincount(lab).argmax()] = [1.0, 0.55, 0.05, 1.0]
    si = find_self_intersections(m, time_budget_s=30, sample=10**7)
    pairs = np.asarray(si.sample_pairs or [], dtype=int).reshape(-1, 2)
    if len(pairs):
        col[np.unique(pairs)] = [0.85, 0.15, 0.85, 1.0]
    e = m.edges_sorted
    _, inv, c = np.unique(e, axis=0, return_inverse=True, return_counts=True)
    col[np.unique(m.edges_face[c[inv.ravel()] == 1])] = [0.9, 0.1, 0.1, 1.0]
    return m, col


def before_after(name: str, a: trimesh.Trimesh, b: trimesh.Trimesh, path: Path, caption: str) -> None:
    s = 300
    views = [(35, 15), (125, 15), (215, 15), (35, -55)]
    img = Image.new("RGB", (s * 4, 2 * (s + 24) + 28), "white")
    d = ImageDraw.Draw(img)
    d.text((6, 6), caption, fill=(0, 0, 0))
    for row, (label, mesh) in enumerate((("before", a), ("after the mesh doctor", b))):
        m, col = defect_colours(mesh)
        y = 28 + row * (s + 24)
        d.text((6, y + 4), label, fill=(0, 0, 0))
        for i, (az, el) in enumerate(views):
            img.paste(render_scene([(m, col)], azimuth_deg=az, elevation_deg=el, size=s), (i * s, y + 24))
    img.save(path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--glb", action="append", default=[], help="name=path of a GLB to include")
    ap.add_argument("--target-faces", type=int, default=23_000)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict] = {}

    cases: dict[str, trimesh.Trimesh] = dict(synthetic())
    for spec in args.glb:
        name, path = spec.split("=", 1)
        cases[name] = lod0(Path(path))
    for name, mesh in cases.items():
        t0 = time.perf_counter()
        res = run_doctor(mesh, target_faces=min(args.target_faces, max(len(mesh.faces), 4000)))
        r = res.to_dict()
        r["seconds"] = round(time.perf_counter() - t0, 1)
        r["shape_change"] = (
            shape_change(res.mesh, mesh) if res.mesh is not mesh else {"mean_m": 0.0, "p95_m": 0.0, "max_m": 0.0}
        )
        results[name] = r
        b, a = r["before"]["summary"], r["after"]["summary"]
        caption = (
            f"{name}: {r['status']} in {r['seconds']} s. pieces {b['pieces']} -> {a['pieces']}, holes {b['holes']} -> {a['holes']}, "
            f"crossing pairs {b['crossing_pairs']} -> {a['crossing_pairs']}, watertight {b['watertight']} -> {a['watertight']}"
        )
        before_after(name, mesh, res.mesh, args.out / f"{name}_before_after.png", caption)
        if len(res.mesh.faces) > 5000:
            res.mesh.export(args.out / f"{name}_doctored.glb")
        print(caption, flush=True)

    for name, parts in procedural().items():
        t0 = time.perf_counter()
        per = [run_doctor(p, allow_rebuild=False) for p in parts]
        results[name] = {
            "parts": len(parts),
            "parts_clean_before": sum(p.before.clean for p in per),
            "parts_changed": sum(p.mesh is not parts[i] for i, p in enumerate(per)),
            "seconds": round(time.perf_counter() - t0, 1),
            "not_clean": {
                i: [d.id for d in p.before.defects if d.severity in ("critical", "major")]
                for i, p in enumerate(per)
                if not p.before.clean
            },
        }
        print(name, {k: v for k, v in results[name].items() if k != "not_clean"}, flush=True)
    (args.out / "results.json").write_text(json.dumps(results, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
