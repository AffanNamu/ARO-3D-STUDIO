"""Automatic "looks like the photo" score (the 40-point part of the quality score), with no hand rating.

For every reference photo of the object (the photo the model was made from, and any other photos of the same object):

1. Fit the camera the photo was taken from (``texturing.camera.fit_camera``, seeded by the photo's azimuth hint when given).
2. Render the textured model from that camera (``utils.render.render_textured``).
3. Put the photo's cut-out and the render on the same grey background and crop both to their own outline, so position and size
   do not count, only appearance.
4. Compare them two ways:
   * **features** (weight 0.7): cosine similarity of DINOv2 image features (``facebook/dinov2-base``, Apache-2.0). DINOv2 features
     are what image-to-3D papers and arenas use to judge whether two views show the same object with the same parts and look;
   * **colour** (weight 0.3): overlap of the two images' hue-saturation-value histograms (catches a smeared or wrongly coloured
     surface that still has the right shape).
5. Map each to 0..1 between a floor and a ceiling (``FEATURE_RANGE``, ``COLOUR_RANGE``), average the views, × 40.

A photo the model was **not** built from is the honest test of the sides the main photo cannot see: it is marked ``held_out`` and
reported separately, so the score cannot be inflated by projecting a photo and then comparing the model with that same photo.
When held-out photos exist, the score is 40% the views the model saw and 60% the views it did not.

The embedder is an interface, so tests run with a stand-in and the benchmark can swap in another model.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

import numpy as np
import trimesh
from PIL import Image

FEATURE_RANGE = (0.55, 0.92)  # cosine similarity: unrelated objects sit near the floor, the photo against itself is 1.0
COLOUR_RANGE = (0.35, 0.90)  # histogram intersection
FEATURE_WEIGHT = 0.7
SEEN_WEIGHT, HELD_OUT_WEIGHT = 0.4, 0.6
BACKGROUND = (128, 128, 128)
EMBED_MODEL = "facebook/dinov2-base"
# the only checkpoints the score loads, each pinned to one Hugging Face commit (bandit B615)
EMBED_REVISIONS = {"facebook/dinov2-base": "f9e44c814b77203eaa57a6bdbbd535f21ede1415"}


class Embedder(Protocol):
    def embed(self, images: list[Image.Image]) -> np.ndarray: ...  # (N, D), rows L2-normalised


@dataclass
class Reference:
    image: Image.Image  # RGBA cut-out of the object (alpha = object)
    name: str = "photo"
    azimuth_hint_deg: float | None = None
    held_out: bool = False  # True: the model was NOT built from this photo


@dataclass
class ViewLooks:
    name: str
    held_out: bool
    azimuth_deg: float
    elevation_deg: float
    silhouette_iou: float
    feature_similarity: float
    colour_similarity: float
    score: float  # 0..1


@dataclass
class LooksReport:
    points: float  # 0..40
    seen: float | None  # 0..1, mean over photos the model was built from
    held_out: float | None  # 0..1, mean over photos it was not built from
    views: list[ViewLooks] = field(default_factory=list)
    renders: list[Image.Image] = field(default_factory=list, repr=False)  # side-by-side pairs, for the evidence sheet

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("renders", None)
        return d


def _ramp(x: float, lo_hi: tuple[float, float]) -> float:
    lo, hi = lo_hi
    return float(np.clip((x - lo) / (hi - lo), 0.0, 1.0))


def on_background(rgba: Image.Image, size: int = 224, pad: float = 0.06) -> Image.Image:
    """The cut-out on grey, cropped square around its outline (so size and position do not matter)."""
    a = np.asarray(rgba.convert("RGBA"))
    ys, xs = np.where(a[..., 3] > 127)
    if xs.size == 0:
        return Image.new("RGB", (size, size), BACKGROUND)
    side = int(max(np.ptp(xs), np.ptp(ys)) * (1 + 2 * pad)) + 2
    cx, cy = (int(np.min(xs)) + int(np.max(xs))) // 2, (int(np.min(ys)) + int(np.max(ys))) // 2
    canvas = Image.new("RGB", (side, side), BACKGROUND)
    canvas.paste(rgba, (side // 2 - int(cx), side // 2 - int(cy)), rgba)
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def colour_similarity(a: Image.Image, b: Image.Image, mask_a: np.ndarray, mask_b: np.ndarray, bins: int = 12) -> float:
    """Histogram intersection of HSV colours inside each image's own outline."""

    def hist(img: Image.Image, mask: np.ndarray) -> np.ndarray:
        hsv = np.asarray(img.convert("HSV"), dtype=np.int32)[mask]
        if len(hsv) == 0:
            return np.zeros(bins**3)
        q = np.minimum(hsv * bins // 256, bins - 1)
        h = np.bincount(q[:, 0] * bins * bins + q[:, 1] * bins + q[:, 2], minlength=bins**3).astype(np.float64)
        return h / h.sum()

    return float(np.minimum(hist(a, mask_a), hist(b, mask_b)).sum())


def render_rgba(
    mesh: trimesh.Trimesh, texture: Image.Image | None, az: float, el: float, size: int = 512
) -> Image.Image:
    """The textured render with the background made transparent (rendered twice on two backgrounds: pixels that change are empty)."""
    from aro_studio.utils.render import render_textured

    a = np.asarray(render_textured(mesh, texture, azimuth_deg=az, elevation_deg=el, size=size, background=(0, 0, 0)))
    b = np.asarray(
        render_textured(mesh, texture, azimuth_deg=az, elevation_deg=el, size=size, background=(255, 255, 255))
    )
    alpha = (np.abs(a.astype(int) - b.astype(int)).sum(axis=2) < 30).astype(np.uint8) * 255
    out = Image.fromarray(a).convert("RGBA")
    out.putalpha(Image.fromarray(alpha))
    return out


def looks_score(
    mesh: trimesh.Trimesh,
    texture: Image.Image | None,
    references: list[Reference],
    embedder: Embedder,
    *,
    render_size: int = 512,
) -> LooksReport:
    """Score how much the textured model looks like each reference photo. See the module docstring."""
    from aro_studio.texturing.camera import fit_camera

    if not references:
        raise ValueError("looks_score needs at least one reference photo")
    pairs: list[tuple[Image.Image, Image.Image]] = []
    cams = []
    for ref in references:
        alpha = np.asarray(ref.image.convert("RGBA"))[..., 3] > 127
        cam = fit_camera(mesh, alpha, azimuth_hint_deg=ref.azimuth_hint_deg)
        cams.append(cam)
        r = render_rgba(mesh, texture, cam.azimuth_deg, cam.elevation_deg, render_size)
        pairs.append((on_background(ref.image), on_background(r)))
    flat = [im for p in pairs for im in p]
    emb = embedder.embed(flat)
    views: list[ViewLooks] = []
    for i, ref in enumerate(references):
        pa, pb = pairs[i]
        feat = float(np.clip(emb[2 * i] @ emb[2 * i + 1], -1, 1))
        ma = np.asarray(pa).astype(int)
        mb = np.asarray(pb).astype(int)
        bg = np.array(BACKGROUND)
        col = colour_similarity(pa, pb, np.abs(ma - bg).sum(2) > 6, np.abs(mb - bg).sum(2) > 6)
        s = FEATURE_WEIGHT * _ramp(feat, FEATURE_RANGE) + (1 - FEATURE_WEIGHT) * _ramp(col, COLOUR_RANGE)
        views.append(
            ViewLooks(
                name=ref.name,
                held_out=ref.held_out,
                azimuth_deg=round(cams[i].azimuth_deg, 1),
                elevation_deg=round(cams[i].elevation_deg, 1),
                silhouette_iou=round(float(cams[i].iou), 3),
                feature_similarity=round(feat, 4),
                colour_similarity=round(col, 4),
                score=round(s, 4),
            )
        )
    seen = [v.score for v in views if not v.held_out]
    held = [v.score for v in views if v.held_out]
    m_seen = float(np.mean(seen)) if seen else None
    m_held = float(np.mean(held)) if held else None
    if m_seen is not None and m_held is not None:
        total = SEEN_WEIGHT * m_seen + HELD_OUT_WEIGHT * m_held
    else:
        total = m_seen if m_seen is not None else float(m_held or 0.0)
    sheets: list[Image.Image] = []
    for pa, pb in pairs:
        pair = Image.new("RGB", (pa.width * 2, pa.height), (255, 255, 255))
        pair.paste(pa, (0, 0))
        pair.paste(pb, (pa.width, 0))
        sheets.append(pair)
    return LooksReport(
        points=round(40.0 * total, 2),
        seen=None if m_seen is None else round(m_seen, 4),
        held_out=None if m_held is None else round(m_held, 4),
        views=views,
        renders=sheets,
    )


class DinoEmbedder:
    """DINOv2 image features (``facebook/dinov2-base``, Apache-2.0): the CLS token and the mean patch token, concatenated."""

    def __init__(self, model: str = EMBED_MODEL, device: str | None = None):
        import torch
        from transformers import AutoImageProcessor, AutoModel

        if model not in EMBED_REVISIONS:
            raise ValueError("only the Apache-2.0 DINOv2 checkpoints are allowed here")
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        rev = EMBED_REVISIONS[model]
        self.processor = AutoImageProcessor.from_pretrained(model, revision=rev)
        self.model = AutoModel.from_pretrained(model, revision=rev).to(self.device).eval()

    def embed(self, images: list[Image.Image]) -> np.ndarray:
        import torch

        inputs = self.processor(images=[im.convert("RGB") for im in images], return_tensors="pt").to(self.device)
        with torch.no_grad():
            h = self.model(**inputs).last_hidden_state
        v = torch.cat([h[:, 0], h[:, 1:].mean(dim=1)], dim=-1).float().cpu().numpy()
        return v / np.linalg.norm(v, axis=1, keepdims=True)
