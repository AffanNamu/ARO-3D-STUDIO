"""Photo clean-up before reconstruction: cut out the object and paint out the people in it.

A street photo of a keke has a driver and a passenger inside and a busy street around it. Both end up in the model when the photo
goes in as it is: the engine builds the people into the cabin, and the texture projection paints them onto the seats. This module
makes the photo that the engine and the texture should see:

1. **Find** the object and the people with a text-prompted detector (Grounding DINO): ``"<subject>."`` and ``"person."``.
2. **Segment** each box with SAM, prompted by the box.
3. **Decide** which people belong to the object: a person whose box lies mostly inside the object's box (the driver, a passenger,
   a rider). People elsewhere are street and are dropped with the background.
4. **Object mask** = the object's segment, plus the people inside it (they stand in front of the cabin, so the cabin is behind
   them), with holes filled.
5. **Paint out** the people inside the object with LaMa, using the real photo around them as context, then cut the object out.

The result also carries ``people_mask``: the pixels that were painted rather than photographed. The texture projection gives them
a low weight, so a real photo of the same spot from another side wins over the painted guess.

Licences of what this module loads (read from the model cards on Hugging Face, 2026-12-19, evidence grade G):

| Part | Model | Licence |
|------|-------|---------|
| detector | ``IDEA-Research/grounding-dino-tiny`` / ``-base`` | Apache-2.0 |
| segmenter | ``facebook/sam-vit-base`` / ``-large`` / ``-huge`` | Apache-2.0 |
| inpainter | ``Carve/LaMa-ONNX`` (``lama_fp32.onnx``, big-lama exported to ONNX, fixed 512 x 512) | Apache-2.0 |

No BRIA model, no non-commercial weights. The three backends are small interfaces, so tests run the logic with stand-ins and a
deployment can swap a backend without touching the logic.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
from PIL import Image
from scipy import ndimage

DETECTOR_MODEL = os.environ.get("ARO_CLEANUP_DETECTOR", "IDEA-Research/grounding-dino-tiny")
SEGMENTER_MODEL = os.environ.get("ARO_CLEANUP_SEGMENTER", "facebook/sam-vit-base")
INPAINTER_REPO = os.environ.get("ARO_CLEANUP_INPAINTER", "Carve/LaMa-ONNX")
INPAINTER_FILE = "lama_fp32.onnx"
# The only checkpoints this module loads, each pinned to one Hugging Face commit so a change upstream can never swap the weights
# under us (bandit B615). Another checkpoint is added here together with its commit id.
ALLOWED_MODELS = {
    "IDEA-Research/grounding-dino-tiny": "a2bb814dd30d776dcf7e30523b00659f4f141c71",
    "facebook/sam-vit-base": "70c1a07f894ebb5b307fd9eaaee97b9dfc16068f",
    "Carve/LaMa-ONNX": "c3c0c9e468934d62e79c329e35d82dd09ff8c444",
}

# Words the detector understands better than the catalogue's category names.
SUBJECT_WORDS = {
    "special_vehicle": "auto rickshaw",
    "keke": "auto rickshaw",
    "tricycle": "auto rickshaw",
    "motorcycle": "motorcycle",
    "car": "car",
    "bus": "bus",
    "truck": "truck",
}


@dataclass
class Box:
    x0: float
    y0: float
    x1: float
    y1: float
    score: float
    label: str

    @property
    def area(self) -> float:
        return max(0.0, self.x1 - self.x0) * max(0.0, self.y1 - self.y0)

    def share_inside(self, other: Box) -> float:
        """Share of this box's area that lies inside ``other``."""
        w = max(0.0, min(self.x1, other.x1) - max(self.x0, other.x0))
        h = max(0.0, min(self.y1, other.y1) - max(self.y0, other.y0))
        return (w * h) / self.area if self.area > 0 else 0.0


class Detector(Protocol):
    def detect(self, image: Image.Image, phrases: list[str]) -> list[Box]: ...


