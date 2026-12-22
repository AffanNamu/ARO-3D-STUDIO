# 13 · Rendering and speed (engineering spec Phase 6, CPU part)

Status 2026-12-21: built and tested on CPU. Code: `aro_studio/rendering.py` (the two qualities), the `final` preset in
`aro_studio/export/blender_worker.py`, the render routes in `aro_studio/api/app.py`, the `render` job in `aro_studio/app_context.py`,
`step_timings` in `aro_studio/processing/ai_pipeline.py`. Tests: `tests/test_rendering.py`, and a real Cycles render in
`tests/test_blender_export.py` (runs in the CI Blender job). Pictures: `scripts/render_showcase.py`.

## Two render qualities (spec 9)

| Quality | Engine | Default | Time (this CPU, 21 Dec) |
|---|---|---|---|
| preview | Studio CPU rasteriser, in-process, textures sampled per triangle | 768 px, one view | 0.2-0.4 s a view |
| final | Blender Cycles on the CPU, preset `final` | 1024 px, 64 samples, 5 views | about 50 s a view |

The `final` preset: soft key, fill and rim disk lights (about 3, 1.1 and 1.9 W/m^2 at the model), a floor that only catches the
contact shadow, OpenImageDenoise, Khronos PBR Neutral colour, the camera placed so every bounding-box corner fits with 10% to spare,
a light studio background laid in after the render. An HDRI can replace the studio world (`--hdri`). The old preset stays as `basic`.

Routes: `GET /api/render-qualities` (says whether final can run here and how to enable it), `GET /api/versions/{id}/render/preview.png`
(cached), `POST /api/versions/{id}/render` (queues a final job; answers at once with the reasons when Blender is missing) and
`GET /api/versions/{id}/render/final/{view}.png`. Neither quality uses a GPU.

## Where the time goes (spec 11)

Every pipeline result now has `timings`: seconds and share per step, slowest first, and the process's peak memory (resident set).
Earlier phases used it to find and fix the 2048 px bake (doc 11) and the self-correction overhead (doc 12).

## Not done here (needs the GPU worker, and your yes to spend)

* Timing and peak GPU memory per stage inside the RunPod worker for the engine itself.
* Keeping the model loaded between jobs on a warm worker, and more than one GPU worker.
* Final renders on the GPU (Cycles with CUDA or OptiX) would be several times faster than 50 s a view.
