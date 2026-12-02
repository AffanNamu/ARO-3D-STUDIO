"""Automatic vehicle set-up (aro_studio.vehicles.autorig): wheels found from shape alone, grouped into axles, rigged, exported."""

from __future__ import annotations

import io
import json
import struct

import numpy as np
import pytest
import trimesh
from PIL import Image

from aro_studio.animation.rig import build_rig
from aro_studio.core.errors import InvalidInputError
from aro_studio.materials.library import make_material
from aro_studio.scene.model import PartDef, Provenance, SceneManifest
from aro_studio.scene.store import Scene
from aro_studio.validation.engine import run_validation
from aro_studio.vehicles.autorig import auto_configure_vehicle, detect_wheels
from aro_studio.vehicles.prepare import prepare_vehicle
from aro_studio.vehicles.titan480 import build_titan480

R, W = 0.33, 0.25  # tyre radius and width of the synthetic car (metres)
AXLES_Z = (1.4, -1.4)
TRACK_X = 0.8


def _wheel_disc(radius: float, width: float, x: float, z: float, centre_y: float = R) -> trimesh.Trimesh:
    m = trimesh.creation.cylinder(radius=radius, height=width, sections=48)
    m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))  # axis along X
    m.apply_translation([x, centre_y, z])
    return m


def _body() -> trimesh.Trimesh:
    b = trimesh.creation.box(extents=[1.8, 0.9, 4.4])
    b.apply_translation([0, 0.75, 0])  # floats above the ground, as a car body does
    return b


def _scene(parts: dict[str, trimesh.Trimesh], category: str = "car") -> Scene:
    mat = make_material("paint", "generic")
    man = SceneManifest(
        name="test_car",
        category=category,
        parts=[PartDef(name=n, component="body", material=mat.name, mesh_file="") for n in parts],
        materials=[mat],
        provenance=Provenance(source="import"),
    )
    sc = Scene(manifest=man, meshes=dict(parts))
    sc.refresh_counts()
    return sc


def separate_part_car() -> Scene:
    """A hand-made model: every tyre and rim its own part, with the meaningless names 3D tools give them."""
    parts = {"pCube1": _body()}
    n = 0
    for z in AXLES_Z:
        for x in (TRACK_X, -TRACK_X):
            parts[f"polySurface{n}"] = _wheel_disc(R, W, x, z)
            parts[f"polySurface{n + 1}"] = _wheel_disc(0.22, 0.27, x, z)  # rim, inside the tyre, off the ground
            n += 2
    return _scene(parts)


def one_object_car() -> Scene:
    """The whole car modelled as ONE object made of separate pieces (body box contains the wheels' boxes)."""
    pieces = [_body()]
    for z in AXLES_Z:
        for x in (TRACK_X, -TRACK_X):
            pieces += [_wheel_disc(R, W, x, z), _wheel_disc(0.22, 0.27, x, z)]
    return _scene({"Car": trimesh.util.concatenate(pieces)})


# ---------------------------------------------------------------------------------------------------------------- detection
def test_the_titan_480_hand_written_spec_is_recovered_exactly_from_geometry():
    truth = build_titan480().manifest.vehicle
    sc = build_titan480()
    sc.manifest.vehicle, sc.manifest.rig = None, None
    for p in sc.manifest.parts:
        if p.component in ("wheel", "tire", "wheel_detail"):
            p.component = "other"
    auto_configure_vehicle(sc)
    got = sc.manifest.vehicle
    assert got.identity.drive_configuration == truth.identity.drive_configuration == "6x4"
    assert [a.name for a in got.axles] == [a.name for a in truth.axles]
    assert [round(a.track_width, 3) for a in got.axles] == [round(a.track_width, 3) for a in truth.axles]
    by_tyre = {w.tire_part: w for w in truth.wheels}
    assert len(got.wheels) == len(truth.wheels) == 10  # twin rear tyres, inner and outer
    for w in got.wheels:
        t = by_tyre[w.tire_part]
        assert np.allclose(w.position, t.position, atol=1e-3)
        assert (w.side, w.axle, w.part, w.steering, w.driven) == (t.side, t.axle, t.part, t.steering, t.driven)
        assert sorted(w.detail_parts) == sorted(t.detail_parts)
        assert w.radius == pytest.approx(t.radius, abs=0.01)


