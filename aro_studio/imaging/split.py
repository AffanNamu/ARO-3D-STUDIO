"""Split one picture into parts that are built in 3D one by one (any-picture plan, stages A and B; first version).

Why: the engine (TRELLIS.2) was trained on single objects and builds a whole picture inside one grid, so in a busy picture a car that
is 4% of the picture gets 4% of the detail and floats with nothing under it (mansion test, Dec 27). Building each part on its own
gives every part the whole grid.

How (CPU, no GPU needed):

1. Cut-out of the whole subject (``alpha``): from the picture's own see-through layer, or from BiRefNet (MIT).
2. Depth for every pixel (``depth``, 1 = nearest): Depth Anything V2 Small (Apache-2.0). A part standing in front of another shows a
   jump in depth along its edge.
3. Regions the cut-out missed but that touch the subject at the same depth are added back (the mansion's waterfall rocks), except flat
   strips of ground at the bottom of the picture.
4. The cut-out is cut along strong depth jumps; regions under 2% join their nearest neighbour; neighbours at nearly the same depth
   sharing a long border are joined again (one object cut by its own inner edges); a small part lying inside a bigger one's outline
   joins it (a seat seen through a door).
5. Each part is saved as its own square RGBA picture (the other parts see-through), with its box, depth and share of the subject.

Measured Dec 30 on the ARO test set (pictures with known object outlines, best overlap per object): cartoon living room 0.82,
living room 0.70, kitchen 0.58. Known limits: walls and floors of whole rooms come out as parts; objects touching at the same depth
stay together (a cat on a chair); hidden bits behind another part are left empty (to be painted in on the GPU).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

MEAN = np.array([0.485, 0.456, 0.406])
STD = np.array([0.229, 0.224, 0.225])


@dataclass
class Part:
    name: str
    share_of_subject: float
    box_px: tuple[int, int, int, int]
    depth_median: float
    touches_bottom_of_subject: bool


def _onnx(model: str | Path, im: Image.Image, size: int) -> np.ndarray:
    import onnxruntime as ort  # optional: only needed when a model is run here

    s = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
    x = (np.asarray(im.resize((size, size), Image.Resampling.BICUBIC), np.float32) / 255.0 - MEAN) / STD
    return s.run(None, {s.get_inputs()[0].name: x.transpose(2, 0, 1)[None].astype(np.float32)})[0]


def cutout_birefnet(model: str | Path, im: Image.Image) -> np.ndarray:
    """0..1 foreground for every pixel (BiRefNet ONNX, 1024 input)."""
    a = _onnx(model, im, 1024)[0, 0]
    if a.min() < 0 or a.max() > 1:
        a = 1 / (1 + np.exp(-a))
    small = Image.fromarray((a * 255).clip(0, 255).astype(np.uint8))
    return np.asarray(small.resize(im.size, Image.Resampling.BILINEAR)) / 255.0


def depth_anything(model: str | Path, im: Image.Image) -> np.ndarray:
    """Relative depth for every pixel, 0 (far) .. 1 (near) (Depth Anything V2 ONNX, 518 input)."""
    d = _onnx(model, im, 518)[0]
    d = np.asarray(Image.fromarray(d.astype(np.float32)).resize(im.size, Image.Resampling.BILINEAR))
    return (d - d.min()) / (np.ptp(d) + 1e-6)


def add_missed_regions(fg: np.ndarray, depth: np.ndarray) -> np.ndarray:
    """Regions next to the subject, at its depth, that the cut-out dropped (not sky, not a flat ground strip at the bottom)."""
    h = fg.shape[0]
    lab0, k0 = ndimage.label(fg)
    if k0 == 0:
        return np.zeros_like(fg)
    main0 = lab0 == (1 + int(np.argmax(ndimage.sum(fg, lab0, index=np.arange(1, k0 + 1)))))
    dm = depth[main0]
    lo_d, hi_d = np.percentile(dm, 10), np.percentile(dm, 90)
    base_row = int(np.percentile(np.nonzero(main0)[0], 99))
    cand = ~fg & (depth >= lo_d) & (depth <= hi_d + 0.05)
    cand[base_row:, :] = False
    cand = ndimage.binary_opening(cand, iterations=3)
    cl, ck = ndimage.label(cand)
    touch = ndimage.binary_dilation(fg, iterations=4)
    added = np.zeros_like(fg)
    for i in range(1, ck + 1):
        r = cl == i
        ys, xs = np.nonzero(r)
        flat_ground = (ys.max() >= 0.85 * h) and (int(np.ptp(xs)) > 3 * max(int(np.ptp(ys)), 1))
        if r.sum() > 0.01 * fg.sum() and (r & touch).any() and not flat_ground:
            added |= r
    return added


def split_labels(alpha: np.ndarray, depth: np.ndarray, *, trust_alpha: bool = False) -> np.ndarray:
    """One integer label per pixel (0 = not the subject), one label per part."""
    fg = ndimage.binary_opening(alpha > 0.5, iterations=2)
    added = np.zeros_like(fg) if trust_alpha else add_missed_regions(fg, depth)
    ds = ndimage.gaussian_filter(depth, 1.5)
    g = np.hypot(ndimage.sobel(ds, 0), ndimage.sobel(ds, 1)) / (ds + 0.05)
    if not fg.any():
        return np.zeros(fg.shape, np.int32)
    edge = ndimage.binary_dilation(g > np.percentile(g[fg], 93), iterations=2) & fg
    regions, k = ndimage.label(fg & ~edge)
    area_fg = fg.sum()
    sizes = ndimage.sum(np.ones_like(regions), regions, index=np.arange(1, k + 1))
    big = [i + 1 for i, s in enumerate(np.atleast_1d(sizes)) if s >= 0.02 * area_fg]
    lab = np.where(np.isin(regions, big), regions, 0)
    if not big:
        return fg.astype(np.int32)
    _, (iy, ix) = ndimage.distance_transform_edt(lab == 0, return_indices=True)
    lab = np.where(fg, lab[iy, ix], 0)
    changed = True
    while changed:  # neighbours at about the same depth with a long shared border are one object
        changed = False
        ids = [i for i in np.unique(lab) if i]
        med = {i: float(np.median(depth[lab == i])) for i in ids}
        for i in ids:
            mi = lab == i
            ring = ndimage.binary_dilation(mi, iterations=3) & ~mi
            nb, cnt = np.unique(lab[ring], return_counts=True)
            for j, c in zip(nb, cnt, strict=True):
                if j and j != i and c > 0.15 * ring.sum() and abs(med[i] - med[j]) < 0.06:
                    lab = np.where(mi, j, lab)
                    changed = True
                    break
            if changed:
                break
    al, ak = ndimage.label(added)
    for i in range(1, ak + 1):
        r = al == i
        if r.sum() > 0.05 * area_fg:
            lab = np.where(r, lab.max() + 1, lab)
        elif r.sum() > 0.003 * area_fg:
            ring = ndimage.binary_dilation(r, iterations=3) & ~r
            nb, c = np.unique(lab[ring], return_counts=True)
            c, nb = c[nb > 0], nb[nb > 0]
            if len(nb):
                lab = np.where(r, nb[np.argmax(c)], lab)
    for i in [i for i in np.unique(lab) if i]:  # a small part inside a bigger part's outline belongs to it
        mi = lab == i
        if mi.sum() >= 0.05 * (lab > 0).sum():
            continue
        ys, xs = np.nonzero(mi)
        for j in [j for j in np.unique(lab) if j and j != i]:
            mj = lab == j
            yj, xj = np.nonzero(mj)
            inside = xs.min() >= xj.min() and xs.max() <= xj.max() and ys.min() >= yj.min() and ys.max() <= yj.max()
            if mj.sum() > 4 * mi.sum() and inside:
                lab = np.where(mi, j, lab)
                break
    # renumber 1..n, biggest first
    ids = sorted([i for i in np.unique(lab) if i], key=lambda i: -(lab == i).sum())
    out = np.zeros_like(lab, dtype=np.int32)
    for n, i in enumerate(ids, 1):
        out[lab == i] = n
    return out


def part_pictures(
    im: Image.Image, alpha: np.ndarray, labels: np.ndarray, depth: np.ndarray
) -> list[tuple[Part, Image.Image]]:
    """Each part as a square RGBA picture with the other parts see-through, plus its facts."""
    w, h = im.size
    fg = labels > 0
    bottom = int(np.nonzero(fg)[0].max()) if fg.any() else h
    rgb = np.asarray(im.convert("RGB"))
    out = []
    for i in range(1, int(labels.max()) + 1):
        m = labels == i
        ys, xs = np.nonzero(m)
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
        side = max(x1 - x0, y1 - y0) + 2 * (int(0.06 * max(x1 - x0, y1 - y0)) + 4)
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        rgba = np.zeros((h, w, 4), np.uint8)
        rgba[..., :3] = rgb
        rgba[..., 3] = (m * np.clip(np.maximum(alpha, m * 1.0), 0, 1) * 255).astype(np.uint8)
        crop = Image.fromarray(rgba).crop((cx - side // 2, cy - side // 2, cx + side // 2, cy + side // 2))
        share = round(float(m.sum() / fg.sum()), 3)
        near = round(float(np.median(depth[m])), 3)
        part = Part(f"part{i}", share, (x0, y0, x1, y1), near, bool(y1 >= bottom - 0.03 * h))
        out.append((part, crop))
    return out


def split_picture(
    path: str | Path, out_dir: str | Path, *, birefnet: str | Path, depth_model: str | Path
) -> list[dict]:
    """Run the whole split on one picture file and save the parts, ``labels.npy``, ``depth.npy`` and ``parts.json``."""
    import json

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    src: Image.Image = Image.open(path)
    given = None
    if src.mode in ("RGBA", "LA") or (src.mode == "P" and "transparency" in src.info):
        src = src.convert("RGBA")
        given = np.asarray(src)[..., 3] / 255.0
        if given.min() > 0.99:
            given = None
        im = Image.new("RGB", src.size, (200, 200, 200))
        im.paste(src, mask=src.split()[3])
    else:
        im = src.convert("RGB")
    alpha = given if given is not None else cutout_birefnet(birefnet, im)
    depth = depth_anything(depth_model, im)
    labels = split_labels(alpha, depth, trust_alpha=given is not None)
    parts = []
    for part, pic in part_pictures(im, alpha, labels, depth):
        pic.save(out / f"{part.name}.png")
        parts.append({**asdict(part), "file": f"{part.name}.png"})
    np.save(out / "labels.npy", labels.astype(np.int16))
    np.save(out / "depth.npy", depth.astype(np.float16))
    (out / "parts.json").write_text(json.dumps({"picture": str(path), "size": list(im.size), "parts": parts}, indent=1))
    return parts
