"""TRELLIS.2 (Microsoft, 4B parameters, MIT): fully textured PBR assets from one image.

UNVERIFIED ON HARDWARE until a GPU run is recorded (docs/architecture/product-reassessment.md). Written from the official README and
pipeline source (microsoft/TRELLIS.2). Licensing notes that matter for a commercial game studio:

* the repository and the TRELLIS.2-4B weights are MIT (code: LICENSE file; weights: Hugging Face model card, read 2026-11-08);
* **CORRECTION 2026-11-08:** ``nvdiffrast`` is NOT cleared for commercial use. Its licence ("NVIDIA Source Code License (1-Way
  Commercial)", section 3.3) limits everyone except NVIDIA to "research or evaluation purposes only and not for any direct or indirect
  monetary gain". Upstream ``o_voxel.postprocess.to_glb`` imports it (it rasterises into UV space to bake textures), so this engine is
  EVALUATION ONLY until an nvdiffrast-free export exists (docs/cto/05-models-and-licensing.md). An earlier version of this comment said
  commercial use was fine; that was wrong;
* **2026-12-19:** this worker no longer uses ``to_glb``. :func:`export_game_mesh` does the same shape clean-up with CuMesh (MIT) and
  samples the colours from the voxel attributes with FlexGEMM (MIT); nvdiffrast is blocked in the process (:func:`block_nvdiffrast`),
  so any use of it fails loudly instead of running. Verified on the keke photo on an A40: same look as upstream's export;
* ``nvdiffrec`` (installed by the upstream setup script, used only to RENDER previews) is NON-COMMERCIAL: this worker never imports it and
  the install script does not install it;
* the upstream pipeline config loads ``briaai/RMBG-2.0`` (CC BY-NC 4.0) as its background remover in ``from_pretrained``; a cut-out input
  means it is never RUN, but it is still LOADED. Before any commercial use the config must be replaced (an MIT BiRefNet, or no remover);
* image conditioning uses DINOv3 (Meta's own gated licence, manual approval): accept Meta's terms, read them, and give the worker an HF_TOKEN.
"""

from __future__ import annotations

import importlib.util
import io
import logging
import os
import sys
import time
import types
from collections.abc import Callable
from typing import Any

from PIL import Image

from aro_worker.engines.base import Cancelled, WorkerEngine, WorkerResult, gpu_info, require_cutout

log = logging.getLogger("aro_worker")
REPO_ID = "microsoft/TRELLIS.2-4B"
AABB = ((-0.5, -0.5, -0.5), (0.5, 0.5, 0.5))  # the unit cube TRELLIS.2 generates in


class _Blocked(types.ModuleType):
    """Stands in for nvdiffrast: importing it works (upstream modules import it at the top), using it raises."""

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        raise RuntimeError(
            f"nvdiffrast is research/evaluation-only and blocked in this worker (tried {self.__name__}.{name})"
        )


def block_nvdiffrast() -> None:
    """Make every use of nvdiffrast fail in this process, installed or not (call before importing trellis2 or o_voxel)."""
    root, sub = _Blocked("nvdiffrast"), _Blocked("nvdiffrast.torch")
    root.__dict__["torch"] = sub
    sys.modules["nvdiffrast"], sys.modules["nvdiffrast.torch"] = root, sub


# Paint (texture) sampler. TRELLIS.2-4B's texturing_pipeline.json defaults are steps 12, guidance_strength 1.0 (no guidance at all),
# guidance_rescale 0.0, guidance_interval [0.6, 0.9], rescale_t 3.0, and the image pipeline lays tex_slat_sampler_params over them.
# Measured on an A40, Dec 27 2026, keke photo, same seed: guidance 3.0 with rescale 0.7 over [0.5, 1.0] gave the cleanest windscreen,
# brighter paint and seats and red rear lamps; 24 steps looked the same as 12; no setting removed the engine's dark side streaks
# (that stays the job of the hand-marked sign and paint tool, aro_studio/textures/decals.py). The mansion test the same night used it too.
PAINT_GUIDANCE = 3.0


def paint_sampler_params(guidance: float) -> dict[str, Any]:
    """Settings for the paint step: ``{}`` (the engine's own defaults) at 1.0 or below, else guidance with rescale over [0.5, 1.0]."""
    g = float(guidance)
    if not 0.0 < g <= 10.0:
        raise ValueError(f"paint_guidance must be in (0, 10], got {guidance}")
    if g <= 1.0:
        return {}
    return {"guidance_strength": g, "guidance_rescale": 0.7, "guidance_interval": [0.5, 1.0]}