def test_wheels_are_found_by_shape_whatever_the_parts_are_called():
    sc = separate_part_car()
    rep = auto_configure_vehicle(sc)
    v = sc.manifest.vehicle
    assert (rep["wheels"], rep["axles"], rep["drive_configuration"]) == (4, 2, "4x2")
    names = {w.name for w in v.wheels}
    assert names == {"Wheel_F_L", "Wheel_F_R", "Wheel_R_L", "Wheel_R_R"}
    fl = next(w for w in v.wheels if w.name == "Wheel_F_L")
    assert fl.position == pytest.approx((TRACK_X, R, 1.4), abs=1e-3) and fl.radius == pytest.approx(R, abs=2e-3)
    assert fl.side == "left" and fl.steering and not fl.driven  # +X is the vehicle's left; the front axle steers
    assert fl.part != fl.tire_part and fl.part.startswith("polySurface")  # the rim rides with its tyre
    roles = {p.name: p.component for p in sc.manifest.parts}
    assert roles[fl.tire_part] == "tire" and roles[fl.part] == "wheel" and roles["pCube1"] == "body"
    assert rep["assumptions"] and any("front" in a for a in rep["assumptions"])  # what was assumed is said


def test_a_car_modelled_as_one_object_is_split_into_one_part_per_tyre_and_per_rim():
    sc = one_object_car()
    rep = auto_configure_vehicle(sc)
    assert rep["wheels"] == 4 and set(rep["parts_split"]) == {"Car"}
    parts = {p.name for p in sc.manifest.parts}
    assert {"Tire_F_L", "Tire_F_R", "Tire_R_L", "Tire_R_R"} <= parts
    assert {"Wheel_Detail_F_L_0", "Wheel_Detail_R_R_0"} <= parts  # each rim is ONE part with its wheel
    assert len(parts) == 9  # body remainder + 4 tyres + 4 rims, not one part per piece
    body = sc.meshes["Car"]
    assert body.bounds[0][1] > 0.25  # what stays in the original part is the floating body, no wheel left in it
    total = sum(len(m.faces) for m in sc.meshes.values())
    assert total == len(one_object_car().meshes["Car"].faces)  # nothing lost, nothing duplicated


def test_texture_seams_do_not_turn_one_surface_into_many_pieces():
    tyre = _wheel_disc(R, W, TRACK_X, 1.4)
    unwelded = trimesh.Trimesh(
        tyre.vertices[tyre.faces].reshape(-1, 3), np.arange(len(tyre.faces) * 3).reshape(-1, 3), process=False
    )
    body = _body()
    sc = _scene({"Body": body, "Tyre": unwelded})
    tyres, _ = detect_wheels(sc)
    assert len(tyres) == 1 and tyres[0].piece.part == "Tyre"


def test_wheels_fused_into_the_body_are_refused_with_the_reason_not_guessed():
    fused = trimesh.util.concatenate(
        [_body(), *[_wheel_disc(R, W, x, z) for z in AXLES_Z for x in (TRACK_X, -TRACK_X)]]
    )
    fused.merge_vertices()
    blob = trimesh.creation.box(extents=[1.8, 1.2, 4.4])
    blob.apply_translation(
        [0, 0.6, 0]
    )  # one closed shape standing on the ground: what a single-image AI model looks like
    with pytest.raises(InvalidInputError, match="No wheels were found") as e:
        auto_configure_vehicle(_scene({"Raw_Mesh": blob}))
    assert "fused" in (e.value.recommended_action or "")


def test_round_things_that_are_not_wheels_are_left_alone():
    sc = separate_part_car()
    steering_wheel = _wheel_disc(0.18, 0.04, 0.35, 0.3, centre_y=0.95)  # round, but in the cabin and off the ground
    square = trimesh.creation.box(extents=[W, 2 * R, 2 * R])  # wheel-sized and on the ground, but square from the side
    square.apply_translation([-TRACK_X, R, 0.0])
    sc.meshes["SteeringWheel"], sc.meshes["Crate"] = steering_wheel, square
    mat = sc.manifest.materials[0].name
    sc.manifest.parts += [
        PartDef(name="SteeringWheel", component="other", material=mat, mesh_file=""),
        PartDef(name="Crate", component="other", material=mat, mesh_file=""),
    ]
    rep = auto_configure_vehicle(sc)
    assert rep["wheels"] == 4
    reasons = {r["piece"]: r["reason"] for r in rep["not_wheels"]}
    assert "circle" in reasons["Crate"] and "ground" in reasons["SteeringWheel"]
    assert sc.manifest.part("SteeringWheel").component == "interior"  # named hint, a role only