class Segmenter(Protocol):
    def segment(self, image: Image.Image, boxes: list[Box]) -> list[np.ndarray]: ...


class Inpainter(Protocol):
    def inpaint(self, image: Image.Image, mask: np.ndarray) -> Image.Image: ...


@dataclass
class CleanupResult:
    rgba: Image.Image  # full-size RGBA: the object with people painted out, everything else transparent
    object_mask: np.ndarray  # bool HxW
    people_mask: np.ndarray  # bool HxW: painted, not photographed (inside the object only)
    people_inside: int
    people_outside: int
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        h, w = self.object_mask.shape
        return {
            "people_removed": self.people_inside,
            "people_in_background": self.people_outside,
            "object_share": round(float(self.object_mask.mean()), 4),
            "painted_share_of_object": round(float(self.people_mask.sum() / max(1, self.object_mask.sum())), 4),
            "size": [w, h],
            **self.detail,
        }


def subject_phrase(subject: str | None, category: str | None = None) -> str:
    """The detector prompt for the object: lower case, ending with a dot (Grounding DINO's format)."""
    text = (subject or "").strip().lower() or SUBJECT_WORDS.get((category or "").lower(), "") or "object"
    return text.rstrip(".") + "."


def pick_subject(boxes: list[Box], width: int, height: int) -> Box | None:
    """The object is the detection with the best mix of confidence, size and closeness to the centre."""
    if not boxes:
        return None
    cx, cy, diag = width / 2, height / 2, float(np.hypot(width, height))

    def rank(b: Box) -> float:
        size = b.area / float(width * height)
        off = np.hypot((b.x0 + b.x1) / 2 - cx, (b.y0 + b.y1) / 2 - cy) / diag
        return b.score + 0.8 * min(size, 0.6) - 0.5 * off

    return max(boxes, key=rank)


def _clean_mask(mask: np.ndarray) -> np.ndarray:
    """Largest connected piece plus pieces at least 5% its size, holes filled."""
    m = ndimage.binary_fill_holes(mask)
    lab, n = ndimage.label(m)
    if n > 1:
        sizes = ndimage.sum(m, lab, range(1, n + 1))
        keep = [i + 1 for i, s in enumerate(sizes) if s >= 0.05 * sizes.max()]
        m = np.isin(lab, keep)
    return np.asarray(m, dtype=bool)


def clean_photo(
    image: Image.Image,
    *,
    detector: Detector,
    segmenter: Segmenter,
    inpainter: Inpainter | None,
    subject: str | None = None,
    category: str | None = None,
    person_threshold: float = 0.35,
    inside_share: float = 0.6,
    grow_px: int | None = None,
) -> CleanupResult:
    """Cut the object out of ``image`` and paint out the people in it. Raises ``ValueError`` when no object is found."""
    rgb = image.convert("RGB")
    w, h = rgb.size
    phrase = subject_phrase(subject, category)
    found = detector.detect(rgb, [phrase, "person."])
    objects = [b for b in found if b.label.rstrip(".") != "person"]
    people = [b for b in found if b.label.rstrip(".") == "person" and b.score >= person_threshold]
    target = pick_subject(objects, w, h)
    if target is None:
        raise ValueError(f"no '{phrase}' found in the photo")

    inside = [p for p in people if p.share_inside(target) >= inside_share]
    outside = [p for p in people if p not in inside]
    masks = segmenter.segment(rgb, [target, *inside])
    obj = np.asarray(masks[0], dtype=bool)
    people_mask = np.zeros((h, w), dtype=bool)
    for m in masks[1:]:
        people_mask |= np.asarray(m, dtype=bool)
    # A person inside the object hides part of it: that part belongs to the object's silhouette. Clip to the object's box so an
    # arm or a leg sticking out of the side does not widen the model.
    x0, y0, x1, y1 = (int(round(v)) for v in (target.x0, target.y0, target.x1, target.y1))
    box_mask = np.zeros((h, w), dtype=bool)
    box_mask[max(0, y0) : min(h, y1), max(0, x0) : min(w, x1)] = True
    people_mask &= box_mask
    obj = _clean_mask(obj | people_mask)
    people_mask &= obj

    grow = grow_px if grow_px is not None else max(4, int(round(0.006 * max(w, h))))
    paint = ndimage.binary_dilation(people_mask, iterations=grow) & obj if people_mask.any() else people_mask
    out = rgb
    painted = False
    if paint.any() and inpainter is not None:
        out = inpainter.inpaint(rgb, paint).convert("RGB")
        painted = True
    alpha = Image.fromarray((obj * 255).astype(np.uint8))
    rgba = out.convert("RGBA")
    rgba.putalpha(alpha)
    return CleanupResult(
        rgba=rgba,
        object_mask=obj,
        people_mask=paint if painted else people_mask,
        people_inside=len(inside),
        people_outside=len(outside),
        detail={
            "subject": phrase,
            "subject_score": round(target.score, 3),
            "subject_box": [round(v, 1) for v in (target.x0, target.y0, target.x1, target.y1)],
            "painted": painted,
            "people_scores": [round(p.score, 3) for p in inside],
        },
    )


