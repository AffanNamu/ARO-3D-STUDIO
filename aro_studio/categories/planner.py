"""Generation planning (engineering spec sections 4 and 13): from a request, decide HOW to build the object before building it.

The planner is the first of the spec's logical modules (the "design planning agent"): a plain function with a clear input and output,
no model. It picks one strategy:

* ``procedural_template``: a hand-built parametric model exists for the category (keke, TITAN 480 truck) and the request asks for it,
  or there is no photo. Clean parts, flat materials, separate wheels; colours and size from the photo or the user.
* ``ai_reconstruct``: photo to 3D with the configured engine, then the Studio's chain: clean-up, mesh doctor, UVs, bake, LODs,
  collision, validation.
* ``not_supported_yet``: the category has no pipeline yet (characters). Reported as the spec's "Not supported yet" state, never
  attempted with a pipeline built for something else.
* ``requires_user_input``: nothing to build from (no photo and no template).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from aro_studio.categories.profiles import get_profile

# the spec's section 13 workflow; for each stage, the Studio module that does it ("" = not built yet)
WORKFLOW: list[tuple[str, str]] = [
    ("Prompt and reference understanding", "imaging.validate / imaging.matting / imaging.cleanup"),
    ("Object classification", "assets.taxonomy (chosen by the user)"),
    ("Design and geometry planning", "categories.planner"),
    ("Generation strategy selection", "categories.planner"),
    ("Geometry generation", "engines.* (AI) or vehicles.* (templates)"),
    ("Component assembly", "vehicles.* (templates only)"),
    ("Topology refinement", "geometry.ops + geometry.doctor"),
    ("UV generation", "textures.uv"),
    ("Material generation", "materials.library (presets per category)"),
    ("Texture generation", "textures.bake / texturing.texel_projection"),
    ("Detail refinement", ""),
    ("Rendering", "utils.render (CPU preview)"),
    ("Automated QA", "validation.engine (53 rules, incl. UV quality)"),
    ("Visual inspection", "quality.looks (multi-view, automatic)"),
    ("Automatic repair", "geometry.doctor (bounded rounds)"),
    ("Final validation", "validation.engine"),
    ("GLB export", "export.gltf"),
    ("Export reopening and verification", "export.verify"),
]


@dataclass
class GenerationPlan:
    category: str
    strategy: str  # procedural_template | ai_reconstruct | not_supported_yet | requires_user_input
    state: str  # the spec's task state for the plan: Planning | Not supported yet | Requires user input
    template: str | None
    settings: dict[str, Any]
    stages: list[dict[str, str]]
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def plan_generation(
    category_id: str, *, has_reference_image: bool, prefer_template: bool = False, template: str | None = None
) -> GenerationPlan:
    prof = get_profile(category_id)
    notes = list(prof.notes)
    settings = {
        "target_triangles": prof.target_triangles,
        "max_triangles": prof.max_triangles,
        "texture_resolution": prof.texture_resolution,
        "min_texel_density_px_m": prof.min_texel_density_px_m,
        "target_texel_density_px_m": prof.target_texel_density_px_m,
        "mesh_doctor_rebuild": prof.allow_rebuild,
        "default_length_m": prof.default_length_m,
    }
    stages = [{"stage": s, "module": m, "status": "available" if m else "not built yet"} for s, m in WORKFLOW]
    if not prof.supported:
        return GenerationPlan(category_id, "not_supported_yet", "Not supported yet", None, settings, stages, notes)
    chosen = template if template in prof.templates else (prof.templates[0] if prof.templates else None)
    if template and template not in prof.templates:
        notes.append(
            f"template '{template}' does not exist for {category_id}; available: {list(prof.templates) or 'none'}"
        )
    if chosen and (prefer_template or not has_reference_image):
        notes.append(
            "hand-built template: clean separate parts and flat materials; colours and size come from the photo or the user"
        )
        return GenerationPlan(category_id, "procedural_template", "Planning", chosen, settings, stages, notes)
    if not has_reference_image:
        return GenerationPlan(
            category_id,
            "requires_user_input",
            "Requires user input",
            None,
            settings,
            stages,
            [*notes, "send a photo of the object (a template exists only for: keke, heavy truck)"],
        )
    if chosen:
        notes.append(
            f"a hand-built '{chosen}' template also exists for this category: choose it for a cleaner, rigged model"
        )
    return GenerationPlan(category_id, "ai_reconstruct", "Planning", None, settings, stages, notes)
