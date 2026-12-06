# ARO 3D quality benchmark

The fixed set of objects every 3D change is measured on. The plan, the score and the gates are in
[`docs/cto/08-3d-quality-plan.md`](../../docs/cto/08-3d-quality-plan.md), section 3 and phase 0. The scorer is
`aro_studio/quality/benchmark.py`; the command is `scripts/quality_benchmark.py`.

## The score (0-100 per object)

| Part | Max | How |
|---|---|---|
| Looks like the photo | 40 | CoreBridge's vision review, 0-10, × 4 (passed in through `truth.json`; it costs money, so the scorer does not call it) |
| Silhouette | 15 | overlap of the model and the photo's cut-out at the fitted camera, 0.70 → 0 … 0.95 → 15 |
| Texture coverage | 15 | 15 × the share of the surface the photo really shows (not mirrored, not filled in) |
| Clean geometry | 15 | 15 − 5 per failed check: ground layer, floating pieces, normals, separate wheels (vehicles) |
| Game-ready | 15 | the validator's overall / 100 × 15 |

A score with a part missing (no review, no worker report) is scaled up from the parts measured and marked `partial`. Partial
and full scores are never averaged together. **Gates:** mean ≥ 70 and no object under 50.

## Layout of a run

One folder per object. Photos and models are **not committed** (they can show number plates, people or private places);
only the numbers are, in `results/`.

```
<runs>/<object id>/model.glb     the prepared GLB the worker returned
<runs>/<object id>/photo.png     the photo it was made from (photo.jpg, photo_clean.png also work)
<runs>/<object id>/report.json   the worker's report (optional: without it game-ready is not scored)
<runs>/<object id>/truth.json    {"category": "special_vehicle", "looks": 6}
```

```
python scripts/quality_benchmark.py <runs> --out benchmarks/quality/results/<date>-<commit>.json
```

`category` is an ARO category id (`aro_studio/assets/taxonomy.py`); it decides the vehicle-only checks. `looks` is optional.

## The 24 objects

Vehicles: keke napep, saloon car, minibus (danfo), motorcycle (okada), pickup, truck. Furniture: plastic chair, wooden
table, sofa, office chair. Props: jerrycan, generator, water tank, crate, barrel, gas cylinder. Buildings and street: kiosk,
small bungalow, bus-stop shelter, street lamp, road sign, bench. Hard cases: a dark glossy car, a branded cooler.

Photos are owner-supplied or properly licensed, phone quality, with busy backgrounds. Making the 24 runs costs about US$5
(GPU plus clean-up and reviews) and needs RunPod credit.

## Results so far

| File | What | Mean | Min | Gates |
|---|---|---|---|---|
| `results/2026-12-06-baseline-keke.json` | 2 keke runs made before phases 1, 2, 4 and 5 were deployed | 60.1 (1 full) | 60.1 | fail |

The keke baseline: run 1 scores **60.1** (looks 24/40 from the 6/10 review, silhouette 13.1, coverage 1.7, geometry 10,
game-ready 11.3); run 2 scores 55.3, partial (no report). Both lose 5 points to the ground disc (phase 4 removes it), and
coverage is the weakest part: one photo shows about 11-12% of the surface.
