"""Check each built part, and decide whether to keep it, repair it or build it again (any-picture plan, stage F; first version).

The system must not silently ship a broken model. For every part this measures, on the CPU:

- ``open_edges``: edges with one face (holes), after welding.
- ``loose_share``: share of the surface outside the biggest piece (crumbs and floating bits).
- ``outline_iou``: how well the part's outline seen from the front (+Z, glTF) matches its outline in the picture, after fitting
  size and place (1.0 = the same outline). Catches squashed or missing parts, like the Dec 27 car.
- ``turn_deg``: TRELLIS.2 builds an object in its own upright pose, not turned the way the picture shows it (Dec 31 mansion
  test: a car seen from the side came out facing the camera, outline 61%; turned, 84%). So the outline is judged at the turn
  about the vertical axis that matches the picture best, and that turn is part of the repair.
- ``below_ground`` / ``floating``: whether the part sinks under, or hangs above, the ground it should stand on.

From those it gives a verdict with plain reasons and the next step:

- ``keep``: nothing to do.
- ``repair``: fixable for free on the CPU (close the shell, drop crumbs, put it on the ground).
- ``rebuild``: the shape itself is wrong (outline far from the picture): build again with another seed or a finer grid, up to
  ``max_tries``; after that the part is reported as weak, never passed off as good.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import trimesh
from PIL import Image, ImageDraw
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

OUTLINE_REBUILD = 0.60  # below this the shape is wrong, not just untidy
OUTLINE_REPAIR = 0.80
LOOSE_REPAIR = 0.02
GROUND_TOL = 0.02  # share of the part's height
TURN_STEP = 10  # degrees between the turns tried
TURN_MIN_GAIN = 0.03  # turn only when the outline matches clearly better
TURN_FACES = 20_000  # the turn search draws at most this many faces (the outline barely changes)


@dataclass
class PartCheck:
    name: str
    verdict: str  # keep | repair | rebuild | weak
    reasons: list[str] = field(default_factory=list)
    next_step: str = ""
    measures: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _weld(mesh: trimesh.Trimesh) -> tuple[np.ndarray, np.ndarray]:
    v = np.asarray(mesh.vertices, float)
    f = np.asarray(mesh.faces, np.int64)
    scale = float(np.ptp(v, axis=0).max()) or 1.0
    _, inv = np.unique(np.round(v / (scale * 1e-6)).astype(np.int64), axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    fw = inv[f]
    ok = (fw[:, 0] != fw[:, 1]) & (fw[:, 1] != fw[:, 2]) & (fw[:, 0] != fw[:, 2])
    vw = np.zeros((int(inv.max()) + 1, 3))
    vw[inv] = v
    return vw, fw[ok]


def surface_measures(mesh: trimesh.Trimesh) -> dict[str, Any]:
    v, f = _weld(mesh)
    if len(f) == 0:
        return {"triangles": 0, "open_edges": 0, "loose_share": 1.0, "pieces": 0}
    e = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    _, cnt = np.unique(e, axis=0, return_counts=True)
    n = len(v)
    g = coo_matrix((np.ones(2 * len(f)), (np.r_[f[:, 0], f[:, 1]], np.r_[f[:, 1], f[:, 2]])), shape=(n, n))
    k, lab = connected_components(g, directed=False)
    tri = v[f]
    area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    per = np.bincount(lab[f[:, 0]], weights=area, minlength=k)
    return {
        "triangles": int(len(f)),
        "open_edges": int((cnt == 1).sum()),
        "pieces": int(k),
        "loose_share": round(float(1.0 - per.max() / max(per.sum(), 1e-12)), 4),
    }


def front_outline(mesh: trimesh.Trimesh, size: int = 256) -> np.ndarray:
    """The part's outline seen from the front (+Z towards the camera, +Y up), as a size x size mask fitted to its box."""
    v = np.asarray(mesh.vertices, float)[:, :2]
    lo, hi = v.min(0), v.max(0)
    s = (size - 4) / max(float((hi - lo).max()), 1e-9)
    p = (v - lo) * s + 2
    p[:, 1] = size - p[:, 1]  # image rows grow downwards
    im = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(im)
    for t in np.asarray(mesh.faces):
        d.polygon([tuple(p[i]) for i in t], fill=255)
    return np.asarray(im) > 0


