# 12 · Self-correction and the spec score (engineering spec Phase 5, CPU part)

Status 2026-12-21: built and tested on CPU. Code: `aro_studio/quality/spec_score.py` (the score), `aro_studio/quality/self_correct.py`
(the loop), the `self_correct` step in `aro_studio/processing/ai_pipeline.py`. Tests: `tests/test_self_correction.py`. Benchmark:
`scripts/self_correct_benchmark.py`.

## The score (spec 8)

Eight dimensions, each 0-100, weighted by the category's profile (spec defaults below). Each validator rule belongs to exactly one
dimension (`RULE_DIMENSION`; a test keeps the map complete). Credit as in the validator: pass 1, warning 0.6, fail 0, weighted by
severity (critical 5, major 3, minor 1).

| Dimension | Weight | Measured from |
|---|---|---|
| Geometry integrity | 15 | G001-G004, G007-G010 (readable, manifold, clean, closed, one piece, no crossing faces) |
| Topology suitability | 15 | G005, G006 (normals, triangle budget), L001-L007 (LOD chain), C002 (cheap collision) |
| Proportional accuracy | 20 | U001, U002, U006, U008 (scale, axes, pivot, size confirmed), V006-V008, V010; the photo outline overlap when given |
| Material quality | 10 | M001-M005, U005 |
| UV and texture quality | 10 | T001-T009 (files, formats, UV range, overlap, stretch, texel density) |
| Detail completeness | 10 | V001-V005, V009 (the parts the category needs as parts) |
| Visual quality | 15 | a looks rating (human or `quality.looks`) only; otherwise "not measured" |
| Export integrity | 5 | U003, U004, U007 (names, hierarchy, dry-run GLB), C001, C003, C004 |

A dimension with nothing to measure is left out and the total is rescaled and marked `partial`. Any critical failure caps the total
at 49; `uncapped` keeps the number before the cap so the loop can still see progress under it.

## The loop (spec 6)

1. Validate and score.
2. Pick one repair: a critical failure first, else the costliest weak dimension (weight x points missing).
3. Run it as new versions, plus what it invalidates (a geometry repair re-bakes the texture from the version before it, rebuilds
   collision and LODs, and drops the material the old bake left unused).
4. Validate and score again. Keep it only with fewer critical failures, or as many and a higher uncapped score. Never retry a repair.
5. At most 4 rounds. Checks no step can fix go to `needs_human` with what a person does (give the real size, split the wheels).

| Repair | Clears |
|---|---|
| geometry_repair (weld, mesh doctor, normals, keep length, re-ground) | G003-G005, G007-G010 |
| decimate_to_budget | G006 |
| rebake_textures / raise_texture_resolution (up to 2048) | T005-T008 / T009 |
| rebuild_lods / rebuild_collision / reset_pivot / prune_materials | L001-L007 / C001-C004 / U006 / M004 |

In the pipeline the loop skips the geometry repair (the mesh doctor ran minutes earlier with the same limits), never raises a
texture size or changes a triangle count the person chose, reuses the validation it was handed, and starts no round after 90 s
(`self_correct_budget_s`). With nothing to repair it adds no measurable time (test truck on CPU: 119.5 s off, 118.8 s on).

Nothing is deleted: a discarded try stays in the asset's history. The pipeline runs the loop after validation (option
`self_correct`, on by default) and reports `quality_score`, `self_correction` (rounds, fixed, remaining) and the score line in
`needs_human`. If the loop fails, the validated version stands.

## Measured (21 Dec, CPU)

See `aro-renders/phase5-self-correction-2026-12-21/` (results.json and one sheet per model).

| Model | Score before -> after | Before the cap | Repairs kept | Time |
|---|---|---|---|---|
| Test prop, hole punched and collision removed | 98.4 -> 99.6 | same | collision, geometry (hole closed) | 7 s |
| Keke template (hand-built, no collision or LODs yet) | 49.0 -> 98.0 | 86.8 -> 98.0 | collision, LODs, unused material | 8 s |
| Keke from 19 Dec as shipped (TRELLIS.2) | 49.0 -> 49.0 | 60.5 -> 76.4 | collision, pivot, geometry, LODs | 118 s |

The 19 Dec keke stays capped at 49 because its wheels are fused into the body (V001-V003, critical): no automatic step can split
them, so the loop names that for a person. Under the cap it fixed eight checks (C001, G005, G008, G009, L002-L004, U006). The
template's shape is unchanged; it gained collision and LODs. Visual quality is "not measured" in all three (no looks model on CPU).

Full CPU suite: 554 passed, 1 old local setup failure (the `jwt` packaging check, which passes in CI).

## Fixed on the way

* Welding for hole filling kept UV seams split, so on a textured mesh every seam looked like a hole and the doctor refused its own
  repair. `merge_vertices(positions_only=True)` welds across seams; the loop uses it only before a re-bake.
* The first push timed out 2 CI test jobs: in the pipeline the loop re-ran the mesh doctor and re-baked a 1024 texture the test
  had chosen at 2048. Both are now skipped (above).
* The first loop compared capped totals: on a model with a critical failure every repair looked useless (49 -> 49) and was dropped.

## Not done yet

* Visual quality needs the looks model (GPU) or a person's rating; detail on non-vehicles is not measured.
* Repairs that need a person (separate wheels, real size, part names) are reported, not attempted.
