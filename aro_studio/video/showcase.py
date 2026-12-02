"""ARO Video, first piece: a showcase film of a 3D model, rendered frame by frame, encoded to MP4.

    python -m aro_studio.video.showcase car_rigged.glb --out car.mp4 --title "ARO 480" --subtitle "Tractor unit" \\
        --motion drive --style sunset --seconds 8

How: ``showcase.html`` is a three.js scene in which every frame is a pure function of time (no clock, no animation loop). It is
served from a private temporary folder on 127.0.0.1, opened in headless Chromium, stepped through ``window.aroRenderFrame(t)`` for
each frame, screenshotted, and piped into FFmpeg. The same input always gives the same film.

What it uses from the model: ARO's rig. ``Spin_*`` nodes turn at the speed the road moves (angle = distance / wheel radius, the
radius from the vehicle metadata ARO exports) and ``Steer_*`` nodes steer gently, so a rigged vehicle really drives. A model
without a rig still renders (motion ``turntable`` suits it best).

Open-source parts, all permissive: three.js (MIT) for the scene, Chromium for rendering, FFmpeg for encoding (run as a separate
program). Nothing is downloaded at render time.

Honesty: every film carries a visible "Made with ARO 3D" label and the MP4's metadata says the 3D model was AI-generated when it
was. Remove neither for content you publish: AI-generated media should be identifiable as such.
"""

from __future__ import annotations