def export_game_mesh(mesh: Any, target_faces: int, texture_px: int = 0) -> bytes:
    """TRELLIS.2's output as a GLB (+Y up), without nvdiffrast: PBR-textured per texel when ``texture_px`` is set, else vertex-coloured.

    TRELLIS.2's raw surface is a set of open sheets with doubled walls; generic clean-up (hole filling, smoothing, non-manifold
    repair) frays those into spikes. So, as upstream's ``to_glb`` does: close small holes, rebuild ONE closed surface by dual
    contouring in a narrow band around it, and simplify (all CuMesh, MIT). The base colour is then sampled from the voxel attributes
    (FlexGEMM, MIT) at each new vertex after snapping it back onto the original surface, as upstream does for its texels.
    """
    import cumesh
    import numpy as np
    import torch
    import trimesh

    v, f = mesh.vertices.cuda(), mesh.faces.cuda()
    cm = cumesh.CuMesh()
    cm.init(v, f)
    cm.fill_holes(max_hole_perimeter=3e-2)
    v, f = cm.read()
    bvh = cumesh.cuBVH(v, f)
    aabb = torch.tensor(AABB, dtype=torch.float32, device="cuda")
    vs = mesh.voxel_size
    vs = vs if torch.is_tensor(vs) else torch.tensor(vs, dtype=torch.float32, device="cuda")
    res = int(((aabb[1] - aabb[0]) / vs).round().int().max().item())
    scale = (aabb[1] - aabb[0]).max().item()
    cm.init(
        *cumesh.remeshing.remesh_narrow_band_dc(
            v, f, center=aabb.mean(0), scale=(res + 3) / res * scale, resolution=res, band=1, project_back=0.0, bvh=bvh
        )
    )
    _cut_closed(cm, int(target_faces))
    v2, f2 = cm.read()
    if texture_px:
        try:
            return _export_textured(mesh, cm, v, f, bvh, int(texture_px))
        except Exception as e:  # noqa: BLE001 - the vertex-coloured export below is a complete result: never lose it to this step
            log.warning("per-texel texture bake failed (%s: %s); exporting vertex colours", type(e).__name__, e)
    _, fid, uvw = bvh.unsigned_distance(v2.float(), return_uvw=True)
    snapped = (v[f[fid.long()].long()] * uvw.unsqueeze(-1)).sum(dim=1)
    attrs = mesh.query_attrs(snapped.float())
    base = np.clip(attrs[:, mesh.layout["base_color"]].float().cpu().numpy() * 255, 0, 255).astype(np.uint8)
    verts = v2.cpu().numpy().astype(np.float64)
    verts[:, 1], verts[:, 2] = verts[:, 2].copy(), -verts[:, 1].copy()  # Z-up -> glTF Y-up, as upstream's export
    colours = np.concatenate([base, np.full((len(base), 1), 255, np.uint8)], axis=1)
    out = trimesh.Trimesh(verts, f2.cpu().numpy(), vertex_colors=colours, process=False)
    buf = io.BytesIO()
    out.export(buf, file_type="glb")
    return buf.getvalue()


def _cut_closed(cm: Any, target_faces: int) -> None:
    """Cut the rebuilt closed surface in ``cm`` down to ``target_faces`` without merging its thin double walls.

    The GPU's quadric cut (``cm.simplify``) merges the two walls of every thin part: the Dec 21 keke came out with 6,709 edges shared
    by 3+ triangles and 2,546 folded duplicate triangles, which mesh checkers report. Manifold's cut on the CPU keeps the surface a
    closed 2-manifold (same test on a CPU stand-in, 7.5M -> 200k faces: 851 such edges with a plain quadric cut, 5 with this one, in
    75 s on 4 cores). Upstream's own export cleans after its cut; that clean-up is the fallback when Manifold refuses the surface."""
    import torch

    from aro_studio.geometry import closed_cut

    v, f = cm.read()
    if closed_cut.available():
        try:
            v3, f3, rep = closed_cut.cut_closed_surface(v.cpu().numpy(), f.cpu().numpy(), target_faces)
        except ValueError as e:
            log.warning("manifold cut refused the rebuilt surface (%s); using the GPU cut and its clean-up", e)
        else:
            log.info("manifold cut: %s", rep)
            cm.init(
                torch.as_tensor(v3, dtype=v.dtype, device="cuda"), torch.as_tensor(f3, dtype=f.dtype, device="cuda")
            )
            return
    cm.simplify(int(target_faces))
    for step in ("remove_duplicate_faces", "remove_degenerate_faces", "repair_non_manifold_edges"):
        if hasattr(cm, step):
            getattr(cm, step)()


TEXEL_QUERY_CHUNK = 1 << 20  # texels snapped and sampled per GPU call


