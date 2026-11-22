"""Module B - refracted radar line-of-sight with continuous Fresnel parameter.

Algorithm
---------
A vectorised *radial sweep* (Franklin & Ray "R2" family, the same scheme used
by GDAL's and GRASS' viewshed tools):

1. Rays are cast from the antenna to **every perimeter cell** of the analysis
   window (max range box), so every cell of the window is crossed by a ray.
2. Each ray is sampled once per cell along its major axis; the obstacle
   (DSM) elevation is linearly interpolated along the minor axis.
3. All heights are converted to the k-factor "flat" frame by subtracting the
   Earth-curvature drop ``d^2 / (2 k R_earth)`` (spec eq. 2).
4. With ``s = (z - z_radar - drop) / d`` (tangent of the elevation angle),
   a target at ``Z_target`` is visible iff ``s_target >= max(s_obstacles)``
   over all obstacles strictly between radar and target.
5. The obstacle that defines that maximum is the dominant knife edge. Its
   height above the radar-target ray is ``h = (s_max - s_target) * d_1``
   (exact in the flattened frame), giving the Fresnel-Kirchhoff parameter
   ``nu = h sqrt(2/lambda (1/d1 + 1/d2))`` (spec eq. 4) for every cell -
   negative in clear line-of-sight, positive in radar shadow.
6. A cell crossed by several rays keeps the sample nearest its centre.

The target height is the per-cell flight floor ``Z_target`` (Module A), the
occluding surface is the obstacle-inclusive DSM, and the antenna sits at the
bare-earth elevation plus mast height (AGL).
"""

from dataclasses import dataclass

import numpy as np

from .constants import K_STANDARD, R_EARTH

NODATA_LOW = -1.0e7  # NoData surface cells are transparent


@dataclass
class TraceResult:
    r0: int          # window origin row in the full grid
    c0: int          # window origin col in the full grid
    visible: np.ndarray   # bool  (window)
    nu: np.ndarray        # float32 Fresnel parameter, NaN outside coverage
    covered: np.ndarray   # bool  in range & valid target
    distance: np.ndarray  # float32 horizontal distance to the antenna (m)


def _perimeter(nr, nc):
    """Local (row, col) of all perimeter cells of an nr x nc window."""
    if nr == 1 and nc == 1:
        return np.zeros(0, int), np.zeros(0, int)
    cols = np.arange(nc)
    rows = np.arange(1, nr - 1)
    pr = np.concatenate([np.zeros(nc, int), np.full(nc, nr - 1), rows, rows])
    pc = np.concatenate([cols, cols, np.zeros(rows.size, int), np.full(rows.size, nc - 1)])
    lin = np.unique(pr * nc + pc)
    return lin // nc, lin % nc