def crop_to_object(result: CleanupResult, margin: float = 0.06) -> Image.Image:
    """The cut-out cropped to the object with a margin, ready for the engine (RGBA, transparent around)."""
    ys, xs = np.where(result.object_mask)
    if xs.size == 0:
        return result.rgba
    pad = int(round(margin * max(np.ptp(xs), np.ptp(ys))))
    h, w = result.object_mask.shape
    box = (max(0, xs.min() - pad), max(0, ys.min() - pad), min(w, xs.max() + 1 + pad), min(h, ys.max() + 1 + pad))
    return result.rgba.crop(box)


# ============================================================================================================== real backends
def _check(model: str) -> str:
    if model not in ALLOWED_MODELS:
        raise ValueError(f"clean-up model '{model}' is not on the allow-list; its licence must be read first")
    return model


class GroundingDinoDetector:
    """Grounding DINO through ``transformers`` (Apache-2.0)."""

    def __init__(self, model: str = DETECTOR_MODEL, device: str | None = None, box_threshold: float = 0.3):
        import torch
        from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor

        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        rev = ALLOWED_MODELS[_check(model)]
        self.processor = AutoProcessor.from_pretrained(model, revision=rev)
        self.model = AutoModelForZeroShotObjectDetection.from_pretrained(model, revision=rev).to(self.device).eval()
        self.box_threshold = box_threshold

    def detect(self, image: Image.Image, phrases: list[str]) -> list[Box]:
        import torch

        boxes: list[Box] = []
        for phrase in phrases:  # one phrase per pass: labels then never mix
            inputs = self.processor(images=image, text=phrase, return_tensors="pt").to(self.device)
            with torch.no_grad():
                outputs = self.model(**inputs)
            try:
                res = self.processor.post_process_grounded_object_detection(
                    outputs,
                    inputs.input_ids,
                    threshold=self.box_threshold,
                    text_threshold=0.25,
                    target_sizes=[image.size[::-1]],
                )[0]
            except TypeError:  # transformers < 4.51 calls it box_threshold
                res = self.processor.post_process_grounded_object_detection(
                    outputs,
                    inputs.input_ids,
                    box_threshold=self.box_threshold,
                    text_threshold=0.25,
                    target_sizes=[image.size[::-1]],
                )[0]
            for box, score in zip(res["boxes"].tolist(), res["scores"].tolist(), strict=False):
                boxes.append(
                    Box(float(box[0]), float(box[1]), float(box[2]), float(box[3]), score=float(score), label=phrase)
                )
        return boxes


