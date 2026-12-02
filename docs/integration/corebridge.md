# Calling ARO 3D (and ARO Video) from CoreBridge AI

**For:** the engineer, human or agent, building **CoreBridge AI** (`AffanNamu/corebridge_ai`, the "ARO AI" app: Flutter mobile app,
Supabase Edge Functions, `aro-jobs`).
**From:** this repository, `AffanNamu/ARO-3D-STUDIO`. Written 2026-12-02 after reading `corebridge_ai` at commit `938a88e`.
**Product name:** the owner chose **"ARO 3D 1.0"** for this model inside CoreBridge.

Read this file top to bottom before changing CoreBridge. Everything marked **Real** has run; **Planned** has not.

---

## 1. What ARO 3D gives CoreBridge

| Capability | Status | How CoreBridge reaches it |
|---|---|---|
| **Photo to game-ready 3D model**: TripoSG on a GPU, then ARO's pipeline (real-world size, cleanup, UVs and colour, 4 LODs, collision, 50-rule validation, GLB) | **Real**: two runs on an RTX 4090, 2026-11-23, about US$0.07 each (`docs/platform/first-real-generation.md`) | the RunPod endpoint, **direct mode** (section 3) |
| Real width/height/length (fixes the stubby one-photo proportions) | **Real** | the `settings` of the same call |
| **Automatic vehicle rigging**: finds the wheels by shape, axles, steering/spin/suspension nodes, wheel colliders | **Real in this repo's code** (`aro_studio/vehicles/autorig.py`, `prepare.py`); **not yet a worker API** | Planned worker kind `vehicle_rig` (section 6) |
| **Showcase film of a model**: a rigged vehicle drives (wheels turn with the road, motion blur), titles, MP4 | **Real in this repo's code** (`aro_studio/video/showcase.py`); **not yet a worker API** | Planned worker kind `showcase_video` (section 6) |
| Prompt to video ("make a video of my truck at sunset") | **Planned** (`docs/cto/07-video-and-creative-tools.md`, phase 2) | an `aro-jobs` engine that plans with ARO 1.5 and calls the kinds above |

Fused AI wheels: single-image models, TripoSG included, fuse the wheels into the body. Automatic rigging then **refuses** with
the reason rather than guessing. Rigging works today on models whose wheels are separate geometry.

## 2. Where it plugs into CoreBridge

CoreBridge already has every slot this needs (read in `corebridge_ai` at `938a88e`):

* **`docs/ARO_PLATFORM_PLAN.md`, step 5.1:** "3D from image: TripoSG worker, `aro-3d-studio` worker image". This document is that
  step.
* **`supabase/functions/aro-jobs`:** step-based `JobEngine`s (`engines.ts`), a runner with a time budget per invocation, a
  scheduler tick every minute, credits reserved on approval (`aro_engines.credits_per_job`). The state machine was ported from this
  repository's `aro_cloud`.
* **Assets:** `aro_assets.kind` already allows `'model3d'` and `'video'`; `aro_asset_versions` stores files by `storage_path` in the
  `aro-assets` bucket under `<userId>/...`.
* **Flutter:**
  * `studio_catalog.dart` has the **3D Studio** tile (`id: '3d'`, `comingSoon`);
  * `asset_widgets.dart` already has an icon and colours for `AssetKind.model3d`;
  * `jobs_client.dart` has `submit(engine:, input:)`.
* **Model catalogue:** `models/catalog.json` has the planned `aro-creative` capability ("Media generation").

So the work in CoreBridge is:
* one new engine file;
* one migration row;
* one Studio screen;
* a 3D viewer;
* the licence duties in section 5.

ARO's code stays in this repository and runs on RunPod; CoreBridge only calls it.

## 3. The call: direct mode (proven)

ARO's RunPod worker accepts the photo **inside** the job and returns the finished model **inside** the result. No shared storage,
no signed URLs, no allow-list changes: both real runs used exactly this. Reference client in this repo:
`aro_cloud/direct_test.py`.

### 3.1 Submit

