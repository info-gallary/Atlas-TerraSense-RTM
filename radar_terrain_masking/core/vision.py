"""RADAR-VIS-01 - Radar Vision & Electromagnetic Visibility Engine.

Dual propagation mode (specification DRONE-UAV-P2/RADAR-VIS-01):

* **Mode 1 - Straight line-of-sight (geometric)**: pure straight-ray tracing over
  the surface, no curvature/refraction/diffraction.
  ``V = 1 if theta_target > max(theta(r)) else 0``          (spec 3.2)
* **Mode 2 - Complex radar propagation**: k-factor effective Earth radius
  (spec 3.3) + ITU-R P.526 single knife-edge diffraction over the dominant
  ridge (spec 3.4). Multi-radar: ``L_total = min_k L_diff_k`` (spec 3.5), then a
  3-zone classification.

Geometry (spec 3.1)::

    Z_radar  = Z_surface(x0, y0) + RADAR_MAST_H
    Z_target = Z_surface(x, y)   + TARGET_ALT_AGL

Zone classification is evaluated on the Fresnel parameter of the least
attenuated path (J(nu) is monotonic, so min nu <=> min L)::

    1 Direct illuminated vision   nu <= 0          (L <= 6.03 dB)
    2 Diffraction spillover       0 < nu <= 2.4    (6.03 < L <= 20.5 dB)
    3 Deep radar blind zone       nu > 2.4         (L > 20.5 dB)
    0 Outside every radar's MAX_RANGE_M

(The specification's table rounds those dB limits to 6.0 and 20.0 dB.)
"""

from dataclasses import dataclass

import numpy as np

from . import radar
from .viewshed import trace_emitter

MODE_GEOMETRIC = 0
MODE_COMPLEX = 1

ZONE_OUT_OF_RANGE = 0
ZONE_DIRECT = 1
ZONE_SPILLOVER = 2
ZONE_BLIND = 3
ZONE_LABELS = {
    ZONE_OUT_OF_RANGE: "Outside radar range",
    ZONE_DIRECT: "Class 1 - Direct illuminated vision",
    ZONE_SPILLOVER: "Class 2 - Diffraction spillover zone",
    ZONE_BLIND: "Class 3 - Deep radar blind zone",
}
NU_SPILLOVER_MAX = 2.4


@dataclass
class RadarSite:
    x: float
    y: float
    mast_h: float = 10.0
    max_range_m: float = 30_000.0
    freq_ghz: float = 9.5
    name: str = ""


@dataclass
class SiteReport:
    name: str
    used: bool
    message: str = ""
    z_radar: float = float("nan")
    visible_km2: float = 0.0


def classify_zones(nu_min, covered):
    """3-zone Radar Vision map from the minimum Fresnel parameter."""
    zones = np.full(nu_min.shape, ZONE_OUT_OF_RANGE, dtype=np.float32)
    with np.errstate(invalid="ignore"):
        zones[covered & (nu_min <= 0)] = ZONE_DIRECT
        zones[covered & (nu_min > 0) & (nu_min <= NU_SPILLOVER_MAX)] = ZONE_SPILLOVER
        zones[covered & (nu_min > NU_SPILLOVER_MAX)] = ZONE_BLIND
    return zones


def compute_radar_vision(surface, grid, sites, mode=MODE_COMPLEX, target_agl=3.0,
                         k_factor=4.0 / 3.0, progress=None, is_canceled=None):
    """Run RADAR-VIS-01 for all sites.

    Returns ``(products, reports)``; products contains ``visibility`` (both
    modes) and, in Mode 2, ``loss_db``, ``zones`` and ``nu``.
    """
    surface = np.asarray(surface, dtype=np.float32)
    rows, cols = surface.shape
    valid = np.isfinite(surface)
    target = surface + np.float32(target_agl)
    complex_mode = mode == MODE_COMPLEX
    k_eff = k_factor if complex_mode else np.inf

    vis = np.zeros((rows, cols), np.float32)
    nu_min = np.full((rows, cols), np.nan, np.float32)
    covered = np.zeros((rows, cols), bool)
    reports = []
    cell_km2 = grid.dx_m * grid.dy_m / 1e6
    n = max(1, len(sites))

    for k, s in enumerate(sites):
        if is_canceled is not None and is_canceled():
            break
        name = s.name or "radar_{}".format(k + 1)
        cell = grid.xy_to_cell(s.x, s.y)
        if cell is None:
            reports.append(SiteReport(name, False, "outside the surface raster - skipped"))
            continue
        r, c = cell
        if not np.isfinite(surface[r, c]):
            reports.append(SiteReport(name, False, "surface is NoData at the radar - skipped"))
            continue
        if s.max_range_m <= 0 or s.freq_ghz <= 0:
            reports.append(SiteReport(name, False, "invalid range/frequency - skipped"))
            continue
        z_radar = float(surface[r, c]) + float(s.mast_h)

        def _prog(f, _k=k):
            if progress is not None:
                progress((_k + f) / n)

        tr = trace_emitter(surface, target, grid, r, c, z_radar, s.max_range_m,
                           radar.wavelength(s.freq_ghz), k_factor=k_eff,
                           progress=_prog, is_canceled=is_canceled,
                           strict=not complex_mode)
        wr, wc = tr.visible.shape
        sl = (slice(tr.r0, tr.r0 + wr), slice(tr.c0, tr.c0 + wc))
        vis[sl] = np.maximum(vis[sl], tr.visible.astype(np.float32))
        covered[sl] |= tr.covered
        nu_min[sl] = np.fmin(nu_min[sl], tr.nu)
        reports.append(SiteReport(name, True, "ok", z_radar,
                                  float(tr.visible.sum() * cell_km2)))

    vis[~valid] = np.nan
    products = {"visibility": vis}
    if complex_mode:
        loss = radar.knife_edge_loss_itu(nu_min).astype(np.float32)
        loss[~covered | ~valid] = np.nan
        zones = classify_zones(nu_min, covered)
        zones[~valid] = np.nan
        nu_out = nu_min.copy()
        nu_out[~np.isfinite(nu_out)] = np.nan
        products.update(loss_db=loss, zones=zones, nu=nu_out)
    return products, reports
