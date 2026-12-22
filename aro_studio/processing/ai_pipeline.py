"""Automatic post-reconstruction pipeline for a single-mesh, vertex-coloured raw asset (e.g. TripoSR output).

Every step is an ordinary processing operation that creates a NEW immutable version; the raw reconstruction is never
touched. Decisions a machine cannot make are NOT guessed silently: they are recorded in ``needs_human`` (e.g. which end of
the vehicle is the front, wheel/axle positions). Nothing here fabricates a vehicle specification.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from aro_studio.core.errors import StudioError
from aro_studio.processing.service import ProcessingService


@dataclass
class AIPipelineOptions:
    up: str | None = None  # source axis that is "up"; None → engine hint (+Z for TripoSR native)
    forward: str | None = (
        None  # source axis that is the vehicle's front; None → longest horizontal axis, sign UNCONFIRMED
    )
    forward_hint: str | None = (
        None  # the end the reference photo shows (detected at generation time): taken as the front
    )
    length_m: float = 6.5  # real-world length along the forward axis
    length_supplied: bool = False  # True only when a person gave the real size; otherwise the size is an ASSUMPTION
    width_m: float | None = (
        None  # real-world width / height, ONLY when a person supplies them (never guessed): the model's depth is
    )
    height_m: float | None = (
        None  # an estimate from one view, so these stretch the reconstruction to the stated proportions
    )
    auto_align_yaw: bool = (
        True  # square the footprint up with the axes (single-view output is often yawed); skipped if forward is given
    )
    smooth_iterations: int = (
        40  # Taubin smoothing of the full-resolution mesh before decimation (0 = off); deviation is reported
    )
    target_triangles: int = 24_000  # decimation target (UV unwrapping is limited to 25,000 triangles per atlas)
    texture_resolution: int = 1024
    fill_holes_edges: int = 200
    vehicle_spec: dict | None = None  # artist-supplied VehicleSpec JSON (never generated automatically)
    component_map: dict | None = None
    lod: bool = True
    tri_budget: int | None = None
    validation_intersections: bool = False
    reference: Any = None  # PIL RGBA cut-out of the source image: geometry-only engines get their colour projected from it (never serialised)
    symmetric_projection: bool | None = None  # mirror the seen side onto the unseen one; None = yes for vehicles only
    photo_overlay: bool = True  # the engine painted the whole object: lay the photo's own detail over the part the photo saw squarely (never mirrored)
    bake_normals: bool = (
        False  # transfer the dense mesh's fine detail into a normal map (for engines with accurate dense geometry)
    )
    remove_ground: bool = (
        True  # cut a ground disc/plate the engine added under the object (never for buildings, roads, bridges)
    )
    protect_thin_parts: bool = True  # smooth thin parts (mirrors, poles, legs) less, so they keep their shape
    explicit_settings: frozenset[str] = (
        frozenset()
    )  # settings the person chose: the category profile never changes these
    self_correct: bool = True  # after validation: score on the spec's 8 dimensions, repair weak ones, keep the best (quality.self_correct)
    self_correct_rounds: int = 4  # at most this many repairs, one per round
    self_correct_budget_s: float = 90.0  # no new repair round starts after this many seconds
    category_profile: bool = (
        True  # fill settings still at their defaults from the category's profile (categories.profiles)
    )
    mesh_doctor: bool = (
        True  # after decimation: inspect, repair, re-check (geometry.doctor); rebuilds a closed shell only when needed
    )
    keep_engine_texture: bool = (
        True  # a FINISHED textured model (Tripo, Meshy, Rodin...): keep its mesh and maps, only cut triangles
    )
    max_simplify_deviation: float = (
        0.01  # the cut may move the surface at most this share of the diagonal (99th percentile), else it is skipped
    )


REAL_BASE_CATEGORIES = frozenset({"building", "road", "bridge"})  # their flat base is part of the object


@dataclass
class StepRecord:
    step: str
    status: str  # PASS | FAIL
    seconds: float
    version_id: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)


def step_timings(steps: list[StepRecord]) -> dict[str, Any]:
    """Where the time went (engineering spec section 11): seconds and share per step, slowest first, and the process's peak
    memory so far (resident set, MB; Linux and macOS)."""
    total = sum(s.seconds for s in steps)
    ordered = sorted(steps, key=lambda s: -s.seconds)
    rows: list[dict[str, Any]] = [
        {"step": s.step, "seconds": round(s.seconds, 2), "share": round(s.seconds / total, 3) if total else 0.0}
        for s in ordered
    ]
    peak_mb = None
    try:
        import resource
        import sys

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_mb = round(
            rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024, 1
        )  # bytes on macOS, KB on Linux
    except (ImportError, OSError):  # pragma: no cover - Windows has no resource module
        pass
    return {
        "total_s": round(total, 2),
        "steps": rows,
        "slowest": rows[0]["step"] if rows else None,
        "peak_rss_mb": peak_mb,
    }


def _has_colours(assets, version_id: str) -> bool:
    """Whether the engine's mesh carries its own colours: vertex colours, or a base-colour texture with UVs."""
    from aro_studio.textures.pipeline import part_colours

    scene = assets.load_scene(version_id)
    return any(part_colours(scene, name, probe=True) for name in scene.meshes)