`POST https://api.runpod.ai/v2/<ARO_3D_ENDPOINT_ID>/run` with `Authorization: Bearer <RUNPOD_API_KEY>` and this body:

```jsonc
{
  "input": {
    "schema_version": 1,
    "job_id": "<a new UUID: use the aro-jobs job id>",
    "kind": "image_to_3d",
    "engine": "triposg",
    "image": {
      "data_b64": "<the photo, base64>",              // at most 6,000,000 bytes BEFORE base64 (RunPod's body limit is ~10 MB)
      "sha256": "<hex sha256 of the photo bytes>",     // the worker checks it
      "bytes": 2158660,
      "content_type": "image/png"                      // image/png | image/jpeg | image/webp
    },
    "settings": {
      "preset": "STANDARD",          // DRAFT | STANDARD | HIGH
      "category": "heavy_truck",     // car, suv, pickup, bus, heavy_truck, ... or "other"
      "length_m": 6.9,               // optional, real size in metres (0-60)
      "width_m": 3.44,               // optional: fixes proportions (stretches the model; the report says so)
      "height_m": 4.0,               // optional
      "target_faces": 24000,         // 2000-25000
      "texture_resolution": 1024,    // 512 | 1024 | 2048
      "seed": null                   // optional integer, for variations
    },
    "outputs": "inline",
    "limits": { "max_glb_bytes": 150000000 }
  },
  "policy": { "executionTimeout": 900000, "ttl": 2700000 }
}
```

The answer is `{"id": "<run id>", "status": "IN_QUEUE"}`. **Store the run id before anything else.** If this POST times out or
fails ambiguously, **never send it again**: the job may already be running, and a second send pays twice. This is the
"ambiguous dispatch" rule `aro-jobs` already ported. Look the job up instead; if it cannot be found, fail it after the deadline.

### 3.2 Poll

`GET https://api.runpod.ai/v2/<ARO_3D_ENDPOINT_ID>/status/<run id>` (same header), once per scheduler tick.

* `IN_QUEUE`: the first job after idle includes a cold start of about 5 minutes (a ~20 GB image downloads onto the GPU machine).
* `IN_PROGRESS`: then about 3 minutes of work on an RTX 4090.
* `COMPLETED`, `FAILED`, `CANCELLED` or `TIMED_OUT`: finished. RunPod keeps the result for 30 minutes.

### 3.3 Result (`output` of a COMPLETED status)

```jsonc
{
  "schema_version": 1,
  "ok": true,
  "engine": { "id": "triposg", "version": "VAST-AI/TripoSG@2c1c516...", "test_double": false },
  "files": [ { "role": "glb", "bytes": 4888516, "sha256": "..." }, { "role": "thumbnail", ... }, { "role": "report", ... } ],
  "inline_files": { "glb": "<base64>", "thumbnail": "<base64 PNG>", "report": "<base64 JSON>" },
  "not_returned": ["raw_mesh"],          // dropped first when the result would pass ~9 MB
  "stats": { "total_s": 167.1, "pipeline_s": 167.0, "gpu": { "name": "NVIDIA GeForce RTX 4090", ... } },
  "validation": { "status": "NEEDS_REVIEW", "overall": 75.6, "critical_failures": 3, "major_failures": 7, ... }
}
```

A failed job returns `{"error": "<JSON string: {code, message, retryable}>"}`. Retry only when `retryable` is true.

### 3.4 What CoreBridge must check before saving

1. Decode each `inline_files` entry and compare its length and sha256 with `files`. Any mismatch fails the job.
2. Refuse `engine.test_double == true`. It is a labelled procedural stand-in used by tests, never AI output.
3. The GLB starts with the bytes `glTF`.

Then store `glb` and `thumbnail` with the service-role `StorageApi.upload` (`_shared/storage.ts`) at
`<userId>/3d/<jobId>/model.glb` and `.../thumbnail.png`.

## 4. The CoreBridge changes, file by file

### 4.1 Engine: `supabase/functions/aro-jobs/engines.ts`, `model3d.fromImage` (id `3d.from_image`)