def picture_outline(alpha: np.ndarray, size: int = 256) -> np.ndarray:
    """The part's outline in its own picture, fitted to its box the same way as ``front_outline``."""
    ys, xs = np.nonzero(alpha > 0.5)
    if len(xs) == 0:
        return np.zeros((size, size), bool)
    crop = (alpha[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1] > 0.5).astype(np.uint8) * 255
    h, w = crop.shape
    s = (size - 4) / max(h, w)
    small = Image.fromarray(crop).resize((max(1, round(w * s)), max(1, round(h * s))), Image.Resampling.NEAREST)
    out = Image.new("L", (size, size), 0)
    out.paste(small, (2, size - 2 - small.size[1]))  # both outlines sit on the same bottom-left corner of their box
    return np.asarray(out) > 0


def outline_iou(mesh: trimesh.Trimesh, alpha: np.ndarray, size: int = 256) -> float:
    a, b = front_outline(mesh, size), picture_outline(alpha, size)
    union = (a | b).sum()
    return float((a & b).sum() / union) if union else 0.0


def turned(mesh: trimesh.Trimesh, deg: float) -> trimesh.Trimesh:
    """A copy of ``mesh`` turned by ``deg`` degrees about the vertical (+Y) axis."""
    out = mesh.copy()
    out.apply_transform(trimesh.transformations.rotation_matrix(np.radians(deg), [0.0, 1.0, 0.0]))
    return out


def best_turn(mesh: trimesh.Trimesh, alpha: np.ndarray, step: int = TURN_STEP) -> tuple[int, float, float]:
    """The turn about the vertical axis whose front outline best matches the picture: (degrees, its match, match unturned).

    Front and back outlines are mirror images, so a part that is the same on both sides can come out facing away; that is
    fine for the outline and for joining, and shows only in its colours."""
    probe = mesh
    if len(mesh.faces) > TURN_FACES:
        keep = np.zeros(len(mesh.faces), bool)
        keep[np.random.default_rng(0).choice(len(mesh.faces), TURN_FACES, replace=False)] = True
        probe = mesh.copy()
        probe.update_faces(keep)
    want = picture_outline(alpha)
    scores: dict[int, float] = {}
    for deg in range(0, 360, step):
        got = front_outline(turned(probe, deg))
        union = (got | want).sum()
        scores[deg] = float((got & want).sum() / union) if union else 0.0
    deg = max(scores, key=lambda k: scores[k])
    if scores[deg] < scores[0] + TURN_MIN_GAIN:
        deg = 0
    return deg, scores[deg], scores[0]


