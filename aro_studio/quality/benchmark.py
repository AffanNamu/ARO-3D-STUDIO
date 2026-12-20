"""The ARO 3D quality score, 0-100 per object (docs/cto/08-3d-quality-plan.md, section 3 and phase 0).

One finished model (the prepared GLB), the photo it was made from and the worker's report give five parts:

| Part              | Max | How                                                                                          |
|-------------------|-----|----------------------------------------------------------------------------------------------|
| looks             | 40  | automatic (quality.looks: DINOv2 + colour against every photo) or a passed-in 0-10 rating x 4   |
| silhouette        | 15  | overlap at the fitted camera (texturing.camera.fit_camera), 0.70 -> 0 ... 0.95 -> 15            |
| coverage          | 15  | 15 x the share of the surface the photo really shows (texel projection: observed, not mirrored) |
| clean geometry    | 15  | 15 - 5 per failed check: ground layer, floating pieces, normals, separate wheels (vehicles)     |
| game-ready        | 15  | the validator's overall / 100 x 15                                                              |

The "looks" part needs a vision model, which costs money, so it is passed in (``looks`` 0-10) rather than called from here. A
score without it is reported out of 60 as well as scaled to 100, and is marked ``partial``: never compare a partial score with a
full one.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from PIL import Image

GATE_MEAN = 70.0
GATE_MIN = 50.0


@dataclass
class ObjectScore:
    name: str
    category: str
    looks: float | None  # 0-40, None = not judged
    silhouette: float
    coverage: float
    clean_geometry: float
    game_ready: float | None  # None = no validator result in the report
    total: float  # 0-100; scaled up from the parts that were measured when some are missing
    partial: bool
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def silhouette_points(iou: float) -> float:
    return float(np.clip((iou - 0.70) / (0.95 - 0.70), 0.0, 1.0) * 15.0)


def floating_pieces(mesh: trimesh.Trimesh, *, min_share: float = 0.005, gap: float = 0.02, sample: int = 4000) -> int:
    """Pieces (at least ``min_share`` of the triangles) further than ``gap`` × the diagonal from every other piece.

    Distances are measured to the other pieces' surfaces, both ways (a small part resting in the middle of a large face has
    no vertex near the large part's vertices, but its vertices lie on the large part's surface)."""
    m = mesh.copy()
    m.merge_vertices()
    faces = np.asarray(m.faces)
    comps = trimesh.graph.connected_components(m.face_adjacency, nodes=np.arange(len(faces)), min_len=1)
    if len(comps) < 2:
        return 0
    v = np.asarray(m.vertices)
    limit = gap * float(np.linalg.norm(np.ptp(v, axis=0)))
    rng = np.random.default_rng(0)

    def points(c: np.ndarray) -> np.ndarray:
        idx = np.unique(faces[c])
        return v[idx if len(idx) <= sample else rng.choice(idx, sample, replace=False)]

    def surface(c: np.ndarray) -> trimesh.Trimesh:
        return trimesh.Trimesh(v, faces[c], process=False)

    count = 0
    for i, c in enumerate(comps):
        if len(c) < min_share * len(faces):
            continue
        rest = np.concatenate([d for j, d in enumerate(comps) if j != i])
        out_d = trimesh.proximity.closest_point(surface(rest), points(c))[1].min()
        in_d = trimesh.proximity.closest_point(surface(c), points(rest))[1].min()
        if min(out_d, in_d) > limit:
            count += 1
    return count


def geometry_checks(mesh: trimesh.Trimesh, category_group: str, report: dict[str, Any]) -> dict[str, bool | None]:
    """True = passed, False = failed, None = could not be judged (not counted)."""
    from aro_studio.geometry.ground import find_ground_layer

    checks: dict[str, bool | None] = {
        "no_ground_layer": not find_ground_layer([mesh]).found,
        "no_floating_pieces": floating_pieces(mesh) == 0,
        "consistent_normals": bool(mesh.is_winding_consistent),
        "separate_wheels": None,
    }
    if category_group == "vehicles":
        notes = " ".join(str(n) for n in report.get("needs_human", []))
        if "vehicle set up AUTOMATICALLY" in notes:  # the worker found and rigged separate wheels
            checks["separate_wheels"] = True
        if "found no separate wheels" in notes:
            checks["separate_wheels"] = False
    return checks


def photo_cutout(photo: Image.Image, size: int = 1024) -> Image.Image:
    """The photo's cut-out (RGBA), made the way the worker makes it."""
    return _cutout(photo, size)[0]


def _cutout(photo: Image.Image, size: int = 1024) -> tuple[Image.Image, bool]:
    """The cut-out and whether the background was really removed. When it was not (a busy photo and no matting model), the
    "cut-out" is the whole frame: the engine then models the background too (a box with the photo on it), and the outline
    check would compare that box with the same full frame and pass it."""
    from aro_studio.imaging.preprocess import PreprocessOptions, preprocess

    pre = preprocess(photo.convert("RGB"), PreprocessOptions(output_size=size))
    kept = any("background kept" in str(s.get("warning", "")) for s in pre.steps)
    alpha = np.asarray(pre.rgba.getchannel("A"))
    return pre.rgba, not kept and bool((alpha < 128).mean() > 0.02)


