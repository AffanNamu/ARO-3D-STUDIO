"""Cut a TEXTURED mesh to a triangle budget without touching its texture: the UVs ride along with every kept vertex, so the engine's
own maps (base colour, normal, metallic-roughness) stay valid as they are and nothing is re-baked.

Uses meshoptimizer's attribute-aware simplifier (``meshopt_simplifyWithAttributes``, zeux/meshoptimizer, MIT): quadric error on the
positions plus the UVs and normals, so a collapse that would smear the texture or bend the shading costs more. UV seams are kept
consistent by the library (a seam is a run of vertices at the same position with different UVs). It is reached through the
``meshoptimizer`` Python package's bundled library, called here with explicit C types (the package's own wrapper mis-passes a float
argument in 0.2.30a0).

Without the package installed ``available()`` is False and the caller keeps the engine's mesh as it is (a heavier but faithful model)
instead of falling back to a decimator that would destroy the UVs.
"""

from __future__ import annotations

import ctypes
from typing import Any

import numpy as np
import trimesh

from aro_studio.core.errors import InvalidInputError
from aro_studio.geometry.ops import OpReport, _report


def _lib() -> Any | None:
    try:
        from meshoptimizer.simplifier import lib  # type: ignore[import-not-found,unused-ignore]
    except Exception:  # noqa: BLE001 - optional dependency (or a broken build of it): reported by available()
        return None
    fn = getattr(lib, "meshopt_simplifyWithAttributes", None)
    if fn is None:
        return None
    fn.restype = ctypes.c_size_t
    fn.argtypes = [
        ctypes.POINTER(ctypes.c_uint),  # destination
        ctypes.POINTER(ctypes.c_uint),  # indices
        ctypes.c_size_t,  # index_count
        ctypes.POINTER(ctypes.c_float),  # vertex_positions
        ctypes.c_size_t,  # vertex_count
        ctypes.c_size_t,  # vertex_positions_stride
        ctypes.POINTER(ctypes.c_float),  # vertex_attributes
        ctypes.c_size_t,  # vertex_attributes_stride
        ctypes.POINTER(ctypes.c_float),  # attribute_weights
        ctypes.c_size_t,  # attribute_count
        ctypes.POINTER(ctypes.c_ubyte),  # vertex_lock (NULL)
        ctypes.c_size_t,  # target_index_count
        ctypes.c_float,  # target_error
        ctypes.c_uint,  # options
        ctypes.POINTER(ctypes.c_float),  # result_error
    ]
    return lib


def available() -> bool:
    return _lib() is not None


def has_uv(mesh: trimesh.Trimesh) -> bool:
    uv = getattr(mesh.visual, "uv", None)
    return getattr(mesh.visual, "kind", None) == "texture" and uv is not None and len(uv) == len(mesh.vertices)


