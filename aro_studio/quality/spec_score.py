"""The engineering spec's quality score (section 8): eight dimensions, weighted per category, capped by any critical defect.

Each dimension is scored 0-100 from the validator's checks that belong to it (same credit as the validator: pass 1, warning 0.6,
fail 0, weighted by severity), plus measured inputs where they exist (the photo outline overlap for proportions, an automatic or
human looks rating for visual quality). A dimension with nothing to measure is reported as ``measured: False`` and left out of the
total, which is then rescaled and marked ``partial``: a partial score is never compared with a full one.

Weights come from the category's profile (``categories.profiles``; spec defaults: geometry 15, topology 15, proportions 20,
materials 10, UV and texture 10, detail 10, visual 15, export 5). Any critical failure caps the total at ``CRITICAL_CAP``
(spec 8: "a model should not receive a high overall score if it contains a critical defect").
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from aro_studio.quality.benchmark import CRITICAL_CAP

# validator rule -> spec dimension. Every rule of validation.engine is listed (a test keeps this complete).
RULE_DIMENSION: dict[str, str] = {
    # geometry integrity: the mesh is real, closed, clean and in one piece
    "G001": "geometry_integrity",
    "G002": "geometry_integrity",
    "G003": "geometry_integrity",
    "G004": "geometry_integrity",
    "G007": "geometry_integrity",
    "G008": "geometry_integrity",
    "G009": "geometry_integrity",
    "G010": "geometry_integrity",
    # topology suitability: fit for a real-time engine (normals, budget, LOD chain, cheap collision)
    "G005": "topology_suitability",
    "G006": "topology_suitability",
    "L001": "topology_suitability",
    "L002": "topology_suitability",
    "L003": "topology_suitability",
    "L004": "topology_suitability",
    "L005": "topology_suitability",
    "L006": "topology_suitability",
    "L007": "topology_suitability",
    "C002": "topology_suitability",
    # proportional accuracy: size, orientation, pivot, wheel and axle placement
    "U001": "proportional_accuracy",
    "U002": "proportional_accuracy",
    "U006": "proportional_accuracy",
    "U008": "proportional_accuracy",
    "V006": "proportional_accuracy",
    "V007": "proportional_accuracy",
    "V008": "proportional_accuracy",
    "V010": "proportional_accuracy",
    # material quality
    "M001": "material_quality",
    "M002": "material_quality",
    "M003": "material_quality",
    "M004": "material_quality",
    "M005": "material_quality",
    "U005": "material_quality",
    # UV and texture quality
    "T001": "uv_texture_quality",
    "T002": "uv_texture_quality",
    "T003": "uv_texture_quality",
    "T004": "uv_texture_quality",
    "T005": "uv_texture_quality",
    "T006": "uv_texture_quality",
    "T007": "uv_texture_quality",
    "T008": "uv_texture_quality",
    "T009": "uv_texture_quality",
    # detail completeness: the parts the category needs exist as parts (wheels, axles, pivots, attachment points)
    "V001": "detail_completeness",
    "V002": "detail_completeness",
    "V003": "detail_completeness",
    "V004": "detail_completeness",
    "V005": "detail_completeness",
    "V009": "detail_completeness",
    # export integrity: the file a game opens
    "U003": "export_integrity",
    "U004": "export_integrity",
    "U007": "export_integrity",
    "C001": "export_integrity",
    "C003": "export_integrity",
    "C004": "export_integrity",
}

DIMENSIONS = (
    "geometry_integrity",
    "topology_suitability",
    "proportional_accuracy",
    "material_quality",
    "uv_texture_quality",
    "detail_completeness",
    "visual_quality",
    "export_integrity",
)
LABELS = {
    "geometry_integrity": "Geometry",
    "topology_suitability": "Topology",
    "proportional_accuracy": "Proportions",
    "material_quality": "Materials",
    "uv_texture_quality": "UV and texture",
    "detail_completeness": "Detail",
    "visual_quality": "Visual",
    "export_integrity": "Export",
}
SEVERITY_WEIGHT = {"critical": 5.0, "major": 3.0, "minor": 1.0, "info": 0.0}
CREDIT = {"passed": 1.0, "warning": 0.6, "failed": 0.0}
WEAK_BELOW = 80.0  # a dimension under this is a repair target


@dataclass
class Dimension:
    name: str
    weight: float
    score: float | None  # 0-100; None = nothing measured
    failed: list[str] = field(default_factory=list)  # rule ids
    warned: list[str] = field(default_factory=list)
    inputs: dict[str, Any] = field(default_factory=dict)

    @property
    def measured(self) -> bool:
        return self.score is not None


@dataclass
class SpecScore:
    category: str
    total: float
    uncapped: float  # the total before the critical-defect cap: lets a repair loop see progress under the cap
    partial: bool
    capped: bool
    critical: list[str]
    dimensions: dict[str, Dimension]

    def weak(self) -> list[Dimension]:
        """Measured dimensions under ``WEAK_BELOW`` or with a failed or warned check, the costliest first (weight x points
        missing)."""
        out = [
            d
            for d in self.dimensions.values()
            if d.measured and (float(d.score or 0.0) < WEAK_BELOW or d.failed or d.warned)
        ]
        return sorted(out, key=lambda d: -d.weight * (100.0 - float(d.score or 0.0)))

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for name, dim in self.dimensions.items():
            d["dimensions"][name]["measured"] = dim.measured
            d["dimensions"][name]["label"] = LABELS[name]
        return d


def _iou_points(iou: float) -> float:
    """Outline overlap with the photo: 0.70 -> 0, 0.95 -> 100 (same scale as the benchmark's silhouette part)."""
    return max(0.0, min(1.0, (iou - 0.70) / 0.25)) * 100.0


def spec_score(
    validation: dict[str, Any],
    category: str,
    *,
    looks: float | None = None,
    photo_iou: float | None = None,
    critical_extra: list[str] | None = None,
) -> SpecScore:
    """Score one validated model. ``validation`` is ``validation.engine.run_validation``'s result.

    ``looks`` is a 0-10 looks rating (human or ``quality.looks``); ``photo_iou`` the outline overlap with the photo at the fitted
    camera; ``critical_extra`` names critical defects found outside the validator (e.g. the background was never removed)."""
    from aro_studio.categories.profiles import DEFAULT_QUALITY_WEIGHTS, get_profile

    try:
        weights = dict(get_profile(category).quality_weights)
    except Exception:  # noqa: BLE001  (an unknown category is scored with the spec's default weights)
        weights = dict(DEFAULT_QUALITY_WEIGHTS)
    num: dict[str, float] = dict.fromkeys(DIMENSIONS, 0.0)
    den: dict[str, float] = dict.fromkeys(DIMENSIONS, 0.0)
    dims = {n: Dimension(n, float(weights.get(n, 0.0)), None) for n in DIMENSIONS}
    critical: list[str] = list(critical_extra or [])
    for chk in validation.get("checks") or []:
        dim = RULE_DIMENSION.get(chk["id"])
        if dim is None or chk["status"] not in CREDIT:
            continue  # skipped / not applicable checks say nothing
        w = SEVERITY_WEIGHT.get(chk["severity"], 0.0)
        if w == 0:
            continue
        num[dim] += w * CREDIT[chk["status"]]
        den[dim] += w
        if chk["status"] == "failed":
            dims[dim].failed.append(chk["id"])
            if chk["severity"] == "critical":
                critical.append(chk["id"])
        elif chk["status"] == "warning":
            dims[dim].warned.append(chk["id"])
    if photo_iou is not None:  # the outline counts as much as all the size and placement checks together
        pts = _iou_points(photo_iou)
        dims["proportional_accuracy"].inputs["photo_outline_points"] = round(pts, 1)
        extra = max(den["proportional_accuracy"], 5.0)
        num["proportional_accuracy"] += extra * pts / 100.0
        den["proportional_accuracy"] += extra
    if looks is not None:
        dims["visual_quality"].inputs["looks_0_10"] = round(float(looks), 2)
        num["visual_quality"] += max(0.0, min(10.0, float(looks))) / 10.0
        den["visual_quality"] += 1.0
    for n, d in dims.items():
        d.score = None if den[n] == 0 else round(100.0 * num[n] / den[n], 1)
    measured = [d for d in dims.values() if d.measured and d.weight > 0]
    wsum = sum(d.weight for d in measured)
    total = sum(d.weight * float(d.score or 0.0) for d in measured) / wsum if wsum else 0.0
    uncapped = total
    capped = bool(critical) and total > CRITICAL_CAP
    if capped:
        total = CRITICAL_CAP
    return SpecScore(
        category=category,
        total=round(total, 1),
        uncapped=round(uncapped, 1),
        partial=any(not d.measured for d in dims.values() if d.weight > 0),
        capped=capped,
        critical=critical,
        dimensions=dims,
    )
