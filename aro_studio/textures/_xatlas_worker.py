"""Out-of-process xatlas runner.

xatlas is native code that was observed to segfault on large meshes (82k faces) with the pinned wheel.
Running it in a child process turns a hard crash into a normal, reportable error. Only numpy + xatlas are
imported here; run with ``python -I _xatlas_worker.py in.npz out.npz``.
"""

import sys

import numpy as np
import xatlas

if __name__ == "__main__":
    src, dst = sys.argv[1], sys.argv[2]
    with np.load(src, allow_pickle=False) as z:
        positions = z["positions"].astype(np.float32)
        indices = z["indices"].astype(np.uint32)
        resolution = int(z["resolution"]) if "resolution" in z else 0
        padding = int(z["padding"]) if "padding" in z else 0
    if resolution > 0:
        # Pack for the texture size it will be baked at, with a gap of ``padding`` texels between charts: without it, bilinear
        # sampling and mip-maps blend the colour of the neighbouring chart into each chart's edge (seams and dark fringes).
        atlas = xatlas.Atlas()
        atlas.add_mesh(positions, indices)
        pack = xatlas.PackOptions()
        pack.resolution = resolution
        pack.padding = padding
        pack.bilinear = True
        pack.blockAlign = True
        atlas.generate(xatlas.ChartOptions(), pack)
        if atlas.atlas_count != 1:
            sys.exit(f"the charts did not fit one {resolution}px atlas ({atlas.atlas_count} atlases)")
        vmapping, new_indices, uvs = atlas[0]
    else:
        vmapping, new_indices, uvs = xatlas.parametrize(positions, indices)
    np.savez(dst, vmapping=vmapping, indices=new_indices, uvs=uvs)
