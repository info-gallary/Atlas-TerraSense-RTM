"""Multi-emitter radar coverage: Modules B + C + D and emitter aggregation.

For every emitter k the tracer yields V_k (binary LoS) and nu_k (Fresnel
parameter). From those this module derives, per cell:

* ``attenuation_db``  A_k = J(nu_k)                 (continuous attenuation)
* ``leakage``         L_k in [0, 1] in shadow cells  (P_diff = W_diff * L)
* ``illumination``    I_k = 1 if V_k else L_k        (0 outside coverage)
* ``slope_exposure``  S_k = (Delta_k / 180) * I_k    (Module C, normalised)

Aggregation over emitters (spec section 4):

* ``max``  - worst case, V_total = max_k(w_k V_k) (default); leakage and slope
             exposure are maxima too, and leakage is zeroed wherever any
             emitter has direct LoS (so the worst single threat is charged once)
* ``sum``  - weighted summation, V_total = sum_k(w_k V_k), likewise L and S

``attenuation_db`` is always the minimum over emitters (strongest path) and the
``azimuth`` / ``exposure_angle`` rasters refer to the dominant emitter (highest
illumination, nearest on ties) - this is what the Doppler filter uses.
"""

from dataclasses import dataclass, field

import numpy as np

from . import radar
from .constants import K_STANDARD
from .terrain import slope_aspect
from .viewshed import trace_emitter

AGG_MAX = "max"
AGG_SUM = "sum"


@dataclass
class Emitter:
    x: float
    y: float
    height_agl: float = 10.0
    freq_ghz: float = 3.0
    max_range_m: float = 50_000.0
    weight: float = 1.0
    name: str = ""


@dataclass
class CoverageParams:
    k_factor: float = K_STANDARD
    diffraction_model: str = radar.DIFF_ITU
    a_mask_db: float = 30.0
    d_max_m: float = 500.0
    aggregation: str = AGG_MAX
    flat_exposure_deg: float = 90.0


@dataclass
class EmitterReport:
    name: str
    used: bool
    message: str = ""
    z_antenna: float = float("nan")
    covered_km2: float = 0.0
    visible_km2: float = 0.0
    stats: dict = field(default_factory=dict)