def trace_emitter(surface, target, grid, obs_row, obs_col, z_obs, max_range_m,
                  wavelength_m, k_factor=K_STANDARD, r_earth=R_EARTH,
                  chunk_samples=1_000_000, progress=None, is_canceled=None,
                  strict=False):
    """Trace one emitter. See module docstring.

    ``k_factor=np.inf`` disables Earth curvature/refraction (pure geometric
    LoS). ``strict=True`` uses ``theta_target > max(theta)`` (RADAR-VIS-01
    Mode 1) instead of ``>=`` (h <= 0, i.e. nu <= 0, counts as visible).

    Parameters
    ----------
    surface : 2-D array  obstacle surface (DSM, AMSL m), NaN = NoData
    target  : 2-D array  target altitude Z_target (AMSL m), NaN = NoData
    grid    : Grid       grid of both arrays
    obs_row, obs_col : int  antenna cell
    z_obs   : float      antenna phase-centre elevation AMSL (m)
    """
    rows, cols = surface.shape
    dx, dy = grid.dx_m, grid.dy_m
    re2 = 2.0 * k_factor * r_earth

    hr = int(np.ceil(max_range_m / dy))
    hc = int(np.ceil(max_range_m / dx))
    r0, r1 = max(0, obs_row - hr), min(rows - 1, obs_row + hr)
    c0, c1 = max(0, obs_col - hc), min(cols - 1, obs_col + hc)
    wr, wc = r1 - r0 + 1, c1 - c0 + 1
    orow, ocol = obs_row - r0, obs_col - c0

    sw = np.asarray(surface[r0:r1 + 1, c0:c1 + 1], dtype=np.float64)
    sw = np.where(np.isfinite(sw), sw, NODATA_LOW)
    tw = np.asarray(target[r0:r1 + 1, c0:c1 + 1], dtype=np.float64)

    best = np.full(wr * wc, np.inf)
    vis = np.zeros(wr * wc, dtype=bool)
    nu_out = np.full(wr * wc, np.nan)

    pr, pc = _perimeter(wr, wc)
    dr = (pr - orow).astype(np.float64)
    dc = (pc - ocol).astype(np.float64)
    n = np.maximum(np.abs(dr), np.abs(dc)).astype(np.int64)
    keep = n > 0
    dr, dc, n = dr[keep], dc[keep], n[keep]
    order = np.argsort(n, kind="stable")
    dr, dc, n = dr[order], dc[order], n[order]
    dray = np.hypot(dr * dy, dc * dx)
    min_cell = 0.5 * min(dx, dy)

    n_rays = n.size
    start = 0
    while start < n_rays:
        if is_canceled is not None and is_canceled():
            break
        # chunk: as many rays as fit in chunk_samples (rays are sorted by length,
        # so the padded chunk size (count * longest) grows monotonically)
        cand = np.arange(start + 1, n_rays + 1)
        fits = (cand - start) * n[cand - 1] <= chunk_samples
        stop = int(cand[fits][-1]) if fits.any() else start + 1
        cdr, cdc, cn, cdray = dr[start:stop], dc[start:stop], n[start:stop], dray[start:stop]
        nmax = int(cn.max())
        k = np.arange(1, nmax + 1, dtype=np.float64)
        t = k[None, :] / cn[:, None]
        valid = t <= 1.0 + 1e-12
        t = np.minimum(t, 1.0)

        rf = orow + cdr[:, None] * t
        cf = ocol + cdc[:, None] * t

        # --- obstacle surface, bilinear (reduces to linear along the minor axis)
        rl = np.floor(rf).astype(np.int64)
        cl = np.floor(cf).astype(np.int64)
        fr = rf - rl
        fc = cf - cl
        rh = np.minimum(rl + 1, wr - 1)
        ch = np.minimum(cl + 1, wc - 1)
        z = (sw[rl, cl] * (1 - fr) * (1 - fc) + sw[rl, ch] * (1 - fr) * fc
             + sw[rh, cl] * fr * (1 - fc) + sw[rh, ch] * fr * fc)
        d = t * cdray[:, None]
        s = (z - z_obs - d * d / re2) / d
        s[~valid] = -np.inf

        smax = np.maximum.accumulate(s, axis=1)
        sprev = np.empty_like(smax)
        sprev[:, 0] = -np.inf
        sprev[:, 1:] = smax[:, :-1]

        kidx = np.broadcast_to(np.arange(nmax), s.shape)
        arg = np.maximum.accumulate(np.where(s >= smax, kidx, 0), axis=1)
        argprev = np.zeros_like(arg)
        argprev[:, 1:] = arg[:, :-1]
        d_obs = np.take_along_axis(d, argprev, axis=1)

        # --- targets: the cell each sample falls in
        ri = np.clip(np.rint(rf).astype(np.int64), 0, wr - 1)
        ci = np.clip(np.rint(cf).astype(np.int64), 0, wc - 1)
        off = np.maximum(np.abs(rf - ri), np.abs(cf - ci))
        dt = np.hypot((ri - orow) * dy, (ci - ocol) * dx)
        zt = tw[ri, ci]
        with np.errstate(invalid="ignore", divide="ignore"):
            st = (zt - z_obs - dt * dt / re2) / dt
            v = (st > sprev) if strict else (st >= sprev)
            h = (sprev - st) * d_obs
            d2 = np.maximum(dt - d_obs, min_cell)
            nu = h * np.sqrt((2.0 / wavelength_m) * (1.0 / d_obs + 1.0 / d2))
        nu = np.where(np.isfinite(sprev), nu, -np.inf)

        m = valid & np.isfinite(zt) & (dt > 0)
        w = (ri * wc + ci)[m]
        o = off[m]
        np.minimum.at(best, w, o)
        hit = o <= best[w]
        vis[w[hit]] = v[m][hit]
        nu_out[w[hit]] = nu[m][hit]

        start = stop
        if progress is not None:
            progress(start / n_rays)

    # antenna cell is trivially visible
    lin0 = orow * wc + ocol
    if np.isfinite(tw[orow, ocol]):
        best[lin0] = 0.0
        vis[lin0] = True
        nu_out[lin0] = -np.inf

    rr, cc = np.mgrid[0:wr, 0:wc]
    dist = np.hypot((rr - orow) * dy, (cc - ocol) * dx)
    covered = (dist <= max_range_m) & np.isfinite(tw) & np.isfinite(best.reshape(wr, wc))
    visible = vis.reshape(wr, wc) & covered
    nu_w = nu_out.reshape(wr, wc)
    nu_w[~covered] = np.nan
    return TraceResult(r0, c0, visible, nu_w.astype(np.float32), covered, dist.astype(np.float32))