import argparse
import functools
import glob
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TEMPLATE = Path(__file__).with_name("showcase.html")
THREE_FILES = [  # the files the scene imports (GLTFLoader pulls in its two utils)
    "build/three.module.js",
    "build/three.core.js",
    "examples/jsm/loaders/GLTFLoader.js",
    "examples/jsm/utils/BufferGeometryUtils.js",
    "examples/jsm/utils/SkeletonUtils.js",
    "examples/jsm/environments/RoomEnvironment.js",
]
LAUNCH_ARGS = ["--use-gl=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]


class VideoError(RuntimeError):
    pass


@dataclass
class ShowcaseOptions:
    seconds: float = 8.0
    fps: int = 30
    width: int = 1280
    height: int = 720
    motion: str = "drive"  # drive | turntable
    camera: str = "track"  # track (moving tracking shot) | side (fixed, beside the vehicle)
    style: str = "sunset"  # sunset | studio
    title: str = ""
    subtitle: str = ""
    end_mark: str = "ARO 3D 1.0"
    end_tag: str = "Made with ARO 3D"
    label: str = "Made with ARO 3D"
    speed_mps: float = 6.0  # driving speed for the road and the wheel spin
    motion_blur: int = (
        3  # sub-frames blended per frame (1 = off): spinning wheels and camera moves blur like a real shutter
    )
    shutter: float = 0.5  # fraction of the frame interval the "shutter" is open (0.5 = the film-standard 180 degrees)
    ai_generated: bool = True  # written into the MP4 metadata
    crf: int = 18

    def validate(self) -> None:
        if self.motion not in ("drive", "turntable"):
            raise VideoError("motion must be 'drive' or 'turntable'")
        if self.camera not in ("track", "side"):
            raise VideoError("camera must be 'track' or 'side'")
        if self.style not in ("sunset", "studio"):
            raise VideoError("style must be 'sunset' or 'studio'")
        if not 1 <= self.seconds <= 60 or not 12 <= self.fps <= 60:
            raise VideoError("seconds must be 1-60 and fps 12-60")
        if not 1 <= self.motion_blur <= 16 or not 0.0 < self.shutter <= 1.0:
            raise VideoError("motion_blur must be 1-16 sub-frames and shutter in (0, 1]")
        if not (320 <= self.width <= 3840 and 240 <= self.height <= 2160) or self.width % 2 or self.height % 2:
            raise VideoError("width/height must be even and between 320x240 and 3840x2160")
        for text in (self.title, self.subtitle, self.end_mark, self.end_tag, self.label):
            if len(text) > 80:
                raise VideoError("text fields are limited to 80 characters")


def find_three() -> Path:
    """three.js from ARO_THREE_DIR, else the web app's installed copy."""
    for cand in (os.environ.get("ARO_THREE_DIR"), Path(__file__).resolve().parents[2] / "apps/web/node_modules/three"):
        if cand and all((Path(cand) / f).is_file() for f in THREE_FILES):
            return Path(cand)
    raise VideoError(
        "three.js was not found: set ARO_THREE_DIR to an installed 'three' package (or run 'npm ci' in apps/web)."
    )


def find_chromium() -> str | None:
    for pat in (os.environ.get("ARO_CHROMIUM", ""), "/opt/pw-browsers/chromium-*/chrome-linux*/chrome"):
        for f in sorted(glob.glob(pat)) if pat else []:
            return f
    return None


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - signature fixed by the base class
        pass


def _stage(glb: Path, opts: ShowcaseOptions, three: Path, root: Path) -> None:
    """Everything the page loads, in one private folder: the page, the model and the three.js files."""
    cfg = {
        "width": opts.width,
        "height": opts.height,
        "seconds": opts.seconds,
        "motion": opts.motion,
        "camera": opts.camera,
        "style": opts.style,
        "title": opts.title,
        "subtitle": opts.subtitle,
        "endMark": opts.end_mark,
        "endTag": opts.end_tag,
        "label": opts.label,
        "speed": opts.speed_mps,
    }
    # JSON inside a <script type="application/json">: escape "<" so no text can close the tag; the page reads it with JSON.parse
    payload = json.dumps(cfg).replace("<", "\\u003c")
    (root / "index.html").write_text(TEMPLATE.read_text().replace("__ARO_CONFIG__", payload))
    shutil.copyfile(glb, root / "model.glb")
    for rel in THREE_FILES:
        dst = root / "three" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(three / rel, dst)


def _frame(page: Any, t: float, opts: ShowcaseOptions) -> bytes:
    """One frame as PNG bytes. With motion blur, several instants inside the shutter interval are rendered and averaged."""
    n = opts.motion_blur
    if n == 1:
        page.evaluate("t => window.aroRenderFrame(t)", t)
        return bytes(page.screenshot(type="png"))
    import io

    import numpy as np
    from PIL import Image

    open_s = opts.shutter / opts.fps
    acc: Any = None
    for k in range(n):
        page.evaluate("t => window.aroRenderFrame(t)", max(0.0, t - open_s / 2 + open_s * (k + 0.5) / n))
        img = np.asarray(Image.open(io.BytesIO(page.screenshot(type="png"))).convert("RGB"), dtype=np.float32)
        acc = img if acc is None else acc + img
    buf = io.BytesIO()
    Image.fromarray(np.clip(acc / n + 0.5, 0, 255).astype(np.uint8)).save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def _jpeg(png: bytes) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.open(io.BytesIO(png)).convert("RGB").save(buf, "JPEG", quality=90)
    return buf.getvalue()


def render_showcase(glb: Path, out: Path, opts: ShowcaseOptions | None = None) -> dict[str, Any]:
    """Render ``glb`` into the MP4 ``out``. Returns a report (frames, seconds taken, size, poster path)."""
    opts = opts or ShowcaseOptions()
    opts.validate()
    if not glb.is_file() or glb.read_bytes()[:4] != b"glTF":
        raise VideoError(f"{glb} is not a GLB file")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise VideoError("FFmpeg is not installed (it encodes the film).")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise VideoError("Playwright is not installed (it drives the headless browser).") from e
    three = find_three()
    out.parent.mkdir(parents=True, exist_ok=True)
    frames = int(round(opts.seconds * opts.fps))
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="aro_video_") as td:
        root = Path(td)
        _stage(glb, opts, three, root)
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(root)))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{httpd.server_address[1]}/index.html"
        meta = "ARO 3D showcase film" + ("; the 3D model was AI-generated" if opts.ai_generated else "")
        enc = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
            [
                ffmpeg, "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(opts.fps), "-i", "-",
                "-c:v", "libx264", "-preset", "medium", "-crf", str(opts.crf), "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", "-metadata", f"comment={meta}", "-metadata", "encoder=ARO 3D", str(out),
            ],
            stdin=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )  # fmt: skip
        errors: list[str] = []
        poster = out.with_suffix(".jpg")
        try:
            with sync_playwright() as p:
                exe = find_chromium()
                browser = (
                    p.chromium.launch(executable_path=exe, args=LAUNCH_ARGS)
                    if exe
                    else p.chromium.launch(args=LAUNCH_ARGS)
                )
                page = browser.new_page(viewport={"width": opts.width, "height": opts.height})
                page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
                page.on(
                    "console", lambda m: errors.append(m.text) if m.type == "error" and "404" not in m.text else None
                )
                page.on(
                    "response",
                    lambda r: (
                        errors.append(f"HTTP {r.status} for {r.url.rsplit('/', 1)[-1]}") if r.status >= 400 else None
                    ),
                )
                page.goto(url)
                try:
                    page.wait_for_function("window.aroState === 'ready'", timeout=120_000)
                except Exception as e:  # noqa: BLE001 - report what the page said
                    raise VideoError(f"the scene did not load: {errors[:3] or type(e).__name__}") from e
                for i in range(frames):
                    png = _frame(page, i / opts.fps, opts)
                    assert enc.stdin is not None
                    enc.stdin.write(png)
                    if i == int(frames * 0.4):
                        poster.write_bytes(_jpeg(png))
                browser.close()
        finally:
            httpd.shutdown()
            if enc.stdin:
                enc.stdin.close()
            code = enc.wait(timeout=300)
        if code != 0:
            raise VideoError(f"FFmpeg failed: {(enc.stderr.read() if enc.stderr else b'').decode()[:300]}")
    if errors:
        raise VideoError(f"the scene reported errors: {errors[:3]}")
    return {
        "out": str(out),
        "poster": str(poster),
        "frames": frames,
        "seconds": opts.seconds,
        "fps": opts.fps,
        "size": [opts.width, opts.height],
        "bytes": out.stat().st_size,
        "render_seconds": round(time.time() - t0, 1),
        "motion": opts.motion,
        "style": opts.style,
        "motion_blur": opts.motion_blur,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", type=Path, help="GLB (a rigged one from 'python -m aro_studio.vehicles.prepare' drives)")
    ap.add_argument("--out", type=Path, default=Path("showcase.mp4"))
    ap.add_argument("--motion", default="drive", choices=["drive", "turntable"])
    ap.add_argument("--style", default="sunset", choices=["sunset", "studio"])
    ap.add_argument(
        "--camera", default="track", choices=["track", "side"], help="drive only: tracking shot or fixed side view"
    )
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--size", default="1280x720", help="WIDTHxHEIGHT, e.g. 1920x1080 or 1080x1920 for vertical")
    ap.add_argument("--title", default="")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--blur", type=int, default=3, help="motion-blur sub-frames per frame (1 = off, faster preview)")
    ap.add_argument("--not-ai", action="store_true", help="the model was NOT AI-generated (changes only the metadata)")
    a = ap.parse_args(argv)
    w, h = (int(x) for x in a.size.lower().split("x"))
    opts = ShowcaseOptions(
        seconds=a.seconds, fps=a.fps, width=w, height=h, motion=a.motion, camera=a.camera, style=a.style, title=a.title,
        subtitle=a.subtitle, ai_generated=not a.not_ai, motion_blur=a.blur,
    )  # fmt: skip
    try:
        rep = render_showcase(a.model, a.out, opts)
    except VideoError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
