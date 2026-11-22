"""Section 4 - unified multi-criteria friction surface (spec eq. 8).

    C_total = C_base + W_los * V + P_diff + W_asp * Slope_Exposure
              + W_wind * Wind_Shear + P_TRN

with P_diff = W_diff * L (L = normalised diffraction leakage, Module D).
"""

import numpy as np


def normalize_minmax(a):
    """Scale to [0, 1]; a constant raster maps to 0. NaN preserved."""
    a = np.asarray(a, dtype=np.float32)
    if not np.isfinite(a).any():
        return a
    lo, hi = np.nanmin(a), np.nanmax(a)
    if hi - lo <= 0:
        out = np.zeros_like(a)
        out[~np.isfinite(a)] = np.nan
        return out
    return ((a - lo) / (hi - lo)).astype(np.float32)


def composite_cost(shape, c_base=1.0, visibility=None, w_los=100.0, leakage=None,
                   w_diff=50.0, slope_exposure=None, w_asp=20.0, wind=None,
                   w_wind=10.0, p_trn=None, valid=None):
    """Return ``(C_total, term_means)``.

    Optional layers that are ``None`` contribute 0. NaNs inside an optional
    layer (e.g. a wind grid not covering the whole DSM) also contribute 0;
    cells where ``valid`` is False become NaN (impassable for routing).
    """
    if c_base <= 0:
        raise ValueError("C_base must be > 0 so every move has a positive cost.")
    c = np.full(shape, np.float32(c_base), dtype=np.float32)
    means = {"C_base": float(c_base)}

    def _add(label, layer, weight):
        if layer is None or weight == 0:
            return
        term = np.nan_to_num(np.asarray(layer, dtype=np.float32) * np.float32(weight), nan=0.0)
        if term.shape != tuple(shape):
            raise ValueError("Layer '{}' does not match the reference grid.".format(label))
        np.add(c, term, out=c)
        means[label] = float(np.mean(term))

    _add("W_los*V", visibility, w_los)
    _add("P_diff", leakage, w_diff)
    _add("W_asp*Slope_Exposure", slope_exposure, w_asp)
    _add("W_wind*Wind_Shear", wind, w_wind)
    _add("P_TRN", p_trn, 1.0)
    if valid is not None:
        c[~valid] = np.nan
    return c, means
