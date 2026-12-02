"""Automatic vehicle set-up: find the wheels in the geometry, group them into axles, and write the vehicle metadata that the rig,
collision, Unity export and the vehicle checks (V001-V010) all read.

Until now a vehicle had to be configured by hand (``configure_vehicle`` with a spec typed in): an AI-generated or imported car came
out "NEEDS_REVIEW, vehicle metadata missing". This module works the metadata out from the shape.

How a wheel is recognised (geometry first, names never required):

* a piece of geometry that is ROUND seen from the side (its outline in the Y-Z plane fills a circle, not a box),
* THINNER across (X) than its diameter, of a plausible size for the vehicle,
* TOUCHING THE GROUND, and standing out to the side of the centre line.

"A piece" is a whole part when the part is one tyre (typical of hand-made models), or a group of touching connected components
inside a bigger part when several wheels were modelled as one object (those are split out into their own parts, so each wheel can
spin on its own). Geometry that sits entirely inside a tyre's cylinder (rims, hubs, brake discs, bolts) rides with that wheel.

Frame: the Studio's canonical asset frame - metres, +Y up, +Z forward, +X = the vehicle's LEFT. Ground = the lowest point.

What is decided from the geometry: which pieces are tyres and wheel details, wheel centres, radii and widths, how wheels group into
axles, left/right, inner/outer on twin tyres, track widths. What is only ASSUMED, and always listed in the report so a person can
change it: the front is +Z; the front axle steers; the other axles are driven; the centre of mass; suspension travel.

What it cannot do: wheels FUSED into the body (one continuous surface, as single-image AI models usually produce) are not separable by
this method; the report says so instead of guessing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import trimesh

from aro_studio.core.errors import InvalidInputError
from aro_studio.scene.model import PartDef
from aro_studio.scene.store import Scene
from aro_studio.vehicles.assemble import configure_vehicle

# --- recognition thresholds (relative, so they hold from a 1.5 m kart to a 16 m bus) ------------------------------------------
ROUND_MIN, ROUND_MAX = 0.80, 1.08  # convex outline area in Y-Z / (pi r^2): a circle is ~1, a square 4/pi = 1.27
SIDE_SQUARENESS = 0.15  # |height - length| / diameter, seen from the side
WIDTH_TO_DIAMETER = (0.08, 1.0)  # a tyre is thinner across than it is tall
DIAMETER_TO_HEIGHT = (0.10, 0.92)  # wheel diameter relative to the vehicle's height
DIAMETER_TO_LENGTH_MAX = 0.45
GROUND_TOL = 0.04  # of the vehicle height: how close to the ground a tyre's lowest point must be
OUTBOARD_MIN = 0.30  # of the half width: a wheel's centre stands out from the centre line
MAX_COMPONENTS = 5000  # parts with more connected components than this are not searched piece by piece

NAME_HINTS = {
    "window": re.compile(r"glass|window|windshield|windscreen", re.I),
    "interior": re.compile(r"seat|steering|interior|inner|dash|cockpit", re.I),
    "headlight": re.compile(r"head.?light|head.?lamp", re.I),
    "taillight": re.compile(r"tail.?light|tail.?lamp|rear.?light", re.I),
    "mirror": re.compile(r"mirror", re.I),
}


@dataclass
class Piece:
    """A candidate: a whole part (``faces is None``) or a group of connected components inside a part."""

    part: str
    mesh: trimesh.Trimesh
    faces: np.ndarray | None = None
    lo: np.ndarray = field(init=False)
    hi: np.ndarray = field(init=False)

    def __post_init__(self) -> None:
        self.lo, self.hi = np.asarray(self.mesh.bounds[0], float), np.asarray(self.mesh.bounds[1], float)

    @property
    def center(self) -> np.ndarray:
        return (self.lo + self.hi) / 2

    @property
    def extents(self) -> np.ndarray:
        return self.hi - self.lo

    @property
    def label(self) -> str:
        return self.part if self.faces is None else f"{self.part}[{len(self.faces)} faces]"


@dataclass
class Tyre:
    piece: Piece
    details: list[Piece] = field(default_factory=list)

    @property
    def center(self) -> np.ndarray:
        return self.piece.center

    @property
    def radius(self) -> float:
        return float(self.piece.extents[1] / 2)

    @property
    def width(self) -> float:
        return float(self.piece.extents[0])


@dataclass
class Frame:
    ground: float
    height: float
    length: float
    half_width: float


def _sub(mesh: trimesh.Trimesh, faces: np.ndarray) -> trimesh.Trimesh:
    """The faces ``faces`` of ``mesh`` as one mesh, keeping UVs / colours (trimesh returns a list unless ``append``)."""
    out = mesh.submesh([faces], append=True, repair=False)
    assert isinstance(out, trimesh.Trimesh)
    return out


def _roundness(mesh: trimesh.Trimesh) -> float:
    """Area of the convex outline seen from the side (Y-Z), over the area of the circle of the same diameter."""
    from scipy.spatial import ConvexHull, QhullError

    yz = np.asarray(mesh.vertices)[:, 1:3]
    if len(yz) < 8:
        return 0.0
    ext = yz.max(0) - yz.min(0)
    r = float(max(ext)) / 2
    if r <= 0:
        return 0.0
    try:
        area = float(ConvexHull(yz).volume)  # in 2-D, "volume" is the area
    except QhullError:
        return 0.0
    return area / (np.pi * r * r)


def _box_reason(lo: np.ndarray, hi: np.ndarray, fr: Frame) -> str | None:
    """The checks that need only the bounding box (cheap: run on every piece before any geometry is touched)."""
    ex = hi - lo
    d = float(max(ex[1], ex[2]))
    if d <= 0:
        return "no extent"
    if abs(ex[1] - ex[2]) / d > SIDE_SQUARENESS:
        return f"not round from the side ({ex[1]:.2f} x {ex[2]:.2f} m)"
    if not WIDTH_TO_DIAMETER[0] <= ex[0] / d <= WIDTH_TO_DIAMETER[1]:
        return f"width/diameter {ex[0] / d:.2f} is not a tyre's"
    if not DIAMETER_TO_HEIGHT[0] <= d / fr.height <= DIAMETER_TO_HEIGHT[1] or d / fr.length > DIAMETER_TO_LENGTH_MAX:
        return f"diameter {d:.2f} m is implausible for this vehicle"
    if lo[1] - fr.ground > GROUND_TOL * fr.height:
        return f"does not reach the ground ({lo[1] - fr.ground:.2f} m above it)"
    if abs((lo[0] + hi[0]) / 2) < OUTBOARD_MIN * fr.half_width:
        return "too close to the centre line"
    return None


def _tyre_check(p: Piece, fr: Frame) -> str | None:
    """None if ``p`` looks like a tyre (or a whole wheel); otherwise the reason it does not."""
    why = _box_reason(p.lo, p.hi, fr)
    if why is not None:
        return why
    rnd = _roundness(p.mesh)
    if not ROUND_MIN <= rnd <= ROUND_MAX:
        return f"side outline is not a circle (fill {rnd:.2f})"
    return None


def _inside_wheel(p: Piece, t: Tyre) -> bool:
    """True when ``p`` lies within the tyre's cylinder (rims, hubs, discs, nuts): it should turn with the wheel."""
    c, r, w = t.center, t.radius, t.width
    if p.lo[0] < c[0] - 0.75 * w or p.hi[0] > c[0] + 0.75 * w:
        return False
    # the piece's own vertices, not its box: a round rim's box corners stick out of the tyre even when the rim is inside it
    yz = np.asarray(p.mesh.vertices)[:, 1:3]
    if len(yz) > 20_000:
        yz = yz[:: len(yz) // 20_000 + 1]
    d2 = (yz[:, 0] - c[1]) ** 2 + (yz[:, 1] - c[2]) ** 2
    return bool(d2.max() <= (1.06 * r) ** 2)


def _components(mesh: trimesh.Trimesh) -> tuple[list[np.ndarray], np.ndarray, np.ndarray]:
    """Face-index arrays of the connected pieces of ``mesh`` and their bounding boxes (lo, hi). Empty when it is one piece.

    Connectivity is judged on POSITIONS only: UV seams and hard-edge splits duplicate vertices, which would otherwise cut one surface
    into thousands of "pieces" (a UV-unwrapped AI mesh has one per texture island). Pieces are NOT merged by touching boxes: a car's
    body box usually contains its wheels.
    """
    welded = trimesh.Trimesh(np.asarray(mesh.vertices), np.asarray(mesh.faces), process=False)
    welded.merge_vertices(merge_tex=True, merge_norm=True)
    comps = trimesh.graph.connected_components(welded.face_adjacency, nodes=np.arange(len(welded.faces)), min_len=1)
    if len(comps) <= 1 or len(comps) > MAX_COMPONENTS:
        return [], np.empty((0, 3)), np.empty((0, 3))
    v, f = np.asarray(welded.vertices), np.asarray(welded.faces)
    lo = np.array([v[f[c].ravel()].min(0) for c in comps])
    hi = np.array([v[f[c].ravel()].max(0) for c in comps])
    return [np.asarray(c) for c in comps], lo, hi


def _frame(scene: Scene) -> Frame:
    meshes = [m for m in scene.meshes.values() if len(m.faces)]
    if not meshes:
        raise InvalidInputError("The scene has no geometry.")
    lo = np.min([m.bounds[0] for m in meshes], axis=0)
    hi = np.max([m.bounds[1] for m in meshes], axis=0)
    ext = hi - lo
    if ext[2] < ext[0]:
        raise InvalidInputError(
            "The vehicle is not in the Studio's frame: its length should run along Z (+Z forward).",
            recommended_action="Orient the model first (geometry step 'orient' with --forward), then configure the vehicle.",
        )
    return Frame(ground=float(lo[1]), height=float(ext[1]), length=float(ext[2]), half_width=float(max(-lo[0], hi[0])))


def detect_wheels(scene: Scene) -> tuple[list[Tyre], list[dict[str, str]]]:
    """The tyres (each with the pieces that turn with it) and, for the report, what was looked at and rejected and why."""
    fr = _frame(scene)
    rejected: list[dict[str, str]] = []
    tyres: list[Tyre] = []
    whole_others: list[Piece] = []
    split_others: dict[str, tuple[list[np.ndarray], np.ndarray, np.ndarray]] = {}  # part -> its non-tyre pieces (boxes)
    for name, mesh in scene.meshes.items():
        if not len(mesh.faces):
            continue
        whole = Piece(name, mesh)
        why = _tyre_check(whole, fr)
        if why is None:
            tyres.append(Tyre(whole))
            continue
        comps, lo, hi = _components(mesh)
        found: list[int] = []
        for i, c in enumerate(comps):
            if _box_reason(lo[i], hi[i], fr) is None:
                p = Piece(name, _sub(mesh, c), faces=c)
                if _tyre_check(p, fr) is None:
                    tyres.append(Tyre(p))
                    found.append(i)
        if found:
            keep = [i for i in range(len(comps)) if i not in found]
            split_others[name] = ([comps[i] for i in keep], lo[keep], hi[keep])
        else:
            whole_others.append(whole)
            if len(rejected) < 40 and whole.extents[1] < 0.95 * fr.height:
                rejected.append({"piece": whole.label, "reason": why})
    # a "tyre" inside another tyre's cylinder is a rim or a hub, not a second wheel
    tyres.sort(key=lambda t: -t.radius)
    kept: list[Tyre] = []
    for t in tyres:
        host = next((k for k in kept if _inside_wheel(t.piece, k)), None)
        if host is None:
            kept.append(t)
        else:
            host.details.append(t.piece)
    attached: set[str] = set()
    for p in whole_others:
        host = next((k for k in kept if _inside_wheel(p, k)), None)
        if host is not None:
            host.details.append(p)
            attached.add(p.label)
    # pieces of a part that also held tyres: everything inside a wheel goes with that wheel, as ONE extra part per wheel
    for name, (comps, lo, hi) in split_others.items():
        mesh = scene.meshes[name]
        for k in kept:
            c, r, w = k.center, k.radius, k.width
            near = np.flatnonzero(
                (lo[:, 0] >= c[0] - 0.75 * w)
                & (hi[:, 0] <= c[0] + 0.75 * w)
                & (lo[:, 1] >= c[1] - 1.06 * r)
                & (hi[:, 1] <= c[1] + 1.06 * r)
                & (lo[:, 2] >= c[2] - 1.06 * r)
                & (hi[:, 2] <= c[2] + 1.06 * r)
            )
            inside = [comps[i] for i in near if _inside_wheel(Piece(name, _sub(mesh, comps[i]), faces=comps[i]), k)]
            if inside:
                faces = np.concatenate(inside)
                k.details.append(Piece(name, _sub(mesh, faces), faces=faces))
    return kept, [r for r in rejected if r["piece"] not in attached]


def _axles(tyres: list[Tyre]) -> list[list[Tyre]]:
    """Tyres grouped by their position along the vehicle, front (+Z) first."""
    r = float(np.median([t.radius for t in tyres]))
    tol = max(0.35 * r, 0.08)
    groups: list[list[Tyre]] = []
    for t in sorted(tyres, key=lambda t: -t.center[2]):
        if groups and abs(np.mean([g.center[2] for g in groups[-1]]) - t.center[2]) <= tol:
            groups[-1].append(t)
        else:
            groups.append([t])
    return groups


def plan_vehicle(scene: Scene, *, drive: str = "rear") -> dict[str, Any]:
    """Work out the vehicle spec, the part roles and the part splits, WITHOUT changing the scene."""
    tyres, rejected = detect_wheels(scene)
    if not tyres:
        raise InvalidInputError(
            "No wheels were found in the geometry.",
            recommended_action=(
                "Automatic set-up needs each wheel as separate geometry (its own part, or a separate piece inside a part). "
                "Wheels fused into the body - usual for single-image AI models - cannot be separated this way: configure the "
                "vehicle by hand, or split the wheels off in a 3D tool first."
            ),
        )
    fr = _frame(scene)
    axle_groups = _axles(tyres)
    n = len(axle_groups)
    axle_names = ["Axle_Front"] + (["Axle_Rear"] if n == 2 else [f"Axle_Rear{i}" for i in range(1, n)])
    assumptions = [
        "the front of the vehicle is +Z (if the wheels are mirrored front to back, re-orient with --forward and run again)",
        "the front axle steers" + ("" if n > 1 else " (only one axle was found)"),
    ]
    if drive == "all":
        assumptions.append("every axle is driven (all-wheel drive)")
    elif drive == "front":
        assumptions.append("the front axle is driven")
    else:
        assumptions.append("the axles behind the front axle are driven")

    axles: list[dict[str, Any]] = []
    wheels: list[dict[str, Any]] = []
    susp: list[dict[str, Any]] = []
    component_map: dict[str, str] = {}
    splits: dict[str, list[dict[str, Any]]] = {}
    used_names = {p.name for p in scene.manifest.parts}
    for ai, (aname, group) in enumerate(zip(axle_names, axle_groups, strict=True)):
        steer = ai == 0 and n > 1
        driven = drive == "all" or (drive == "front" and ai == 0) or (drive == "rear" and (ai > 0 or n == 1))
        key = aname.replace("Axle_", "").replace("Front", "F").replace("Rear", "R")
        sides: dict[str, list[Tyre]] = {"left": [], "right": []}
        for t in group:
            sides["left" if t.center[0] > 0 else "right"].append(t)
        for side, ts in sides.items():
            ts.sort(key=lambda t: abs(t.center[0]))
            for i, t in enumerate(ts):
                tag = "" if len(ts) == 1 else ("I" if i == 0 else "O" if i == len(ts) - 1 else f"M{i}")
                wname = f"Wheel_{key}_{side[0].upper()}{tag}"
                tire_part = _claim(t.piece, f"Tire_{key}_{side[0].upper()}{tag}", used_names, splits)
                detail_parts = [
                    _claim(d, f"Wheel_Detail_{key}_{side[0].upper()}{tag}_{j}", used_names, splits)
                    for j, d in enumerate(sorted(t.details, key=lambda d: -float(np.prod(d.extents))))
                ]
                component_map[tire_part] = "tire"
                rim = detail_parts[0] if detail_parts else None
                for j, dp in enumerate(detail_parts):
                    component_map[dp] = "wheel" if j == 0 else "wheel_detail"
                c = t.center
                wheels.append(
                    {
                        "name": wname,
                        "axle": aname,
                        "side": side,
                        "position": [round(float(c[0]), 4), round(float(c[1]), 4), round(float(c[2]), 4)],
                        "radius": round(t.radius, 4),
                        "width": round(t.width, 4),
                        "steering": steer,
                        "driven": driven,
                        "part": rim or tire_part,
                        "tire_part": tire_part,
                        "detail_parts": detail_parts[1:],
                    }
                )
            if ts:
                outer = max(ts, key=lambda t: abs(t.center[0]))
                susp.append(
                    {
                        "name": f"Susp_{key}_{side[0].upper()}",
                        "axle": aname,
                        "side": side,
                        "position": [
                            round(float(outer.center[0]) * 0.8, 4),
                            round(float(outer.center[1] + 0.5 * outer.radius), 4),
                            round(float(outer.center[2]), 4),
                        ],
                        "travel": round(0.25 * outer.radius, 3),
                    }
                )
        lefts = [w for w in wheels if w["axle"] == aname and w["side"] == "left"]
        rights = [w for w in wheels if w["axle"] == aname and w["side"] == "right"]
        track = (
            float(np.mean([w["position"][0] for w in lefts]) - np.mean([w["position"][0] for w in rights]))
            if lefts and rights
            else 2 * abs(float(np.mean([w["position"][0] for w in lefts or rights])))
        )
        axles.append(
            {
                "name": aname,
                "position": [
                    0.0,
                    round(float(np.mean([t.center[1] for t in group])), 4),
                    round(float(np.mean([t.center[2] for t in group])), 4),
                ],
                "track_width": round(max(track, 1e-3), 4),
                "steering": steer,
                "driven": driven,
                "suspension_travel": round(0.25 * float(np.median([t.radius for t in group])), 3),
            }
        )

    zs = [a["position"][2] for a in axles]
    com = [0.0, round(fr.ground + 0.38 * fr.height, 4), round((max(zs) + min(zs)) / 2, 4)]
    assumptions.append(f"centre of mass at {com} m (38% of the height, midway between the outer axles)")
    assumptions.append("suspension travel = a quarter of the wheel radius")
    positions = len({(w["axle"], w["side"]) for w in wheels})
    driven_positions = len({(w["axle"], w["side"]) for w in wheels if w["driven"]})
    for p in scene.manifest.parts:
        if p.name in component_map or p.component not in ("other", "body"):
            continue
        for role, rx in NAME_HINTS.items():
            if rx.search(p.name):
                component_map[p.name] = role
                break
    spec = {
        "identity": {
            "manufacturer": "unknown",
            "brand": "unknown",
            "model": scene.manifest.name or "vehicle",
            "category": scene.manifest.category,
            "drive_configuration": f"{positions}x{driven_positions}",
        },
        "axles": axles,
        "wheels": wheels,
        "suspension_points": susp,
        "center_of_mass": com,
    }
    return {
        "spec": spec,
        "component_map": component_map,
        "splits": splits,
        "assumptions": assumptions,
        "rejected": rejected[:12],
    }


def _claim(p: Piece, wanted: str, used: set[str], splits: dict[str, list[dict[str, Any]]]) -> str:
    """The part name the wheel will reference: the existing part when the piece IS a whole part, else a new part split out of it."""
    if p.faces is None:
        return p.part
    name, i = wanted, 1
    while name in used:
        i += 1
        name = f"{wanted}_{i}"
    used.add(name)
    splits.setdefault(p.part, []).append({"name": name, "faces": p.faces})
    return name


def _apply_splits(scene: Scene, splits: dict[str, list[dict[str, Any]]]) -> dict[str, list[str]]:
    """Move the split-out faces into their own parts (same material); what remains keeps the original part's name."""
    man = scene.manifest
    done: dict[str, list[str]] = {}
    for src, outs in splits.items():
        mesh = scene.meshes[src]
        part = man.part(src)
        assert part is not None
        taken = np.zeros(len(mesh.faces), bool)
        for o in outs:
            taken[o["faces"]] = True
            sub = _sub(mesh, o["faces"])
            scene.meshes[o["name"]] = sub
            man.parts.append(PartDef(name=o["name"], component="tire", material=part.material, mesh_file=""))
        rest = np.flatnonzero(~taken)
        if len(rest):
            scene.meshes[src] = _sub(mesh, rest)
        else:
            del scene.meshes[src]
            man.parts = [p for p in man.parts if p.name != src]
        done[src] = [o["name"] for o in outs]
    if splits and (
        man.lods or scene.lod_meshes
    ):  # the detail levels no longer match the parts: they are rebuilt by the LOD step
        man.lods, scene.lod_meshes = [], {}
    scene.refresh_counts()
    return done


def auto_configure_vehicle(scene: Scene, *, drive: str = "rear") -> dict[str, Any]:
    """Detect the wheels and axles and configure the vehicle IN PLACE. Returns a report of what was found and what was assumed."""
    if drive not in ("rear", "front", "all"):
        raise InvalidInputError("drive must be 'rear', 'front' or 'all'.")
    plan = plan_vehicle(scene, drive=drive)
    split_done = _apply_splits(scene, plan["splits"])
    rep = configure_vehicle(scene, plan["spec"], plan["component_map"])
    spec = plan["spec"]
    return {
        **rep,
        "mode": "automatic",
        "drive_configuration": spec["identity"]["drive_configuration"],
        "axles_found": [
            {k: a[k] for k in ("name", "position", "track_width", "steering", "driven")} for a in spec["axles"]
        ],
        "wheels_found": [
            {
                k: w[k]
                for k in ("name", "axle", "side", "position", "radius", "width", "tire_part", "part", "detail_parts")
            }
            for w in spec["wheels"]
        ],
        "parts_split": split_done,
        "roles_assigned": plan["component_map"],
        "assumptions": plan["assumptions"],
        "not_wheels": plan["rejected"],
    }
