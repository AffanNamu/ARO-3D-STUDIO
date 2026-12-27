# 09 · Mesh doctor: inspect, repair, re-check (engineering spec Phase 2)

Status 2026-12-20: **built and tested on CPU, not yet on the RunPod worker.** Code: `aro_studio/geometry/doctor.py`; tests:
`tests/test_mesh_doctor.py`; benchmark: `scripts/mesh_doctor_benchmark.py`.

## Why

The Studio already found geometry defects (`geometry/inspect.py`, the validator) but exported the model anyway with NEEDS_REVIEW. The
best AI keke of 19-20 Dec, measured on its LOD0 (23,349 triangles) with the seam vertices welded, had 142 separate pieces, 150 holes,
1,199 open edges, inconsistent winding and 12,383 pairs of faces cutting through each other. TRELLIS.2 and single-view engines return
open, doubled sheets; the light fixes (fill holes, smoothing) fray them and decimation makes them cross.

## What it does

| Step | Function | What |
|---|---|---|
| Inspect | `diagnose` | A ranked defect list (critical, major, minor), each with what fixes it: `light_repair`, `rebuild` or `needs_user`. Self-intersections are rated by share of faces: over 0.2% major, over 5% critical. A weighted score (0 = clean) |
| Light repair | `light_repair` | Existing ops: remove invalid, degenerate and duplicate faces, over-shared edges, holes up to 60 edges, winding |
| Rebuild | `rebuild_closed_shell` | Voxelise (about 260 voxels on the long side), grow one voxel, fill the inside, smooth, marching cubes, pull each vertex back onto the original surface, simplify with manifold3d (keeps the surface closed) to the triangle budget, light Taubin smoothing |
| Loop | `run_doctor` | At most 3 rounds (1 to 5). A round is kept only if it lowers the defect score. A rebuild is kept only if the surface moved less than 1.5% of the model's longest side (95th percentile, both ways). Every round is reported |
| Pipeline | `doctor_op`, op `mesh_doctor` | Runs in `processing/ai_pipeline.py` after decimation (option `mesh_doctor`, on by default). Its result goes into `needs_human` and the step report |

Colour: the rebuilt mesh carries no colour. The AI pipeline already bakes the texture afterwards from the cleaned full-resolution
version, which the rebuild stays close to (about 1 cm on the keke).

## Measured (CPU, Python 3.13, 4 vCPU, 20 Dec 2026)

| Mesh | Before | After | Rounds | Time | Surface moved (mean / 95%) |
|---|---|---|---|---|---|
| Keke, Dec 19 game-ready LOD0 | 142 pieces, 150 holes, 12,383 crossing pairs | 1 piece, 0 holes, watertight, 7 crossing pairs | light repair (discarded: worse), rebuild (kept) | 95 s | 1.0 / 2.0 cm |
| Keke, Dec 20 CPU clean-up | 142 pieces, 150 holes, 13,204 crossing pairs | 1 piece, 0 holes, watertight, 0 crossing pairs | same | 74 s | 1.0 / 1.9 cm |
| Doubled open sheets (synthetic) | 2 pieces, 2 holes, 126 crossing pairs | 1 piece, 0 holes, watertight, 0 | light repair, rebuild | 32 s | closes the open top on purpose |
| Flipped + duplicated faces (synthetic) | winding inconsistent | clean | light repair | under 1 s | 0 |
| TITAN 480 truck, 165 parts | 158 parts clean; 7 parts with crossing faces | unchanged (rebuild off for hand-built parts) | | 3 s | 0 |
| Keke template, 67 parts | all clean | unchanged | | 2 s | 0 |

Visual check: the keke's colours, baked again onto the rebuilt surface from the old texture, look the same from four sides; fine
lettering is slightly softer. No GPU was used.

## Limits

* The rebuild fills closed cavities and merges parts that touch, so separate wheels cannot come out of it (they were already fused in
  the AI output). Thin real parts thinner than about one voxel (1 cm on a keke) get about 1 cm thick.
* Genus stays high (91 small tunnels on the keke in one run, from the voxel grid); harmless for rendering and collision, not ideal for
  animation.
* Self-intersections are counted by the Studio's own checker only; coplanar overlaps are not detected.
* About 70-95 s of CPU per rebuilt model. On the RunPod worker that time is billed at the GPU rate (about $0.02 on an RTX 4090).
* The worker image needs `manifold3d` (added to `worker/runpod/requirements.txt`); the live endpoint is unchanged until the image is
  rebuilt and the owner agrees.

## Licences

scikit-image BSD-3-Clause, scipy BSD-3-Clause, manifold3d Apache-2.0 (PyPI, read 2026-12-20). Rejected: ManifoldPlus (README: free for
non-commercial use only), pymeshfix/MeshFix (AGPL-3.0; commercial use of MeshFix needs a licence from its authors).