def default_up_axis(provenance) -> str:
    """Native up axis of a raw mesh, from the engine's documented orientation hint (+Y for imported/glTF meshes)."""
    detected = getattr(provenance, "native_up", None)
    if detected:  # judged from the reference image at generation time (aro_studio.quality.fidelity.detect_up_axis)
        return str(detected)
    if (
        getattr(provenance, "source", None) == "ai_reconstruction"
        and getattr(provenance, "engine_id", None) == "triposr"
    ):
        return "+Z"
    return "+Y"


def choose_axes(extents: np.ndarray, opts: AIPipelineOptions) -> tuple[str, str, list[str]]:
    """Return (up, forward, needs_human). ``forward`` sign is a guess unless the caller supplied it."""
    notes: list[str] = []
    up = opts.up or "+Z"
    if opts.up is None:
        notes.append(
            "up axis taken from the engine hint (TripoSR native +Z, inferred from upstream source; confirm visually)"
        )
    if opts.forward:
        return up, opts.forward, notes
    names = "XYZ"
    up_i = names.index(up[1])
    horizontal = [i for i in range(3) if i != up_i]
    fwd_i = max(horizontal, key=lambda i: extents[i])
    hint = opts.forward_hint
    if hint and len(hint) == 2 and hint[1] == names[fwd_i] and hint[0] in "+-":
        notes.append(
            f"front taken as the end the photo shows ({hint}, found by comparing the model's colours with the photo from both "
            "ends): if the photo shows the BACK of the object, re-run with --forward set the other way"
        )
        return up, hint, notes
    fwd = "+" + names[fwd_i]
    notes.append(
        f"forward axis guessed as the longest horizontal extent ({fwd}); WHICH END IS THE FRONT cannot be determined automatically - review the 6-view renders and re-run with --forward if reversed"
    )
    return up, fwd, notes


def _photo_camera(steps: list[StepRecord]) -> dict[str, float] | None:
    """The camera the reference photo was matched at (texel projection in the bake), in the final model's frame: the bake runs
    after the last rotation, so the thumbnail can be rendered from where the photo was taken."""
    for st in reversed(steps):
        for g in (st.detail.get("report") or {}).get("groups", []) or []:
            views = (g.get("texel_projection") or {}).get("views") or []
            if views:
                v = views[0]
                return {
                    "azimuth_deg": float(v["azimuth_deg"]),
                    "elevation_deg": float(v["elevation_deg"]),
                    "silhouette_iou": float(v.get("silhouette_iou", -1.0)),
                }
    return None


def apply_category_profile(opts: AIPipelineOptions, category: str) -> tuple[AIPipelineOptions, dict[str, Any]]:
    """Settings the caller left at their defaults take the category profile's value (engineering spec section 3).

    Anything set explicitly wins. Returns the new options and what was taken from the profile (reported in the result)."""
    from dataclasses import fields, replace

    from aro_studio.categories.profiles import get_profile

    try:
        prof = get_profile(category)
    except StudioError:
        return opts, {}
    defaults = {f.name: f.default for f in fields(AIPipelineOptions)}
    changes: dict[str, Any] = {}

    def untouched(name: str) -> bool:
        return name not in opts.explicit_settings and getattr(opts, name) == defaults[name]

    if untouched("target_triangles") and prof.target_triangles != opts.target_triangles:
        changes["target_triangles"] = min(prof.target_triangles, 25_000)  # the UV unwrap limit
    if untouched("texture_resolution") and prof.texture_resolution != opts.texture_resolution:
        changes["texture_resolution"] = prof.texture_resolution
    if opts.tri_budget is None:
        changes["tri_budget"] = prof.max_triangles
    if not opts.length_supplied and opts.length_m == defaults["length_m"] and prof.default_length_m:
        changes["length_m"] = prof.default_length_m
    applied = {
        "category": category,
        **changes,
        "allow_rebuild": prof.allow_rebuild,
        "max_shape_change": prof.max_shape_change,
    }
    applied["min_texel_density_px_m"] = prof.min_texel_density_px_m
    applied["target_texel_density_px_m"] = prof.target_texel_density_px_m
    return replace(opts, **changes), applied