Steps, each well inside `ctx.timeLeft()`:

| Step | Does | Next |
|---|---|---|
| `submit` | read the photo (the `from_assets` source, or an `image_storage_path` in `input`) with the service key; check type and size (6 MB max); build the body in 3.1; POST `/run`; **save the run id in `stepState` before returning** | `continue` to `poll`, stage "Starting the 3D engine" |
| `poll` | GET `/status`; `IN_QUEUE` gives stage "Waiting for a GPU (first run after idle takes about 5 minutes)"; `IN_PROGRESS` gives "Building the 3D model" | `continue` to `poll` until finished |
| `save` | the checks in 3.4; upload the files; return `done` with the asset | finished |

* `validate(input)`: needs a photo, and a known `category`. Sizes, if given, between 0 and 60 m.
* `deadline_seconds`: 2,700 (45 minutes covers a cold start).
* `max_attempts`: 2. Retry only on a `retryable` error or a 429 from `/run`.

The asset it returns:
`{ kind: 'model3d', title, version: { storage_path, mime: 'model/gltf-binary', bytes, sha256, meta: { engine, triangles, lods, extents_m, checks, thumbnail_path } } }`

`AssetOut` in `engines.ts` currently only carries `text`. Extend it with the optional
`storage_path`/`storage_bucket`/`bytes`/`sha256` fields, which `aro_asset_save` already accepts.

Register it in `LIVE_ENGINES`.

### 4.2 Migration: a row in `aro_engines`

```sql
insert into public.aro_engines (id, studio, label, status, credits_per_job, max_attempts, deadline_seconds, description) values
  ('3d.from_image', '3d', 'ARO 3D 1.0: 3D model from a photo', 'preview', <credits>, 2, 2700,
   'Turns one photo into a game-ready 3D model (GLB with detail levels and collision). About 3 minutes; the first run after idle adds about 5.');
```

Choose `<credits>` from the cost: about US$0.07 of GPU time per model, at the RTX 4090 serverless rate of $1.34/hour.

### 4.3 Secrets (`supabase/functions/.env`, never committed)

* `ARO_3D_ENDPOINT_ID`: the endpoint id, from the RunPod console (Serverless → `aro-worker`).
* `ARO_3D_RUNPOD_API_KEY`: a RunPod API key. Prefer a key restricted to this endpoint if RunPod offers one.

### 4.4 Catalogue: `models/catalog.json`

Add an entry so the product says "ARO 3D 1.0":

* `id: 'aro-3d'`, `name: 'ARO 3D 1.0'`, capability `creative`;
* `chat_selectable: false`, `billing: 'credits'`;
* `default_status: 'preview'`;
* `architecture: { strategy: 'specialist', engine: '3d.from_image' }`.

Keep the identity rule in the file honest:
* ARO 3D 1.0 is ARO's pipeline running TripoSG, an open model by VAST-AI. It is not a model trained from scratch.
* Say "built on open models" in its description.

### 4.5 Chat: the orchestrator (`supabase/functions/_shared/orchestrator.ts`)

When a message asks for a 3D model and carries a photo ("make a 3D model of this", "turn my truck photo into 3D"), propose a
`3d.from_image` job: a plan card with the price. Ask for the real length when the user knows it ("How long is it in real life?").
The plan states that the first run can take up to about 8 minutes.

### 4.6 Flutter

* **`studio_catalog.dart`:** set the 3D Studio to `preview` and add a `route`. Update `engineNote` to "ARO 3D 1.0: built on open
  models (TripoSG) plus ARO's game-ready pipeline".
* **A `three_d_studio_screen.dart`:**
  1. pick a photo;
  2. upload it through `aro-assets` → `upload_url` (an existing action);
  3. category plus optional length/width/height;
  4. `jobsClient.submit(engine: '3d.from_image', input: {...})`;
  5. show the job card;
  6. when done, open the asset.
* **A 3D viewer:** `model_viewer_plus`, as the platform plan says, which shows a GLB from a signed URL (`aro-assets` →
  `asset_url`). Until it is added, the existing `webview_flutter` can show a page with `<model-viewer>`.
