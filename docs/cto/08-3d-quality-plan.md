# 08 · Making every ARO 3D model look right: diagnosis and plan (2026-12-06)

**Who this is for:** the engineer working on this repository, and the agent working on CoreBridge AI (`AffanNamu/corebridge_ai`).
**Scope:** every object ARO 3D makes (vehicles, furniture, props, buildings, street furniture, signs, anything), not one photo.
**Status words:** PASS, PARTIAL, NOT STARTED, as in the rest of `docs/cto/`.

## 1. Where we are, honestly

The owner scores today's models at about **25 / 100** for how they look. The evidence agrees:

* Two live end-to-end runs on 6 December 2026, both from the same photo (a yellow keke napep on a Kano street, with a driver and a
  passenger), went through CoreBridge's new photo clean-up (people and street removed) and then this worker (TripoSG, STANDARD
  preset, RTX 4090, about 170 s of GPU time each).
* **The shape is recognisable:** cabin, canopy, three wheels, seats and correct proportions after `length_m`.
* **The surface is not:** black and grey smears on the back and roof, yellow streaks across the seats, a soft or lost number
  plate, headlights, "Keke Napep" header and side decals.
* CoreBridge's vision review gave both models **6 / 10**, noting a "canopy flattened to a block", "headlights and front
  features heavily degraded", "side decals lost" and "an extra ground plane fragment".
* The worker's own validation: **75.6 / 100, NEEDS_REVIEW**. The vehicle category scored **0 / 10** (wheels fused to the body),
  and G005 failed (inconsistent normals).
* A ground disc came out under the model in both runs: once joined to the wheels, once floating 3 cm below them. CoreBridge now
  removes a floating disc after the worker (`supabase/functions/aro-jobs/model3d_glb.ts` there). A joined one stays.

A competitor's textured image-to-3D costs US$0.375–0.60 (see [03-meshy-competitive-audit](03-meshy-competitive-audit.md)).
We cannot sell 25 / 100 against that.

## 2. Why it looks like this (root causes, ranked by how much they cost us)

Each cause is in this repository; references are to commit `f132e2c`.

| # | Cause | Where | What you see |
|---|---|---|---|
| R1 | **Colour comes from one photo.** TripoSG makes geometry only. `project_reference` colours the mesh from the single reference image. Anything the photo cannot see is **mirrored** (vehicles) or **diffused** from neighbours. | `aro_studio/texturing/projection.py` (whole module; see its docstring, steps 4–5) | The back, the roof, the far side and the underside are guesses: smears, wrong colours, mirrored decals |
| R2 | **Colour is stored per vertex, then baked by "nearest vertex".** The projection writes vertex colours. `bake_color_texture` then fills each texel with the colour of the **nearest source vertex** (`cKDTree.query`, no interpolation). | `aro_studio/textures/bake.py:74–130`; called from `aro_studio/processing/ai_pipeline.py` ("unwrap + bake colour from the cleaned full-resolution mesh") | Texture detail is capped by vertex spacing and comes out blocky. Text, plates, headlights and decals cannot survive, even on the side the photo shows clearly |
| R3 | **The camera is fitted loosely.** The view is the best orthographic silhouette match, then the silhouette's bounding box is stretched onto the cut-out's. A phone photo is perspective, so near and far parts land a few percent off. | `projection.py:87–120`, `aro_studio/quality/fidelity.py:best_view` | Dark pixels (tyres, the dark cabin interior, the matte fringe) are sampled onto bright panels: the black streaks on the sides |
| R4 | **Visibility is tested on points, not surfaces.** A coarse 256² z-buffer of vertices, dilated. | `projection.py:122–131` | Inner surfaces (seats, cabin) take colour from the outer panel in front of them and the reverse: yellow on the seats |
| R5 | **Geometry clean-up misses ground and parts.** `remove_small_components` drops only pieces under 1% of the largest. No ground-plane cut. Wheels stay fused (`vehicles/autorig.py` cannot split them). Smoothing thickens thin parts. | `aro_studio/processing/ai_pipeline.py` (prep steps), `aro_studio/geometry/ops.py:118` | Ground disc, blocky canopy, fused wheels (vehicle checks 0 / 10) |
| R6 | **The thumbnail is untextured** and made before CoreBridge's clean-up. | `aro_worker/runpod_handler.py` (thumbnail), `aro_studio/utils/render.py` | The Library card shows a grey model, sometimes with the disc CoreBridge removed |
| R7 | **Nothing measures quality.** There is no fixed benchmark across object types, so no change can be shown to help or hurt. | (missing) | We find problems one photo at a time |

