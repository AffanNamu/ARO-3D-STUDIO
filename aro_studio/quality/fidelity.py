"""Reference fidelity: how closely does a generated model match the image it was generated from?

A model can be a perfectly valid, manifold, Khronos-clean GLB and still be a lumpy approximation of the picture. These metrics do
not look at file validity at all. They compare the model with the REFERENCE IMAGE:

* ``silhouette_iou``  - the camera (azimuth x elevation) is searched for the view whose orthographic silhouette best overlaps the
  reference cut-out (both normalised to their tight bounding boxes). 1.0 = identical outline. This is sensitive to proportions
  (a stubby truck loses IoU against a long one), missing/extra parts and wrong outlines; it cannot see surface detail or colour.
* ``aspect_error``    - |ln(render aspect / reference aspect)| at that best view: a direct proportion error (0 = same shape ratio).
* ``proportion_check``- length/width/height ratios of the model against explicit, heuristic plausibility bands for the vehicle class.
  The bands are the author's estimates of typical vehicle dimensions, not a standard: they flag implausible results, they do not
  certify correct ones.

IMPORTANT, measured on the first real baselines: the silhouette overlap is BLIND TO DEPTH. A single photo shows one 3/4 view, so a
model whose depth is wrong still reproduces that outline from some camera: TripoSR's truck and SUV score IoU 0.91-0.94 although they are
about 35-60 % too short for their width/height. ``proportion_check`` is therefore the primary criterion for vehicles; IoU is only a sanity
floor (right object, right outline). ``meets_floor`` requires both.

Perspective in the reference photo is not modelled (the render is orthographic), so a perfect model scores < 1.0 against a photo.
Use the numbers to compare engines on the same image, not as an absolute grade. Appearance (texture/colour) and fine detail are NOT
measured here; see docs/architecture/product-reassessment.md for what is measured and what still needs eyes.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import trimesh
from PIL import Image, ImageDraw

SEARCH_FACES = 12_000  # the view search runs on a decimated copy; the final score is re-checked on the full mesh
SIZE = 192
IOU_FLOOR = 0.85  # right object, right outline; says nothing about depth (see the module docstring)

# Heuristic plausibility bands for vehicles in the Studio's canonical frame (X width, Y height, Z length): (min, max) of W/L and H/L.
# Author's estimates from typical dimensions (car ~4.5 x 1.8 x 1.5 m, tractor unit ~6.5 x 2.55 x 3.8 m, 12 m bus ~12 x 2.55 x 3.2 m).
VEHICLE_BANDS: dict[str, dict[str, tuple[float, float]]] = {
    "car": {"width_over_length": (0.34, 0.50), "height_over_length": (0.27, 0.45)},
    "heavy_truck": {"width_over_length": (0.25, 0.46), "height_over_length": (0.40, 0.66)},
    "bus": {"width_over_length": (0.17, 0.28), "height_over_length": (0.22, 0.36)},
}
BAND_ALIASES = {
    "suv": "car",
    "taxi": "car",
    "pickup": "car",
    "van": "car",
    "truck": "heavy_truck",
    "tractor": "heavy_truck",
}


@dataclass
class BestView:
    azimuth_deg: float
    elevation_deg: float
    iou: float
    render_aspect: float  # width / height of the silhouette's tight bounding box
    reference_aspect: float

    @property
    def aspect_error(self) -> float:
        return abs(math.log(max(self.render_aspect, 1e-6) / max(self.reference_aspect, 1e-6)))


@dataclass
class FidelityReport:
    silhouette_iou: float
    aspect_error: float
    best_azimuth_deg: float
    best_elevation_deg: float
    proportions: dict[str, Any]
    mesh: dict[str, Any]
    meets_floor: bool
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# -- reference ---------------------------------------------------------------------------------------------------------
def reference_mask(image: Image.Image) -> np.ndarray:
    """Foreground of the reference image, cut out exactly as the generation path does it (alpha if present, else the Studio matting)."""
    from aro_studio.imaging.preprocess import PreprocessOptions, preprocess

    alpha = np.asarray(preprocess(image, PreprocessOptions()).rgba.convert("RGBA"))[..., 3]
    return alpha > 127


def _tight(mask: np.ndarray) -> tuple[np.ndarray, float]:
    ys, xs = np.where(mask)
    if not len(xs):
        raise ValueError("empty silhouette")
    crop = mask[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    return crop, crop.shape[1] / crop.shape[0]


def normalise_mask(mask: np.ndarray, size: int = SIZE) -> tuple[np.ndarray, float]:
    """Tight crop, aspect preserved, centred on a size x size canvas. Returns (canvas, width/height of the crop)."""
    crop, aspect = _tight(mask)
    h, w = crop.shape
    s = (size - 2) / max(h, w)
    nw, nh = max(1, round(w * s)), max(1, round(h * s))
    img = Image.fromarray((crop * 255).astype(np.uint8)).resize((nw, nh), Image.Resampling.BILINEAR)
    canvas = Image.new("L", (size, size), 0)
    canvas.paste(img, ((size - nw) // 2, (size - nh) // 2))
    return np.asarray(canvas) > 127, aspect


# -- rendering ---------------------------------------------------------------------------------------------------------
def _basis(az_deg: float, el_deg: float) -> np.ndarray:
    """Camera right/up rows for a camera at (azimuth, elevation) looking at the origin: the same convention as utils.render.render_scene
    (azimuth 0 looks at the +Z face from +Z, +Y up), so an angle found here reproduces the same view in the contact sheet."""
    az, el = math.radians(az_deg), math.radians(el_deg)
    d = np.array([math.sin(az) * math.cos(el), math.sin(el), math.cos(az) * math.cos(el)])  # origin -> camera
    f = -d
    r = np.cross(f, [0.0, 1.0, 0.0])
    r /= np.linalg.norm(r)
    u = np.cross(r, f)
    return np.stack([r, u])


def silhouette(
    vertices: np.ndarray, faces: np.ndarray, az_deg: float, el_deg: float, size: int = SIZE
) -> tuple[np.ndarray, float]:
    """Orthographic silhouette from (az, el), normalised like the reference. Returns (canvas, tight-bbox aspect)."""
    xy = vertices @ _basis(az_deg, el_deg).T
    lo, hi = xy.min(axis=0), xy.max(axis=0)
    span = np.maximum(hi - lo, 1e-9)
    big = 4 * size  # draw large, then normalise: keeps thin parts (antennas, mirrors) from vanishing
    s = (big - 2) / span.max()
    px = (xy - lo) * s + 1
    px[:, 1] = (big - 1) - px[:, 1]  # image y points down
    img = Image.new("L", (big, big), 0)
    d = ImageDraw.Draw(img)
    tri = px[faces]
    for t in tri:
        d.polygon([(t[0, 0], t[0, 1]), (t[1, 0], t[1, 1]), (t[2, 0], t[2, 1])], fill=255)
    return normalise_mask(np.asarray(img) > 127, size)


def _search_mesh(mesh: trimesh.Trimesh, max_faces: int = SEARCH_FACES) -> tuple[np.ndarray, np.ndarray]:
    v, f = np.asarray(mesh.vertices, dtype=float), np.asarray(mesh.faces)
    if len(f) > max_faces:
        from aro_studio.geometry import ops

        small, _ = ops.decimate(mesh, target_faces=max_faces)
        v, f = np.asarray(small.vertices, dtype=float), np.asarray(small.faces)
    return v, f


def iou(a: np.ndarray, b: np.ndarray) -> float:
    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / union) if union else 0.0


def best_view(
    mesh: trimesh.Trimesh,
    ref_mask: np.ndarray,
    *,
    azimuths: np.ndarray | None = None,
    elevations: tuple[float, ...] = (0.0, 8.0, 16.0, 26.0, 38.0),
    size: int = SIZE,
    search_faces: int = SEARCH_FACES,
    refine: bool = True,
) -> BestView:
    """Coarse-to-fine search over the camera for the best silhouette overlap with the reference cut-out."""
    ref, ref_aspect = normalise_mask(ref_mask, size)
    v, f = _search_mesh(mesh, search_faces)
    best: tuple[float, float, float, float] | None = None  # iou, az, el, aspect

    def consider(az: float, el: float) -> None:
        nonlocal best
        m, aspect = silhouette(v, f, az, el, size)
        score = iou(m, ref)
        if best is None or score > best[0]:
            best = (score, az, el, aspect)

    for az in azimuths if azimuths is not None else np.arange(0, 360, 10):
        for el in elevations:
            consider(float(az), float(el))
    assert best is not None
    if refine:
        _, az0, el0, _ = best
        for az in np.arange(az0 - 8, az0 + 8.1, 2.0):
            for el in np.arange(max(-5.0, el0 - 6), el0 + 6.1, 3.0):
                consider(float(az % 360), float(el))
    assert best is not None
    return BestView(best[1], best[2], best[0], best[3], ref_aspect)


# -- native frame ------------------------------------------------------------------------------------------------------
# Rotation that carries a candidate "up" axis of the mesh onto +Y (the Studio's up axis).
_UP_TO_Y: dict[str, np.ndarray] = {
    "+Y": np.eye(3),
    "-Y": np.diag([-1.0, -1.0, 1.0]),
    "+Z": np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]]),  # Rx(-90 deg)
    "-Z": np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]]),  # Rx(+90 deg)
    "+X": np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]),  # Rz(+90 deg)
    "-X": np.array([[0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]),  # Rz(-90 deg)
}


def detect_up_axis(
    mesh: trimesh.Trimesh,
    ref_mask: np.ndarray,
    *,
    hint: str | None = None,
    margin: float = 0.03,
) -> dict[str, Any]:
    """Which native axis of ``mesh`` is up, judged by which orientation makes the model's silhouette match the reference cut-out best.

    The photo is a roughly level view of an upright object, so the right axis gives a clearly higher best-view IoU than the five wrong
    ones. ``confident`` is False when the winner leads the runner-up by less than ``margin`` (symmetric shapes, bad cut-out): the
    caller should then keep its engine hint. Cheap on purpose (coarse grid, small canvas, decimated copy).
    """
    v0, f0 = _search_mesh(mesh, 5_000)
    coarse: dict[str, BestView] = {}
    rotated_meshes: dict[str, trimesh.Trimesh] = {}
    for axis, rot in _UP_TO_Y.items():
        rotated = trimesh.Trimesh(v0 @ rot.T, f0, process=False)
        rotated_meshes[axis] = rotated
        coarse[axis] = best_view(
            rotated,
            ref_mask,
            azimuths=np.arange(0, 360, 20),
            elevations=(4.0, 18.0, 32.0),
            size=96,
            search_faces=len(f0),
            refine=False,
        )
    scores = {axis: bv.iou for axis, bv in coarse.items()}
    # the coarse grid can leave the right axis only slightly ahead; give the best three a fine search around their own best camera
    for axis in sorted(scores, key=lambda k: -scores[k])[:3]:
        c = coarse[axis]
        fine = best_view(
            rotated_meshes[axis],
            ref_mask,
            azimuths=np.arange(c.azimuth_deg - 20, c.azimuth_deg + 20.1, 5.0) % 360,
            elevations=tuple(np.clip(np.arange(c.elevation_deg - 12, c.elevation_deg + 12.1, 4.0), -5.0, 60.0)),
            size=128,
            search_faces=len(f0),
            refine=False,
        )
        scores[axis] = max(fine.iou, c.iou)
    scores = {k: round(v, 4) for k, v in scores.items()}
    order = sorted(scores, key=lambda k: -scores[k])
    lead = scores[order[0]] - scores[order[1]]
    chosen = order[0] if lead >= margin or hint is None else hint
    return {
        "up": chosen,
        "best_by_silhouette": order[0],
        "scores": scores,
        "lead": round(lead, 4),
        "confident": lead >= margin,
        "used_hint": chosen != order[0],
    }


# -- which end faces the camera ----------------------------------------------------------------------------------------
def _surface_colours(mesh: trimesh.Trimesh, n: int, seed: int = 0) -> tuple[np.ndarray, np.ndarray] | None:
    """``n`` points spread evenly over the surface with their colour (base-colour texture or vertex colours); None without colours."""
    rng = np.random.default_rng(seed)
    area = np.asarray(mesh.area_faces, dtype=float)
    if not len(area) or area.sum() <= 0:
        return None
    fi = rng.choice(len(area), n, p=area / area.sum())
    r = rng.random((n, 2))
    flip = r.sum(axis=1) > 1
    r[flip] = 1 - r[flip]
    bary = np.c_[1 - r.sum(axis=1), r][:, :, None]
    corners = np.asarray(mesh.faces)[fi]
    pts = (np.asarray(mesh.vertices, dtype=float)[corners] * bary).sum(axis=1)
    visual = mesh.visual
    if getattr(visual, "kind", None) == "texture" and getattr(visual, "uv", None) is not None:
        from aro_studio.textures.transfer import _sample_bilinear, source_images

        image = source_images(mesh).get("base_color")
        if image is None:
            return None
        uv = (np.asarray(getattr(visual, "uv", None), dtype=np.float64)[corners] * bary).sum(axis=1)
        return pts, _sample_bilinear(image, uv)[:, :3]
    if getattr(visual, "kind", None) == "vertex":
        vc = np.asarray(getattr(visual, "vertex_colors", None), dtype=np.float64)[:, :3]
        return pts, (vc[corners] * bary).sum(axis=1)
    return None


def _colour_view(
    pts: np.ndarray, cols: np.ndarray, az_deg: float, el_deg: float, size: int
) -> tuple[np.ndarray, np.ndarray]:
    """Orthographic colour picture of coloured surface points from (az, el): the nearest point wins each pixel."""
    xy = pts @ _basis(az_deg, el_deg).T
    az, el = math.radians(az_deg), math.radians(el_deg)
    towards_camera = pts @ np.array([math.sin(az) * math.cos(el), math.sin(el), math.cos(az) * math.cos(el)])
    lo, hi = xy.min(axis=0), xy.max(axis=0)
    s = (size - 2) / max(float((hi - lo).max()), 1e-9)
    w, h = int(math.ceil((hi - lo)[0] * s)) + 2, int(math.ceil((hi - lo)[1] * s)) + 2
    ix = np.clip(((xy[:, 0] - lo[0]) * s + 1).astype(int), 0, w - 1)
    iy = np.clip((h - 1) - ((xy[:, 1] - lo[1]) * s + 1).astype(int), 0, h - 1)
    order = np.argsort(towards_camera)  # far first, so nearer points overwrite them
    img, mask = np.zeros((h, w, 3)), np.zeros((h, w), bool)
    img[iy[order], ix[order]] = cols[order]
    mask[iy[order], ix[order]] = True
    return img, mask


def _cropped(img: np.ndarray, mask: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray]:
    ys, xs = np.where(mask)
    sl = (slice(ys.min(), ys.max() + 1), slice(xs.min(), xs.max() + 1))
    im = Image.fromarray(np.clip(img[sl], 0, 255).astype(np.uint8)).resize((size, size), Image.Resampling.BOX)
    mm = Image.fromarray((mask[sl] * 255).astype(np.uint8)).resize((size, size), Image.Resampling.BOX)
    return np.asarray(im, dtype=float), np.asarray(mm) > 200


def _brightness_match(a: np.ndarray, am: np.ndarray, b: np.ndarray, bm: np.ndarray) -> float:
    """Correlation of the light and dark pattern of two pictures where both show the object (1 = same pattern)."""
    both = am & bm
    if both.sum() < 20:
        return 0.0
    la, lb = a.mean(axis=2)[both], b.mean(axis=2)[both]
    za, zb = (la - la.mean()) / (la.std() + 1e-6), (lb - lb.mean()) / (lb.std() + 1e-6)
    return float((za * zb).mean())


def detect_camera_end(
    mesh: trimesh.Trimesh,
    reference_rgba: np.ndarray,
    up: str = "+Y",
    *,
    margin: float = 0.12,
    points: int = 200_000,
) -> dict[str, Any] | None:
    """Which end of the model's long horizontal axis the photo's camera looks at, as a native axis (``-Z``, ``+X``...).

    A side-on outline cannot tell the two ends apart (from the opposite three-quarter view a left-right symmetric object casts the
    same outline), so the best camera is found on each side and the model's own COLOURS are compared with the photo there: the
    windscreen and lamps of the front, or the open back, show as a different light and dark pattern. Needs a coloured model; None
    without colours. ``confident`` is False when the two sides match the photo about equally well.
    """
    sampled = _surface_colours(mesh, points)
    if sampled is None:
        return None
    rot = _UP_TO_Y.get(up, np.eye(3))
    pts = sampled[0] @ rot.T
    v0, f0 = _search_mesh(mesh, 8_000)
    upright = trimesh.Trimesh(v0 @ rot.T, f0, process=False)
    ext = pts.max(axis=0) - pts.min(axis=0)
    long_i = 0 if ext[0] > ext[2] else 2
    ref_mask = reference_rgba[..., 3] > 127
    if not ref_mask.any():
        return None
    ref, ref_m = _cropped(reference_rgba[..., :3].astype(float), ref_mask, 48)
    scores: dict[str, float] = {}
    views: dict[str, tuple[float, float, float]] = {}
    for sign in (1.0, -1.0):
        # azimuth 0 looks at +Z, azimuth 90 at +X: cameras on the ``sign`` side of the long axis
        centre = (0.0 if sign > 0 else 180.0) if long_i == 2 else (90.0 if sign > 0 else 270.0)
        bv = best_view(upright, ref_mask, azimuths=np.arange(centre - 80, centre + 80.1, 10) % 360, size=128)
        img, m = _colour_view(pts, sampled[1], bv.azimuth_deg, bv.elevation_deg, 192)
        rendered, rendered_m = _cropped(img, m, 48)
        vec = np.zeros(3)
        vec[long_i] = sign
        native = rot.T @ vec  # back into the mesh's own frame
        k = int(np.argmax(np.abs(native)))
        axis = ("+" if native[k] > 0 else "-") + "XYZ"[k]
        scores[axis] = round(_brightness_match(rendered, rendered_m, ref, ref_m), 4)
        views[axis] = (round(bv.azimuth_deg, 1), round(bv.elevation_deg, 1), round(bv.iou, 4))
    order = sorted(scores, key=lambda a: -scores[a])
    lead = scores[order[0]] - scores[order[1]]
    return {
        "camera_end": order[0],
        "scores": scores,
        "views": views,
        "lead": round(lead, 4),
        "confident": lead >= margin,
    }


# -- proportions -------------------------------------------------------------------------------------------------------
def proportion_check(extents_xyz: tuple[float, float, float], category: str) -> dict[str, Any]:
    """Ratios in the canonical frame (X width, Y height, Z length) against the heuristic band of the vehicle class."""
    w, h, length = (float(x) for x in extents_xyz)
    ratios = {"width_over_length": w / max(length, 1e-9), "height_over_length": h / max(length, 1e-9)}
    key = BAND_ALIASES.get(category, category)
    band = VEHICLE_BANDS.get(key)
    out: dict[str, Any] = {
        "ratios": {k: round(v, 3) for k, v in ratios.items()},
        "class": key if band else None,
        "bands_are_heuristic": True,
    }
    if band is None:
        out["verdict"] = "not_applicable"
        return out
    inside = {k: band[k][0] <= ratios[k] <= band[k][1] for k in band}
    out["bands"] = {k: list(v) for k, v in band.items()}
    out["inside"] = inside
    out["verdict"] = "plausible" if all(inside.values()) else "implausible"
    return out


# -- scoring -----------------------------------------------------------------------------------------------------------
def component_count(mesh: trimesh.Trimesh) -> int:
    """Face-connected components, counted on the adjacency graph.

    NOT ``len(mesh.split())``: split() builds a submesh per component and every one of them copies the texture image. On a textured
    model with a few hundred loose fragments that is gigabytes (Colab, 2026-10-29: 9.3 GB, killed by the 12.7 GB limit)."""
    if len(mesh.faces) == 0:
        return 0
    return len(trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces)), min_len=1))


def mesh_summary(mesh: trimesh.Trimesh) -> dict[str, Any]:
    uv = getattr(mesh.visual, "uv", None)
    return {
        "triangles": int(len(mesh.faces)),
        "vertices": int(len(mesh.vertices)),
        "watertight": bool(mesh.is_watertight),
        "components": component_count(mesh) if len(mesh.faces) < 400_000 else None,
        "has_uv": uv is not None,
        "extents": [round(float(x), 4) for x in mesh.extents],
    }


def score_model(mesh: trimesh.Trimesh, reference: Image.Image, category: str = "other") -> FidelityReport:
    ref = reference_mask(reference)
    bv = best_view(mesh, ref)
    e = mesh.extents
    prop = proportion_check((float(e[0]), float(e[1]), float(e[2])), category)
    notes = [
        "orthographic silhouette vs a perspective photo: compare engines on the SAME image, not against 1.0",
        "surface detail, colour and texture are not measured by this score",
    ]
    floor = bv.iou >= IOU_FLOOR and prop["verdict"] != "implausible"
    return FidelityReport(
        round(bv.iou, 4),
        round(bv.aspect_error, 4),
        bv.azimuth_deg,
        bv.elevation_deg,
        prop,
        mesh_summary(mesh),
        floor,
        notes,
    )
