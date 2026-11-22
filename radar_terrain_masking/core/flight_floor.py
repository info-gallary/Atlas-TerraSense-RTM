"""Module A - Adaptive 3D flight floor buffer (target altitude matrix).

Specification eq. 1::

    LAC: Z_target(x, y) = DSM(x, y) + 3.0 m
    LoC: Z_target(x, y) = DEM(x, y) + H_buffer,   H_buffer in [5.0, 7.0] m
"""

import numpy as np

SECTOR_LAC = "LAC"
SECTOR_LOC = "LoC"
SECTORS = (SECTOR_LAC, SECTOR_LOC)

LAC_CLEARANCE_M = 3.0
LOC_BUFFER_MIN_M = 5.0
LOC_BUFFER_MAX_M = 7.0
LOC_BUFFER_DEFAULT_M = 6.0


def flight_floor(sector, dsm, dem=None, lac_clearance=LAC_CLEARANCE_M,
                 loc_buffer=LOC_BUFFER_DEFAULT_M):
    """Return ``(Z_target, notes)``.

    ``notes`` is a list of human readable warnings (e.g. DEM fallback).
    LAC hugs the obstacle-inclusive DSM; LoC buffers above the bare-earth DEM.
    """
    notes = []
    dsm = np.asarray(dsm, dtype=np.float32)
    if sector == SECTOR_LAC:
        z = dsm + np.float32(lac_clearance)
    elif sector == SECTOR_LOC:
        if not (LOC_BUFFER_MIN_M <= loc_buffer <= LOC_BUFFER_MAX_M):
            notes.append(
                "H_buffer = {:.2f} m is outside the specified 5-7 m LoC band.".format(loc_buffer)
            )
        if dem is None:
            notes.append(
                "LoC mode expects a bare-earth DEM; none supplied, so the DSM is "
                "used as the base surface (Z_target = DSM + H_buffer)."
            )
            base = dsm
        else:
            base = np.asarray(dem, dtype=np.float32)
            if base.shape != dsm.shape:
                raise ValueError("DEM and DSM grids differ - align them first.")
        z = base + np.float32(loc_buffer)
    else:
        raise ValueError("Unknown theater sector '{}' (use LAC or LoC).".format(sector))
    return z.astype(np.float32), notes
