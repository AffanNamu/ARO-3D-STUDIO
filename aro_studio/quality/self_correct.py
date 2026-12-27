"""Self-correction (engineering spec sections 6 and 8): score the result, repair only what scored badly, check again, keep the best.

The loop is bounded and never makes a result worse:

1. Validate the version and score it on the spec's eight dimensions (``quality.spec_score``).
2. Pick one repair (``REPAIRS``): for a critical failure first, else for the costliest weak dimension's checks. A failed check
   with no automatic repair (the size was never confirmed, the wheels are fused into the body) goes to ``needs_human`` instead.
3. Run that repair as new Studio versions, then the steps it invalidates (a geometry repair re-bakes the texture from the version
   before it and rebuilds collision and LODs).
4. Validate and score again. Keep the new version only when it has fewer critical failures, or as many and a higher score before
   the critical cap (``is_better``); otherwise discard it. Either way the repair is not tried again. Critical failures are repaired
   first, because they cap the score.
5. Stop after ``max_rounds`` repairs (default 4), or when nothing repairable is left.

Every round is reported (before, after, kept or discarded, seconds). Nothing is deleted: discarded versions stay in the asset's
history like any other version.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aro_studio.core.errors import StudioError
from aro_studio.quality.spec_score import SpecScore, spec_score

TEXTURE_STEPS = (512, 1024, 2048)  # 4096 stays a person's choice: on CPU a 4096 bake takes minutes


@dataclass(frozen=True)
class Repair:
    name: str
    fixes: tuple[str, ...]  # validator rule ids it can clear
    what: str  # one line for the report


REPAIRS: tuple[Repair, ...] = (
    Repair(
        "geometry_repair",
        ("G003", "G004", "G005", "G007", "G008", "G009", "G010"),
        "mesh doctor (merge, clean, close, rebuild if needed), then re-bake, collision and LODs",
    ),
    Repair(
        "decimate_to_budget", ("G006",), "decimate to the category's triangle target, then re-bake, collision and LODs"
    ),
    Repair(
        "rebake_textures", ("T005", "T006", "T007", "T008"), "new UV unwrap and texture bake from the current colours"
    ),
    Repair("raise_texture_resolution", ("T009",), "bake at the next texture size (up to 2048)"),
    Repair("rebuild_lods", ("L001", "L002", "L003", "L004", "L005", "L006", "L007"), "rebuild the LOD chain"),
    Repair("rebuild_collision", ("C001", "C002", "C003", "C004"), "rebuild collision"),
    Repair("reset_pivot", ("U006",), "move the pivot to the ground centre, then collision and LODs"),
    Repair("prune_materials", ("M004",), "remove materials no part uses"),
)
REPAIR_FOR_RULE = {rid: r for r in REPAIRS for rid in r.fixes}

# failed checks no automatic step can fix, with what a person does about each
HUMAN_ACTION = {
    "U008": "give the real length (the size is a placeholder)",
    "U001": "check the scale in metres",
    "U002": "check which way is up and forward",
    "V002": "the wheels are not separate parts: give a vehicle specification or split them in a 3D tool",
    "V003": "axles need separate wheels first",
    "V004": "wheels and axles need separate parts first",
    "V005": "pivots need separate moving parts first",
    "V001": "vehicle set-up is missing: give a vehicle specification",
    "M001": "the model has no materials",
    "M002": "assign a material to every part",
    "M003": "fix the material values",
    "M005": "the vehicle needs its material types (body, glass, tyre, metal)",
    "U003": "rename parts to Unity-safe names",
    "U004": "fix the part hierarchy",
    "U007": "the GLB dry-run export failed: see the export report",
    "T001": "a texture file is missing",
    "T002": "a material points to a missing texture",
}


def _failed(validation: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in validation.get("checks") or [] if c["status"] in ("failed", "warning")}


def plan_repair(
    score: SpecScore, validation: dict[str, Any], tried: set[str], *, texture_resolution: int
) -> Repair | None:
    """The one repair to try next. Critical failures first (they cap the score), then the costliest weak dimension's checks."""

    def usable(rid: str) -> Repair | None:
        rep = REPAIR_FOR_RULE.get(rid)
        if rep is None or rep.name in tried:
            return None
        if rep.name == "raise_texture_resolution" and texture_resolution >= TEXTURE_STEPS[-1]:
            return None
        return rep

    for rid in score.critical:
        if rep := usable(rid):
            return rep
    for dim in score.weak():
        for rid in [*dim.failed, *dim.warned]:
            if rep := usable(rid):
                return rep
    return None


