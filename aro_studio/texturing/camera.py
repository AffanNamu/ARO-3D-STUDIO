"""Where was the photo taken from? (docs/cto/08-3d-quality-plan.md, phase 2)

``fidelity.best_view`` matches silhouettes with an orthographic camera, which is right for a photo taken from far away. A phone
photo of a vehicle or a piece of furniture is usually taken from a few metres: near parts look bigger than far ones, and an
orthographic fit then leaves the texture sliding off at one end. ``fit_camera`` starts from ``best_view`` and also tries
perspective cameras at a few distances (in multiples of the object's radius), then refines the winner in 1-degree steps.

The result is used by the texel projection (texel_projection.py), which rejects a view whose best overlap is still under
``MIN_IOU``: projecting a photo that does not line up smears it across the model, which is worse than not projecting it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import trimesh
from PIL import Image, ImageDraw

from aro_studio.quality import fidelity as fd

MIN_IOU = 0.80
DISTANCES: tuple[float | None, ...] = (None, 6.0, 4.0, 3.0)  # camera distance / object radius; None = orthographic
SIZE = fd.SIZE


@dataclass
class Camera:
    azimuth_deg: float
    elevation_deg: float
    distance: float | None = None  # camera distance in object radii from the centre; None = orthographic
    iou: float = float("nan")

    def to_dict(self) -> dict:
        return asdict(self)


def view_direction(az_deg: float, el_deg: float) -> np.ndarray:
    """Unit vector from the object's centre towards the camera (fidelity's convention: azimuth 0 looks at +Z from +Z)."""
    az, el = np.radians(az_deg), np.radians(el_deg)
    return np.array([np.sin(az) * np.cos(el), np.sin(el), np.cos(az) * np.cos(el)])


def project(points: np.ndarray, centre: np.ndarray, radius: float, cam: Camera) -> np.ndarray:
    """Image-plane coordinates (right, up) of ``points``, before the 2D fit onto the photo. Perspective when
    ``cam.distance`` is set: the camera sits ``distance × radius`` from ``centre``, looking at it."""
    basis = fd._basis(cam.azimuth_deg, cam.elevation_deg)
    rel = np.asarray(points, dtype=np.float64) - centre
    xy = rel @ basis.T
    if cam.distance is None:
        return xy
    depth = cam.distance * radius - rel @ view_direction(cam.azimuth_deg, cam.elevation_deg)
    return xy / np.maximum(depth, 1e-6 * radius)[:, None]


def eye(centre: np.ndarray, radius: float, cam: Camera) -> np.ndarray | None:
    """The camera position for a perspective camera; None for an orthographic one."""
    if cam.distance is None:
        return None
    return centre + view_direction(cam.azimuth_deg, cam.elevation_deg) * cam.distance * radius


def frame(vertices: np.ndarray) -> tuple[np.ndarray, float]:
    v = np.asarray(vertices, dtype=np.float64)
    return (v.min(axis=0) + v.max(axis=0)) / 2.0, float(np.linalg.norm(np.ptp(v, axis=0))) / 2.0


def silhouette(
    v: np.ndarray, f: np.ndarray, centre: np.ndarray, radius: float, cam: Camera, size: int = SIZE
) -> np.ndarray:
    """The model's silhouette from ``cam``, normalised like the photo's cut-out (fidelity.normalise_mask)."""
    xy = project(v, centre, radius, cam)
    lo, hi = xy.min(axis=0), xy.max(axis=0)
    span = np.maximum(hi - lo, 1e-12)
    big = 4 * size
    px = (xy - lo) * ((big - 2) / span.max()) + 1
    px[:, 1] = (big - 1) - px[:, 1]
    img = Image.new("L", (big, big), 0)
    d = ImageDraw.Draw(img)
    for t in px[f]:
        d.polygon([(t[0, 0], t[0, 1]), (t[1, 0], t[1, 1]), (t[2, 0], t[2, 1])], fill=255)
    return fd.normalise_mask(np.asarray(img) > 127, size)[0]


def fit_camera(
    mesh: trimesh.Trimesh,
    mask: np.ndarray,
    *,
    azimuth_hint_deg: float | None = None,
    distances: tuple[float | None, ...] = DISTANCES,
) -> Camera:
    """The camera (azimuth, elevation, perspective distance) whose silhouette overlaps the photo's cut-out best."""
    azimuths = None if azimuth_hint_deg is None else np.arange(azimuth_hint_deg - 35.0, azimuth_hint_deg + 35.1, 5.0)
    start = fd.best_view(mesh, mask, azimuths=azimuths)
    ref, _ = fd.normalise_mask(mask, SIZE)
    v, f = fd._search_mesh(mesh)
    centre, radius = frame(v)
    seen: dict[tuple, float] = {}

    def score(az: float, el: float, k: float | None) -> float:
        key = (round(az % 360, 3), round(el, 3), k)
        if key not in seen:
            seen[key] = fd.iou(silhouette(v, f, centre, radius, Camera(az % 360, el, k)), ref)
        return seen[key]

    best = Camera(start.azimuth_deg, start.elevation_deg, None, score(start.azimuth_deg, start.elevation_deg, None))
    for k in distances:
        # a closer camera looks more from above for the same picture: search a little lower too
        for az in np.arange(start.azimuth_deg - 8.0, start.azimuth_deg + 8.1, 2.0):
            for el in np.arange(max(-5.0, start.elevation_deg - 9.0), start.elevation_deg + 6.1, 3.0):
                s = score(float(az), float(el), k)
                if s > best.iou:
                    best = Camera(float(az) % 360, float(el), k, s)
    # refine the winner in 1-degree steps
    for _ in range(3):
        improved = False
        for daz, del_ in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1)):
            az, el = best.azimuth_deg + daz, best.elevation_deg + del_
            s = score(az, el, best.distance)
            if s > best.iou + 1e-9:
                best, improved = Camera(az % 360, el, best.distance, s), True
        if not improved:
            break
    best.iou = round(float(best.iou), 4)
    return best
