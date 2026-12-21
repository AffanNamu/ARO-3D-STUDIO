"""One TRELLIS.2 run (the worker's own engine and licence-clean export): cut-out in, raw textured GLB out. Nothing else runs on the GPU.

Usage: python gen_raw.py CUT_PNG OUT_DIR [PRESET]
Writes OUT_DIR/raw.glb (the engine's output, untouched: PBR maps per texel, no nvdiffrast) and OUT_DIR/gen.json (timings, VRAM, pbr flag).
Weights from /w/models (dl2.py): TRELLIS.2-4B (MIT), DINOv3 mirror (Meta DINOv3 licence), BiRefNet (MIT) in place of RMBG-2.0 (CC BY-NC).
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, "/w/TRELLIS.2")
from PIL import Image  # noqa: E402

from aro_worker.engines import trellis2 as T  # noqa: E402

M = "/w/models"


class LocalTrellis2(T.Trellis2Engine):
    def load(self):
        cfg_path = Path(f"{M}/microsoft/TRELLIS.2-4B/pipeline.json")
        cfg = json.loads(cfg_path.read_text())
        cfg["args"]["image_cond_model"]["args"]["model_name"] = f"{M}/camenduru/dinov3-vitl16-pretrain-lvd1689m"
        cfg["args"]["rembg_model"]["args"]["model_name"] = f"{M}/ZhengPeng7/BiRefNet"
        cfg_path.write_text(json.dumps(cfg, indent=2))
        T.block_nvdiffrast()
        from trellis2.pipelines import Trellis2ImageTo3DPipeline

        self._pipe = Trellis2ImageTo3DPipeline.from_pretrained(f"{M}/microsoft/TRELLIS.2-4B")
        self._pipe.cuda()
        self.version = "TRELLIS.2-4B@local"


def main(cut: Path, out: Path, preset: str = "HIGH") -> None:
    out.mkdir(parents=True, exist_ok=True)
    eng = LocalTrellis2()
    t = time.time()
    eng.load()
    load_s = round(time.time() - t, 1)
    print("LOADED", load_s, flush=True)
    res = eng.generate(Image.open(cut), {"preset": preset}, lambda f, m: print(f"{f:.2f} {m}", flush=True), lambda: False)
    (out / "raw.glb").write_bytes(res.glb)
    meta = {"load_seconds": load_s, **res.details, "bytes": len(res.glb)}
    (out / "gen.json").write_text(json.dumps(meta, default=str, indent=1))
    print("RAW_DONE", json.dumps(meta, default=str), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), *(sys.argv[3:4] or []))