What is **not** the main cause: TripoSG's geometry. On the keke it was the best part. Changing the engine first would leave
R1–R4 in place, and those decide most of the score.

## 3. What "fixed" means: the quality score

A fixed set of photos, scored the same way on every change. This is built first (phase 0), so every later phase is measured.

**Benchmark set** (`benchmarks/quality/`, 24 objects, owner-supplied or properly licensed photos, phone-quality, one per object):

| Group | Objects |
|---|---|
| Vehicles | keke napep, saloon car, minibus (danfo), motorcycle (okada), pickup, truck |
| Furniture | plastic chair, wooden table, sofa, office chair |
| Props | jerrycan, generator, water tank, crate, barrel, gas cylinder |
| Buildings and street | kiosk, small bungalow, bus-stop shelter, street lamp, road sign, bench |
| Hard cases | a dark glossy object (black car), an object with large text or a logo (branded cooler) |

Photos include a busy background and people, so CoreBridge's clean-up is part of the test. Each object has
`truth.json` with its real length in metres and the category.

**Score per object (0–100)**, computed by `scripts/quality_benchmark.py` (new):

| Part | Weight | How it is measured |
|---|---|---|
| Looks like the photo | 40 | Render the model from the photo's fitted camera and from 5 more views (back, left, right, top three-quarter, front). A vision model compares each render with the photo using the rubric of CoreBridge's `REVIEW_PROMPT` (`aro-jobs/model3d_photo.ts`). This part = mean score × 4 |
| Silhouette | 15 | IoU of the model's silhouette from the fitted camera with the photo's cut-out (`fidelity.py`), scaled from 0.70→0 to 0.95→15 |
| Texture coverage | 15 | Share of texels coloured from a real or generated view, not mirrored or diffused (new report field). 15 × observed share |
| Clean geometry | 15 | No ground disc, no floating pieces, consistent normals, wheels separate for wheeled vehicles: 15 minus 5 per failed check |
| Game-ready | 15 | Validator `overall` / 100 × 15 (LODs, collision, Unity rules) |

**Gates:**
* **Ship ARO 3D out of preview at a mean of 70 or more, with no object under 50.**
* A pull request that lowers the mean by more than 2 points does not merge.
* The vision model gives different scores on repeat runs. Run it 3 times per view and use the median; the run-to-run spread
  is recorded in the report.

Cost of one benchmark run: 24 × (about US$0.10 GPU + about US$0.10 of clean-up, views and reviews) ≈ **US$5**. Run it per
phase, not per commit.

## 4. The plan, phase by phase

Every phase applies to every category. Category-specific behaviour (mirroring, wheels) is switched by the category group,
never by one object.

### Phase 0 · The benchmark (R7). PARTIAL (scorer built, keke baseline recorded; 24-object set not yet run)

* `benchmarks/quality/<id>/photo.jpg` + `truth.json`; `scripts/quality_benchmark.py` runs the full CoreBridge → worker path
  (or the worker directly with an already-cleaned photo) and writes `benchmarks/quality/results/<date>-<commit>.json` and a
  contact sheet of renders.
* Record today's score as the baseline before changing anything.
* **Done when:** the baseline is committed, with the score per object and the mean.

**Built (2026-12-06):**