def _export_textured(mesh: Any, cm: Any, v: Any, f: Any, bvh: Any, texture_px: int) -> bytes:
    """The simplified surface in ``cm`` with PBR textures sampled per texel from TRELLIS.2's voxel attributes (no nvdiffrast).

    As upstream's ``to_glb``: unwrap UVs (CuMesh, which uses xatlas; xatlas on the CPU when CuMesh has no unwrap), find each texel's 3D
    point, snap it onto the original surface (``bvh``) and sample base colour, metallic and roughness there (FlexGEMM). Upstream
    rasterises UV space with nvdiffrast; the Studio's own CPU rasteriser (MIT, ours) does it here. Vertex colours keep only one colour
    per vertex, which painted large patches on the keke on Dec 19-20; a texel is a few millimetres on a car.
    """
    import numpy as np
    import torch
    import trimesh

    from aro_studio.textures.bake import bake_attribute_maps

    if hasattr(cm, "uv_unwrap"):
        uv_v, uv_f, uv, _ = cm.uv_unwrap(return_vmaps=True)
        uv_v, uv_f, uv = (t.cpu().numpy() for t in (uv_v, uv_f, uv))
    else:
        import xatlas

        v2, f2 = cm.read()
        vmap, uv_f, uv = xatlas.parametrize(v2.cpu().numpy(), f2.cpu().numpy())
        uv_v = v2.cpu().numpy()[vmap]
    uv_v = np.asarray(uv_v, dtype=np.float64)
    work = trimesh.Trimesh(uv_v, np.asarray(uv_f, dtype=np.int64), process=False)
    work.visual = trimesh.visual.TextureVisuals(uv=np.asarray(uv, dtype=np.float64))
    layout = mesh.layout

    def sample(points: np.ndarray) -> dict[str, np.ndarray]:
        parts: list[np.ndarray] = []
        for i in range(0, len(points), TEXEL_QUERY_CHUNK):
            p = torch.as_tensor(points[i : i + TEXEL_QUERY_CHUNK], dtype=torch.float32, device="cuda")
            _, fid, uvw = bvh.unsigned_distance(p, return_uvw=True)
            snapped = (v[f[fid.long()].long()] * uvw.unsqueeze(-1)).sum(dim=1)
            parts.append(mesh.query_attrs(snapped.float()).float().cpu().numpy())
        a = np.concatenate(parts)
        out = {"base_color": a[:, layout["base_color"]]}
        for key in ("metallic", "roughness"):
            if key in layout:
                out[key] = a[:, layout[key]]
        return out

    maps, stats = bake_attribute_maps(work, sample, texture_px)
    log.info("per-texel bake: %s", stats)
    verts = uv_v.copy()
    verts[:, 1], verts[:, 2] = verts[:, 2].copy(), -verts[:, 1].copy()  # Z-up -> glTF Y-up, as upstream's export
    from PIL import Image

    zeros = np.zeros_like(maps["base_color"][..., :1])
    rough = maps.get("roughness", np.full_like(zeros, 200))
    metal = maps.get("metallic", zeros)
    material = trimesh.visual.material.PBRMaterial(
        name="trellis2_pbr",
        baseColorTexture=Image.fromarray(maps["base_color"][..., :3]),
        metallicRoughnessTexture=Image.fromarray(np.concatenate([zeros, rough[..., :1], metal[..., :1]], axis=-1)),
        metallicFactor=1.0,
        roughnessFactor=1.0,
    )
    out = trimesh.Trimesh(verts, np.asarray(uv_f), process=False)
    out.visual = trimesh.visual.TextureVisuals(uv=np.asarray(uv, dtype=np.float64), material=material)
    buf = io.BytesIO()
    out.export(buf, file_type="glb")
    return buf.getvalue()


