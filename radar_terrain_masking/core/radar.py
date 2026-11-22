"""Radar propagation formulas - Modules B (refraction), C (aspect) and D (diffraction).

Notes on the specification formulas
-----------------------------------
* Eq. 2 (k = 4/3 effective Earth) is implemented exactly:
  ``R_eff = k * R_earth`` and ``dh(d) = d^2 / (2 R_eff)``.
* Eq. 4 gives ``A_dB = -20 log10(0.225 / nu)``. That expression is the
  large-nu branch of Lee's (1985) knife-edge approximation and is accurate only
  for nu > ~2.4 (it under-predicts the loss by ~1.6 dB at nu = 0.78). The plugin
  therefore offers:

  - ``itu``: ITU-R P.526-15 eq. 31,
    ``J(nu) = 6.9 + 20 log10( sqrt((nu-0.1)^2 + 1) + nu - 0.1 )`` for
    nu > -0.78 (0 otherwise). Continuous and accurate everywhere; converges to
    the spec formula for large nu (difference < 0.1 dB for nu > 3).
  - ``lee``: the full Lee piecewise approximation, whose nu > 2.4 branch is
    exactly the specification's formula.
"""

import numpy as np

from .constants import C_LIGHT, GRAZING_LOSS_DB, K_STANDARD, NU_ITU_MIN, R_EARTH

DIFF_ITU = "itu"
DIFF_LEE = "lee"
DIFF_EDT = "edt"
DIFFRACTION_MODELS = (DIFF_ITU, DIFF_LEE, DIFF_EDT)


# --------------------------------------------------------------------------- #
# Module B helpers
# --------------------------------------------------------------------------- #
def wavelength(f_ghz):
    """lambda = c / f (m) for a frequency in GHz."""
    if f_ghz <= 0:
        raise ValueError("Radar frequency must be > 0 GHz.")
    return C_LIGHT / (f_ghz * 1e9)


def effective_radius(k=K_STANDARD, r_earth=R_EARTH):
    """R_eff = k * R_earth (spec eq. 2)."""
    return k * r_earth


def curvature_drop(d, k=K_STANDARD, r_earth=R_EARTH):
    """dh_curv(d) = d^2 / (2 R_eff) (spec eq. 2)."""
    d = np.asarray(d, dtype=np.float64)
    return d * d / (2.0 * effective_radius(k, r_earth))


def radar_horizon(h_radar, h_target, k=K_STANDARD, r_earth=R_EARTH):
    """Smooth-Earth radar horizon distance sqrt(2 Re h1) + sqrt(2 Re h2) (m)."""
    re = effective_radius(k, r_earth)
    return np.sqrt(2 * re * h_radar) + np.sqrt(2 * re * h_target)


# --------------------------------------------------------------------------- #
# Module C - aspect / radar azimuth differential
# --------------------------------------------------------------------------- #
def radar_azimuth(x_target, y_target, x_radar, y_radar):
    """Spec eq. 3: atan2(Xt - Xr, Yt - Yr) in compass degrees [0, 360)."""
    return np.degrees(np.arctan2(np.asarray(x_target) - x_radar,
                                 np.asarray(y_target) - y_radar)) % 360.0


def exposure_angle(aspect_deg, azimuth_deg, flat_value=90.0):
    """Spec eq. 3: |Aspect - Azimuth| wrapped to [0, 180] deg.

    180 deg = slope faces straight into the beam (maximum exposure);
    0 deg = reverse slope (masked). Flat cells (aspect NaN) get ``flat_value``.
    """
    d = np.abs(np.asarray(aspect_deg, dtype=np.float64) - azimuth_deg) % 360.0
    d = np.minimum(d, 360.0 - d)
    return np.where(np.isnan(d), flat_value, d)