* `aro_studio/quality/benchmark.py`: `score_object` scores one finished model (the prepared GLB) against its photo with
  the five parts of section 3. The camera is `texturing.camera.fit_camera`; coverage is the observed share from the texel
  projection; the clean-geometry checks are `geometry.ground.find_ground_layer`, floating pieces (distance to the other
  pieces' surfaces, both ways, over 2% of the diagonal), winding consistency and, for vehicles, the worker's wheel note.
  `summarise` gives the mean, minimum and gates and never mixes partial scores with full ones.
* `scripts/quality_benchmark.py <runs> --out results.json` scores a folder of runs; `benchmarks/quality/README.md`
  gives the layout. Photos and models are not committed, only numbers.
* `tests/test_quality_benchmark.py` (5 tests): silhouette scale, floating pieces, a clean box scoring well and a ground
  plate costing 5 points, partial scaling, gates.
* **Baseline** (`benchmarks/quality/results/2026-12-06-baseline-keke.json`), two keke runs made before phases 1, 2, 4 and
  5 were deployed: run 1 **60.1/100** (looks 24 from the 6/10 review, silhouette 13.1, coverage 1.7, geometry 10,
  game-ready 11.3); run 2 55.3, partial (no worker report). Both fail the ground check; coverage is the weakest part.

**Differs from the plan above:** "looks" is passed in (CoreBridge's review score), not rendered and judged 3 × 6 views by
the scorer, because that costs money; the 24-object set needs owner photos and about US$5 of RunPod credit.

**Still to do for PASS:** collect the 24 photos, run them through the deployed worker, record the full baseline.

### Phase 1 · Texture straight from the photo, per texel (R2, R3, R4). The biggest win without any new model. PARTIAL (built, not yet deployed)

Replace "photo → vertex colours → nearest-vertex bake" with "photo → texels" on the final, unwrapped mesh. New module
`aro_studio/texturing/texel_projection.py`:

1. **Unwrap first.** Decimate, then unwrap with xatlas (`textures/uv.py:unwrap_jointly`) as now.
2. **Texel samples.** Rasterise every triangle in UV space to get, for every texel, its 3D position **and its interpolated
   normal**. `textures/bake.py:rasterize_uv_positions` already gives positions; extend it to return the face index and
   barycentrics.
3. **Camera.** Fit per view: azimuth, elevation and a 2D similarity (scale and offset) by maximising silhouette IoU on the
   full-resolution mesh. Start from `fidelity.best_view`, then refine with Nelder–Mead. A weak-perspective term (focal length)
   is phase 2.
4. **Visibility on surfaces.** Build a depth map per view by rasterising the mesh's triangles (not points) at the photo's
   resolution, capped at 1024 px on the long side. A texel is visible when its depth is within a small tolerance of the map.
5. **Sample the photo bilinearly** at each visible texel's projected position. Weight each sample by:
   * `facing²`, where `facing = n · v`;
   * distance from the cut-out's edge (no weight within 4 px, full weight from 16 px), which kills the matte fringe and the
     dark-edge smears;
   * the view's own weight (the user's photo 1.0, a generated view 0.6; see phase 3).
6. **Blend** all views per texel by weight. Keep the most-weighted view where one dominates by 3 times, so detail is not
   averaged away.
7. **Fill what no view saw.** For symmetric groups only (vehicles), mirror at texel level. Then fill the rest from the
   nearest coloured texels **in 3D**, not in UV (so UV seams do not leak). Then dilate the padding as now.
8. **Report** `observed`, `mirrored` and `filled` shares per texel. This replaces the vertex shares in `needs_human`, and the
   benchmark's coverage part reads it.

Keep `project_reference` for meshes that have no UVs, and as the fallback when the new path fails.
**Acceptance:**
* Unit tests on synthetic meshes with known cameras:
  * a cube with six differently coloured faces seen from 6 views gives each face its colour (≥ 98% of texels within ΔE 5);
  * a 1-pixel checkerboard decal survives at 2048²;
  * nothing leaks through occluders.
* The keke benchmark object shows a readable plate area and header band.
* The mean benchmark score rises.

**Built (2026-12-06):**
* `aro_studio/texturing/texel_projection.py` implements steps 2–8 above. The camera is `fidelity.best_view` (a given camera or a
  ±35° hint for generated views is accepted). Visibility uses a face-index buffer (the mesh's triangles drawn nearest-last in the
  photo's pixel space) plus a plane test, not a depth map. The edge weight runs from 3 px (none) to 14 px (full).
* It runs **on top of** the old bake instead of replacing it. `textures/pipeline.py:bake_scene_textures(views=…)` first bakes
  the vertex colours as before, then lays the photo over that texture. A texel the photo saw squarely takes the photo's colour.
  A texel seen at a grazing angle or near the cut-out's edge is blended. A texel no photo saw, nor its mirror image, keeps the
  old bake exactly. The model is therefore never worse than before where the photo says nothing. If the projection fails for
  any reason, the old texture is kept and the reason is reported in `texel_projection.failed`.
* `ai_pipeline.py` passes the reference photo, plus the vehicle symmetry flag, to the bake whenever the colour came from the
  photo, which means every geometry-only engine, TripoSG included. `needs_human` reports the observed, mirrored and kept shares.
* Tests: `tests/test_texel_projection.py` (6 tests). Each side of a cube takes its photo's colour (≥ 98% of texels within 12/255).
  A 6 px stripe survives at 1024². Nothing leaks through an occluder. With a base texture, unseen texels stay byte-identical.
  Mirroring copies only what was observed. Bad inputs are refused.
* Evidence on the keke run (LOD0, 2048², CPU, 34 s): the number plate became readable ("KN 421 KNR"), along with the headlights
  and the side decals. 15% of the surface was observed, 40% mirrored and 45% kept. The silhouette IoU was 0.875 at az 46°, el 11°.
  The back is unchanged, because no photo shows it; phase 3 is what fixes that.

**Still to do for PASS:** deploy a new worker image (see "Deploying a worker change" below), then run the benchmark (phase 0).

### Phase 2 · Camera registration that matches a real phone photo (R3). PARTIAL (built, not yet deployed; edge-map scoring not started)

* Add focal length and distance (a weak-perspective then perspective camera) to the fit, scored by silhouette IoU plus the
  distance between edge maps (Canny on the photo vs the rendered normal discontinuities).
* Reject a view whose final IoU is under 0.80 and say so in the report, instead of projecting a misaligned photo.
* **Acceptance:** on the benchmark, the mean IoU at the fitted camera rises, and the score's silhouette part rises.

**Built (2026-12-06), `aro_studio/texturing/camera.py`:**
* `fit_camera` starts from `fidelity.best_view` (orthographic). It then also tries perspective cameras at 6, 4 and 3 object
  radii, over ±8° of azimuth and −9…+6° of elevation, and refines the winner in 1° steps.
* The texel projection uses the fitted camera throughout: the 2D fit, the per-texel view direction for facing and
  visibility, and depth order in the face-index buffer.
* A view whose best overlap is under 0.80 is **not projected**; it is reported as `rejected`. With no usable view the bake keeps
  the vertex-colour texture.
* Keke, run 2: the overlap went from 0.875 (orthographic, az 46°, el 11°) to **0.887** (perspective at 6 radii, az 42°, el
  4°). The texture now lines up well enough for the green "Keke Napep" header band and its flag to appear on the front. The
  observed share fell from 15% to 12%, because the lower camera sees less of the top.
* Tests: `tests/test_camera_fit.py` (4). The test photos come from the independent `utils.render` perspective renderer: a
  close-up gets a perspective camera and a higher overlap than orthographic; a far photo stays near orthographic; a ring
  cut-out is rejected.
* **Not started:** scoring by edge maps (Canny on the photo against the rendered creases).


### Phase 3 · More views of the same object (R1). The step that removes the guessed sides

**CoreBridge side** (`aro-jobs`, using the hosted image-editing model it already uses: Qwen Image Edit 2511, Apache-2.0,
US$0.02 per image):

1. From the cleaned photo, generate **4 views** of the same object on the same plain background: back, left side, right side,
   and a high three-quarter view (for roofs and tops).
   * Prompt template: "the same <subject>, identical in every detail, seen from <view>".
   * Size: `editSizeFor` the photo.
   * Seed: fixed per job.
2. Check each view with the vision model:
   * same object;
   * colours and markings consistent;
   * nobody in it;
   * the requested side;
   * no new text invented.
   Drop a failing view; never block the job on it.
3. Send them with the photo in **schema_version 2**:

```json
{
  "schema_version": 2,
  "image": { "data_b64": "…", "sha256": "…", "bytes": 0, "content_type": "image/png" },
  "views": [
    { "data_b64": "…", "sha256": "…", "bytes": 0, "content_type": "image/png",
      "view": "back", "azimuth_hint_deg": 180, "elevation_hint_deg": 10, "source": "generated" }
  ]
}
```

   * `image` stays the photo that drives geometry; TripoSG is single-image.
   * `views` only colour the surface.
   * Schema 1 requests keep working unchanged.

**Worker side:**

* Accept `views` (at most 6; same size and type checks as `image`; cut out with the same matting).
* Register each view with phase 2, seeded by its hint (search ±35° around it), and project it in phase 1 with weight 0.6.
* Where the photo sees a texel well, the photo wins. Where it does not, the generated views fill in, and mirroring is only the
  last resort.
* Record per texel whether its colour came from the photo, a generated view, a mirror or a fill. Report the shares in
  `report.json` and in the asset meta CoreBridge saves.
* **Honest labelling:** "parts of the surface were painted from AI-generated views of the object". CoreBridge shows this.

**Risks and how they are handled:**

| Risk | How it is handled |
|---|---|
| The editing model invents details (extra text, different wheels) | The vision check, the lower weight, and the photo's priority |
| Logos and text appear mirrored on generated sides | The vision check asks about text; for text-heavy objects, prefer fill over a view that adds text |
| The cost | See section 6 |

**Acceptance:**
* On the benchmark, texture coverage from real or generated views rises from today's single-view share (about 35–45% seen)
  to ≥ 85%.
* The "looks like the photo" part rises on the back, left, right and top renders.

### Phase 4 · Geometry clean-up for every object (R5). PARTIAL (ground cut and thin parts built, not yet deployed; wheels not started)

In the worker, before LODs and collision, so the thumbnail, the collision hull and every LOD agree:

* **Ground cut.** Fit a plane to the lowest 3% of the surface. If a broad, thin region lies there, extending past the object's
  contact points (wheels, legs, base), cut it at the contact height and remove floating pieces under it.
  * Skip for buildings and road pieces, whose base is real.
  * Report the area removed.
* **Keep thin parts thin.** Make `smooth_iterations` adaptive: fewer iterations where the local thickness is small, measured
  with a quick ray cast along the inverse normal.
* **Wheels (wheeled vehicles only).** Find wheel candidates as near-cylindrical regions at the ground contact points; the
  `vehicles/autorig.py` heuristics are the start. Split them into separate parts with a cap, so rigging and the vehicle
  checks can pass.
  * This is the hardest item. Ship the ground cut and thin parts first.
* **Normals.** Re-orient faces consistently after every cut (G005).
* **Acceptance:** the "clean geometry" part of the score is 15 for every non-vehicle, and ≥ 10 for vehicles.

**Built (2026-12-06), `aro_studio/geometry/ground.py`:**
* **Ground cut** (`remove_ground` scene step, run right after `orient`/`align_yaw` and before `scale`, so a disc wider than
  the object cannot set its length). It looks at the model from above in thin slices of 1% of its height. A ground layer is
  a slice at the very bottom that covers at least 25% of the footprint, at most 6% of the height thick, with the next 4
  slices at most 40% as full. That means wheels or legs, then air. Everything below the layer's top is removed, plus any
  loose piece left at ground level.
  * Not cut: a real flat base, because walls rise from it (a crate or a cabinet on a plinth); objects standing on legs or
    wheels; flat objects (height under 15% of the length). Buildings, roads and bridges never get the step.
  * Checked on both keke runs. Run 1's disc, fused to the wheels (which CoreBridge's after-the-fact remover could not
    touch), is cut at 3.5% of the height (848 triangles); run 2's separate disc is cut at 4.5% (1,222 triangles).
  * `needs_human` reports how many triangles were removed.
* **Thin parts:** `smooth(protect_thin=True)` smooths rod-like parts at 20% strength (mirror stalks, poles, legs, handles).
  A rod is found by stepping inwards (the far side is close) and then sideways (the surface wraps around). Thin flat panels
  keep full smoothing: on the keke about 80% of the surface is thinner than 1.5 cm, and protecting all of it would switch
  smoothing off.
* Tests: `tests/test_ground.py` (11).
* **Not started:** splitting fused wheels.


### Phase 5 · Thumbnail and previews that show the real model (R6). PARTIAL (built, not yet deployed)

* Render the thumbnail **textured**, from the photo's fitted camera, after every clean-up step (`render_asset_scene(...,
  textured=True)` exists).
* Also return a 4-view contact sheet. CoreBridge uses it for the Library card and for its review, which then judges the
  textured model instead of a grey one.
* Once phase 4 ships, CoreBridge's `removeGroundPieces` becomes a safety net that should find nothing.
* **Acceptance:** CoreBridge's review runs on the textured render, and the Library card shows colour.

**Built (2026-12-06):**
* `utils/render.py:render_textured` is a small z-buffer renderer with perspective-correct UVs. It samples the texture per pixel,
  where the old renderer used one grey per triangle. `aro_worker/headless.py:_previews` renders:
  * the 512 px thumbnail from the camera the photo was matched at. The pipeline result now carries `photo_camera` from the
    texel projection;
  * a 1024 px 2×2 sheet: front, right, back, left.
  * Together they take about 11 s on CPU.
* The sheet travels back as the inline file `views`. In inline mode it is dropped before the raw mesh when space is short. The
  storage-URL contract's fixed file set is unchanged.
* CoreBridge checks the sheet's checksum, saves it as `views.png` and records `meta.views_path`. Its review already compares
  the photo with the thumbnail, so it now judges the textured model from the photo's angle. Deleting a 3D asset now also
  deletes its thumbnail, views, report and cleaned photo.
* Tests: `tests/test_previews.py` (4) and `tests/cloud/test_direct_test.py` (views inline). In CoreBridge: `model3d_test.ts`
  and `assets_test.ts`.


### Phase 6 · Engine bake-off (later, only if the benchmark says geometry is the limit). NOT STARTED

`scripts/engine_bakeoff.py` exists. Run it on the benchmark after phases 1–5. Licence position:

* **TRELLIS.2:** evaluation only while its export imports nvdiffrast (see `aro_worker/engines/trellis2.py`).
* **Hunyuan3D 2.x:** Tencent community licence, same territory limits as today.

Do not switch engines on one photo's result.

## 5. Order, owners and size

| Phase | Where | Depends on | Rough size | Effect on the score (expected) |
|---|---|---|---|---|
| 0 Benchmark | this repo (script); photos from the owner | – | 2–3 days | baseline |
| 1 Texel projection | this repo | 0 | 4–6 days | large: sharp detail where the photo sees |
| 2 Camera fit | this repo | 1 | 2–3 days | medium: no smears from misalignment |
| 3 More views | CoreBridge (views, checks, schema 2) + this repo (accept, register, project) | 1, 2 | 4–5 days | largest: the unseen sides stop being guesses |
| 4 Geometry clean-up | this repo | 0 | 3–5 days (wheels more) | medium |
| 5 Textured thumbnail | this repo + CoreBridge | 1 | 1 day | how it is perceived in the Library |
| 6 Bake-off | this repo | 0–5 | 2 days + GPU | unknown until measured |

Phases 1, 2 and 4 need no new external service and no GPU change. They can be built and unit-tested on CPU, then proven with
one benchmark run.

**Deploying a worker change:**
1. Merge to the default branch.
2. The `worker-image.yml` workflow publishes `ghcr.io/<owner>/aro-worker:<tag>`.
3. Point the `aro-worker` RunPod endpoint (`1qb5fomdnuwz58`) at the new tag. This is the owner's step, or the agent's with
   the owner's approval.
4. Run the benchmark.
5. If the score drops, point the endpoint back at the previous tag.

## 6. Cost and price

Per model, after phase 3:

| Item | Cost |
|---|---|
| GPU, warm / cold start | $0.065 / $0.18 |
| CoreBridge photo check + clean-up + clean check + review | $0.031 |
| 4 generated views + 4 checks | $0.08 + $0.016 |
| Extra worker CPU time for texel projection | about 10–30 s on the GPU worker: ≤ $0.01 |
| **Total** | **≈ $0.20 warm, ≈ $0.31 cold** |

At 80 credits (₦614 per model on the cheapest pack, about US$0.36 at ₦1,700), the worst case (cold start, model made twice,
15% failures, ≈ US$0.45) would lose money. **Move ARO 3D to 100 credits when phase 3 ships.** Recompute with the numbers the
benchmark measures, in CoreBridge's `docs/ARO_3D.md` ("Price and profit").

## 7. Contracts that must not break

* Schema 1 requests and results keep working; `views` is optional.
* Result files and checks are unchanged: inline files with SHA-256, `engine.test_double`, GLB with `Raw_Mesh_LOD0..3`,
  `Collision/COL_Hull`, `extras.aro_lod`, `extras.aro_collider`. CoreBridge's viewer depends on these extras to show only
  LOD0.
* New report fields are additive:
  * `texture.observed_share`, `texture.generated_share`, `texture.mirrored_share`, `texture.filled_share`;
  * `views_used[]`, each with its fitted camera and IoU;
  * `geometry.ground_removed_area_m2`.
* Licences: Qwen Image Edit 2511 is Apache-2.0 and runs in CoreBridge as a hosted call, so nothing new enters this
  repository's runtime. No non-commercial matting or rasteriser (BRIA RMBG, nvdiffrast, nvdiffrec) may be imported. The
  phase 1 rasteriser is our own numpy code, as `textures/bake.py` already is.

## 8. Definition of done (ARO 3D leaves preview)

1. The benchmark mean is ≥ 70, with no object under 50; the results file is committed.
2. Every phase 1–5 acceptance above is met, with its test or its benchmark evidence.
3. CoreBridge shows the photo-preparation, generated-view and review facts on each model, and the price is recomputed.
4. The ARO 3D terms are published (CoreBridge `docs/legal/ARO_3D_TERMS.md`).