def run_ai_pipeline(
    processing: ProcessingService,
    assets,
    raw_version_id: str,
    opts: AIPipelineOptions | None = None,
    *,
    progress: Callable[[float, str], None] | None = None,
    check_cancel: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Run the full chain, report step progress, and stop at the first recorded failure."""
    opts = opts or AIPipelineOptions()
    if check_cancel:
        check_cancel()
    raw_scene = assets.load_scene(raw_version_id)
    profile_applied: dict[str, Any] = {}
    if opts.category_profile:
        opts, profile_applied = apply_category_profile(opts, str(raw_scene.manifest.category))
    ext = np.asarray(raw_scene.combined().extents)
    up, fwd, needs_human = choose_axes(ext, opts)
    from aro_studio.assets.taxonomy import get_category

    try:
        group = get_category(raw_scene.manifest.category).group
    except StudioError:
        group = "other"
    if not opts.length_supplied:
        needs_human.append(
            f"real-world size is not recoverable from a single image: the model was scaled to {opts.length_m:g} m along "
            "its forward axis as a PLACEHOLDER - enter the true length and re-run before using it for dimensions"
        )
    steps: list[StepRecord] = []
    cur = raw_version_id
    total_steps = (
        6 + int(opts.lod) + int(opts.self_correct) + (2 if opts.vehicle_spec is not None or group == "vehicles" else 0)
    )
    completed_steps = 0

    def announce(message: str) -> None:
        if check_cancel:
            check_cancel()
        if progress:
            progress(min(0.97, 0.03 + 0.92 * completed_steps / total_steps), message)

    def advance(message: str) -> None:
        nonlocal completed_steps
        completed_steps += 1
        if progress:
            progress(min(0.98, 0.03 + 0.92 * completed_steps / total_steps), message)

    def run(name: str, op: str, params: dict[str, Any], source: str | None = None) -> bool:
        """Run one operation on the current version (or on ``source``, an earlier one); a success becomes the current version."""
        nonlocal cur
        announce(name)
        t = time.perf_counter()
        try:
            r = processing.run(op, source or cur, params)
        except StudioError as e:
            steps.append(StepRecord(name, "FAIL", time.perf_counter() - t, None, {"error": e.to_dict()}))
            advance(f"{name} failed")
            return False
        except Exception as e:  # noqa: BLE001
            steps.append(StepRecord(name, "FAIL", time.perf_counter() - t, None, {"error": f"{type(e).__name__}: {e}"}))
            advance(f"{name} failed")
            return False
        vid = r.get("version_id") if op != "validate" else None
        if vid and op != "validate":
            cur = vid
        steps.append(StepRecord(name, "PASS", time.perf_counter() - t, vid or cur, r))
        advance(f"{name} complete")
        return True

    # an engine that returns a TEXTURED mesh (TRELLIS.2): its UV seams split vertices, so the clean-up below would see every seam as a
    # hole (and cap it), smoothing would tear the seams open, and rebuilding faces drops the texture. So the clean-up works on geometry
    # welded across seams, and the colour is baked from a copy of the raw mesh moved into the same frame, texture intact.
    raw_textured = _has_colours(assets, raw_version_id) and any(
        getattr(m.visual, "kind", None) == "texture" for m in raw_scene.meshes.values()
    )
    # a finished textured model from a strong engine is better than anything the clean-up and re-bake below can make of it (seen on
    # Tripo and TRELLIS.2 output, aro-renders 2026-12-19c and 2026-12-21): move it into the game frame, cut its triangles keeping the
    # UVs so its own maps stay valid, and skip smoothing, hole filling, the mesh doctor, projection and the re-bake
    keep_route = raw_textured and opts.keep_engine_texture
    prep_steps: list[dict[str, Any]] = [{"op": "orient", "params": {"up": up, "forward": fwd}}]
    category = str(raw_scene.manifest.category)
    if opts.remove_ground and category not in REAL_BASE_CATEGORIES:
        # before the turn and the scale: a ground plate wider than the object sets both (the Dec 21 keke from our own engine stood
        # on a plate made from the photo's floor shadow: the turn followed the plate and put the keke 45 degrees off). The cut only
        # drops triangles, so a finished model keeps its UVs and maps: it runs in the keep route too
        prep_steps.append({"op": "remove_ground"})
    if opts.auto_align_yaw and not opts.forward:
        prep_steps.append({"op": "align_yaw"})
    prep_steps.append({"op": "scale", "params": {"length_m": opts.length_m, "axis": "Z"}})
    if opts.width_m is not None or opts.height_m is not None:
        prep_steps.append({"op": "fit_dimensions", "params": {"width_m": opts.width_m, "height_m": opts.height_m}})
    prep_steps += [
        {"op": "set_pivot", "params": {"mode": "ground_center"}},
        {"op": "remove_invalid"},
        {"op": "merge_vertices", "params": {"positions_only": raw_textured}},
        {"op": "remove_degenerate"},
        {"op": "remove_duplicate_faces"},
        {"op": "remove_small_components", "params": {"min_face_ratio": 0.01}},
        {"op": "fix_normals"},
        {"op": "fill_holes", "params": {"max_hole_edges": opts.fill_holes_edges}},
    ]
    if opts.smooth_iterations > 0:
        # low-pass the iso-surface noise at FULL resolution (before decimation, so facets are not baked in); the raw version is untouched
        prep_steps += [
            {
                "op": "smooth",
                "params": {"iterations": int(opts.smooth_iterations), "protect_thin": opts.protect_thin_parts},
            }
        ]
    frame_ops = {"orient", "align_yaw", "remove_ground", "scale", "fit_dimensions", "set_pivot"}
    colour_source: str | None = None
    if keep_route:
        ok = run(
            "geometry: orient + scale + pivot (a finished textured model: no clean-up, its mesh and maps stay as made)",
            "geometry",
            {"steps": [s_ for s_ in prep_steps if s_["op"] in frame_ops]},
        )
    else:
        ok = run("geometry: orient + scale + pivot + cleanup + fill holes + smooth", "geometry", {"steps": prep_steps})
    geo_record = steps[-1] if steps else None
    if ok and raw_textured and not keep_route:
        # the same frame steps (deterministic on the same input), nothing else: the engine's texture stays exactly as it was
        t_cs = time.perf_counter()
        try:
            colour_source = processing.run(
                "geometry", raw_version_id, {"steps": [s_ for s_ in prep_steps if s_["op"] in frame_ops]}
            )["version_id"]
            steps.append(
                StepRecord(
                    "textures: keep the engine's texture in the model's frame (colour source for the bake)",
                    "PASS",
                    time.perf_counter() - t_cs,
                    colour_source,
                    {},
                )
            )
        except StudioError as e:
            steps.append(
                StepRecord(
                    "textures: keep the engine's texture in the model's frame (colour source for the bake)",
                    "FAIL",
                    time.perf_counter() - t_cs,
                    None,
                    {"error": e.to_dict()},
                )
            )
            colour_source = None
    if geo_record is not None:
        details = ((geo_record.detail.get("report") or {}).get("step_details")) or {}
        yaw = details.get("align_yaw")
        if yaw is not None:
            needs_human.append(
                f"footprint aligned to the axes by rotating {yaw['yaw_deg']:+.1f} deg about the up axis (long side = forward, footprint {yaw['footprint_long_m']:.3g} x {yaw['footprint_short_m']:.3g})"
                if yaw.get("aligned")
                else f"footprint NOT yaw-aligned: {yaw.get('reason', 'not applicable')}"
            )
        ground = details.get("remove_ground")
        if ground is not None and ground.get("found"):
            needs_human.append(
                f"a ground disc/plate under the object was REMOVED ({sum(ground['removed_triangles'].values()):,} triangles, "
                f"covering {ground['layer_cover']:.0%} of the footprint): check that no real base was cut"
            )
        fit = details.get("fit_dimensions")
        if fit is not None:
            needs_human.append(
                "proportions were STRETCHED to the supplied width/height (distortion vs a uniform scale: "
                f"{fit['distortion_vs_uniform']}): this is not what the model predicted, and a stretch of the height changes wheel roundness"
            )
        elif opts.width_m is None and opts.height_m is None:
            needs_human.append(
                "width and height relative to the length are the model's estimate from ONE view and are often wrong (often too stubby): "
                "supply the real width/height to correct the proportions"
            )
    if keep_route:
        cleaned = cur
        if ok:
            cur = _keep_textured_model(assets, opts, cur, run, steps, needs_human)
    else:
        photo_projection: dict[
            str, Any
        ] = {}  # set when colour came from the reference: the bake then projects it texel by texel too
        if ok and opts.reference is not None and not raw_textured and not _has_colours(assets, cur):
            symmetric = (group == "vehicles") if opts.symmetric_projection is None else opts.symmetric_projection
            projected = run(
                "textures: project the reference image onto the geometry",
                "textures",
                {"action": "project_reference", "reference": opts.reference, "symmetric": symmetric},
            )
            if projected:
                photo_projection = {"reference": opts.reference, "symmetric": symmetric}
                rep_p = (steps[-1].detail.get("report") or {}).get("projected") or [{}]
                needs_human.append(
                    "the engine returned geometry only: colour was PROJECTED from the reference photo "
                    f"(seen {rep_p[0].get('seen_fraction', 0):.0%}, mirrored {rep_p[0].get('mirrored_fraction', 0):.0%}, "
                    f"filled {rep_p[0].get('filled_fraction', 0):.0%}). Everything not seen is inferred; check the far side and the roof"
                )
            else:
                needs_human.append(
                    "projecting the reference colours failed (see the step detail): the mesh has no colour"
                )
        elif ok and opts.reference is not None and opts.photo_overlay:
            # the engine's own colours stay wherever the photo did not see the surface squarely; the bake projects the photo over the rest
            # (texel_projection blends it with the engine's texture by how squarely each texel was seen). Mirroring would copy the seen
            # side's lettering onto the other side, so it is off here.
            photo_projection = {"reference": opts.reference, "symmetric": False}
        cleaned = cur
        ok = ok and run(
            "geometry: decimate for texturing",
            "geometry",
            {
                "steps": [
                    {"op": "decimate", "params": {"target_faces": opts.target_triangles, "stages": 5}},
                    # quadric decimation can pinch a closed surface (edges shared by 3+ triangles): repair, close the specks, re-orient
                    {"op": "remove_non_manifold"},
                    {"op": "fill_holes", "params": {"max_hole_edges": 60}},
                    {"op": "fix_normals"},
                    # what the light fixes leave (open double sheets, faces crossing each other, loose bits): the doctor repairs it in at most
                    # 3 rounds and keeps a round only when it lowers the defect score and moves the surface less than 1.5% of the model's size
                    *(
                        [
                            {
                                "op": "mesh_doctor",
                                "params": {
                                    "max_rounds": 3,
                                    "target_faces": opts.target_triangles,
                                    "allow_rebuild": profile_applied.get("allow_rebuild", True),
                                    "max_shape_change": profile_applied.get("max_shape_change", 0.015),
                                },
                            }
                        ]
                        if opts.mesh_doctor
                        else []
                    ),
                    # smoothing and decimation shift the surface a little: restore the exact requested length, then re-ground so the
                    # wheels/base sit exactly on Y=0
                    {"op": "scale", "params": {"length_m": opts.length_m, "axis": "Z"}},
                    # that uniform rescale moves a supplied width/height off its value again: re-fit them so all three are what the user gave
                    *(
                        [{"op": "fit_dimensions", "params": {"width_m": opts.width_m, "height_m": opts.height_m}}]
                        if opts.width_m is not None or opts.height_m is not None
                        else []
                    ),
                    {"op": "set_pivot", "params": {"mode": "ground_center"}},
                ]
            },
        )
        if ok and opts.mesh_doctor and steps:
            doc = (((steps[-1].detail.get("report") or {}).get("step_details")) or {}).get("mesh_doctor") or {}
            for part, rep in (doc.get("parts") or {}).items():
                det = rep.get("details") or {}
                b = (det.get("diagnosis_before") or {}).get("summary") or {}
                a = (det.get("diagnosis_after") or {}).get("summary") or {}
                if det.get("status") in ("improved", "clean") and det.get("rounds"):
                    needs_human.append(
                        f"mesh doctor repaired '{part}' ({det['status']}): pieces {b.get('pieces')} -> {a.get('pieces')}, holes "
                        f"{b.get('holes')} -> {a.get('holes')}, crossing face pairs {b.get('crossing_pairs')} -> {a.get('crossing_pairs')}"
                    )
                needs_human.extend(f"mesh doctor, '{part}': {w}" for w in rep.get("warnings") or [])
        if ok and opts.target_triangles > 25_000:
            needs_human.append("target_triangles exceeds the 25,000-triangle UV unwrap limit; texture baking will fail")
        if ok:
            textured = run(
                "textures: unwrap + bake colour from the cleaned full-resolution mesh (which carries the raw vertex colours)",
                "textures",
                {
                    "action": "bake",
                    "resolution": opts.texture_resolution,
                    "source_version_id": colour_source or cleaned,
                    "max_faces": 25_000,
                    "bake_normals": opts.bake_normals,
                    **photo_projection,
                },
            )
            ok = textured
            baked = (steps[-1].detail.get("report") or {}) if textured else {}
            for tp in (g.get("texel_projection") for g in baked.get("groups", [])):
                if not tp:
                    continue
                if tp.get("failed"):
                    needs_human.append(
                        f"projecting the photo texel by texel failed ({tp['failed']}): the vertex-colour bake was kept"
                    )
                else:
                    needs_human.append(
                        f"photo projected texel by texel: {tp['observed_share']:.0%} of the surface seen in the photo, "
                        f"{tp['mirrored_share']:.0%} mirrored from it, {tp['filled_share']:.0%} kept from the vertex-colour bake"
                    )
            if textured and not baked.get("groups"):
                # the step "succeeded" but baked nothing (e.g. the mesh had lost its colours): never present that as a texture
                reasons = (
                    "; ".join(str(x.get("reason")) for x in baked.get("skipped", [])) or "no texture group was produced"
                )
                steps[-1].status = "SKIPPED"
                needs_human.append(
                    f"texture baking produced NO texture ({reasons}): the prepared mesh has no baked colour"
                )
            if not textured and opts.target_triangles <= 25_000:
                ok = True
                # Texturing is optional: keep going with untextured geometry rather than discarding a usable mesh.
                # (A target above the unwrap limit is a configuration error and still stops the run.)
                steps[-1].status = "SKIPPED"
                needs_human.append(
                    "texture baking failed (see the step detail): the prepared mesh has NO baked colour texture. "
                    "Geometry, collision, LODs and validation continued without it"
                )
    if opts.vehicle_spec is not None:
        ok = ok and run(
            "vehicle: artist-supplied specification",
            "vehicle",
            {"spec": opts.vehicle_spec, "component_map": opts.component_map},
        )
        ok = ok and run("rig: pivots and hierarchy", "rig", {})
    else:
        if group == "vehicles" and ok:
            # find the wheels in the geometry; a model whose wheels are fused into the body is reported, not failed
            if run("vehicle: find the wheels and axles automatically", "vehicle", {"auto": True}):
                found = steps[-1].detail.get("report") or {}
                needs_human.append(
                    f"vehicle set up AUTOMATICALLY: {found.get('wheels')} wheels on {found.get('axles')} axles "
                    f"({found.get('drive_configuration')}). Assumed, check them: "
                    + "; ".join(found.get("assumptions", []))
                )
                ok = run("rig: pivots and hierarchy", "rig", {})
            else:
                steps[-1].status = "SKIPPED"
                err = steps[-1].detail.get("error")
                why = err.get("message", "no wheels found") if isinstance(err, dict) else str(err)
                needs_human.append(
                    f"automatic vehicle set-up found no separate wheels ({why}): wheels fused into the body - usual for "
                    "single-image AI models - cannot be rigged automatically yet. Supply a vehicle specification, or split the "
                    "wheels off in a 3D tool; validation WILL report NEEDS_REVIEW for a vehicle category"
                )
        elif group == "vehicles":
            pass  # an earlier step failed: the run stops below, nothing to add here
        else:
            needs_human.append(
                "the result is one merged mesh: parts, pivots and hierarchy are not detected automatically (part detection is not implemented)"
            )
    ok = ok and run("collision", "collision", {})
    if opts.lod:
        ok = ok and run("LOD generation", "lod", {})
    validation = None
    val_config = None
    if ok:
        announce("Validation")
        t = time.perf_counter()
        try:
            from aro_studio.validation.engine import ValidationConfig

            val_config = ValidationConfig(
                check_intersections=opts.validation_intersections,
                size_confirmed=opts.length_supplied,
                **({"tri_budget_lod0": opts.tri_budget} if opts.tri_budget else {}),
                **{
                    k: profile_applied[k]
                    for k in ("min_texel_density_px_m", "target_texel_density_px_m")
                    if k in profile_applied
                },
            )
            validation = processing.validation.validate_version(cur, val_config)
            steps.append(
                StepRecord(
                    "validation",
                    "PASS",
                    time.perf_counter() - t,
                    cur,
                    {
                        "status": validation["status"],
                        "overall": validation["overall"],
                        "critical_failures": validation["critical_failures"],
                        "major_failures": validation["major_failures"],
                    },
                )
            )
        except Exception as e:  # noqa: BLE001
            steps.append(
                StepRecord("validation", "FAIL", time.perf_counter() - t, cur, {"error": f"{type(e).__name__}: {e}"})
            )
            ok = False
        advance("Validation complete" if ok else "Validation failed")
    self_correction = None
    if ok and opts.self_correct and validation is not None:
        announce("Self-correction")
        t = time.perf_counter()
        try:
            from aro_studio.quality.self_correct import run_self_correction

            self_correction = run_self_correction(
                processing,
                cur,
                str(raw_scene.manifest.category),
                config=val_config,
                max_rounds=opts.self_correct_rounds,
                target_triangles=opts.target_triangles,
                allow_rebuild=bool(profile_applied.get("allow_rebuild", True)),
                max_shape_change=float(profile_applied.get("max_shape_change", 0.015)),
                # the mesh doctor already ran in the decimation step with these limits: running it again only costs time; and
                # a texture size or triangle count the person chose is never changed by a repair
                skip=frozenset(
                    name
                    for name, cond in (
                        ("geometry_repair", opts.mesh_doctor or keep_route),
                        # a finished textured model keeps its own maps and UVs: no re-bake, no resize, no UV-blind decimation
                        ("rebake_textures", keep_route),
                        ("raise_texture_resolution", keep_route),
                        ("decimate_to_budget", keep_route),
                        ("raise_texture_resolution", "texture_resolution" in opts.explicit_settings),
                        ("decimate_to_budget", "target_triangles" in opts.explicit_settings),
                    )
                    if cond
                ),
                time_budget_s=opts.self_correct_budget_s,
                start_validation=validation,
            )
            if self_correction["changed"]:
                cur = self_correction["best_version_id"]
                validation = self_correction["validation"]
            before, after = self_correction["before"]["total"], self_correction["after"]["total"]
            steps.append(
                StepRecord(
                    "self-correction: score on the spec's 8 dimensions, repair weak ones, keep the best",
                    "PASS",
                    time.perf_counter() - t,
                    cur,
                    {k: v for k, v in self_correction.items() if k != "validation"},
                )
            )
            tried = ", ".join(
                f"{r['repair']} ({'kept' if r.get('kept') else 'discarded'})" for r in self_correction["rounds"]
            )
            needs_human.append(
                f"quality score (spec, 8 dimensions): {before} -> {after}"
                + (f"; repairs tried: {tried}" if tried else "; nothing to repair automatically")
                + (f"; fixed: {', '.join(self_correction['fixed'])}" if self_correction["fixed"] else "")
            )
            needs_human.extend(f"needs you: {line}" for line in self_correction["needs_human"])
        except Exception as e:  # noqa: BLE001  (the loop is an improvement step: the validated version stands if it fails)
            steps.append(
                StepRecord(
                    "self-correction: score on the spec's 8 dimensions, repair weak ones, keep the best",
                    "SKIPPED",
                    time.perf_counter() - t,
                    cur,
                    {"error": f"{type(e).__name__}: {e}"},
                )
            )
            needs_human.append(f"self-correction did not run ({type(e).__name__}): the validated version was kept")
        advance("Self-correction complete")
    final_version = None
    if ok:
        ok = run("finalize", "finalize", {"note": "AI mesh preparation pipeline"})
        final_version = cur
    return {
        "ok": ok,
        "source_axes": {"up": up, "forward": fwd},
        "needs_human": needs_human,
        "raw_version_id": raw_version_id,
        "cleaned_version_id": cleaned,
        "final_version_id": final_version,
        "validation": validation,
        "final_extents_m": [round(float(x), 4) for x in assets.load_scene(cur).combined().extents] if ok else None,
        "photo_camera": _photo_camera(steps),
        "category_profile": profile_applied,
        "timings": step_timings(steps),
        "quality_score": (self_correction or {}).get("after"),
        "self_correction": None
        if self_correction is None
        else {k: v for k, v in self_correction.items() if k not in ("validation", "before", "after")}
        | {"score_before": self_correction["before"]["total"], "score_after": self_correction["after"]["total"]},
        "steps": [s.__dict__ for s in steps],
        "options": {k: v for k, v in opts.__dict__.items() if k != "vehicle_spec"},
    }


def _keep_textured_model(
    assets,
    opts: AIPipelineOptions,
    cur: str,
    run: Callable[..., bool],
    steps: list[StepRecord],
    needs_human: list[str],
) -> str:
    """The middle of the route for a finished textured model: cut triangles to the budget keeping the UVs (so the engine's own maps
    stay valid), refuse a cut that moved the surface too far, and keep the maps as made. Returns the version to continue from."""
    from aro_studio.geometry.simplify_uv import available

    start = cur
    scene = assets.load_scene(start)
    tris = scene.triangle_count
    if tris <= opts.target_triangles:
        needs_human.append(
            f"the engine's model is already within the triangle budget ({tris:,} <= {opts.target_triangles:,}): kept as made"
        )
    elif not available():
        needs_human.append(
            f"UV-preserving simplification is not installed (Python package 'meshoptimizer'): the engine's full mesh was kept "
            f"({tris:,} triangles, over the {opts.target_triangles:,} budget) rather than cut by a method that would break its texture"
        )
    elif run(
        "geometry: cut triangles keeping the UVs, so the engine's own maps stay valid",
        "geometry",
        {"steps": [{"op": "simplify_keep_uv", "params": {"target_faces": opts.target_triangles}}]},
    ):
        rec = steps[-1]
        details = ((rec.detail.get("report") or {}).get("step_details")) or {}
        parts = (details.get("simplify_keep_uv") or {}).get("parts") or {}
        dev = max(
            (float((p.get("details") or {}).get("deviation_p99_share", 0.0)) for p in parts.values()), default=0.0
        )
        after = sum(int(p.get("faces_after", 0)) for p in parts.values())
        left = {
            k: sum(
                int((((p.get("details") or {}).get("tidy") or {}).get("defects_after") or {}).get(k, 0))
                for p in parts.values()
            )
            for k in ("non_manifold_edges", "collapsed", "open_edges")
        }
        if dev > opts.max_simplify_deviation:
            rec.status = "SKIPPED"
            rec.detail["reverted"] = (
                f"surface moved {dev:.2%} of the diagonal (limit {opts.max_simplify_deviation:.2%})"
            )
            needs_human.append(
                f"cutting the engine's mesh to {opts.target_triangles:,} triangles moved its surface too far ({dev:.2%} of its size): "
                f"the full mesh was kept ({tris:,} triangles) so it looks as made"
            )
        else:
            cut_id = rec.version_id or cur
            crossings = _uv_chart_crossings(assets.load_scene(start), assets.load_scene(cut_id))
            if crossings > max(20, after // 500):
                # the atlas is too fragmented to cut while keeping UVs (TRELLIS.2's xatlas layout: 13,627 charts on the Dec 22 keke,
                # 1,347 of 40,000 triangles took texture from elsewhere): cut the shape instead and move the model's own maps onto it
                rec.status = "SKIPPED"
                rec.detail["reverted"] = (
                    f"{crossings} triangles joined corners from different UV charts (wrong texture on them)"
                )
                if run(
                    "textures: move the model's own maps onto a lighter mesh (its UV atlas is too fragmented to cut)",
                    "textures",
                    {"action": "transfer", "target_faces": opts.target_triangles},
                    source=start,  # from the engine's own mesh, not the cut just refused
                ):
                    trec = steps[-1]
                    tparts = ((trec.detail.get("report") or {}).get("parts")) or {}
                    after = sum(int(p.get("faces_after", 0)) for p in tparts.values()) or after
                    cur = trec.version_id or cur
                    needs_human.append(
                        f"the engine's UV atlas was too fragmented to cut keeping its UVs ({crossings} triangles would show texture "
                        f"from elsewhere): its shape was cut from {tris:,} to {after:,} triangles without merging thin walls, and its "
                        "own maps were moved onto it texel by texel (no photo)"
                    )
                    if after > opts.target_triangles * 1.15:
                        needs_human.append(
                            f"kept {after:,} triangles, over the {opts.target_triangles:,} budget: cutting further would delete thin "
                            "parts (a number plate, a bumper) or merge the two walls of thin panels; the smaller LOD levels carry the "
                            "budget at a distance"
                        )
                    lost = max((float(p.get("lost_share", 0.0)) for p in tparts.values()), default=0.0)
                    if lost > 0.001:
                        needs_human.append(
                            f"parts may be missing: {lost:.2%} of the engine's surface is more than 0.5% of the model's size away "
                            "from the result; compare it with the raw model"
                        )
                    return _record_kept_maps(assets, cur, steps, needs_human, moved=True)
                needs_human.append(
                    "moving the maps failed (see the step detail): the full mesh was kept, so it looks as made"
                )
                return _record_kept_maps(assets, start, steps, needs_human)
            cur = cut_id
            needs_human.append(
                f"engine's mesh cut from {tris:,} to {after:,} triangles keeping its UVs (surface moved at most {dev:.2%} of its size "
                "for 99% of points); its texture maps are untouched"
            )
            if any(left.values()):
                needs_human.append(
                    f"after the cut (positions welded across UV seams): {left['non_manifold_edges']} edges shared by 3+ triangles, "
                    f"{left['collapsed']} collapsed triangles, {left['open_edges']} open edges, where thin double walls were merged; "
                    "invisible in a render, but a mesh checker reports them"
                )
    else:
        needs_human.append(
            "cutting the engine's mesh failed (see the step detail): the full mesh was kept, so it looks as made"
        )
    return _record_kept_maps(assets, cur, steps, needs_human)


def _uv_chart_crossings(before: Any, after: Any) -> int:
    from aro_studio.geometry.simplify_uv import has_uv
    from aro_studio.textures.transfer import uv_chart_crossings

    total = 0
    for name, m in after.meshes.items():
        src = before.meshes.get(name)
        if src is not None and has_uv(src) and has_uv(m):
            total += uv_chart_crossings(src, m)
    return total


def _record_kept_maps(
    assets: Any, cur: str, steps: list[StepRecord], needs_human: list[str], *, moved: bool = False
) -> str:
    final = assets.load_scene(cur)
    maps = sorted({ch for m in final.manifest.materials for ch in m.textures})
    sizes = sorted({t.width for t in final.manifest.textures})
    label = (
        "textures: the engine's own maps, moved onto the lighter mesh (no photo projection)"
        if moved
        else "textures: keep the engine's own maps as made (no re-bake, no photo projection)"
    )
    steps.append(StepRecord(label, "PASS", 0.0, cur, {"maps": maps, "sizes_px": sizes}))
    needs_human.append(
        f"the engine's own texture maps were {'moved' if moved else 'kept as made'} ({', '.join(maps) or 'none'}; "
        f"{', '.join(map(str, sizes)) or '-'} px): nothing was projected from the photo"
    )
    return cur