def test_the_vehicle_must_be_in_the_studio_frame():
    sc = separate_part_car()
    for m in sc.meshes.values():
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))  # length along X now
    with pytest.raises(InvalidInputError, match="length should run along Z"):
        auto_configure_vehicle(sc)


@pytest.mark.parametrize(
    ("drive", "driven"), [("rear", (False, True)), ("front", (True, False)), ("all", (True, True))]
)
def test_the_drive_choice_is_applied_and_reported(drive, driven):
    sc = separate_part_car()
    rep = auto_configure_vehicle(sc, drive=drive)
    assert tuple(a.driven for a in sc.manifest.vehicle.axles) == driven
    assert rep["drive_configuration"] == f"4x{2 * sum(driven)}"


# ------------------------------------------------------------------------------------------------ the whole game-ready step
def test_prepare_vehicle_passes_every_vehicle_check_and_exports_a_working_rig():
    from aro_studio.export.gltf import export_glb

    sc = separate_part_car()
    res = prepare_vehicle(sc, category="car")
    checks = {c["id"]: c["status"] for c in res["validation"]["checks"]}
    assert all(checks[f"V00{i}"] in ("passed", "warning") for i in range(1, 10)) and checks["V010"] == "passed"
    assert checks["C001"] == "passed" and checks["L004"] == "passed" and checks["U004"] == "passed"
    glb, _ = export_glb(sc)
    n = struct.unpack("<I", glb[12:16])[0]
    g = json.loads(glb[20 : 20 + n])
    names = [nd.get("name") for nd in g["nodes"]]
    children = {nd.get("name"): [g["nodes"][c].get("name") for c in nd.get("children", [])] for nd in g["nodes"]}
    w = sc.manifest.vehicle.wheels[0]
    assert "Steer_Wheel_F_L" in names and "Spin_Wheel_F_L" in children["Steer_Wheel_F_L"]
    spin = next(wh for wh in sc.manifest.vehicle.wheels if wh.name == "Wheel_F_L")
    assert f"{spin.tire_part}_LOD0" in children["Spin_Wheel_F_L"] and f"{spin.part}_LOD0" in children["Spin_Wheel_F_L"]
    assert "Steer_Wheel_R_L" not in names  # rear wheels do not steer
    assert w.radius > 0


def test_the_rig_is_rebuilt_when_detection_runs_again():
    sc = separate_part_car()
    auto_configure_vehicle(sc)
    first = build_rig(sc)
    auto_configure_vehicle(sc)  # running it twice must not duplicate wheels or break references
    assert len(sc.manifest.vehicle.wheels) == 4 and len(build_rig(sc).nodes) == len(first.nodes)
    assert run_validation(sc, "car")["critical_failures"] <= 1  # (collision is not made by this step)


# ------------------------------------------------------------------------------------------------ importing keeps textures
def test_an_imported_textured_model_keeps_its_texture_and_uvs():
    from aro_studio.assets.importer import import_mesh_bytes
    from aro_studio.export.gltf import export_glb

    box = trimesh.creation.box(extents=[1, 1, 1])
    img = Image.new("RGB", (64, 64), (200, 30, 30))
    uv = np.random.default_rng(0).random((len(box.vertices), 2))
    box.visual = trimesh.visual.TextureVisuals(
        uv=uv, material=trimesh.visual.material.PBRMaterial(baseColorTexture=img)
    )
    src = io.BytesIO()
    trimesh.Scene(box).export(src, file_type="glb")
    sc, rep = import_mesh_bytes(src.getvalue(), "box.glb", name="box", category="other", max_bytes=10_000_000)
    assert rep["textures_kept"] == 1 and not any("not imported" in w for w in rep["warnings"])
    part = sc.manifest.parts[0]
    mat = next(m for m in sc.manifest.materials if m.name == part.material)
    tex = sc.manifest.texture(mat.textures["base_color"])
    assert tex is not None and tex.file in sc.texture_data and (tex.width, tex.height) == (64, 64)
    assert np.allclose(sc.meshes[part.name].visual.uv, uv, atol=1e-5)
    glb, _ = export_glb(sc)
    n = struct.unpack("<I", glb[12:16])[0]
    g = json.loads(glb[20 : 20 + n])
    assert len(g["images"]) == 1 and g["materials"][0]["pbrMetallicRoughness"].get("baseColorTexture") is not None