def check_part(
    name: str,
    mesh: trimesh.Trimesh,
    alpha: np.ndarray | None = None,
    *,
    ground_y: float | None = None,
    tries: int = 1,
    max_tries: int = 2,
) -> PartCheck:
    m = surface_measures(mesh)
    reasons: list[str] = []
    if m["triangles"] == 0:
        return PartCheck(name, "rebuild" if tries < max_tries else "weak", ["no surface at all"], "build again", m)
    if alpha is not None:
        deg, iou, iou0 = best_turn(mesh, alpha)
        m["turn_deg"] = deg
        m["outline_iou"] = round(iou if deg else outline_iou(mesh, alpha), 3)
        m["outline_iou_unturned"] = round(iou0, 3)
    if ground_y is not None:
        lo_y, hi_y = float(mesh.bounds[0][1]), float(mesh.bounds[1][1])
        tol = GROUND_TOL * max(hi_y - lo_y, 1e-9)
        m["below_ground"] = bool(lo_y < ground_y - tol)
        m["floating"] = bool(lo_y > ground_y + tol)
    if "outline_iou" in m and m["outline_iou"] < OUTLINE_REBUILD:
        reasons.append(f"outline matches the picture only {m['outline_iou']:.0%}")
        if tries < max_tries:
            return PartCheck(name, "rebuild", reasons, "build again with another seed and a finer grid", m)
        return PartCheck(name, "weak", reasons, "report it as weak: tried twice", m)
    fix = []
    if m["open_edges"]:
        reasons.append(f"{m['open_edges']} open edges")
        fix.append("close the shell")
    if m["loose_share"] > LOOSE_REPAIR:
        reasons.append(f"{m['loose_share']:.0%} of the surface is loose bits")
        fix.append("drop loose bits")
    if m.get("floating") or m.get("below_ground"):
        reasons.append("floats above the ground" if m.get("floating") else "sinks under the ground")
        fix.append("stand it on the ground")
    if m.get("turn_deg"):
        reasons.append(f"faces another way than in the picture (turn {m['turn_deg']} degrees)")
        fix.append(f"turn it {m['turn_deg']} degrees")
    if "outline_iou" in m and m["outline_iou"] < OUTLINE_REPAIR:
        reasons.append(f"outline matches the picture {m['outline_iou']:.0%}")
    if fix:
        return PartCheck(name, "repair", reasons, ", ".join(fix), m)
    return PartCheck(name, "keep", reasons, "", m)


def stand_on_ground(mesh: trimesh.Trimesh, ground_y: float) -> trimesh.Trimesh:
    """Move a part straight down (or up) so its lowest point touches the ground."""
    out = mesh.copy()
    out.apply_translation([0.0, ground_y - float(out.bounds[0][1]), 0.0])
    return out


def drop_loose_bits(mesh: trimesh.Trimesh, min_share_of_biggest: float = 0.05) -> trimesh.Trimesh:
    """Drop the pieces smaller than ``min_share_of_biggest`` of the biggest piece's surface."""
    parts = mesh.split(only_watertight=False)
    if len(parts) <= 1:
        return mesh
    biggest = max(p.area for p in parts)
    out = trimesh.util.concatenate([p for p in parts if p.area >= min_share_of_biggest * biggest])
    assert isinstance(out, trimesh.Trimesh)
    return out


def check_split(labels: np.ndarray, depth: np.ndarray, *, cut_out_given: bool = False) -> dict[str, Any]:
    """Things a picture's split left out, before anything is built.

    Upright things in front of the subject that no part holds (the mansion's gate and fence): pixels nearer than the subject
    whose depth does not grow going down the picture (a floor's does). Skipped when the picture came already cut out.

    Measured Dec 30: mansion 14.4% of the picture flagged (gate, fence, lamps), kitchen 16.0% (counters left out); living
    rooms, keke, motorbike, town 0.0-0.6% (floors only, not flagged).

    Not caught yet on the CPU, both need object names (a segmenter with words, on the GPU): one part holding two objects at
    different depths (the mansion's fountain part also holds the house's small side building; a depth rule flagged ordinary
    deep objects too), and two objects at the same depth that touch (the helicopter on the house).
    """
    from scipy import ndimage

    fg = labels > 0
    if cut_out_given or not fg.any():
        return {"left_out_upright_share": 0.0, "left_out_note": ""}
    ds = ndimage.gaussian_filter(depth, 1.5)
    vy = ndimage.sobel(ds, 0)  # rows grow downwards: a floor's depth value rises going down
    near = (~fg) & (depth > float(np.median(depth[fg])) + 0.05)
    upright = near & (np.abs(vy) < np.abs(vy).mean())
    upright = ndimage.binary_opening(upright, iterations=2)
    share = float(upright.mean())
    note = f"upright things in front of the subject are in no part ({share:.0%} of the picture)" if share > 0.02 else ""
    return {"left_out_upright_share": round(share, 3), "left_out_note": note}