def is_better(new: SpecScore, old: SpecScore) -> bool:
    """Fewer critical failures wins; with as many, a higher score before the cap wins (a capped total cannot show progress)."""
    if len(new.critical) != len(old.critical):
        return len(new.critical) < len(old.critical)
    return new.uncapped > old.uncapped + 0.05


def needs_human(validation: dict[str, Any]) -> list[str]:
    out = []
    failed = {rid: c for rid, c in _failed(validation).items() if c["status"] == "failed"}
    no_vehicle = "V001" in failed or "V002" in failed  # every later vehicle check follows from these two: say it once
    for rid, chk in failed.items():
        if rid in REPAIR_FOR_RULE or (no_vehicle and rid.startswith("V") and rid not in ("V001", "V002")):
            continue
        out.append(f"{rid} {chk['title']}: {HUMAN_ACTION.get(rid, chk.get('message', 'check it by hand'))}")
    return out


def _texture_size(scene: Any) -> int:
    sizes = [t.width for t in scene.manifest.textures]
    return max(sizes) if sizes else 0


def run_self_correction(
    processing: Any,
    version_id: str,
    category: str,
    *,
    config: Any = None,
    max_rounds: int = 4,
    target_triangles: int | None = None,
    allow_rebuild: bool = True,
    max_shape_change: float = 0.015,
    looks: float | None = None,
    skip: frozenset[str] | set[str] = frozenset(),
    start_validation: dict[str, Any] | None = None,
    time_budget_s: float | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the loop on a validated version. ``config`` is the ``ValidationConfig`` the pipeline validated with.

    Returns the best version (``best_version_id``, possibly the one passed in), the score before and after, every round, the
    checks fixed and the checks a person still has to look at. ``skip`` names repairs not to try (the pipeline skips the
    geometry repair: its mesh doctor ran minutes earlier with the same limits). No new round starts after ``time_budget_s``."""
    assets = processing.assets
    if config is None:
        from aro_studio.validation.engine import profile_config

        config = profile_config(category)

    def validate(vid: str) -> tuple[dict[str, Any], SpecScore]:
        val = processing.validation.validate_version(vid, config)
        return val, spec_score(val, category, looks=looks)

    def step(op: str, vid: str, params: dict[str, Any]) -> str:
        return processing.run(op, vid, params)["version_id"]

    def downstream(vid: str, before: str, *, bake: bool, size: int) -> str:
        scene = assets.load_scene(before)
        if bake and scene.manifest.textures:
            vid = step(
                "textures",
                vid,
                {"action": "bake", "resolution": size, "source_version_id": before, "max_faces": 25_000},
            )
        if scene.manifest.colliders:
            vid = step("collision", vid, {})
        if scene.manifest.lods:
            vid = step("lod", vid, {})
        if bake and scene.manifest.textures:
            vid = step("materials", vid, {})  # a new bake leaves the old material unused: drop it
        return vid

    def apply(rep: Repair, vid: str) -> str:
        scene = assets.load_scene(vid)
        size = _texture_size(scene) or 1024
        if rep.name in ("geometry_repair", "decimate_to_budget"):
            ext = scene.combined().extents
            tris = target_triangles or sum(p.triangle_count for p in scene.manifest.parts)
            steps: list[dict[str, Any]]
            if rep.name == "geometry_repair":
                steps = [
                    {"op": "remove_degenerate"},
                    {"op": "remove_duplicate_faces"},
                    {"op": "merge_vertices", "params": {"positions_only": True}},  # the texture is re-baked below
                    {
                        "op": "mesh_doctor",
                        "params": {
                            "max_rounds": 3,
                            "target_faces": tris,
                            "allow_rebuild": allow_rebuild,
                            "max_shape_change": max_shape_change,
                        },
                    },
                    {"op": "fix_normals"},
                ]
            else:
                steps = [
                    {"op": "decimate", "params": {"target_faces": tris, "stages": 5}},
                    {"op": "remove_non_manifold"},
                    {"op": "fill_holes", "params": {"max_hole_edges": 60}},
                    {"op": "fix_normals"},
                ]
            # repairs move the surface a little: keep the length the version had, and keep it standing on the ground
            steps += [
                {"op": "scale", "params": {"length_m": float(ext[2]), "axis": "Z"}},
                {"op": "set_pivot", "params": {"mode": "ground_center"}},
            ]
            new = step("geometry", vid, {"steps": steps})
            return downstream(new, vid, bake=True, size=size)
        if rep.name in ("rebake_textures", "raise_texture_resolution"):
            if rep.name == "raise_texture_resolution":
                size = next((s for s in TEXTURE_STEPS if s > size), size)
            new = step(
                "textures", vid, {"action": "bake", "resolution": size, "source_version_id": vid, "max_faces": 25_000}
            )
            return step("lod", new, {}) if scene.manifest.lods else new
        if rep.name == "rebuild_lods":
            return step("lod", vid, {})
        if rep.name == "rebuild_collision":
            return step("collision", vid, {})
        if rep.name == "prune_materials":
            return step("materials", vid, {})
        if rep.name == "reset_pivot":
            new = step("geometry", vid, {"steps": [{"op": "set_pivot", "params": {"mode": "ground_center"}}]})
            return downstream(new, vid, bake=False, size=size)
        raise ValueError(f"unknown repair {rep.name}")

    if (
        start_validation is not None
    ):  # the caller just validated this version with the same config: no need to do it twice
        start_val, start = start_validation, spec_score(start_validation, category, looks=looks)
    else:
        start_val, start = validate(version_id)
    best_vid, best_val, best = version_id, start_val, start
    tried: set[str] = set(skip)
    rounds: list[dict[str, Any]] = []
    started = time.perf_counter()
    stopped_by_time = False
    for i in range(max(0, int(max_rounds))):
        if time_budget_s is not None and time.perf_counter() - started > time_budget_s:
            stopped_by_time = True
            break
        size = _texture_size(assets.load_scene(best_vid))
        rep = plan_repair(best, best_val, tried, texture_resolution=size)
        if rep is None:
            break
        tried.add(rep.name)
        if progress:
            progress(f"Self-correction round {i + 1}: {rep.what}")
        t0 = time.perf_counter()
        entry: dict[str, Any] = {
            "round": i + 1,
            "repair": rep.name,
            "what": rep.what,
            "score_before": best.total,
            "uncapped_before": best.uncapped,
        }
        try:
            new_vid = apply(rep, best_vid)
            val, sc = validate(new_vid)
        except StudioError as e:
            entry.update(kept=False, error=e.message, seconds=round(time.perf_counter() - t0, 1))
            rounds.append(entry)
            continue
        better = is_better(sc, best)
        entry.update(
            version_id=new_vid,
            score_after=sc.total,
            uncapped_after=sc.uncapped,
            kept=better,
            seconds=round(time.perf_counter() - t0, 1),
            fixed=sorted(set(_failed(best_val)) - set(_failed(val))),
            new_problems=sorted(set(_failed(val)) - set(_failed(best_val))),
        )
        rounds.append(entry)
        if better:
            best_vid, best_val, best = new_vid, val, sc
    return {
        "start_version_id": version_id,
        "best_version_id": best_vid,
        "changed": best_vid != version_id,
        "before": start.to_dict(),
        "after": best.to_dict(),
        "validation": best_val,
        "rounds": rounds,
        "stopped_by_time_budget": stopped_by_time,
        "fixed": sorted(set(_failed(start_val)) - set(_failed(best_val))),
        "remaining": sorted(_failed(best_val)),
        "needs_human": needs_human(best_val),
    }
