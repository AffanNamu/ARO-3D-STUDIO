"""Background removal behind a replaceable interface (spec §4, §8)."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

from aro_studio.core.errors import EngineUnavailableError, InvalidInputError

# The rembg PACKAGE is MIT, but each background-removal MODEL it downloads has its own licence and rembg changes its default over
# time (2.0.86 defaults to BRIA RMBG-2.0, a ~1 GB model). We therefore NEVER rely on rembg's default: the model is chosen here.
# Allow-list (licences as recalled from the upstream repositories - confirm before relying on them commercially):
#   u2net, u2netp   U^2-Net, Apache-2.0        isnet-general-use   DIS / IS-Net, Apache-2.0
REMBG_ALLOWED_MODELS = ("u2net", "u2netp", "isnet-general-use")
REMBG_DEFAULT_MODEL = "u2net"
# Blocked until a person has read the licence for that exact artefact (BRIA RMBG is published for NON-commercial use, as far as we know).
REMBG_BLOCKED_PREFIXES = ("bria",)


def rembg_model_name() -> str:
    name = os.environ.get("ARO_REMBG_MODEL", REMBG_DEFAULT_MODEL).strip()
    if name.lower().startswith(REMBG_BLOCKED_PREFIXES):
        raise InvalidInputError(
            f"Background-removal model '{name}' is blocked: it is published under a non-commercial licence (unverified here).",
            recommended_action=f"Use one of {list(REMBG_ALLOWED_MODELS)} (ARO_REMBG_MODEL), or have the licence read and verified first.",
        )
    if name not in REMBG_ALLOWED_MODELS:
        raise InvalidInputError(
            f"Background-removal model '{name}' is not on the allow-list.",
            recommended_action=f"Use one of {list(REMBG_ALLOWED_MODELS)}; adding a model needs its licence read and recorded.",
        )
    return name


class BackgroundRemover(ABC):
    id: str
    name: str

    @abstractmethod
    def available(self) -> tuple[bool, str]:
        """(usable, reason-if-not)."""

    @abstractmethod
    def remove(self, image: Image.Image) -> Image.Image:
        """Return an RGBA image whose alpha is the foreground matte."""


def border_pixels(rgb: np.ndarray, width: int = 4) -> np.ndarray:
    top, bottom = rgb[:width].reshape(-1, 3), rgb[-width:].reshape(-1, 3)
    left, right = rgb[:, :width].reshape(-1, 3), rgb[:, -width:].reshape(-1, 3)
    return np.concatenate([top, bottom, left, right])


def background_stats(image: Image.Image) -> dict:
    """Describe the image border: dominant colour and how uniform it is."""
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    bp = border_pixels(rgb)
    med = np.median(bp, axis=0)
    dist = np.linalg.norm(bp - med, axis=1)
    return {
        "color": [int(c) for c in med],
        "spread": float(np.percentile(dist, 90)),  # 90th pct distance from median, in 0..441 RGB units
        "uniform": bool(np.percentile(dist, 90) < 18.0),
    }


def cast_shadow(
    rgb: np.ndarray,
    background: np.ndarray,
    bg_color: list[int],
    *,
    k_lo: float = 0.3,
    cos_min: float = 0.996,
    grad_max: float = 10.0,
    below: float = 0.55,
) -> np.ndarray:
    """The object's cast shadow on a studio floor: pixels that are a darker shade of the background colour (same hue, 30-100% as
    bright), smooth (no texture), in the lower part of the object and touching the background. Kept in the matte, the 3D engine
    builds the shadow as a flat plate under the object (the Dec 21 keke stood on a grey-green plate); grey parts of the object itself
    are textured or not connected to the background, so they stay."""
    b = np.asarray(bg_color, dtype=np.float32)
    bn = float(np.linalg.norm(b)) + 1e-6
    n = np.linalg.norm(rgb, axis=2) + 1e-6
    k = n / bn
    cos = (rgb @ b) / (n * bn)
    g = ndimage.gaussian_filter(rgb.mean(axis=2), 1.0)
    grad = np.hypot(ndimage.sobel(g, 0), ndimage.sobel(g, 1)) / 8.0
    cand = (cos > cos_min) & (k > k_lo) & (k < 1.0) & (grad < grad_max) & ~background
    rows = np.flatnonzero((~background).any(axis=1))
    if not len(rows):
        return np.zeros_like(background)
    top, bot = int(rows[0]), int(rows[-1])
    cand[: int(top + below * (bot - top))] = False
    lab, _n = ndimage.label(cand)
    touch = np.unique(lab[ndimage.binary_dilation(background, iterations=2) & cand])
    return np.isin(lab, touch[touch != 0])


class BorderColorMatte(BackgroundRemover):
    """Classical matting for plain/studio backgrounds.

    Estimates the background colour from the image border, marks pixels whose colour differs, and keeps
    only background that is *connected to the border* so interior regions that happen to share the
    background colour (e.g. white windows) are kept. Works for uniform backgrounds; it is NOT a general
    segmentation model - use RembgRemover (or a future segmentation engine) for cluttered scenes.
    """

    id = "border_color_matte"
    name = "Border-colour matte (classical)"

    def __init__(self, remove_shadow: bool = True) -> None:
        self.remove_shadow = remove_shadow
        self.last_shadow_share = 0.0

    def available(self) -> tuple[bool, str]:
        return True, ""

    def remove(self, image: Image.Image) -> Image.Image:
        rgba = image.convert("RGBA")
        rgb = np.asarray(rgba.convert("RGB"), dtype=np.float32)
        stats = background_stats(rgba)
        dist = np.linalg.norm(rgb - np.array(stats["color"], dtype=np.float32), axis=2)
        thr = max(22.0, stats["spread"] * 2.5 + 8.0)
        bg_candidate = dist < thr
        labels, _n = ndimage.label(bg_candidate)
        border_labels = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
        border_labels = border_labels[border_labels != 0]
        background = np.isin(labels, border_labels)
        self.last_shadow_share = 0.0
        if self.remove_shadow and background.any() and not background.all():
            shadow = cast_shadow(rgb, background, stats["color"])
            self.last_shadow_share = float(shadow.sum() / max(1, (~background).sum()))
            background |= shadow
        fg = ~background
        fg = ndimage.binary_opening(fg, iterations=1)
        fg = ndimage.binary_closing(fg, iterations=2)
        fg = ndimage.binary_fill_holes(fg)
        # keep only the largest connected foreground components (drops speckle)
        lab, n = ndimage.label(fg)
        if n > 1:
            sizes = ndimage.sum(fg, lab, range(1, n + 1))
            keep = [i + 1 for i, s in enumerate(sizes) if s >= 0.02 * sizes.max()]
            fg = np.isin(lab, keep)
        alpha = Image.fromarray((fg * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.0))
        out = rgba.copy()
        out.putalpha(alpha)
        return out


class RembgRemover(BackgroundRemover):
    """Neural matting via the MIT-licensed ``rembg`` package with an EXPLICITLY chosen model (see REMBG_ALLOWED_MODELS)."""

    id = "rembg"
    name = "rembg (explicit model)"

    def __init__(self) -> None:
        self._session = None
        self.model_name: str | None = None

    def available(self) -> tuple[bool, str]:
        try:
            import rembg  # noqa: F401
        except Exception as e:  # noqa: BLE001
            return False, f"'rembg' is not installed ({type(e).__name__}). Install with: pip install rembg onnxruntime"
        return True, ""

    def remove(self, image: Image.Image) -> Image.Image:
        ok, why = self.available()
        if not ok:
            raise EngineUnavailableError(
                why, recommended_action="Install rembg or choose the 'border_color_matte' remover."
            )
        import rembg

        model = rembg_model_name()  # raises for blocked / unknown models BEFORE anything is downloaded
        if self._session is None or self.model_name != model:
            self._session = rembg.new_session(model)
            self.model_name = model
        return rembg.remove(image.convert("RGBA"), session=self._session).convert("RGBA")


REMOVERS: dict[str, BackgroundRemover] = {r.id: r for r in (BorderColorMatte(), RembgRemover())}


def get_remover(remover_id: str) -> BackgroundRemover:
    try:
        return REMOVERS[remover_id]
    except KeyError:
        from aro_studio.core.errors import InvalidInputError

        raise InvalidInputError(
            f"Unknown background remover '{remover_id}'.", recommended_action=f"Use one of: {sorted(REMOVERS)}"
        ) from None
