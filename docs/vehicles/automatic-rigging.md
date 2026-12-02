# Automatic vehicle set-up and rigging

Status (2026-12-02): **PASS** on the TITAN 480 reference (its hand-written spec recovered exactly) and on a hand-made test car supplied
by the owner. **Does not apply** to models whose wheels are fused into the body, which includes single-image AI output such as TripoSG's.
That case is refused with its reason, never guessed.

## What it does

Before this, a vehicle model came out of the Studio flagged "vehicle metadata missing". Someone had to type in where every wheel
and axle was before the rig, the wheel colliders or the Unity hierarchy could be built. `aro_studio/vehicles/autorig.py` works it out
from the geometry:

1. **Finds each tyre by its shape.** A piece of geometry counts as a tyre when it is:
   * round seen from the side, measured as how much of a circle its convex outline fills (0.80 to 1.08; a square fills 1.27);
   * narrower than it is tall;
   * a plausible size for the vehicle;
   * touching the ground;
   * standing out to the side of the centre line.

   Part names are never required: a tyre called `polySurface82` is found like one called `Tire_FL`.
2. **Attaches what turns with it.** Rims, hubs, discs and nuts are anything lying inside a tyre's cylinder.
3. **Groups wheels into axles** front to back, and sorts them left/right (+X is the vehicle's left) and inner/outer on twin tyres.
4. **Splits models made as one object.** When several wheels are pieces of one part, each tyre, and everything inside it, becomes a
   part of its own, so it can spin. One part per tyre and one per rim, not one per piece.
5. **Writes the vehicle spec** the rest of the Studio already uses: axles (track width, steering, drive), wheels (centre, radius,
   width, tyre/rim/detail parts), suspension points, centre of mass, and part roles (tyre, wheel, wheel detail; glass, interior from
   names).

Then the existing steps do the rest: `build_rig` makes
`Vehicle_Root > Susp_<axle> > Steer_<wheel> (front, ±35°) > Spin_<wheel> > tyre + rim`, collision adds a vehicle body collider plus
one collider per wheel, LODs keep the wheels as separate parts at every level, and the GLB/Unity export writes the hierarchy with
correct pivots.

**Always reported as assumptions:** the front is +Z, the front axle steers, the other axles are driven (`--drive` changes it), the
centre of mass is at 38% of the height midway between the outer axles, and suspension travel is a quarter of the wheel radius.

## How to use it

* One command: `python -m aro_studio.vehicles.prepare car.glb --category car --out car_ready/ [--drive rear|front|all] [--unity]`
  writes the rigged GLB, `vehicle_report.json` (what was found and assumed), `checks.json`, a side/top diagram with the wheels and
  axles drawn on, and with `--unity` the Unity package.
* In the Studio: **Vehicle setup -> Detect wheels automatically** (choose the drive), or the API
  `POST /api/versions/{id}/process` with `{"operation": "vehicle", "params": {"auto": true, "drive": "rear"}}`.
* Automatic preparation (`auto-process`, and every generation of a vehicle category) now tries it. If no separate wheels are found,
  the step is marked SKIPPED, with the reason, and the run continues.

Importing now **keeps a model's own colour texture and UVs**. Previously they were dropped, so a textured model would have come
out of the Studio untextured.

## Evidence

| Model | Result |
|---|---|
| TITAN 480 (procedural; spec written by hand) | 3 axles, 10 wheels including the twin rear tyres, 6x4. Every wheel centre within 1 mm, and the same rims, hubs, details, steering and drive as the hand-written spec (`tests/test_autorig.py`) |
| Owner's test car (hand-made, 10k triangles, parts named `polySurface82` and so on; not committed: third-party file) | 4 wheels on 2 axles with each rim on its tyre. Studio checks went from 56% with 4 critical failures to 95.5% with 0 critical; the one remaining failure is the source model's own non-manifold edges. Texture kept |
| Synthetic car modelled as one object | split into body + 4 tyres + 4 rims; no faces lost or duplicated |
| TripoSG truck (one fused surface) | refused: "No wheels were found", with the reason; the generation continues without a rig |

## Not done yet

* Wheels fused into the body (single-image AI models): they need part segmentation, or cutting each wheel out at its detected
  position and replacing it with a separate wheel. Next step.
* Doors, mirrors, steering wheel and lights are not given pivots automatically (the vehicle check for pivots stays a warning).
* Unity: the package documents where to add `WheelCollider`s; a script that sets them up on import is the next Unity step.