class SamSegmenter:
    """Segment Anything through ``transformers`` (Apache-2.0), one box prompt per mask."""

    def __init__(self, model: str = SEGMENTER_MODEL, device: str | None = None):
        import torch
        from transformers import SamModel, SamProcessor

        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        rev = ALLOWED_MODELS[_check(model)]
        self.processor = SamProcessor.from_pretrained(model, revision=rev)
        self.model = SamModel.from_pretrained(model, revision=rev).to(self.device).eval()

    def segment(self, image: Image.Image, boxes: list[Box]) -> list[np.ndarray]:
        import torch

        prompt = [[[b.x0, b.y0, b.x1, b.y1] for b in boxes]]
        inputs = self.processor(image, input_boxes=prompt, return_tensors="pt").to(self.device)
        with torch.no_grad():
            out = self.model(**inputs, multimask_output=True)
        masks = getattr(self.processor, "image_processor").post_process_masks(  # noqa: B009
            out.pred_masks.cpu(), inputs["original_sizes"].cpu(), inputs["reshaped_input_sizes"].cpu()
        )[0]  # (boxes, 3, H, W)
        scores = out.iou_scores.cpu()[0]  # (boxes, 3)
        best = scores.argmax(dim=-1)
        return [masks[i, int(best[i])].numpy().astype(bool) for i in range(len(boxes))]


class LamaInpainter:
    """big-lama as ONNX (``Carve/LaMa-ONNX``, Apache-2.0), run with onnxruntime. The model takes 512 x 512, so the region around the
    mask is cropped, scaled to 512, painted and pasted back; only masked pixels change."""

    SIZE = 512

    def __init__(self, repo: str = INPAINTER_REPO, filename: str = INPAINTER_FILE, providers: list[str] | None = None):
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download

        path = hf_hub_download(_check(repo), filename, revision=ALLOWED_MODELS[repo])
        avail = ort.get_available_providers()
        prov = providers or [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in avail]
        self.session = ort.InferenceSession(path, providers=prov)
        self.inputs = [i.name for i in self.session.get_inputs()]

    def _run(self, img: np.ndarray, mask: np.ndarray) -> np.ndarray:
        feed = {}
        for name in self.inputs:
            feed[name] = (
                mask[None, None].astype(np.float32)
                if "mask" in name
                else img.transpose(2, 0, 1)[None].astype(np.float32)
            )
        out = self.session.run(None, feed)[0][0].transpose(1, 2, 0)
        if out.max() <= 1.5:  # some exports return 0..1
            out = out * 255.0
        return np.clip(out, 0, 255)

    def inpaint(self, image: Image.Image, mask: np.ndarray) -> Image.Image:
        rgb = np.asarray(image.convert("RGB"))
        h, w = mask.shape
        ys, xs = np.where(mask)
        side = int(max(np.ptp(xs), np.ptp(ys)) * 1.6) + 32
        side = min(max(side, self.SIZE // 2), max(w, h))
        cx, cy = (xs.min() + xs.max()) // 2, (ys.min() + ys.max()) // 2
        x0 = int(np.clip(cx - side // 2, 0, max(0, w - side)))
        y0 = int(np.clip(cy - side // 2, 0, max(0, h - side)))
        x1, y1 = min(w, x0 + side), min(h, y0 + side)
        crop = Image.fromarray(rgb[y0:y1, x0:x1]).resize((self.SIZE, self.SIZE), Image.Resampling.BICUBIC)
        mcrop = Image.fromarray((mask[y0:y1, x0:x1] * 255).astype(np.uint8)).resize(
            (self.SIZE, self.SIZE), Image.Resampling.NEAREST
        )
        m = (np.asarray(mcrop) > 127).astype(np.float32)
        img = np.asarray(crop, dtype=np.float32) / 255.0
        painted = self._run(img, m)
        back = np.asarray(
            Image.fromarray(painted.astype(np.uint8)).resize((x1 - x0, y1 - y0), Image.Resampling.BICUBIC)
        )
        out = rgb.copy()
        region = mask[y0:y1, x0:x1]
        out[y0:y1, x0:x1][region] = back[region]
        return Image.fromarray(out)


def default_cleaner() -> dict[str, Any]:
    """The three real backends (downloads the models on first use)."""
    return {"detector": GroundingDinoDetector(), "segmenter": SamSegmenter(), "inpainter": LamaInpainter()}
