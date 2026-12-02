# 07 · ARO Video: the 16 creative-tool repositories, and the plan to "say it, get a video"

Read 2026-12-02 from each repository's own README and LICENSE (`main`/`master` branch). Status of ARO Video: **phase 1 PASS**
(showcase films of ARO models, `aro_studio/video/showcase.py`); phases 2-5 NOT STARTED.

## The goal

The owner wants a user to type *"make a video of my truck driving at sunset"* and get a finished video. The 16 repositories the owner
collected are the right family of tools, but **none of them is a model that generates video from a sentence** (like Sora or Veo).
They fall into five groups, and ARO's advantage is the combination:

1. **Code-to-video engines:** a video written as HTML or React and rendered frame by frame.
2. **AI editors of existing footage.**
3. **Design-taste skills** for coding agents.
4. **3D tools.**
5. **A whiteboard.**

ARO already makes the 3D model **and rigs it**, so its videos can show a vehicle that really drives, with real wheels turning,
which a generic video tool cannot.

## The 16 repositories

Licence column = the licence file's own text, read the same day.

| Repository | What it is | Licence | Where it fits ARO | Decision |
|---|---|---|---|---|
| `heygen-com/hyperframes` | HTML, CSS and JS rendered into deterministic MP4s; CLI, agent skills, Studio app (HeyGen) | **Apache-2.0** | the engine for titles, typography, transitions and layout in prompt-to-video (phase 2) | **adopt** (pin a version at least two weeks old: it publishes several times a day; 646 releases since March 2026) |
| `remotion-dev/remotion` | React code rendered into video | **Remotion License**: free for individuals and companies with up to **3 employees**; above that a paid Company License; reselling a modified Remotion is forbidden | same job as HyperFrames | **avoid as a dependency** (cost grows with the company); HyperFrames does the job under Apache-2.0 |
| `remotion-dev/skills` | Remotion best-practice skills for agents | **no licence file**: all rights reserved | — | not used |
| `Leonxlnx/cinetic` | an agent skill that directs launch films: story, beats, a 192-piece motion library, rules for motion | MIT (its kit renders with **Remotion**) | its *director's method* and motion rules guide phase 2's planner | **take the ideas** (MIT), not the Remotion kit |
| `motion-canvas/motion-canvas` | TypeScript vector animations synced to voice-over | MIT | explainer and diagram videos | **later**, if HyperFrames is not enough for explainers |
| `browser-use/video-use` | Claude Code edits raw footage into `final.mp4`: cuts filler words, grades, subtitles, overlays | MIT (needs an **ElevenLabs** API key, paid, for transcripts) | phase 3, "edit my clips" | **adopt the approach**; transcribe with an open model instead of a paid API |
| `Forward-Future/scarlet` | desktop AI video editor (cut lists, partial re-render, captions) | MIT | phase 3 design reference (review workspace, safe edits vs judgment calls) | **reference** |
| `FFmpeg/FFmpeg` | encoding, cutting, mixing | **LGPL-2.1+** (GPL when built with x264 and similar) | the final encode, already used by phase 1 | **adopt**, run as a separate program; shipping it in an image follows its licence (distro packages carry the source offer) |
| `mrdoob/three.js` | 3D in the browser | MIT | ARO's web viewer, and phase 1's film renderer | **in use** |
| `ahujasid/blender-mcp` (now `mcp-for-blender`) | lets Claude drive Blender | **GPL-3.0**; telemetry; its premium features call Meshy, Tripo, Rodin | — | **not at runtime**: ARO already scripts Blender directly (CI's Blender round trip); fine as a personal dev tool |
| `excalidraw/excalidraw` | hand-drawn whiteboard, embeddable | MIT | a storyboard step in the prompt-to-video screen | **later** |
| `nexu-io/open-design` | AI design workspace | Apache-2.0 | designing ARO's own site and app | **dev-time tool** |
| `pbakaus/impeccable` | design vocabulary and a 62-rule slop detector for coding agents | Apache-2.0 | reviewing ARO's UI and video title cards | **dev-time skill** |
| `Leonxlnx/taste-skill` | makes agents build pro-level company websites | MIT | ARO's marketing site | **dev-time skill** |
| `Nutlope/hallmark` | design skill that refuses the AI look; browser-checked gates | MIT | ARO's UI | **dev-time skill** |
| `heydamir/unslop` | turns AI-looking UI into a designed one | **CC BY 4.0**: attribution required | ARO's UI | **dev-time skill**, credit the author if its material is reused |

"Dev-time skill" means a tool for whoever builds ARO's own pages, not code shipped to customers.

## The plan

### Phase 1, built: showcase films of ARO models

`python -m aro_studio.video.showcase car_rigged.glb --out car.mp4 --motion drive|turntable --camera track|side --style sunset|studio --title ...`

* A three.js scene (`showcase.html`) in which every frame is a pure function of time, rendered by headless Chromium and encoded by
  FFmpeg. The same input always gives the same film; nothing is downloaded at render time.
* It uses ARO's rig: `Spin_*` nodes turn at the road's speed (angle = distance / wheel radius, from the exported vehicle data),
  and `Steer_*` nodes steer.
* The road flows **backwards along the vehicle's length**. An early render moved it across the car, as if the car were sliding
  sideways; fixed, and guarded by a test that measures, frame by frame, that the lane markings travel backwards past a fixed side
  camera.
* **Motion blur:** 3 sub-frames are blended per frame (a 180-degree shutter), so spinning wheels and camera moves blur like real
  footage instead of strobing.
* Every film carries a visible "Made with ARO 3D" label, and its MP4 metadata says when the model was AI-generated.
* **Evidence:** the owner's rigged test car, 8 s at 1280x720, rendered on CPU only (69 s without motion blur, a few minutes with it).
  Tests: `tests/test_video_showcase.py` (options, and that no title can break out of the page) and
  `tests/e2e/test_video_showcase.py` (a real render, checked with ffprobe).

### Phase 2: say it, get a video

```
"a video of my truck driving at sunset, 15 seconds, vertical"
      |
      v  planner: an LLM (Claude through the Anthropic API) writes a SHOT PLAN as JSON, checked against a schema:
      |  the asset to use or make (ARO 3D from a photo, or the library), shots (motion, style, camera, seconds), text, format
      v
ARO 3D (if a model is needed) -> automatic rig -> phase 1 renderer, per shot
      v
HyperFrames composition: title cards, transitions, typography (cinetic's rules for motion: a new beat every 0.8-2.2 s, no dead holds)
      v
FFmpeg: join, music, export (16:9, 9:16, 1:1)
```

Needs:
* an Anthropic API key for the planner (cents per video);
* HyperFrames installed in a worker image built by CI (installing it in this session was refused by its safety checks, so the image
  build is the place);
* a "Video" screen in the web app.

GPU cost: the 3D model as today (about US$0.07); the film itself renders on CPU.

### Phase 3: edit my clips

The user uploads footage and ARO cuts filler words and dead air, grades, captions and adds overlays. This is video-use's approach,
with an open speech-to-text model instead of a paid transcription API.

### Phase 4: voice and music

Voice-over from an open text-to-speech model, and music from a licensed or CC0 catalogue. Every model and track has its licence read
first.

### Phase 5: photoreal generative video

Clips from a video diffusion model. Not one of these 16 repositories: it needs its own model choice, licence reading and larger GPUs,
with a separate price.

## "Videos nobody can tell came from AI"

ARO aims for footage that looks studio-made: smooth motion, real motion blur, restrained typography, no AI-look tells. That is what
the taste skills and cinetic's rules are for.

ARO does **not** hide where media came from:
* every film keeps its visible label and its metadata;
* C2PA Content Credentials are planned;
* AI-generated media must be identifiable under the EU AI Act's transparency rules and under the main video platforms' policies.
  (The Tencent-licensed models are not offered in the EU in any case.)
