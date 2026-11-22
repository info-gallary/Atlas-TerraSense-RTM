"""Anisotropic 8-neighbour least-cost routing (spec section 4, Modules E & G).

Edge weight for a move i -> j (directed, so up- and down-hill differ)::

    w_ij = L_ij * (C_i + C_j)/2 * F_slope(i->j) * F_doppler(i->j) * F_power

* L_ij       horizontal step length (m)
* C          composite cost raster C_total (eq. 8)
* F_slope    UAS : 1 + alpha*max(0, tan) + beta*max(0, -tan)            (eq. 7)
             foot: S_flat / S_tobler(tan)                               (eq. 7 note)
             with tan = (Z_target_j - Z_target_i) / L_ij
* F_doppler  1 + W_dop * mean_k(I_k * D_k),  D = clip((V_r - MDV)/(V - MDV), 0, 1),
             V_r = V * |cos(psi_ij - Radar_Azimuth)|                     (eq. 5)
             (I = radar illumination 0..1, so only exposed cells care)
* F_power    sqrt(rho_0 / rho_local) averaged over the edge (UAS only)    (eq. 7)

Solved with ``scipy.sparse.csgraph.dijkstra`` on a CSR adjacency matrix.
"""

from dataclasses import dataclass

import numpy as np
from scipy import ndimage
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from .grid import Grid
from .terrain import tobler_slope_factor, tobler_speed_kmh, uas_slope_factor

MODE_UAS = "uas"
MODE_FOOT = "foot"

NEIGHBOURS = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))


@dataclass
class RouteParams:
    mode: str = MODE_UAS
    alpha: float = 5.0
    beta: float = 1.0
    speed_ms: float = 25.0
    mdv_ms: float = 3.0
    w_doppler: float = 2.0
    use_power: bool = True
    sigma_ins: float = 0.5     # INS drift rate (m/s) for E_drift = sigma_INS * t
    t_min: float = 1.5         # TRN heterogeneity threshold (m)


def doppler_factor(psi_deg, az_deg, speed, mdv):
    """Fraction of the platform speed seen as radial velocity above the MDV."""
    radial = np.abs(np.cos(np.radians(np.asarray(psi_deg) - np.asarray(az_deg))))
    if speed <= mdv:
        return np.zeros_like(radial)
    return np.clip((speed * radial - mdv) / (speed - mdv), 0.0, 1.0)


