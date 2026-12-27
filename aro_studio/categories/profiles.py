"""Category profiles (engineering spec section 3): each kind of object gets its own build settings, checks and quality expectations.

A profile is data, not code: adding a category means registering a profile (``register_profile``), not changing the pipeline. The
pipeline, the validator and the planner read the profile of the asset's category; anything a person sets explicitly still wins.

Budgets (LOD0 triangles) follow published real-time guidance for PC-class games, kept toward the low end because the game ships as
WebGL: vehicles 10,000-50,000, environment assets 1,000-10,000, props 500-5,000, supporting characters 5,000-15,000 (neural4d.com
polygon count guide, read 2026-12-21). Texel density targets come from ``textures.uv_quality`` (256 px/m floor, 512 target).
The quality weights are the spec's section 8 defaults; a category changes them only with a reason written next to the change.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Any

from aro_studio.assets.taxonomy import CATEGORIES, get_category

# Spec section 8 default weights (sum 100)
DEFAULT_QUALITY_WEIGHTS: dict[str, float] = {
    "geometry_integrity": 15.0,
    "topology_suitability": 15.0,
    "proportional_accuracy": 20.0,
    "material_quality": 10.0,
    "uv_texture_quality": 10.0,
    "detail_completeness": 10.0,
    "visual_quality": 15.0,
    "export_integrity": 5.0,
}


@dataclass(frozen=True)
class CategoryProfile:
    category: str
    group: str
    supported: bool = True
    # build
    target_triangles: int = 15_000  # LOD0 after decimation / repair
    max_triangles: int = 50_000  # validator budget (G006)
    texture_resolution: int = 1024
    min_texel_density_px_m: float = 256.0
    target_texel_density_px_m: float = 512.0
    templates: tuple[str, ...] = ()  # hand-built (procedural) models available for this category
    allow_rebuild: bool = True  # may the mesh doctor rebuild a closed shell
    max_shape_change: float = 0.015  # share of the model's size a rebuild may move the surface
    separate_parts_needed: tuple[str, ...] = ()  # parts the category needs as separate pieces (e.g. wheels for a rig)
    default_length_m: float | None = None  # placeholder size when nobody supplies one
    quality_weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_QUALITY_WEIGHTS))
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["templates"] = list(self.templates)
        d["separate_parts_needed"] = list(self.separate_parts_needed)
        d["notes"] = list(self.notes)
        return d


_GROUP_DEFAULTS: dict[str, CategoryProfile] = {
    "vehicles": CategoryProfile(
        "",
        "vehicles",
        target_triangles=24_000,
        max_triangles=50_000,
        texture_resolution=2048,
        separate_parts_needed=("wheels",),
        notes=(
            "wheels must be separate parts for the rig; AI reconstructions fuse them, so the rig step reports them as missing",
        ),
    ),
    "environment": CategoryProfile(
        "", "environment", target_triangles=8_000, max_triangles=10_000, texture_resolution=1024
    ),
    "objects": CategoryProfile("", "objects", target_triangles=5_000, max_triangles=8_000, texture_resolution=1024),
    "characters": CategoryProfile(
        "",
        "characters",
        supported=False,
        target_triangles=15_000,
        max_triangles=15_000,
        texture_resolution=2048,
        allow_rebuild=False,
        notes=("not supported yet: needs a body-aware pipeline (anatomy, skeleton, deformation-ready topology)",),
    ),
    "other": CategoryProfile("", "other", target_triangles=15_000, max_triangles=50_000, texture_resolution=1024),
}

# per-category changes from the group default (each with its reason)
_OVERRIDES: dict[str, dict[str, Any]] = {
    "special_vehicle": {"templates": ("keke",), "default_length_m": 2.65},  # TVS King class keke (vehicles/keke.py)
    "heavy_truck": {
        "templates": ("titan480",),
        "default_length_m": 6.5,
    },  # ARO TITAN 480 reference (vehicles/titan480.py)
    "car": {"default_length_m": 4.3},
    "suv": {"default_length_m": 4.7},
    "pickup": {"default_length_m": 5.3},
    "bus": {"target_triangles": 24_000, "default_length_m": 12.0},
    "building": {
        "target_triangles": 10_000,
        "max_triangles": 20_000,
        "texture_resolution": 2048,
    },  # large surfaces need texels
    "road": {"target_triangles": 4_000},
    "bridge": {"target_triangles": 10_000, "max_triangles": 20_000},
    "sign": {"target_triangles": 1_500, "max_triangles": 3_000, "texture_resolution": 512},
    "prop": {"target_triangles": 3_000, "max_triangles": 5_000},
    "street_furniture": {"target_triangles": 3_000, "max_triangles": 5_000},
    "household_object": {"target_triangles": 3_000, "max_triangles": 5_000},
}

_REGISTRY: dict[str, CategoryProfile] = {}


def register_profile(profile: CategoryProfile) -> None:
    """Add or replace the profile for one category id (the category must exist in ``assets.taxonomy``)."""
    get_category(profile.category)
    _REGISTRY[profile.category] = profile


def get_profile(category_id: str) -> CategoryProfile:
    if category_id in _REGISTRY:
        return _REGISTRY[category_id]
    cat = get_category(category_id)
    base = _GROUP_DEFAULTS.get(cat.group, _GROUP_DEFAULTS["other"])
    prof = replace(base, category=cat.id, **_OVERRIDES.get(cat.id, {}))
    if not cat.available:
        prof = replace(prof, supported=False)
    return prof


def all_profiles() -> list[CategoryProfile]:
    return [get_profile(c.id) for c in CATEGORIES]