class Trellis2Engine(WorkerEngine):
    id = "trellis2"
    name = "TRELLIS.2 (4B, PBR)"
    version = f"{REPO_ID}@UNRESOLVED"
    vram_mb = 24_000  # README: "An NVIDIA GPU with at least 24GB of memory is necessary" (verified on A100 / H100 by the authors)
    license = {
        "spdx": "MIT",
        "source_url": "https://github.com/microsoft/TRELLIS.2/blob/main/LICENSE",
        "commercial_use": "restricted",
        "notes": "EVALUATION ONLY: code and weights are MIT, but nvdiffrast (needed by the GLB export) is research/evaluation-only for everyone but NVIDIA; "
        "RMBG-2.0 (CC BY-NC) is loaded by the upstream pipeline; DINOv3 has Meta's gated licence; never install nvdiffrec",
    }

    def __init__(self) -> None:
        self._pipe: Any = None

    def presets(self) -> dict[str, dict[str, Any]]:
        return {
            # pipeline_type values are the pipeline's own: '512', '1024_cascade', '1536_cascade' (README: ~17 s at 1024, ~60 s at 1536 on H100)
            # target_faces is the size of the closed surface handed to the Studio, which then makes the game mesh (about 24,000
            # triangles) and bakes the texture from it: 200,000 keeps the colour detail the 1536 grid has (measured on the keke, A40)
            # texture_px: the colour (and metallic/roughness) is baked per texel into maps of this size; 0 = vertex colours only
            # paint_guidance: how strongly the paint (texture) step follows the picture; see paint_sampler_params
            "DRAFT": {
                "pipeline_type": "1024_cascade",
                "target_faces": 100_000,
                "texture_px": 2048,
                "seed": 42,
                "paint_guidance": PAINT_GUIDANCE,
            },
            "STANDARD": {
                "pipeline_type": "1536_cascade",
                "target_faces": 200_000,
                "texture_px": 2048,
                "seed": 42,
                "paint_guidance": PAINT_GUIDANCE,
            },
            "HIGH": {
                "pipeline_type": "1536_cascade",
                "target_faces": 400_000,
                "texture_px": 4096,
                "seed": 42,
                "paint_guidance": PAINT_GUIDANCE,
            },
        }

    def available(self) -> tuple[bool, list[str]]:
        reasons: list[str] = []
        for mod in ("trellis2", "o_voxel"):
            if importlib.util.find_spec(mod) is None:
                reasons.append(
                    f"python package '{mod}' is not importable (run worker/install_engines.sh and set PYTHONPATH to the TRELLIS.2 checkout)"
                )
        g = gpu_info()
        if not g:
            reasons.append("no CUDA GPU is available")
        elif g["total_mb"] < 15_000:
            reasons.append(f"GPU has {g['total_mb']} MB; TRELLIS.2 documents a 24 GB minimum")
        return not reasons, reasons

    def warnings(self) -> list[str]:
        g = gpu_info()
        out = []
        if g and g["total_mb"] < self.vram_mb - 1500:
            out.append(
                f"{g['name']} has {g['total_mb']} MB, below the documented 24 GB: only the DRAFT preset may fit (unmeasured)"
            )
        if g and not g.get("bf16", True):
            out.append("this GPU has no native bf16 (e.g. T4): the bf16 flow models may be very slow or fail")
        return out

    def load(self) -> None:
        os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
        block_nvdiffrast()
        from trellis2.pipelines import Trellis2ImageTo3DPipeline

        self._pipe = Trellis2ImageTo3DPipeline.from_pretrained(REPO_ID)
        self._pipe.cuda()
        sha = None
        try:  # the resolved revision is RECORDED (the upstream loader does not pin one)
            from huggingface_hub import HfApi

            sha = HfApi().model_info(REPO_ID).sha
        except Exception as e:  # noqa: BLE001 - the revision is informational
            log.info("could not resolve the model revision: %s", e)
        self.version = f"{REPO_ID}@{sha or 'UNRESOLVED'}"

    def unload(self) -> None:
        self._pipe = None
        import gc

        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001, S110
            pass

    def generate(
        self,
        image: Image.Image,
        settings: dict[str, Any],
        progress: Callable[[float, str], None],
        cancelled: Callable[[], bool],
    ) -> WorkerResult:
        if self._pipe is None:
            raise RuntimeError("TRELLIS.2 is not loaded")
        import torch

        s = self.normalize(settings)
        t0 = time.perf_counter()
        torch.cuda.reset_peak_memory_stats()
        if cancelled():
            raise Cancelled()
        progress(0.08, f"TRELLIS.2 {s['pipeline_type']}: sampling structure, shape and PBR materials")
        # an RGBA input with a real alpha is used as given: the Studio's cut-out, no second matting model is involved
        mesh = self._pipe.run(
            require_cutout(image),
            seed=int(s["seed"]),
            pipeline_type=s["pipeline_type"],
            preprocess_image=True,
            tex_slat_sampler_params=paint_sampler_params(float(s.get("paint_guidance", PAINT_GUIDANCE))),
        )[0]
        mesh.simplify(16_777_216)  # the cap upstream applies before its export
        if cancelled():
            raise Cancelled()
        progress(0.75, f"Rebuilding a closed surface and baking its colours per texel ({s['target_faces']:,} faces)")
        # the surface rebuild allocates outside torch's cache: on an A40 (48 GB) it ran out of memory at the
        # 1536 grid with the models still on the GPU (Dec 21), so they wait on the CPU while it runs
        self._pipe.cpu()
        torch.cuda.empty_cache()
        try:
            data = export_game_mesh(mesh, int(s["target_faces"]), int(s.get("texture_px", 0) or 0))
        finally:
            self._pipe.cuda()
        peak = int(torch.cuda.max_memory_allocated() / 2**20)
        torch.cuda.empty_cache()
        progress(1.0, "done")
        return WorkerResult(
            data,
            {
                "settings": s,
                "seconds": round(time.perf_counter() - t0, 2),
                "peak_vram_allocated_mb": peak,
                "pbr": b"trellis2_pbr" in data,  # per-texel PBR maps; False when it fell back to vertex colours
                "gpu": gpu_info(),
            },
        )