def compute_coverage(surface, target, grid, emitters, params=None, base=None,
                     aspect=None, visibility_override=None, progress=None,
                     is_canceled=None):
    """Run Modules B-D for all emitters and aggregate.

    Parameters
    ----------
    surface : DSM (obstacle surface) - also used for aspect (Module C)
    target  : Z_target from Module A
    base    : bare-earth DEM for antenna base elevation (falls back to DSM)
    visibility_override : optional list (one entry per emitter, or None)
        of full-grid binary arrays (e.g. GRASS r.viewshed output) replacing
        the built-in V_k. Fresnel nu is still taken from the built-in tracer.

    Returns ``(products: dict of float32 arrays, reports: list[EmitterReport])``.
    """
    params = params or CoverageParams()
    rows, cols = surface.shape
    dx, dy = grid.dx_m, grid.dy_m
    valid = np.isfinite(surface) & np.isfinite(target)
    if aspect is None:
        _, aspect = slope_aspect(surface, dx, dy)

    vis_t = np.zeros((rows, cols), np.float32)
    leak_t = np.zeros((rows, cols), np.float32)
    slope_t = np.zeros((rows, cols), np.float32)
    illum_t = np.zeros((rows, cols), np.float32)
    att_t = np.full((rows, cols), np.nan, np.float32)
    az_t = np.full((rows, cols), np.nan, np.float32)
    ang_t = np.full((rows, cols), np.nan, np.float32)
    dom_t = np.full((rows, cols), np.nan, np.float32)
    score_t = np.full((rows, cols), -np.inf, np.float32)

    reports = []
    n_em = max(1, len(emitters))
    cell_km2 = dx * dy / 1e6
    is_sum = params.aggregation == AGG_SUM

    for k, em in enumerate(emitters):
        if is_canceled is not None and is_canceled():
            break
        name = em.name or "emitter_{}".format(k + 1)
        cell = grid.xy_to_cell(em.x, em.y)
        if cell is None:
            reports.append(EmitterReport(name, False, "outside the elevation raster - skipped"))
            continue
        r, c = cell
        zb = base[r, c] if base is not None and np.isfinite(base[r, c]) else surface[r, c]
        if not np.isfinite(zb):
            reports.append(EmitterReport(name, False, "elevation is NoData at the antenna - skipped"))
            continue
        if em.max_range_m <= 0 or em.freq_ghz <= 0:
            reports.append(EmitterReport(name, False, "invalid range/frequency - skipped"))
            continue
        z_ant = float(zb) + float(em.height_agl)
        lam = radar.wavelength(em.freq_ghz)

        def _prog(f, _k=k):
            if progress is not None:
                progress((_k + f) / n_em)

        tr = trace_emitter(surface, target, grid, r, c, z_ant, em.max_range_m, lam,
                           k_factor=params.k_factor, progress=_prog,
                           is_canceled=is_canceled)
        wr, wc = tr.visible.shape
        sl = (slice(tr.r0, tr.r0 + wr), slice(tr.c0, tr.c0 + wc))
        cov = tr.covered
        vis = tr.visible
        if visibility_override is not None and visibility_override[k] is not None:
            vis = (np.asarray(visibility_override[k])[sl] > 0.5) & cov

        att = radar.knife_edge_loss(tr.nu, params.diffraction_model)
        att = np.where(np.isfinite(att), att, np.nan)  # +inf never expected
        att[~cov] = np.nan
        shadow = cov & ~vis
        if params.diffraction_model == radar.DIFF_EDT:
            leak = radar.leakage_from_edt(vis, shadow, dx, dy, params.d_max_m)
        else:
            a0 = float(radar.knife_edge_loss(0.0, params.diffraction_model))
            leak = radar.leakage_from_attenuation(att, shadow, params.a_mask_db, a0)
        illum = np.where(vis, 1.0, leak)
        illum[~cov] = 0.0

        # Module C - azimuth & exposure angle
        rr, cc = np.mgrid[tr.r0:tr.r0 + wr, tr.c0:tr.c0 + wc]
        xc, yc = grid.cell_center(rr, cc)
        az = radar.radar_azimuth(xc, yc, em.x, em.y)
        ang = radar.exposure_angle(aspect[sl], az, params.flat_exposure_deg)
        sexp = (ang / 180.0) * illum

        w = float(em.weight)
        if is_sum:
            vis_t[sl] += w * vis
            leak_t[sl] += w * leak
            slope_t[sl] += w * sexp
            illum_t[sl] += w * illum
        else:
            vis_t[sl] = np.maximum(vis_t[sl], w * vis)
            leak_t[sl] = np.maximum(leak_t[sl], w * leak)
            slope_t[sl] = np.maximum(slope_t[sl], w * sexp)
            illum_t[sl] = np.maximum(illum_t[sl], w * illum)
        att_t[sl] = np.fmin(att_t[sl], att)

        score = np.where(cov, w * illum - 1e-3 * tr.distance / em.max_range_m, -np.inf)
        upd = score > score_t[sl]
        score_t[sl] = np.where(upd, score, score_t[sl])
        az_t[sl] = np.where(upd, az, az_t[sl])
        ang_t[sl] = np.where(upd, ang, ang_t[sl])
        dom_t[sl] = np.where(upd, k + 1, dom_t[sl])

        reports.append(EmitterReport(
            name, True, "ok", z_ant,
            covered_km2=float(cov.sum() * cell_km2),
            visible_km2=float(vis.sum() * cell_km2),
            stats={
                "cell": (r, c),
                "window": (tr.r0, tr.c0, wr, wc),
                "shadow_km2": float(shadow.sum() * cell_km2),
                "wavelength_m": lam,
            },
        ))

    if not is_sum:
        # worst-case semantics: a cell in direct LoS of any emitter is already
        # charged W_los; shadow leakage from other emitters must not stack on it
        leak_t[vis_t > 0] = 0.0

    products = {
        "visibility": vis_t,
        "leakage": leak_t,
        "slope_exposure": slope_t,
        "illumination": illum_t,
        "attenuation_db": att_t,
        "azimuth": az_t,
        "exposure_angle": ang_t,
        "dominant_emitter": dom_t,
    }
    for key, arr in products.items():
        arr[~valid] = np.nan
    return products, reports