def simplify_keep_uv(
    mesh: trimesh.Trimesh,
    *,
    target_faces: int,
    uv_weight: float = 1.0,
    normal_weight: float = 0.5,
    max_error: float = 1.0,
) -> tuple[trimesh.Trimesh, OpReport]:
    """Simplify to about ``target_faces`` triangles keeping every surviving vertex's UV exactly (no re-mapping, no re-bake).

    ``max_error`` is the largest allowed error relative to the mesh's size (1.0 = no limit: the triangle target decides).
    The report carries the library's own relative error, the mean and the 99th-percentile surface deviation as a share of the
    model's diagonal, so a caller can refuse a cut that moved the surface too far."""
    if not has_uv(mesh):
        raise InvalidInputError("simplify_keep_uv needs a mesh with UVs (a textured mesh).")
    lib = _lib()
    if lib is None:
        raise InvalidInputError(
            "UV-preserving simplification is not installed (Python package 'meshoptimizer').",
            recommended_action="pip install meshoptimizer, or keep the engine's mesh as it is.",
        )
    target_faces = max(4, int(target_faces))
    n = len(mesh.faces)
    if target_faces >= n:
        return mesh.copy(), _report(
            "simplify_keep_uv", mesh, mesh, target_faces=target_faces, note="already below target"
        )
    pos = np.ascontiguousarray(mesh.vertices, dtype=np.float32)
    idx = np.ascontiguousarray(np.asarray(mesh.faces).ravel(), dtype=np.uint32)
    uv = np.asarray(getattr(mesh.visual, "uv", None), dtype=np.float32)
    nrm = np.asarray(mesh.vertex_normals, dtype=np.float32)
    attrs = np.ascontiguousarray(np.c_[nrm, uv], dtype=np.float32)
    weights = np.array([normal_weight] * 3 + [uv_weight] * 2, dtype=np.float32)
    dst = np.zeros_like(idx)

    def ptr(a: np.ndarray, t: Any) -> Any:
        return a.ctypes.data_as(ctypes.POINTER(t))

    err = ctypes.c_float(0.0)
    count = lib.meshopt_simplifyWithAttributes(
        ptr(dst, ctypes.c_uint),
        ptr(idx, ctypes.c_uint),
        len(idx),
        ptr(pos, ctypes.c_float),
        len(pos),
        12,
        ptr(attrs, ctypes.c_float),
        attrs.shape[1] * 4,
        ptr(weights, ctypes.c_float),
        len(weights),
        ctypes.POINTER(ctypes.c_ubyte)(),
        target_faces * 3,
        float(max_error),
        0,
        ctypes.byref(err),
    )
    faces = dst[: int(count)].reshape(-1, 3).astype(np.int64)
    used, inv = np.unique(faces, return_inverse=True)
    out = trimesh.Trimesh(np.asarray(mesh.vertices)[used], inv.reshape(-1, 3), process=False)
    out.visual = trimesh.visual.TextureVisuals(uv=np.asarray(getattr(mesh.visual, "uv", None), dtype=np.float64)[used])
    dev = surface_deviation(mesh, out)
    return out, _report(
        "simplify_keep_uv",
        mesh,
        out,
        target_faces=target_faces,
        achieved_ratio=len(out.faces) / n,
        library_error=round(float(err.value), 6),
        **dev,
    )


def surface_deviation(
    ref: trimesh.Trimesh, test: trimesh.Trimesh, samples: int = 20_000, seed: int = 0
) -> dict[str, float]:
    """How far ``test`` strays from ``ref``: distances from points on ``ref`` to the nearest point sampled densely on ``test``, as a
    share of ``ref``'s bounding-box diagonal (mean and 99th percentile)."""
    from scipy.spatial import cKDTree

    diag = float(np.linalg.norm(np.ptp(np.asarray(ref.vertices), axis=0))) or 1.0
    a, _ = trimesh.sample.sample_surface(ref, samples, seed=seed)
    b, _ = trimesh.sample.sample_surface(test, samples * 10, seed=seed + 1)
    d, _ = cKDTree(np.r_[b, np.asarray(test.vertices)]).query(a)
    return {
        "deviation_mean_share": round(float(d.mean()) / diag, 6),
        "deviation_p99_share": round(float(np.percentile(d, 99)) / diag, 6),
    }


def simplify_keep_uv_op(mesh: trimesh.Trimesh, **params: Any) -> tuple[trimesh.Trimesh, OpReport]:
    """Geometry-pipeline step: a mesh without UVs is left as it is (this step is only for textured engine output)."""
    if not has_uv(mesh):
        return mesh.copy(), OpReport(
            "simplify_keep_uv",
            len(mesh.faces),
            len(mesh.faces),
            len(mesh.vertices),
            len(mesh.vertices),
            False,
            {"skipped": "no UVs"},
        )
    return simplify_keep_uv(mesh, **params)


__all__ = ["available", "has_uv", "simplify_keep_uv", "simplify_keep_uv_op", "surface_deviation"]
