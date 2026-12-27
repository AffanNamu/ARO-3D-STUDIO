"""ARO KEKE - an original, procedurally authored auto rickshaw ("keke") that a user's photo can size and colour.

The layout follows the common three-wheeler taxi seen on Nigerian roads: one steered front wheel on a fork, a tear-drop front cowl
with the headlamps, a driver's saddle behind the windscreen, a passenger bench under a canvas canopy and two driven rear wheels.
The default proportions come from a published spec sheet of that class of vehicle (overall 2.647 x 1.329 x 1.740 m, wheelbase
1.990 m, rear track 1.150 m, 4.00-8 tyres; TVS King Deluxe, tvsmotor.com, read 2026-12-20). The design itself is original: no
manufacturer's logos, badges, trademarks or distinctive styling are reproduced.

IMPORTANT: like the TITAN 480 this is a hand-parameterised geometric model (lofts, extrusions, revolves). It is NOT an AI
reconstruction and is never labelled as one (provenance.source = "procedural_reference"). A photo only sets its colours
(:func:`colours_from_photo`) and the person can set its size; the shape is the template's.

Conventions: metres, +Y up, +Z forward, +X = vehicle LEFT, origin on the ground at the centre of the wheelbase on the centreline.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np
import trimesh
from PIL import Image
from shapely.geometry import LineString, Point, Polygon

from aro_studio.core.tm import as_mesh
from aro_studio.materials.library import REFERENCE_MATERIALS, make_material
from aro_studio.scene.model import (
    AxleDef,
    LightDef,
    MaterialCategory,
    PartDef,
    PivotDef,
    Provenance,
    SceneManifest,
    SuspensionPoint,
    VehicleIdentity,
    VehicleSpec,
    WheelDef,
)
from aro_studio.scene.store import Scene
from aro_studio.vehicles import primitives as P
from aro_studio.vehicles.components import ComponentRole as R

RGB = tuple[float, float, float]

# spec-sheet proportions of the class (see the module docstring); every other dimension is derived from these
SPEC_LENGTH, SPEC_WIDTH, SPEC_HEIGHT = 2.647, 1.329, 1.740
SPEC_WHEELBASE, SPEC_TRACK = 1.990, 1.150
TIRE_R, TIRE_W, RIM_R = 0.203, 0.10, 0.11  # 4.00-8: an 8" rim and a 4" section of about the same height


@dataclass
class KekeColours:
    """Flat colours of the paint scheme (0-1 sRGB). The defaults are the yellow commercial scheme common in Nigerian cities."""

    body: RGB = (0.86, 0.64, 0.05)
    canopy: RGB = (0.20, 0.20, 0.19)
    seat: RGB = (0.36, 0.19, 0.12)
    trim: RGB = (0.05, 0.05, 0.05)
    stripe: RGB = (0.30, 0.31, 0.33)
    accent: RGB = (0.78, 0.10, 0.10)
    header: RGB = (0.02, 0.50, 0.22)


@dataclass
class KekeParams:
    length: float = SPEC_LENGTH
    width: float = SPEC_WIDTH
    height: float = SPEC_HEIGHT
    colours: KekeColours = field(default_factory=KekeColours)


# ------------------------------------------------------------------------------------------------- shape helpers
def _ring(
    y0: float, y1: float, hw_bottom: float, hw_top: float, z: float, n: int = 24, sharp: float = 5.0
) -> np.ndarray:
    """A rounded-trapezoid cross-section at ``z`` (points in order, closed implicitly): bottom ``y0``, top ``y1``, half-widths
    ``hw_bottom``/``hw_top``. ``sharp`` is the superellipse exponent: 2 = ellipse, larger = boxier with rounded corners."""
    t = np.linspace(0, 2 * np.pi, n, endpoint=False)
    c, s = np.cos(t), np.sin(t)
    ex = np.sign(c) * np.abs(c) ** (2 / sharp)
    ey = np.sign(s) * np.abs(s) ** (2 / sharp)
    yc, hh = (y0 + y1) / 2, (y1 - y0) / 2
    y = yc + hh * ey
    frac = (y - y0) / max(y1 - y0, 1e-9)
    hw = hw_bottom + (hw_top - hw_bottom) * frac
    return np.stack([hw * ex, y, np.full(n, z)], axis=1)


def loft(stations: list[tuple[float, float, float, float, float]], n: int = 24, sharp: float = 5.0) -> trimesh.Trimesh:
    """Closed solid through rounded cross-sections. ``stations`` = [(z, y_bottom, y_top, half_width_bottom, half_width_top)]."""
    rings = [_ring(y0, y1, hb, ht, z, n, sharp) for z, y0, y1, hb, ht in stations]
    verts = np.concatenate(rings)
    faces = []
    for i in range(len(rings) - 1):
        a, b = i * n, (i + 1) * n
        for k in range(n):
            k2 = (k + 1) % n
            faces += [[a + k, b + k, b + k2], [a + k, b + k2, a + k2]]
    # caps: a centre vertex fans each end
    for ring_index in (0, len(rings) - 1):
        centre = len(verts)
        verts = np.vstack([verts, rings[ring_index].mean(axis=0)])
        base = ring_index * n
        for k in range(n):
            k2 = (k + 1) % n
            faces.append([centre, base + k2, base + k] if ring_index == 0 else [centre, base + k, base + k2])
    m = trimesh.Trimesh(verts, np.asarray(faces), process=True)
    trimesh.repair.fix_normals(m)
    return m


def _extrude_shape_zy(shape: Polygon, x0: float, x1: float) -> trimesh.Trimesh:
    """Extrude a side-view (z, y) shapely shape across X from ``x0`` to ``x1``."""
    m = trimesh.creation.extrude_polygon(shape, height=x1 - x0)
    perm = np.array([[0, 0, 1, 0], [0, 1, 0, 0], [1, 0, 0, 0], [0, 0, 0, 1]], dtype=float)
    m.apply_transform(perm)
    if m.volume < 0:
        m.invert()
    m.apply_translation([x0, 0, 0])
    return m


def sheet_zy(
    points: list[tuple[float, float]], thickness: float, width: float, center_x: float = 0.0
) -> trimesh.Trimesh:
    """A bent sheet (canvas, roof skin): a side-view polyline thickened to ``thickness`` and pulled across ``width``."""
    shape = LineString(points).buffer(thickness / 2, cap_style=2, join_style=2)
    return _extrude_shape_zy(shape, center_x - width / 2, center_x + width / 2)


def arc_band(
    z: float, y: float, r_in: float, r_out: float, a0: float, a1: float, x0: float, x1: float
) -> trimesh.Trimesh:
    """Mudguard / arch: an annulus sector in side view (angles in degrees, 0 = forward, 90 = up) extruded from ``x0`` to ``x1``."""
    angles = np.radians(np.linspace(a0, a1, 24))
    outer = [(z + r_out * np.cos(a), y + r_out * np.sin(a)) for a in angles]
    inner = [(z + r_in * np.cos(a), y + r_in * np.sin(a)) for a in angles[::-1]]
    return _extrude_shape_zy(Polygon(outer + inner), x0, x1)


def extrude_xy(points_xy: list[tuple[float, float]], z0: float, z1: float) -> trimesh.Trimesh:
    """A front-view (x, y) outline extruded along Z from ``z0`` to ``z1`` (fascia plates, badges)."""
    m = trimesh.creation.extrude_polygon(Polygon(points_xy).buffer(0), height=z1 - z0)
    m.apply_translation([0, 0, z0])
    return m


def _fine(mesh: trimesh.Trimesh, max_edge: float = 0.06) -> trimesh.Trimesh:
    """Split long triangles so a large flat panel sorts and shades well next to curved parts."""
    v, f = trimesh.remesh.subdivide_to_size(mesh.vertices, mesh.faces, max_edge=max_edge)
    return trimesh.Trimesh(v, f, process=True)


def _tyre(center) -> trimesh.Trimesh:
    h = TIRE_W / 2
    prof = [
        (RIM_R - 0.005, -h + 0.008),
        (TIRE_R - 0.045, -h),
        (TIRE_R - 0.012, -h + 0.012),
        (TIRE_R, -h + 0.03),
        (TIRE_R, h - 0.03),
        (TIRE_R - 0.012, h - 0.012),
        (TIRE_R - 0.045, h),
        (RIM_R - 0.005, h - 0.008),
    ]
    return P.revolve_x(prof, center, sections=40)


def _rim(center, outward: float) -> trimesh.Trimesh:
    """Pressed-steel wheel: a shallow dish facing ``outward`` (+1/-1 along X)."""
    h = TIRE_W / 2 - 0.006
    prof = [(0.035, -h), (RIM_R, -h), (RIM_R, h), (0.07, h), (0.07, h - 0.02 * outward), (0.035, h - 0.03)]
    return P.revolve_x(prof, center, sections=32)


# ------------------------------------------------------------------------------------------------- colours from a photo
def colours_from_photo(rgba: Image.Image, base: KekeColours | None = None) -> KekeColours:
    """Set the paint scheme from a cut-out photo of a keke (transparent background).

    body = the most common saturated colour of the cut-out; canopy = the most common dark colour in its top fifth. Seats and
    small trim keep the template's colours (a photo shows them too small or too shaded to sample reliably)."""
    base = replace(base or KekeColours())
    im = rgba.convert("RGBA")
    im.thumbnail((256, 256))
    a = np.asarray(im).astype(np.float64) / 255.0
    mask = a[..., 3] > 0.5
    if mask.sum() < 50:
        return base
    rgb = a[..., :3]
    mx, mn = rgb.max(-1), rgb.min(-1)
    sat = (mx - mn) / np.maximum(mx, 1e-6)
    ys = np.where(mask.any(1))[0]

    def mode_colour(sel: np.ndarray) -> RGB | None:
        px = rgb[sel]
        if len(px) < 20:
            return None
        q = np.clip((px * 15.999).astype(int), 0, 15)  # 16 levels per channel
        keys = q[:, 0] * 256 + q[:, 1] * 16 + q[:, 2]
        top = int(np.argmax(np.bincount(keys)))
        return tuple(float(v) for v in np.median(px[keys == top], axis=0))  # type: ignore[return-value]

    body = mode_colour(mask & (sat > 0.45) & (mx > 0.35))
    top_band = np.zeros_like(mask)
    top_band[ys[0] : ys[0] + max(1, (ys[-1] - ys[0]) // 5)] = True
    canopy = mode_colour(mask & top_band & (mx < 0.40) & (sat < 0.35))  # canvas is a dull grey or black
    if body:
        base.body = body
    if canopy:
        base.canopy = canopy
    return base


# ------------------------------------------------------------------------------------------------- the model
def build_keke(name: str = "ARO KEKE", params: KekeParams | None = None) -> Scene:
    p = params or KekeParams()
    col = p.colours
    parts: list[tuple[str, R, str, trimesh.Trimesh]] = []

    def add(pname: str, role: R, material: str, mesh: trimesh.Trimesh) -> None:
        parts.append((pname, role, material, mesh))

    # everything is authored at the spec size and scaled at the end (lengths, widths and heights independently)
    zn, zt = SPEC_LENGTH / 2, -SPEC_LENGTH / 2  # nose, tail
    z_front = SPEC_WHEELBASE / 2 + 0.005  # front wheel centre
    z_rear = -SPEC_WHEELBASE / 2 + 0.005
    x_rear = SPEC_TRACK / 2
    half_w = SPEC_WIDTH / 2
    roof_top = SPEC_HEIGHT
    roof_base = roof_top - 0.09
    floor_y = 0.33
    tub_top = 0.98

    # --- front cowl: the tear-drop nose panel, narrow at the fork and broad at the headlamps -----------------------------
    cowl = [
        (zn, 0.48, 1.00, 0.18, 0.46),
        (zn - 0.03, 0.42, 1.05, 0.22, 0.48),
        (zn - 0.08, 0.38, 1.09, 0.26, 0.50),
        (zn - 0.16, 0.36, 1.12, 0.30, 0.51),
        (zn - 0.30, 0.34, 1.15, 0.33, 0.51),
        (zn - 0.45, 0.34, 1.16, 0.35, 0.51),
        (zn - 0.62, 0.34, 1.16, 0.36, 0.50),
    ]
    add("Body_Front_Cowl", R.BODY, "keke_paint", _fine(loft(cowl, n=48, sharp=4.0), 0.04))
    # black front mask around the headlamps, with a small grille in the middle
    # black front mask: the nose outline inset a little, from just under the headlamps to the fork
    nose = Polygon(_ring(*cowl[0][1:], 0.0, n=48, sharp=4.0)[:, :2]).buffer(-0.025)
    mask = nose.intersection(Polygon([(-1, 0.50), (1, 0.50), (1, 0.93), (-1, 0.93)]))
    add("Front_Mask", R.GRILLE, "keke_black", _fine(extrude_xy(list(mask.exterior.coords), zn - 0.02, zn + 0.015)))
    add(
        "Grille",
        R.GRILLE,
        "keke_black",
        P.merge([P.box([0, 0.62 + 0.022 * i, zn + 0.02], [0.18, 0.008, 0.012]) for i in range(4)]),
    )
    for sx, s in ((1, "L"), (-1, "R")):
        add(f"Headlight_{s}", R.HEADLIGHT, "headlight", P.cylinder_z([sx * 0.255, 0.835, zn + 0.025], 0.075, 0.03, 28))
        add(f"Headlight_Bezel_{s}", R.HEADLIGHT, "chrome", P.torus_z([sx * 0.255, 0.835, zn + 0.04], 0.075, 0.010))
        add(f"Indicator_{s}", R.HEADLIGHT, "indicator", P.box([sx * 0.47, 1.00, zn - 0.04], [0.05, 0.04, 0.06]))
    add("Plate_Front", R.ATTACHMENT, "plate", P.box([0, 1.005, zn - 0.01], [0.30, 0.13, 0.012]))
    # dash shelf on top of the cowl, behind the windscreen
    add("Dash", R.INTERIOR, "keke_black", P.box([0, 1.17, zn - 0.47], [0.98, 0.03, 0.34]))

    # --- front wheel, fork and mudguard ---------------------------------------------------------------------------------
    add(
        "Mudguard_Front",
        R.BODY,
        "keke_paint",
        arc_band(z_front, TIRE_R, TIRE_R + 0.03, TIRE_R + 0.06, 5, 150, -0.085, 0.085),
    )
    for sx in (1, -1):
        add(
            "Fork_L" if sx > 0 else "Fork_R",
            R.CHASSIS,
            "chrome",
            P.tube_between([sx * 0.075, TIRE_R, z_front], [sx * 0.075, 0.55, z_front - 0.07], 0.018),
        )
    add(
        "Fork_Shock",
        R.CHASSIS,
        "keke_black",
        P.tube_between([0.075, 0.30, z_front - 0.02], [0.075, 0.50, z_front - 0.06], 0.026),
    )

    # --- windscreen, pillars and the hard front roof --------------------------------------------------------------------
    zw_bottom, zw_top = zn - 0.30, zn - 0.40
    glass_y0, glass_y1 = 1.17, roof_base - 0.12
    add(
        "Windscreen",
        R.WINDOW,
        "glass",
        P.extrude_profile_zy(
            [(zw_bottom, glass_y0), (zw_top, glass_y1), (zw_top - 0.012, glass_y1), (zw_bottom - 0.012, glass_y0)], 0.96
        ),
    )
    for sx, s in ((1, "L"), (-1, "R")):
        add(
            f"A_Pillar_{s}",
            R.BODY,
            "keke_paint",
            P.extrude_profile_zy(
                [
                    (zw_bottom + 0.02, 1.15),
                    (zw_top + 0.02, roof_base),
                    (zw_top - 0.06, roof_base),
                    (zw_bottom - 0.06, 1.15),
                ],
                0.06,
                center_x=sx * 0.51,
            ),
        )
    header_y = roof_base - 0.06
    add("Header_Panel", R.BODY, "keke_paint", P.box([0, header_y, zw_top + 0.005], [1.08, 0.13, 0.05]))
    add("Header_Board", R.ATTACHMENT, "header", P.box([0, header_y, zw_top + 0.033], [0.92, 0.085, 0.008]))
    add("Header_Board_Label", R.ATTACHMENT, "plate", P.box([0, header_y, zw_top + 0.038], [0.62, 0.065, 0.006]))
    front_roof = [
        (zw_top + 0.02, roof_base - 0.02, roof_top - 0.005, half_w - 0.07, half_w - 0.10),
        (zw_top - 0.10, roof_base - 0.02, roof_top, half_w - 0.03, half_w - 0.06),
        (zw_top - 0.50, roof_base - 0.02, roof_top, half_w - 0.02, half_w - 0.05),
    ]
    add("Roof_Front", R.BODY, "keke_paint", loft(front_roof, n=24, sharp=6.0))
    add(
        "Wiper",
        R.WIPER,
        "keke_black",
        P.tube_between([0.10, glass_y0 + 0.03, zw_bottom + 0.005], [-0.18, glass_y0 + 0.36, zw_bottom - 0.03], 0.008),
    )
    add(
        "Mirror_Stalk_L",
        R.MIRROR,
        "keke_black",
        P.tube_between([0.53, 1.30, zw_bottom - 0.02], [0.66, 1.42, zw_bottom - 0.02], 0.010),
    )
    add("Mirror_L", R.MIRROR, "keke_black", P.box([0.69, 1.44, zw_bottom - 0.02], [0.05, 0.14, 0.10]))

    # --- canvas canopy over the cabin: a thin bent sheet that drops down at the back -----------------------------------
    z_canopy_front = zw_top - 0.46
    canopy_line = [
        (z_canopy_front, roof_top - 0.03),
        (zt + 0.34, roof_top - 0.03),
        (zt + 0.13, roof_top - 0.10),
        (zt + 0.04, roof_top - 0.30),
        (zt + 0.015, tub_top + 0.02),
    ]
    add("Canopy", R.BODY, "canvas", sheet_zy(canopy_line, 0.03, 2 * half_w + 0.01))
    for sx, s in ((1, "L"), (-1, "R")):
        flap = Polygon(
            [
                (zt + 0.03, tub_top + 0.02),
                (zt + 0.03, roof_top - 0.05),
                (zt + 0.62, roof_top - 0.05),
                (zt + 0.62, 1.30),
                (zt + 0.40, 1.22),
                (zt + 0.20, tub_top + 0.02),
            ]
        )
        add(f"Canopy_Side_{s}", R.BODY, "canvas", _extrude_shape_zy(flap, sx * half_w - 0.012, sx * half_w + 0.012))
    add("Rear_Window", R.WINDOW, "glass", P.box([0, roof_top - 0.33, zt + 0.02], [0.62, 0.18, 0.02]))

    # --- rear tub with wheel arches -------------------------------------------------------------------------------------
    z_tub_front = 0.02
    tub = Polygon(
        [
            (zt + 0.02, 0.36),
            (zt + 0.02, tub_top - 0.05),
            (zt + 0.08, tub_top),
            (z_tub_front, tub_top),
            (z_tub_front, floor_y),
            (zt + 0.25, floor_y - 0.02),
        ]
    )
    inner = 0.47
    add("Body_Rear_Tub", R.BODY, "keke_paint", _extrude_shape_zy(tub, -inner, inner))
    arch = Point(z_rear, TIRE_R).buffer(TIRE_R + 0.06, 32)
    side = tub.union(
        Polygon(
            [
                (z_tub_front, floor_y),
                (z_tub_front, tub_top),
                (z_tub_front + 0.08, tub_top),
                (z_tub_front + 0.08, floor_y),
            ]
        )
    ).difference(arch)
    for sx, s in ((1, "L"), (-1, "R")):
        x0, x1 = (inner, half_w) if sx > 0 else (-half_w, -inner)
        add(f"Body_Side_{s}", R.BODY, "keke_paint", _extrude_shape_zy(side, x0, x1))
        add(
            f"Fender_Lip_{s}",
            R.BODY,
            "keke_black",
            arc_band(
                z_rear,
                TIRE_R,
                TIRE_R + 0.06,
                TIRE_R + 0.085,
                0,
                180,
                x1 - 0.03 if sx > 0 else x0,
                x1 if sx > 0 else x0 + 0.03,
            ),
        )
        # side graphics: a grey swoosh and a red flash, original shapes
        xs = sx * (half_w + 0.003)
        sw = Polygon([(zt + 0.30, 0.62), (zt + 0.95, 0.86), (zt + 1.05, 0.86), (zt + 0.40, 0.62)])
        add(f"Stripe_{s}", R.BODY, "stripe", _extrude_shape_zy(sw, xs - 0.004, xs + 0.004))
        red = Polygon([(zt + 0.62, 0.78), (zt + 0.88, 0.88), (zt + 0.93, 0.88), (zt + 0.67, 0.78)])
        add(f"Flash_{s}", R.BODY, "accent", _extrude_shape_zy(red, xs - 0.005, xs + 0.005))
        add(
            f"Taillight_{s}",
            R.TAILLIGHT,
            "taillight",
            P.box([sx * (half_w - 0.10), 0.80, zt + 0.015], [0.09, 0.12, 0.03]),
        )
    add("Plate_Rear", R.ATTACHMENT, "plate", P.box([0, 0.55, zt + 0.015], [0.30, 0.13, 0.012]))

    # --- floor, seats, pillars ------------------------------------------------------------------------------------------
    add(
        "Floor_Plate",
        R.BODY,
        "chequer",
        P.box([0, floor_y + 0.01, (z_tub_front + zn - 0.62) / 2], [2 * half_w - 0.10, 0.02, zn - 0.62 - z_tub_front]),
    )
    add("Step_L", R.BODY, "chequer", P.box([half_w - 0.06, floor_y - 0.02, z_tub_front + 0.20], [0.12, 0.02, 0.36]))
    z_driver = zn - 0.98
    add("Seat_Driver_Base", R.BODY, "keke_paint", P.box([0, 0.55, z_driver], [0.36, 0.42, 0.34]))
    add("Seat_Driver", R.INTERIOR, "seat", P.box([0, 0.81, z_driver], [0.44, 0.11, 0.42]))
    add("Seat_Driver_Back", R.INTERIOR, "seat", P.box([0, 1.07, z_driver - 0.27], [0.82, 0.30, 0.08]))
    add("Bench", R.INTERIOR, "seat", P.box([0, tub_top + 0.06, zt + 0.62], [2 * inner + 0.16, 0.12, 0.50]))
    add("Bench_Back", R.INTERIOR, "seat", P.box([0, tub_top + 0.32, zt + 0.32], [2 * inner + 0.16, 0.42, 0.10]))
    for sx, s in ((1, "L"), (-1, "R")):
        add(
            f"Pillar_Mid_{s}",
            R.BODY,
            "keke_paint",
            P.tube_between(
                [sx * (half_w - 0.03), tub_top, z_tub_front + 0.04],
                [sx * (half_w - 0.03), roof_top - 0.03, z_tub_front + 0.04],
                0.022,
            ),
        )
    add(
        "Grab_Rail",
        R.INTERIOR,
        "chrome",
        P.tube_between([-(half_w - 0.04), 1.40, z_driver - 0.33], [half_w - 0.04, 1.40, z_driver - 0.33], 0.013),
    )
    add("Handlebar", R.INTERIOR, "chrome", P.tube_between([-0.30, 1.22, zn - 0.70], [0.30, 1.22, zn - 0.70], 0.014))
    for sx, s in ((1, "L"), (-1, "R")):
        add(f"Grip_{s}", R.INTERIOR, "keke_black", P.cylinder_x([sx * 0.34, 1.22, zn - 0.70], 0.02, 0.09, 12))

    # --- underside: frame, engine, rear axle housing, exhaust ------------------------------------------------------------
    add(
        "Chassis_Frame",
        R.CHASSIS,
        "chassis_steel",
        P.merge([P.box([sx * 0.30, 0.27, -0.25], [0.05, 0.06, 2.0]) for sx in (-1, 1)]),
    )
    add("Engine", R.CHASSIS, "chassis_steel", P.box([0.10, 0.27, z_rear + 0.42], [0.42, 0.24, 0.40]))
    add("Exhaust", R.EXHAUST, "chrome", P.tube_between([0.30, 0.22, z_rear + 0.30], [0.42, 0.22, zt + 0.05], 0.025))

    # --- running gear -----------------------------------------------------------------------------------------------------
    axle_defs, wheel_defs, susp = [], [], []
    add("Axle_Rear", R.AXLE, "chassis_steel", P.cylinder_x([0, TIRE_R, z_rear], 0.035, 2 * x_rear - TIRE_W, 16))
    axle_defs.append(
        AxleDef(name="Axle_Front", position=(0.0, TIRE_R, z_front), track_width=TIRE_W, steering=True, driven=False)
    )
    axle_defs.append(
        AxleDef(name="Axle_Rear", position=(0.0, TIRE_R, z_rear), track_width=2 * x_rear, steering=False, driven=True)
    )
    wheels = [
        ("F", "Axle_Front", "center", 0.0, z_front, 1.0),
        ("RL", "Axle_Rear", "left", x_rear, z_rear, 1.0),
        ("RR", "Axle_Rear", "right", -x_rear, z_rear, -1.0),
    ]
    for key, axle, side, x, z, outward in wheels:
        c = [x, TIRE_R, z]
        wn, tn, hn = f"Wheel_{key}", f"Tire_{key}", f"Wheel_Hub_{key}"
        add(wn, R.WHEEL, "rim_steel", _rim(c, outward))
        add(tn, R.TIRE, "rubber", _tyre(c))
        add(hn, R.WHEEL_DETAIL, "chrome", P.cylinder_x([x + outward * 0.05, TIRE_R, z], 0.03, 0.03, 16))
        wheel_defs.append(
            WheelDef(
                name=wn,
                axle=axle,
                side=side,
                position=tuple(c),
                radius=TIRE_R,
                width=TIRE_W,
                steering=axle == "Axle_Front",
                driven=axle == "Axle_Rear",
                part=wn,
                tire_part=tn,
                detail_parts=[hn],
            )
        )
    for sx, side in ((1, "left"), (-1, "right")):
        susp.append(
            SuspensionPoint(
                name=f"Susp_Rear_{'L' if sx > 0 else 'R'}",
                axle="Axle_Rear",
                side=side,
                position=(sx * 0.30, 0.32, z_rear),
                travel=0.08,
            )
        )
    susp.append(
        SuspensionPoint(
            name="Susp_Front", axle="Axle_Front", side="center", position=(0.075, 0.40, z_front - 0.04), travel=0.08
        )
    )

    # --- size: scale the template to the requested length, width and height ---------------------------------------------
    sx_, sy_, sz_ = p.width / SPEC_WIDTH, p.height / SPEC_HEIGHT, p.length / SPEC_LENGTH
    S = np.diag([sx_, sy_, sz_, 1.0])
    for _, _, _, mesh in parts:
        mesh.apply_transform(S)

    def sc(v):
        return (v[0] * sx_, v[1] * sy_, v[2] * sz_)

    for a in axle_defs:
        a.position = sc(a.position)
        a.track_width *= sx_
    for w in wheel_defs:
        w.position = sc(w.position)
        w.radius *= sy_
        w.width *= sx_
    for s_ in susp:
        s_.position = sc(s_.position)

    lights = [
        *[
            LightDef(
                name=f"Light_Head_{s}",
                kind="head",
                side="left" if sx > 0 else "right",
                position=sc((sx * 0.255, 0.835, zn + 0.04)),
                direction=(0, 0, 1),
                part=f"Headlight_{s}",
            )
            for sx, s in ((1, "L"), (-1, "R"))
        ],
        *[
            LightDef(
                name=f"Light_Tail_{s}",
                kind="tail",
                side="left" if sx > 0 else "right",
                position=sc((sx * (half_w - 0.10), 0.80, zt)),
                direction=(0, 0, -1),
                color=(1.0, 0.05, 0.05),
                part=f"Taillight_{s}",
            )
            for sx, s in ((1, "L"), (-1, "R"))
        ],
    ]
    pivots = [
        PivotDef(
            name="Pivot_Handlebar",
            kind="steering_wheel",
            position=sc((0.0, 1.22, zn - 0.70)),
            axis=(0, 0.94, 0.34),
            limits_deg=(-40.0, 40.0),
            part="Handlebar",
            children=["Grip_L", "Grip_R"],
        ),
        PivotDef(
            name="Pivot_Mirror_L",
            kind="mirror",
            position=sc((0.53, 1.30, zw_bottom - 0.02)),
            axis=(0, 1, 0),
            limits_deg=(0.0, 90.0),
            part="Mirror_L",
            children=["Mirror_Stalk_L"],
        ),
        PivotDef(
            name="Pivot_Wiper",
            kind="wiper",
            position=sc((0.10, glass_y0 + 0.03, zw_bottom)),
            axis=(0, 0.3, 0.95),
            limits_deg=(0.0, 80.0),
            part="Wiper",
        ),
    ]
    vehicle = VehicleSpec(
        identity=VehicleIdentity(
            manufacturer="ARO Motors",
            brand="ARO",
            model="KEKE",
            category="special_vehicle",
            body_type="auto_rickshaw",
            drive_configuration="3x2",
            asset_version="0.1.0",
        ),
        axles=axle_defs,
        wheels=wheel_defs,
        suspension_points=susp,
        steering_points=[sc((0.0, TIRE_R, z_front))],
        center_of_mass=sc((0.0, 0.55, -0.25)),
        pivots=pivots,
        mirror_positions=[sc((0.69, 1.44, zw_bottom - 0.02))],
        lights=lights,
        wheelbase=(z_front - z_rear) * sz_,
    )

    materials = [m.model_copy(deep=True) for m in REFERENCE_MATERIALS]
    for m in materials:
        if m.name == "glass":
            m.base_color = (0.10, 0.16, 0.19, 0.55)
            m.alpha_mode = "BLEND"
            m.double_sided = True
    materials += [
        make_material("keke_paint", MaterialCategory.PAINT, base_color=(*col.body, 1.0), metallic=0.15, roughness=0.35),
        make_material("keke_black", MaterialCategory.PLASTIC, base_color=(*col.trim, 1.0), roughness=0.55),
        make_material(
            "canvas", MaterialCategory.GENERIC, base_color=(*col.canopy, 1.0), roughness=0.9, double_sided=True
        ),
        make_material("seat", MaterialCategory.INTERIOR, base_color=(*col.seat, 1.0), roughness=0.45),
        make_material("stripe", MaterialCategory.PAINT, base_color=(*col.stripe, 1.0), roughness=0.4),
        make_material("accent", MaterialCategory.PAINT, base_color=(*col.accent, 1.0), roughness=0.4),
        make_material("header", MaterialCategory.PAINT, base_color=(*col.header, 1.0), roughness=0.5),
        make_material("plate", MaterialCategory.PAINT, base_color=(0.93, 0.93, 0.90, 1.0), roughness=0.5),
        make_material(
            "chequer", MaterialCategory.METAL, base_color=(0.70, 0.71, 0.72, 1.0), metallic=0.9, roughness=0.4
        ),
    ]
    manifest = SceneManifest(
        name=name,
        category="special_vehicle",
        parts=[PartDef(name=n, component=r.value, material=m, mesh_file="") for n, r, m, _ in parts],
        materials=materials,
        vehicle=vehicle,
        provenance=Provenance(
            source="procedural_reference",
            note="Original procedurally authored keke template. Not AI-generated: a photo may only set its colours, and its size may be set.",
        ),
    )
    vehicle.components = {}
    for n, r, _, _ in parts:
        vehicle.components.setdefault(r.value, []).append(n)
    scene = Scene(manifest=manifest, meshes={n: as_mesh(mesh) for n, _, _, mesh in parts})
    scene.refresh_counts()
    return scene
