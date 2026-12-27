# 11 · Build rules per category (engineering spec Phase 4, CPU part)

Status 2026-12-21: built and tested on CPU. Code: `aro_studio/categories/profiles.py` (one profile per category),
`aro_studio/categories/planner.py` (picks the build route), `apply_category_profile` in `aro_studio/processing/ai_pipeline.py`,
the default validator config in `aro_studio/validation/engine.py`, and `GET /api/categories/{id}/plan`. Tests:
`tests/test_category_profiles.py`.

## What a profile holds (spec 3)

| Field | Used by |
|---|---|
| `target_triangles`, `max_triangles` | decimation target; validator budget G006 |
| `texture_resolution`, texel density floor and target | colour bake; UV rule T009 |
| `allow_rebuild`, `max_shape_change` | mesh doctor (may it rebuild a closed shell, and how far may the surface move) |
| `templates` | planner: hand-built model available (keke, TITAN 480) |
| `separate_parts_needed` | rig expectations (wheels for vehicles) |
| `default_length_m` | placeholder size when nobody gives one (still flagged as a placeholder) |
| `quality_weights` | spec section 8 defaults; change only with a written reason |

Group defaults: vehicles 24,000 / 50,000 triangles and a 2048 texture; environment 8,000 / 10,000; objects 5,000 / 8,000; characters
"not supported yet". Per-category changes sit in `_OVERRIDES`, each with its reason. Budgets follow published real-time guidance
(neural4d.com polygon count guide, read 2026-12-21: vehicles 10k-50k, environment 1k-10k, props 0.5k-5k), kept toward the low end
because the game ships as WebGL. Adding a category means `register_profile(...)`, not a pipeline change.

## Rule: the person's settings win

A profile fills only settings the person did not choose. `/api/convert` now sends `target_triangles` and `texture_resolution` to the
job only when the form has them; the job records them in `AIPipelineOptions.explicit_settings`, and the profile never changes those,
even when the chosen value equals the old default. The Studio UI always sends its texture choice, so the UI's choice wins there.
The pipeline result has `category_profile`: what the profile set for this run.

## Planner (spec 4 and 13)

| Situation | Route |
|---|---|
| Category has no pipeline (characters) | `not_supported_yet`, never attempted with a vehicle pipeline |
| Template exists and the person asks for it, or no photo | `procedural_template` (keke, TITAN 480) |
| Photo | `ai_reconstruct`: engine, clean-up, mesh doctor, UVs, bake, LODs, collision, validation |
| No photo and no template | `requires_user_input` |

A template asked for a category that lacks it is reported, not invented. The plan also lists the spec's 18 workflow stages and which
Studio module does each; "Detail refinement" is marked "not built yet".

## Measured

* Full CPU suite: 527 passed before the new tests, plus 17 new tests passing.
* A 2048 texture bake hit the 300 s test limit (345 s for a test truck on CPU). A profiler (py-spy) showed two thirds of the time in
  one nearest-neighbour search (mirroring colours to the unseen side). Bounding that search to its 1.5% reach gives the same result
  and cut the 2048 run to 114 s (1024: 107 s to 96 s). Vehicle tests still send 1024 explicitly to keep CI quick.
* The keke at 2048 was 249 px/m after the mesh doctor (doc 10), still under the 512 target. 2048 is the right default for vehicles;
  meeting 512 needs 4096 or tighter UV packing, which is Phase 6 work (GPU bake).

## Not done yet

* The Studio UI does not yet read `/api/categories/{id}/plan` to pre-fill its texture and triangle fields.
* The procedural route is chosen by the planner but `/api/convert` still always runs the photo route; wiring a "use template" button
  is the next step.
* Characters stay "not supported yet".
