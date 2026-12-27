"""Cutting our engine's closed rebuilt surface keeps its thin double walls apart (Dec 21 keke: 6,709 edges shared by 3+ triangles)."""

import numpy as np
import pytest
import trimesh

from aro_studio.geometry import closed_cut
from aro_studio.geometry.simplify_uv import surface_defects

pytestmark = pytest.mark.skipif(not closed_cut.available(), reason="manifold3d is not installed")


def _thin_walled() -> trimesh.Trimesh:
    """A closed shell around a thin bent sheet, dense, as the engine's narrow-band rebuild makes of a roof or a seat back."""
    from skimage import measure

    n = 96
    g = np.linspace(-1, 1, n)
    x, y, z = np.meshgrid(g, g, g, indexing="ij")
    sheet = np.abs(y - 0.3 * np.sin(2.5 * x)) - 0.035  # about two voxels thick
    field = np.maximum(sheet, np.maximum(np.abs(x), np.abs(z)) - 0.8)
    v, f, _, _ = measure.marching_cubes(field, 0.0)
    return trimesh.Trimesh(v, f, process=False)


def test_cut_meets_the_budget_with_no_merged_walls():
    m = _thin_walled()
    assert surface_defects(m)["non_manifold_edges"] == 0
    v, f, rep = closed_cut.cut_closed_surface(m.vertices, m.faces, len(m.faces) // 8)
    d = surface_defects(trimesh.Trimesh(v, f, process=False))
    assert rep["met_budget"], rep
    assert d["non_manifold_edges"] == 0 and d["duplicate_triangles"] == 0 and d["collapsed"] == 0, d
    assert d["open_edges"] == 0


def test_an_open_surface_is_refused_so_the_caller_keeps_its_own_cut():
    m = trimesh.creation.box()
    m = trimesh.Trimesh(m.vertices, m.faces[:-2], process=False)  # a hole: not a closed manifold
    with pytest.raises(ValueError):
        closed_cut.cut_closed_surface(m.vertices, m.faces, 4)
