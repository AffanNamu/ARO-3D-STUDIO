#!/usr/bin/env python
"""The ARO 3D quality score (docs/cto/08-3d-quality-plan.md, phase 0; aro_studio/quality/benchmark.py).

Score finished runs, one folder per object, each holding what a run leaves behind:

    <runs>/<object id>/model.glb      the prepared GLB (CoreBridge saves it as model.glb)
    <runs>/<object id>/photo.png      the photo the model was made from (photo_clean.png or photo.jpg also work)
    <runs>/<object id>/report.json    the worker's report (optional: without it game-ready is not scored)
    <runs>/<object id>/truth.json     {"category": "...", "looks": 0-10 (optional: CoreBridge's review score)}

    python scripts/quality_benchmark.py <runs> --out results.json

Prints one line per object and the summary; writes everything to --out. Making the runs themselves (24 objects through the
CoreBridge -> worker path) costs about US$5 and is a separate step.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PHOTOS = ("photo.png", "photo.jpg", "photo.jpeg", "photo_clean.png", "photo.webp")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    from aro_studio.quality.benchmark import score_object, summarise

    scores = []
    for d in sorted(p for p in a.runs.iterdir() if p.is_dir()):
        model = d / "model.glb"
        photo = next((d / n for n in PHOTOS if (d / n).exists()), None)
        if not model.exists() or photo is None:
            print(f"{d.name}: skipped (needs model.glb and a photo)")
            continue
        truth = json.loads((d / "truth.json").read_text()) if (d / "truth.json").exists() else {}
        report = json.loads((d / "report.json").read_text()) if (d / "report.json").exists() else None
        s = score_object(
            d.name,
            model,
            Image.open(photo),
            category=truth.get("category", "other"),
            report=report,
            looks=truth.get("looks"),
        )
        scores.append(s)
        parts = f"looks {s.looks} | silhouette {s.silhouette} | coverage {s.coverage} | geometry {s.clean_geometry} | game-ready {s.game_ready}"
        print(f"{d.name}: {s.total}{' (partial)' if s.partial else ''} | {parts}")
    summary = summarise(scores)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps({"summary": summary, "objects": [s.to_dict() for s in scores]}, indent=2) + "\n")
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