def score_object(
    name: str,
    model: Path,
    photo: Image.Image,
    *,
    category: str = "other",
    report: dict[str, Any] | None = None,
    looks: float | None = None,
    texture_size: int = 512,
    embedder: Any = None,
    extra_photos: list[tuple[str, Image.Image, float | None]] | None = None,
) -> ObjectScore:
    """Score one finished model (the prepared GLB) against the photo it was made from.

    ``looks`` (0-10) is a hand or vision-model rating. Without it, and with an ``embedder`` (``quality.looks.DinoEmbedder``), the
    looks part is measured automatically (``quality.looks.looks_score``) against the photo and against ``extra_photos``
    (name, photo, azimuth hint): photos of the same object that the model was NOT built from, which test the hidden sides."""
    from aro_studio.assets.taxonomy import get_category
    from aro_studio.quality.report import load_lod0
    from aro_studio.texturing.camera import fit_camera
    from aro_studio.texturing.texel_projection import View, project_views_to_texture

    report = report or {}
    mesh = load_lod0(model)
    try:
        group = get_category(category).group
    except Exception:  # noqa: BLE001
        group = "other"
    cut, cut_ok = _cutout(photo)
    alpha = np.asarray(cut)[..., 3] > 127
    camera = fit_camera(mesh, alpha)
    detail: dict[str, Any] = {"camera": camera.to_dict()}

    observed = 0.0
    uv = getattr(mesh.visual, "uv", None)
    if uv is not None and len(uv) == len(mesh.vertices):
        try:
            _, rep = project_views_to_texture(
                [mesh],
                [View(cut, camera=(camera.azimuth_deg, camera.elevation_deg, camera.distance))],
                size=texture_size,
            )
            observed = rep.observed_share  # of the covered texels
        except Exception as e:  # noqa: BLE001
            detail["coverage_error"] = f"{type(e).__name__}: {e}"
    else:
        detail["coverage_error"] = "the model has no UVs"
    detail["observed_share"] = round(observed, 4)

    checks = geometry_checks(mesh, group, report)
    detail["geometry_checks"] = checks
    failed = sum(1 for v in checks.values() if v is False)
    clean = max(0.0, 15.0 - 5.0 * failed)

    overall = (report.get("validation") or {}).get("overall")
    game = None if overall is None else float(np.clip(float(overall), 0, 100)) / 100.0 * 15.0
    looks_pts = None if looks is None else float(np.clip(looks, 0, 10)) * 4.0
    if looks_pts is None and embedder is not None:
        from aro_studio.quality.looks import Reference, looks_score

        refs = [Reference(cut, "photo")]
        for nm, im, hint in extra_photos or []:
            refs.append(Reference(photo_cutout(im), nm, azimuth_hint_deg=hint, held_out=True))
        tex = getattr(getattr(mesh.visual, "material", None), "baseColorTexture", None)
        try:
            lr = looks_score(mesh, tex, refs, embedder)
            looks_pts = lr.points
            detail["looks_auto"] = lr.to_dict()
        except Exception as e:  # noqa: BLE001
            detail["looks_error"] = f"{type(e).__name__}: {e}"

    silhouette = silhouette_points(camera.iou)
    coverage = 15.0 * float(np.clip(observed, 0, 1))
    if not cut_ok:
        # the photo was never cut out, so the model (and this check) include its background: no outline or coverage points
        detail["background_not_removed"] = True
        silhouette = coverage = 0.0
        if looks is None and looks_pts is not None:
            looks_pts = 0.0  # a box with the photo printed on it looks "like the photo" to an image model
    parts = {
        "looks": (looks_pts, 40.0),
        "silhouette": (silhouette, 15.0),
        "coverage": (coverage, 15.0),
        "clean_geometry": (clean, 15.0),
        "game_ready": (game, 15.0),
    }
    got = sum(v for v, _ in parts.values() if v is not None)
    possible = sum(m for v, m in parts.values() if v is not None)
    total = 100.0 * got / possible if possible else 0.0
    detail["points_measured"] = f"{got:.1f} / {possible:.0f}"
    return ObjectScore(
        name=name,
        category=category,
        looks=None if looks_pts is None else round(looks_pts, 2),
        silhouette=round(silhouette, 2),
        coverage=round(coverage, 2),
        clean_geometry=round(clean, 2),
        game_ready=None if game is None else round(game, 2),
        total=round(total, 1),
        partial=any(v is None for v, _ in parts.values()),
        detail=detail,
    )


def summarise(scores: list[ObjectScore]) -> dict[str, Any]:
    """Mean, minimum and the release gates. Partial and full scores are never mixed in one mean."""
    full = [s.total for s in scores if not s.partial]
    partial = [s.total for s in scores if s.partial]
    out: dict[str, Any] = {"objects": len(scores), "full": len(full), "partial": len(partial)}
    if full:
        out.update(mean=round(statistics.fmean(full), 1), min=round(min(full), 1))
        out["passes_gates"] = out["mean"] >= GATE_MEAN and out["min"] >= GATE_MIN and len(full) == len(scores)
    if partial:
        out.update(partial_mean=round(statistics.fmean(partial), 1), partial_min=round(min(partial), 1))
    return out