* **`asset_widgets.dart`:** for `AssetKind.model3d`, show the thumbnail and "Open in 3D".

### 4.7 Tests, in CoreBridge's own style

* **`supabase/functions/tests/jobs_test.ts`:** a fake RunPod `fetch` covering `/run`, then `IN_QUEUE`, `IN_PROGRESS`, `COMPLETED`
  with inline files, then an asset saved. Also:
  * a sha256 mismatch fails the job;
  * `test_double: true` is refused;
  * an ambiguous `/run` (timeout) is **not resent**;
  * a `retryable` error retries; a non-retryable one fails;
  * credits are released on failure.
* **Flutter:** a widget test of the 3D Studio screen with a fake jobs client.

## 5. Licence duties before real users

These come from the model, not from ARO's code. TripoSG's code carries Tencent community licences; Hunyuan3D, if used later, has
the same terms (read 2026-11-13 and 2026-12-02; see `docs/cto/05-models-and-licensing.md`).

1. **Territory.** Not offered to users in the **EU, UK or South Korea**. Block those countries for this engine, from the request's
   country header behind your CDN, or the profile country, and say why in the app.
2. **Disclosure.** Show your company's **legal name** as the provider of the service, and a clear statement that **Tencent is
   not affiliated with, sponsoring or endorsing** it. Never use Tencent's name or logo in a way that suggests a relationship.
   "Powered by Tencent Hunyuan" is encouraged, not required.
3. **Acceptable Use Policy.** Include Tencent's Acceptable Use Policy in your terms of service.
4. **No training other models on its outputs.** These models' outputs may not be used to improve a different AI model. CoreBridge's
   training loop (`training/`) must **exclude** 3D outputs from datasets for other models.
5. **Scale.** Above 1 million monthly active users you need a licence from Tencent.
6. **Honest labels.** Keep "ARO 3D 1.0 is built on open models" in the app's About or Credits. Keep the "Made with ARO 3D" label and
   metadata on videos.

## 6. What ARO's side does next (Planned)

The pieces below exist as code in this repository and are tested. They are not yet callable by CoreBridge. The ARO side will add
them as new `kind`s on the same worker protocol, so CoreBridge's engine code barely changes:

| `kind` | Input | Output | Runs on |
|---|---|---|---|
| `vehicle_rig` | a GLB (inline), `category`, `drive` | the rigged GLB with wheel colliders and LODs, plus the report of wheels found and what was assumed | CPU |
| `showcase_video` | a GLB, `motion` (drive, turntable), `camera` (track, side), `style` (sunset, studio), title, seconds, size | an MP4 and a poster JPEG (stored by signed URL: films pass the 9 MB inline limit) | CPU (Chromium + FFmpeg) |
| `image_to_3d` with signed URLs | as today, but `get_url`/`put_url`s into CoreBridge's own storage | the raw mesh and 2K textures too | GPU |

For signed URLs into Supabase Storage, the endpoint's `ARO_WORKER_ALLOWED_HOSTS` must include `<project-ref>.supabase.co`. The
worker PUTs raw bytes with a `Content-Type` header, which Supabase signed upload URLs accept; check it with one upload first.

When these land, this file will be updated with their exact request and result shapes.

## 7. Quick reference

| Item | Value |
|---|---|
| Worker image | `ghcr.io/affannamu/aro-worker@sha256:...`: the newest digest is in this repo's Actions → **Worker image** run summary |
| GPU | RTX 4090 (24 GB) serverless, US$1.34/hour; 0 workers on standby, so idle costs nothing |
| One model | about 3 minutes warm (TripoSG reconstruction 77 s, preparation 88 s); about 5 minutes more after idle; about US$0.07 |
| Allowed data centres | outside the EU, UK and South Korea (set on the endpoint, for the Tencent terms) |
| Reference client | `aro_cloud/direct_test.py` (Python); its `build_input()` builds the exact `input` above |
| Evidence | `docs/acceptance/evidence/first-real-generation/` |
