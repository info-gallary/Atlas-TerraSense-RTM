"""Terrain derivatives, Module F (TRN heterogeneity) and Module G (air density).

Conventions
-----------
* Arrays are row-major with row 0 = north edge.
* ``gx`` = dz/d(east), ``gy`` = dz/d(north) in metres per metre.
* Aspect is the compass bearing (0 = N, clockwise) the slope *faces*
  (i.e. the down-slope direction), identical to GDAL/QGIS aspect.
"""

import numpy as np
from scipy import ndimage

from .constants import RHO_0

FLAT_SLOPE_DEG = 1.0


# --------------------------------------------------------------------------- #
# Slope / aspect (Horn 1981, identical to gdaldem / QGIS)
# --------------------------------------------------------------------------- #
def horn_gradient(z, dx, dy):
    """Horn third-order finite-difference gradient. NaNs are edge-filled."""
    z = np.asarray(z, dtype=np.float64)
    zf = z.copy()
    if np.isnan(zf).any():
        # nearest-neighbour fill so NoData does not poison neighbours
        idx = ndimage.distance_transform_edt(
            np.isnan(zf), return_distances=False, return_indices=True
        )
        zf = zf[tuple(idx)]
    p = np.pad(zf, 1, mode="edge")
    a, b, c = p[:-2, :-2], p[:-2, 1:-1], p[:-2, 2:]
    d, f = p[1:-1, :-2], p[1:-1, 2:]
    g, h, i = p[2:, :-2], p[2:, 1:-1], p[2:, 2:]
    gx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * dx)
    # rows increase southward, so north-gradient has the opposite sign
    gy = ((a + 2 * b + c) - (g + 2 * h + i)) / (8.0 * dy)
    return gx, gy


def slope_aspect(z, dx, dy):
    """Return ``(slope_deg, aspect_deg)``; aspect is NaN on flat cells."""
    gx, gy = horn_gradient(z, dx, dy)
    slope = np.degrees(np.arctan(np.hypot(gx, gy)))
    aspect = np.degrees(np.arctan2(-gx, -gy)) % 360.0
    aspect[slope < FLAT_SLOPE_DEG] = np.nan
    nan = np.isnan(np.asarray(z, dtype=np.float64))
    slope[nan] = np.nan
    aspect[nan] = np.nan
    return slope.astype(np.float32), aspect.astype(np.float32)


# --------------------------------------------------------------------------- #
# Module F - local terrain heterogeneity (sigma_terrain) and TRN penalty
# --------------------------------------------------------------------------- #
def local_std(z, kernel=5):
    """Moving-window population standard deviation (NaN aware).

    Mathematically identical to ``generic_filter(z, np.std, size=kernel)``
    but O(N) via box filters. Computed in float64 on a de-meaned surface to
    avoid catastrophic cancellation (z ~ 5000 m => z^2 ~ 2.5e7).
    """
    kernel = int(kernel)
    if kernel < 3 or kernel % 2 == 0:
        raise ValueError("Kernel size must be an odd integer >= 3.")
    z = np.asarray(z, dtype=np.float64)
    valid = np.isfinite(z)
    if not valid.any():
        return np.full(z.shape, np.nan, dtype=np.float32)
    zc = np.where(valid, z - np.nanmean(z), 0.0)
    w = valid.astype(np.float64)
    n = ndimage.uniform_filter(w, size=kernel, mode="nearest")
    s1 = ndimage.uniform_filter(zc, size=kernel, mode="nearest")
    s2 = ndimage.uniform_filter(zc * zc, size=kernel, mode="nearest")
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = s1 / n
        var = s2 / n - mean * mean
    var = np.clip(var, 0.0, None)
    out = np.sqrt(var)
    out[~valid] = np.nan
    return out.astype(np.float32)


def trn_penalty(sigma, t_min=1.5, p_trn=30.0):
    """P_TRN = p_trn where sigma_terrain < T_min, else 0 (NaN preserved)."""
    sigma = np.asarray(sigma, dtype=np.float32)
    out = np.where(sigma < t_min, np.float32(p_trn), np.float32(0.0)).astype(np.float32)
    out[~np.isfinite(sigma)] = np.nan
    return out


def ins_drift(sigma_ins, t_seconds):
    """Spec eq. 6: E_drift(t) = sigma_INS * t."""
    return sigma_ins * t_seconds


# --------------------------------------------------------------------------- #
# Module G - ISA air density and rotor power scaling
# --------------------------------------------------------------------------- #
def isa_density(h_m):
    """ICAO standard atmosphere density (kg/m^3), valid 0-11 km AMSL."""
    h = np.clip(np.asarray(h_m, dtype=np.float64), -500.0, 11000.0)
    return RHO_0 * np.power(1.0 - 2.25577e-5 * h, 4.25588)


def power_factor(z_amsl=None, rho_local=None, rho0=RHO_0):
    """Spec eq. 7: P_altitude / P_0 = sqrt(rho_0 / rho_local).

    ``rho_local`` (scalar) overrides the ISA density derived from ``z_amsl``.
    """
    if rho_local is not None and rho_local > 0:
        if z_amsl is None:
            return float(np.sqrt(rho0 / rho_local))
        out = np.full(np.shape(z_amsl), np.sqrt(rho0 / rho_local), dtype=np.float32)
        out[~np.isfinite(z_amsl)] = np.nan
        return out
    rho = isa_density(z_amsl)
    out = np.sqrt(rho0 / rho).astype(np.float32)
    out[~np.isfinite(np.asarray(z_amsl, dtype=np.float64))] = np.nan
    return out


# --------------------------------------------------------------------------- #
# Slope cost models (Module G)
# --------------------------------------------------------------------------- #
def uas_slope_factor(tan_theta, alpha, beta):
    """C_slope / Base_Cost = 1 + alpha*max(0, tan) + beta*max(0, -tan)."""
    t = np.asarray(tan_theta, dtype=np.float64)
    return 1.0 + alpha * np.maximum(0.0, t) + beta * np.maximum(0.0, -t)


TOBLER_FLAT_KMH = 6.0 * np.exp(-3.5 * 0.05)


def tobler_speed_kmh(tan_theta):
    """Tobler hiking function S = 6 * exp(-3.5 * |tan(theta) + 0.05|) km/h."""
    return 6.0 * np.exp(-3.5 * np.abs(np.asarray(tan_theta, dtype=np.float64) + 0.05))


def tobler_slope_factor(tan_theta):
    """Travel-time multiplier relative to flat ground (S_flat / S)."""
    return TOBLER_FLAT_KMH / tobler_speed_kmh(tan_theta)
