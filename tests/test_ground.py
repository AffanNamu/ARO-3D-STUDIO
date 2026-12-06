"""Ground-layer removal and thin-part protection (docs/cto/08-3d-quality-plan.md, phase 4). +Y is up throughout."""

from __future__ import annotations

import numpy as np
import pytest
import trimesh

from aro_studio.geometry import ops
from aro_studio.geometry.ground import cut_below, find_ground_layer, thin_part_weights


def box(x0, y0, z0, x1, y1, z1) -> trimesh.Trimesh:
    b = trimesh.creation.box(extents=(x1 - x0, y1 - y0, z1 - z0))
    b.apply_translation(((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2))
    return b


def wheel(x, z, r=0.3, y=0.0, width=0.2) -> trimesh.Trimesh:
    w = trimesh.creation.cylinder(radius=r, height=width, sections=32)
    w.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, (0, 1, 0)))  # axle along X
    w.apply_translation((x, y + r, z))
    return w


def car(disc: str | None = None) -> trimesh.Trimesh:
    """A body standing on four wheels (ground clearance 0.35 of 1.6 m), optionally on a ground disc."""
    lift = 0.04 if disc else 0.0
    parts = [box(-0.9, 0.35 + lift, -2.0, 0.9, 1.6 + lift, 2.0)]
    parts += [wheel(x, z, y=lift - 0.005) for x in (-0.85, 0.85) for z in (-1.4, 1.4)]
    if disc == "separate":
        parts.append(box(-1.3, 0.0, -2.4, 1.3, 0.03, 2.4))
    elif disc == "fused":  # the wheels sink into the plate: one connected surface after a union, as engines produce it
        parts.append(box(-1.3, 0.0, -2.4, 1.3, 0.045, 2.4))
    return trimesh.util.concatenate(parts)


def test_a_disc_fused_to_the_wheels_is_found_and_cut_at_its_top():
    m = car("fused")
    layer = find_ground_layer([m])
    assert layer.found, layer
    h = np.ptp(m.vertices[:, 1])
    assert 0.03 * h <= layer.cut_height <= 0.07 * h
    out, removed = cut_below(m, layer.cut_height, debris_height=0.08 * h)
    assert removed >= 12  # the plate's triangles (at least the 12 of a box)
    xz = np.ptp(out.vertices[:, [0, 2]], axis=0)
    assert xz[0] < 2.0 and xz[1] < 4.7, "the plate's footprint is gone"
    assert out.vertices[:, 1].max() == pytest.approx(m.vertices[:, 1].max())  # the body is untouched


def test_a_separate_disc_is_removed_and_the_car_is_kept_whole():
    m = car("separate")
    layer = find_ground_layer([m])
    assert layer.found
    out, _ = cut_below(m, layer.cut_height, debris_height=0.08 * np.ptp(m.vertices[:, 1]))
    assert np.ptp(out.vertices[:, 0]) < 2.0
    assert len(out.split(only_watertight=False)) == 5  # body + four wheels


@pytest.mark.parametrize(
    "name,mesh",
    [
        ("a car without a disc", car()),
        ("a crate", box(-0.5, 0, -0.5, 0.5, 0.8, 0.5)),
        (
            "a cabinet on a plinth",
            trimesh.util.concatenate([box(-0.5, 0, -0.3, 0.5, 0.05, 0.3), box(-0.48, 0.05, -0.28, 0.48, 1.8, 0.28)]),
        ),
        (
            "a chair",
            trimesh.util.concatenate(
                [box(x - 0.02, 0, z - 0.02, x + 0.02, 0.45, z + 0.02) for x in (-0.2, 0.2) for z in (-0.2, 0.2)]
                + [box(-0.22, 0.45, -0.22, 0.22, 0.5, 0.22), box(-0.22, 0.5, 0.18, 0.22, 0.95, 0.22)]
            ),
        ),
        ("a rug", box(-1, 0, -1.5, 1, 0.02, 1.5)),
    ],
)
def test_real_bases_and_objects_without_a_disc_are_never_cut(name, mesh):
    layer = find_ground_layer([mesh])
    assert not layer.found, (name, layer)


def test_the_scene_step_cuts_every_part_at_one_height_and_reports_it():
    from aro_studio.geometry.pipeline import _scene_op
    from tests.conftest import make_scene_from_mesh

    scene = make_scene_from_mesh(car("separate"), category="car")
    out, rep = _scene_op(scene, "remove_ground", {}, "vehicles")
    assert rep["found"] and sum(rep["removed_triangles"].values()) >= 12
    mesh = next(iter(out.meshes.values()))
    assert np.ptp(mesh.vertices[:, 0]) < 2.0
    # nothing to remove: the scene comes back unchanged
    again, rep2 = _scene_op(out, "remove_ground", {}, "vehicles")
    assert not rep2["found"] and rep2["removed_triangles"] == {}


def test_buildings_roads_and_bridges_never_get_the_ground_step():
    from aro_studio.processing.ai_pipeline import REAL_BASE_CATEGORIES

    assert {"building", "road", "bridge"} <= REAL_BASE_CATEGORIES
    assert "car" not in REAL_BASE_CATEGORIES and "furniture" not in REAL_BASE_CATEGORIES


def pole_on_block() -> trimesh.Trimesh:
    block = trimesh.creation.box(extents=(1.0, 1.0, 1.0)).subdivide().subdivide()
    pole = trimesh.creation.cylinder(radius=0.012, height=1.0, sections=32)  # built along Z: stand it up
    pole.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, (1, 0, 0)))
    pole.apply_translation((0, 1.0, 0))
    pole = pole.subdivide().subdivide().subdivide()
    m = trimesh.util.concatenate([block, pole])
    m.merge_vertices()
    return m


def test_thin_parts_get_less_smoothing_than_bulky_ones():
    m = pole_on_block()
    w = thin_part_weights(m)
    on_pole = (m.vertices[:, 1] > 0.7) & (m.vertices[:, 1] < 1.3)  # the side wall, away from the flat end caps
    on_block_faces = ((np.abs(m.vertices) < 0.45).sum(axis=1) == 2) & (
        m.vertices[:, 1] < 0.45
    )  # block faces, away from the pole
    assert np.median(w[on_pole]) <= 0.3
    assert (w[on_block_faces] == 1.0).all()


def test_protect_thin_keeps_a_thin_pole_from_shrinking():
    m = pole_on_block()
    on_pole = (m.vertices[:, 1] > 0.7) & (m.vertices[:, 1] < 1.3)  # the side wall, away from the flat end caps

    def radius(mesh):
        return float(np.median(np.linalg.norm(mesh.vertices[on_pole][:, [0, 2]], axis=1)))

    plain, _ = ops.smooth(m, iterations=40)
    kept, rep = ops.smooth(m, iterations=40, protect_thin=True)
    r0 = radius(m)
    assert abs(radius(kept) - r0) < abs(radius(plain) - r0)
    assert rep.details["thin_vertex_share"] > 0
