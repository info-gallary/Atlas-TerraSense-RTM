"""Optional GRASS r.viewshed engine for the binary visibility V (spec section 5).

Refraction coefficient
----------------------
r.viewshed lowers a target at distance d by ``d^2 * (1 - c) / (2 R)``, so the
effective Earth radius factor is ``k = 1 / (1 - c)``. The k = 4/3 radio standard
therefore needs ``refraction_coeff = 1 - 3/4 = 0.25``. (GRASS' default 0.14286
= 1/7 is the *optical* value, k = 7/6 - not 4/3 as the specification states.)
"""

import numpy as np
from qgis.core import QgsApplication, QgsProcessing, QgsProcessingException, QgsProcessingUtils

from ..core import raster_io


def grass_algorithm_id():
    reg = QgsApplication.processingRegistry()
    for provider in ("grass", "grass7"):
        alg_id = provider + ":r.viewshed"
        if reg.algorithmById(alg_id) is not None:
            return alg_id
    return None


def refraction_coeff_for_k(k):
    return 1.0 - 1.0 / k


def viewsheds(surface, target, base, grid, wkt, crs, emitters, k_factor, context, feedback):
    """Run r.viewshed per emitter; returns a list of full-grid 0/1 arrays."""
    import processing  # QGIS core plugin

    alg_id = grass_algorithm_id()
    if alg_id is None:
        raise QgsProcessingException(
            "GRASS r.viewshed is not available. Enable the 'GRASS GIS provider' plugin "
            "or choose the built-in ray tracer.")

    dsm_tmp = QgsProcessingUtils.generateTempFilename("rtm_surface.tif")
    raster_io.write_band(dsm_tmp, surface, grid, wkt)

    offsets = np.asarray(target, np.float64) - np.asarray(surface, np.float64)
    tgt_off = float(np.nanmedian(offsets))
    if np.nanmax(offsets) - np.nanmin(offsets) > 0.01:
        feedback.pushWarning(
            "GRASS r.viewshed only supports a constant target height above its input surface; "
            "Z_target is approximated as DSM + {:.2f} m. Use the built-in engine for the exact "
            "per-cell flight floor (LoC: DEM + H_buffer).".format(max(0.0, tgt_off)))
    tgt_off = max(0.0, tgt_off)

    refr = refraction_coeff_for_k(k_factor)
    xmin, ymin, xmax, ymax = grid.extent
    suffix = " [{}]".format(crs.authid()) if crs.authid() else ""
    feedback.pushInfo("GRASS {}: -c -r refraction_coeff={:.5f} (k = {:.4f}).".format(
        alg_id, refr, k_factor))

    out = []
    for em in emitters:
        if feedback.isCanceled():
            break
        cell = grid.xy_to_cell(em.x, em.y)
        if cell is None:
            out.append(None)
            continue
        r, c = cell
        zb = base[r, c] if base is not None and np.isfinite(base[r, c]) else surface[r, c]
        obs = max(0.0, float(zb) + em.height_agl - float(surface[r, c]))
        params = {
            "input": dsm_tmp,
            "coordinates": "{!r},{!r}{}".format(em.x, em.y, suffix),
            "observer_elevation": obs,
            "target_elevation": tgt_off,
            "max_distance": em.max_range_m / grid.unit_m,
            "refraction_coeff": refr,
            "memory": 1000,
            "-c": True,
            "-r": True,
            "-b": True,
            "-e": False,
            "output": QgsProcessing.TEMPORARY_OUTPUT,
            "GRASS_REGION_PARAMETER": "{!r},{!r},{!r},{!r}{}".format(xmin, xmax, ymin, ymax, suffix),
            "GRASS_REGION_CELLSIZE_PARAMETER": grid.xres,
        }
        res = processing.run(alg_id, params, context=context, feedback=feedback,
                             is_child_algorithm=True)
        arr = raster_io.warp_to_grid(res["output"], grid, wkt, resample="nearest")
        out.append(np.nan_to_num(arr, nan=0.0))
    return out
