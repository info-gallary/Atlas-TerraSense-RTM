"""QGIS-independent numerical core of the Radar Terrain Masking plugin.

Everything in this package depends only on NumPy, SciPy and (for raster I/O)
GDAL/OSR, so it can be unit-tested and reused outside QGIS.

Module map (specification section 3):

* :mod:`.flight_floor`  - Module A, adaptive 3D flight floor (Z_target)
* :mod:`.viewshed`      - Module B, k-factor refracted radial-sweep ray tracer
* :mod:`.radar`         - Modules C/D, aspect exposure & knife-edge diffraction
* :mod:`.terrain`       - Module F (TRN heterogeneity) and Module G (ISA density)
* :mod:`.cost`          - Section 4, master composite cost raster (eq. 8)
* :mod:`.routing`       - Module E (Doppler) + G (slope) anisotropic Dijkstra
"""