# --------------------------------------------------------------------------- #
# Module D - Fresnel-Kirchhoff knife-edge diffraction
# --------------------------------------------------------------------------- #
def fresnel_nu(h_obs, d1, d2, lam):
    """Spec eq. 4: nu = h * sqrt( (2/lambda) * (1/d1 + 1/d2) )."""
    h_obs = np.asarray(h_obs, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        return h_obs * np.sqrt((2.0 / lam) * (1.0 / np.asarray(d1) + 1.0 / np.asarray(d2)))


def knife_edge_loss_itu(nu):
    """ITU-R P.526-15 eq. 31 single knife-edge loss J(nu) in dB (>= 0)."""
    nu = np.asarray(nu, dtype=np.float64)
    out = np.zeros_like(nu)
    m = nu > NU_ITU_MIN
    v = nu[m] - 0.1
    with np.errstate(over="ignore", invalid="ignore"):
        out[m] = 6.9 + 20.0 * np.log10(np.sqrt(v * v + 1.0) + v)
    out[np.isposinf(nu)] = np.inf
    out[np.isnan(nu)] = np.nan
    return np.maximum(out, 0.0)


def knife_edge_loss_lee(nu):
    """Lee (1985) piecewise knife-edge loss in dB (>= 0).

    Branch nu > 2.4 is exactly the specification's -20 log10(0.225 / nu).
    """
    nu = np.asarray(nu, dtype=np.float64)
    g = np.zeros_like(nu)  # diffraction gain (dB, <= ~1)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        m1 = (nu > -1.0) & (nu <= 0.0)
        g[m1] = 20 * np.log10(0.5 - 0.62 * nu[m1])
        m2 = (nu > 0.0) & (nu <= 1.0)
        g[m2] = 20 * np.log10(0.5 * np.exp(-0.95 * nu[m2]))
        m3 = (nu > 1.0) & (nu <= 2.4)
        g[m3] = 20 * np.log10(0.4 - np.sqrt(0.1184 - (0.38 - 0.1 * nu[m3]) ** 2))
        m4 = nu > 2.4
        g[m4] = 20 * np.log10(0.225 / nu[m4])
    out = np.asarray(np.maximum(-g, 0.0))
    out[np.isposinf(nu)] = np.inf
    out[np.isnan(nu)] = np.nan
    return out


def knife_edge_loss(nu, model=DIFF_ITU):
    if model == DIFF_LEE:
        return knife_edge_loss_lee(nu)
    return knife_edge_loss_itu(nu)


def leakage_from_attenuation(att_db, shadow, a_mask_db=30.0, a0_db=GRAZING_LOSS_DB):
    """Normalised diffraction leakage in [0, 1] from a dB attenuation.

    Linear in dB between grazing incidence (``a0_db`` = J(0) of the chosen
    model, ~6 dB, leakage = 1 at the shadow boundary) and ``a_mask_db`` (fully
    masked, leakage = 0). Only shadow cells carry leakage; illuminated cells are
    already penalised by W_los * V.
    """
    a_mask_db = max(float(a_mask_db), a0_db + 0.1)
    with np.errstate(invalid="ignore"):
        lk = (a_mask_db - np.asarray(att_db, dtype=np.float64)) / (a_mask_db - a0_db)
    lk = np.clip(lk, 0.0, 1.0)
    return np.where(shadow & np.isfinite(lk), lk, 0.0)


def leakage_from_edt(visible, shadow, dx, dy, d_max_m=500.0):
    """Spec 'fast raster approximation': P_diff/W_diff = 1 - D_shadow/D_max.

    ``D_shadow`` is the Euclidean distance (m) from each shadow cell inward to
    the nearest illuminated cell (scipy.ndimage.distance_transform_edt).
    """
    from scipy import ndimage

    visible = np.asarray(visible, dtype=bool)
    if not visible.any() or d_max_m <= 0:
        return np.zeros(visible.shape, dtype=np.float64)
    dist = ndimage.distance_transform_edt(~visible, sampling=(dy, dx))
    lk = np.clip(1.0 - dist / d_max_m, 0.0, 1.0)
    return np.where(shadow, lk, 0.0)