# --------------------------------------------------------------------------- #
def coarsen(arr, f, how="mean"):
    """NaN-aware block reduction by an integer factor ``f``."""
    if f <= 1:
        return arr
    a = np.asarray(arr, dtype=np.float64)
    rows, cols = a.shape
    R, C = -(-rows // f) * f, -(-cols // f) * f
    p = np.full((R, C), np.nan)
    p[:rows, :cols] = a
    b = p.reshape(R // f, f, C // f, f)
    ok = np.isfinite(b)
    n = ok.sum(axis=(1, 3))
    with np.errstate(invalid="ignore", divide="ignore"):
        if how == "circular":
            rad = np.radians(np.where(ok, b, 0.0))
            s = np.where(ok, np.sin(rad), 0).sum(axis=(1, 3))
            c = np.where(ok, np.cos(rad), 0).sum(axis=(1, 3))
            out = np.degrees(np.arctan2(s, c)) % 360.0
        elif how == "max":
            out = np.where(ok, b, -np.inf).max(axis=(1, 3))
        else:
            out = np.where(ok, b, 0.0).sum(axis=(1, 3)) / n
    out[n == 0] = np.nan
    return out.astype(np.float32)


def coarsen_grid(grid, f):
    if f <= 1:
        return grid
    return Grid(grid.x0, grid.y0, grid.xres * f, grid.yres * f,
                -(-grid.rows // f), -(-grid.cols // f), grid.unit_m)


# --------------------------------------------------------------------------- #
def build_graph(cost, z, dx, dy, params, illum=None, azimuth=None, power=None):
    """Directed CSR graph of the 8-neighbour lattice."""
    rows, cols = cost.shape
    n_nodes = rows * cols
    valid = np.isfinite(cost) & np.isfinite(z) & (cost > 0)
    idx = np.arange(n_nodes, dtype=np.int64).reshape(rows, cols)
    use_dop = (illum is not None and azimuth is not None and params.w_doppler > 0)
    if use_dop:
        il = np.nan_to_num(np.asarray(illum, dtype=np.float64), nan=0.0)
        az = np.asarray(azimuth, dtype=np.float64)
    use_pow = params.mode == MODE_UAS and params.use_power and power is not None
    if use_pow:
        pw = np.nan_to_num(np.asarray(power, dtype=np.float64), nan=1.0)
    c64 = np.asarray(cost, dtype=np.float64)
    z64 = np.asarray(z, dtype=np.float64)

    srcs, dsts, ws = [], [], []
    for dr, dc in NEIGHBOURS:
        rs = slice(max(0, -dr), rows - max(0, dr))
        cs = slice(max(0, -dc), cols - max(0, dc))
        rd = slice(max(0, dr), rows - max(0, -dr))
        cd = slice(max(0, dc), cols - max(0, -dc))
        v = valid[rs, cs] & valid[rd, cd]
        if not v.any():
            continue
        L = float(np.hypot(dr * dy, dc * dx))
        psi = float(np.degrees(np.arctan2(dc * dx, -dr * dy)) % 360.0)
        tan = (z64[rd, cd][v] - z64[rs, cs][v]) / L
        if params.mode == MODE_FOOT:
            fs = tobler_slope_factor(tan)
        else:
            fs = uas_slope_factor(tan, params.alpha, params.beta)
        w = L * 0.5 * (c64[rs, cs][v] + c64[rd, cd][v]) * fs
        if use_dop:
            d_s = doppler_factor(psi, az[rs, cs][v], params.speed_ms, params.mdv_ms)
            d_d = doppler_factor(psi, az[rd, cd][v], params.speed_ms, params.mdv_ms)
            e = 0.5 * (il[rs, cs][v] * np.nan_to_num(d_s) + il[rd, cd][v] * np.nan_to_num(d_d))
            w = w * (1.0 + params.w_doppler * e)
        if use_pow:
            w = w * 0.5 * (pw[rs, cs][v] + pw[rd, cd][v])
        srcs.append(idx[rs, cs][v])
        dsts.append(idx[rd, cd][v])
        ws.append(np.maximum(w, 1e-12))
    if not ws:
        return csr_matrix((n_nodes, n_nodes)), valid
    g = csr_matrix((np.concatenate(ws), (np.concatenate(srcs), np.concatenate(dsts))),
                   shape=(n_nodes, n_nodes))
    return g, valid


def _snap(valid, r, c):
    """Nearest valid cell to (r, c) (or None if the raster has none)."""
    if valid[r, c]:
        return r, c
    if not valid.any():
        return None
    _, (ir, ic) = ndimage.distance_transform_edt(~valid, return_indices=True)
    return int(ir[r, c]), int(ic[r, c])


def shortest_path(graph, src, dst):
    """Return ``(node_list, total_cost)``; empty list when unreachable."""
    dist, pred = dijkstra(graph, directed=True, indices=src, return_predecessors=True)
    if not np.isfinite(dist[dst]):
        return [], float("inf")
    path = [dst]
    node = dst
    while node != src:
        node = pred[node]
        if node < 0:
            return [], float("inf")
        path.append(node)
    path.reverse()
    return path, float(dist[dst])


# --------------------------------------------------------------------------- #
def plan_route(cost, z, grid, waypoints, params=None, illum=None, azimuth=None,
               power=None, layers=None, corridor_m=0.0, routing_cell=0.0,
               max_cells=6_000_000, log=None, is_canceled=None):
    """Route through ``waypoints`` [(x, y), ...] in order.

    ``layers`` (optional dict of full-grid arrays: visibility, attenuation_db,
    sigma_terrain) are sampled along the path for the leg statistics.
    Returns a list of leg dicts with ``xyz`` (N x 3 array) and statistics.
    """
    params = params or RouteParams()
    layers = layers or {}
    log = log or (lambda msg: None)
    if len(waypoints) < 2:
        raise ValueError("Routing needs at least a start and a target node.")

    # ---- corridor window -------------------------------------------------- #
    cells = []
    for i, (x, y) in enumerate(waypoints):
        cell = grid.xy_to_cell(x, y)
        if cell is None:
            raise ValueError("Node {} ({:.2f}, {:.2f}) lies outside the cost raster.".format(i + 1, x, y))
        cells.append(cell)
    r0, r1, c0, c1 = 0, grid.rows, 0, grid.cols
    if corridor_m and corridor_m > 0:
        br = int(np.ceil(corridor_m / grid.dy_m))
        bc = int(np.ceil(corridor_m / grid.dx_m))
        rs_, cs_ = zip(*cells)
        r0, r1 = max(0, min(rs_) - br), min(grid.rows, max(rs_) + br + 1)
        c0, c1 = max(0, min(cs_) - bc), min(grid.cols, max(cs_) + bc + 1)
    sub = (slice(r0, r1), slice(c0, c1))
    g = grid.window(r0, r1, c0, c1)

    def cut(a):
        return None if a is None else np.asarray(a)[sub]

    w_cost, w_z, w_il, w_az, w_pw = cut(cost), cut(z), cut(illum), cut(azimuth), cut(power)
    w_layers = {k: cut(v) for k, v in layers.items() if v is not None}

    # ---- resolution ------------------------------------------------------- #
    f = 1
    if routing_cell and routing_cell > 0:
        f = max(1, int(round(routing_cell / g.xres)))
    n_cells = g.rows * g.cols
    if n_cells / (f * f) > max_cells:
        f = int(np.ceil(np.sqrt(n_cells / max_cells)))
        log("Routing grid has {:,} cells; coarsening by x{} to stay below {:,} "
            "cells (set a search corridor or routing cell size to control this)."
            .format(n_cells, f, int(max_cells)))
    if f > 1:
        w_cost, w_z = coarsen(w_cost, f), coarsen(w_z, f)
        w_il = coarsen(w_il, f) if w_il is not None else None
        w_az = coarsen(w_az, f, "circular") if w_az is not None else None
        w_pw = coarsen(w_pw, f) if w_pw is not None else None
        w_layers = {k: coarsen(v, f, "max" if k == "visibility" else "mean")
                    for k, v in w_layers.items()}
        g = coarsen_grid(g, f)

    graph, valid = build_graph(w_cost, w_z, g.dx_m, g.dy_m, params, w_il, w_az, w_pw)

    legs = []
    for i in range(len(waypoints) - 1):
        if is_canceled is not None and is_canceled():
            break
        a = g.xy_to_cell(*waypoints[i])
        b = g.xy_to_cell(*waypoints[i + 1])
        sa, sb = _snap(valid, *a), _snap(valid, *b)
        if sa is None or sb is None:
            raise ValueError("No passable cells in the routing window.")
        if sa != tuple(a) or sb != tuple(b):
            log("Leg {}: a node sat on an impassable/NoData cell and was snapped "
                "to the nearest valid cell.".format(i + 1))
        src, dst = sa[0] * g.cols + sa[1], sb[0] * g.cols + sb[1]
        nodes, total = shortest_path(graph, src, dst)
        if not nodes:
            log("Leg {}: target unreachable (separated by NoData).".format(i + 1))
            continue
        legs.append(_leg_stats(i + 1, nodes, total, g, w_z, w_il, w_az, w_pw, w_layers, params))
    return legs, g


def _leg_stats(leg_id, nodes, total, g, z, illum, az, power, layers, p):
    nodes = np.asarray(nodes)
    r, c = np.divmod(nodes, g.cols)
    x, y = g.cell_center(r, c)
    zz = z[r, c].astype(np.float64)
    xyz = np.column_stack([x, y, zz])
    stats = {"leg": leg_id, "cost": total, "n_vertices": int(nodes.size)}
    if nodes.size < 2:
        stats.update(length_2d_m=0.0, length_3d_m=0.0, time_s=0.0)
        return {"xyz": xyz, "stats": stats}

    seg2 = np.hypot(np.diff(x) * g.unit_m, np.diff(y) * g.unit_m)
    dz = np.diff(zz)
    seg3 = np.hypot(seg2, dz)
    tan = dz / np.maximum(seg2, 1e-9)
    psi = np.degrees(np.arctan2(np.diff(x), np.diff(y))) % 360.0
    if p.mode == MODE_FOOT:
        dt = seg2 / (tobler_speed_kmh(tan) / 3.6)
    else:
        dt = seg3 / max(p.speed_ms, 1e-6)
    t_total = float(dt.sum())

    stats.update(
        length_2d_m=float(seg2.sum()),
        length_3d_m=float(seg3.sum()),
        climb_m=float(dz[dz > 0].sum()),
        descent_m=float(-dz[dz < 0].sum()),
        z_min=float(np.nanmin(zz)),
        z_max=float(np.nanmax(zz)),
        time_s=t_total,
        ins_drift_m=float(p.sigma_ins * t_total),
    )

    vis = layers.get("visibility")
    if vis is not None:
        v = np.nan_to_num(vis[r, c])
        exposed = np.maximum(v[:-1], v[1:]) > 0
        stats["los_length_m"] = float(seg2[exposed].sum())
        stats["los_pct"] = float(100.0 * seg2[exposed].sum() / max(seg2.sum(), 1e-9))
        stats["los_time_s"] = float(dt[exposed].sum())

    att = layers.get("attenuation_db")
    if att is not None:
        a = att[r, c]
        stats["min_atten_db"] = float(np.nanmin(a)) if np.isfinite(a).any() else float("nan")

    if illum is not None and az is not None:
        il = np.nan_to_num(illum[r, c])
        lit = np.maximum(il[:-1], il[1:]) > 0
        azd = az[r, c][1:]
        speed = p.speed_ms if p.mode == MODE_UAS else None
        if speed is None:
            vel = seg2 / np.maximum(dt, 1e-9)
        else:
            vel = np.full(seg2.shape, speed)
        vr = vel * np.abs(np.cos(np.radians(psi - azd)))
        ok = lit & np.isfinite(vr)
        stats["max_radial_ms"] = float(vr[ok].max()) if ok.any() else 0.0
        stats["below_mdv_pct"] = (float(100.0 * dt[ok & (vr < p.mdv_ms)].sum() / dt[ok].sum())
                                  if ok.any() else 100.0)

    sig = layers.get("sigma_terrain")
    if sig is not None:
        s = sig[r, c][1:]
        flat = np.nan_to_num(s, nan=0.0) < p.t_min
        longest = run = 0.0
        for f_, t_ in zip(flat, dt):
            run = run + t_ if f_ else 0.0
            longest = max(longest, run)
        stats["trn_gap_s"] = float(longest)
        stats["trn_gap_drift_m"] = float(p.sigma_ins * longest)

    if power is not None and p.mode == MODE_UAS:
        pw = np.nan_to_num(power[r, c], nan=1.0)
        stats["power_factor"] = float(np.sum(0.5 * (pw[:-1] + pw[1:]) * dt) / max(t_total, 1e-9))
    return {"xyz": xyz, "stats": stats}
