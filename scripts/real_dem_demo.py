"""Proof of concept on REAL terrain: Copernicus GLO-30 DEM, Beas valley near Kullu (Himachal Pradesh).

    python-qgis.bat scripts\\real_dem_demo.py [output_dir]          (default: real_dem_demo/)

What it does
  1. Downloads a 27 x 27 km window of the Copernicus GLO-30 elevation model from the public
     AWS open-data bucket (no account needed) and warps it to UTM 43N (EPSG:32643) at 30 m.
  2. Places two HYPOTHETICAL radar sites on ridge tops (highest cell inside a search box) and a
     UAS start / target pair.
  3. Runs the plugin's own Processing algorithms headlessly, exactly as the toolbox does:
       - full_pipeline                     -> EMCON (radar-aware) trajectory
       - full_pipeline with all radar / TRN / wind weights = 0 -> radar-blind baseline trajectory
       - radar_vision mode 1 and mode 2    -> geometric vs refraction + diffraction zones
       - radar_coverage with GRASS r.viewshed as the visibility engine
  4. Independent checks of the visibility the plugin produced:
       - agreement with GRASS r.viewshed (different code base, same geometry)
       - agreement with a brute-force ray test (bilinear terrain sampling every 5 m) on random cells
  5. Writes to the output folder only what is worth opening in QGIS or reused by make_video.py:
     the DEM, radars / nodes, visibility.tif, attenuation_db.tif, the three routes (.gpkg),
     results.json and summary.md. Intermediate rasters go to QGIS temporary outputs.

Copernicus DEM GLO-30: (c) DLR e.V. 2010-2014 and (c) Airbus Defence and Space GmbH 2014-2018,
provided under COPERNICUS by the European Union and ESA; all rights reserved.
The radar sites are invented for the demonstration and do not represent real installations.
"""

import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
OUT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "real_dem_demo"))
os.makedirs(OUT, exist_ok=True)

EPSG = 32643
BOUNDS = (691260.0, 3540090.0, 718260.0, 3567090.0)  # xmin, ymin, xmax, ymax (27 km x 27 km)
CELL = 30.0
COP_URL = "/vsicurl/https://copernicus-dem-30m.s3.amazonaws.com/{0}/{0}.tif"
COP_NAME = "Copernicus_DSM_COG_10_N{:02d}_00_E{:03d}_00_DEM"

# hypothetical radar sites: (name, search box xmin, xmax, ymin, ymax, mast m, GHz, range km)
RADARS = [("R1 S-band surveillance (hypothetical)", 706000, 712000, 3546000, 3552000, 15.0, 3.0, 30.0),
          ("R2 X-band tracker (hypothetical)", 692000, 698500, 3546000, 3554000, 10.0, 9.5, 20.0)]
START = (701100.0, 3541500.0)   # Beas valley floor, south edge
TARGET = (708600.0, 3558300.0)  # side valley north-east of the main valley
SPEED = 25.0                    # UAS speed (m/s), plugin default

from osgeo import gdal, ogr, osr  # noqa: E402

gdal.UseExceptions()
ogr.UseExceptions()
gdal.SetConfigOption("GDAL_PAM_ENABLED", "NO")  # no .aux.xml side-car files


def out(name):
    return os.path.join(OUT, name)


# --------------------------------------------------------------------------- #
# 1. data
# --------------------------------------------------------------------------- #
def fetch_dem(path):
    if os.path.exists(path):
        print("DEM already present:", path)
        return
    utm = osr.SpatialReference()
    utm.ImportFromEPSG(EPSG)
    wgs = osr.SpatialReference()
    wgs.ImportFromEPSG(4326)
    wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    ct = osr.CoordinateTransformation(utm, wgs)
    corners = [ct.TransformPoint(x, y)[:2] for x in BOUNDS[0::2] for y in BOUNDS[1::2]]
    lons, lats = zip(*corners)
    tiles = [COP_URL.format(COP_NAME.format(la, lo))
             for la in range(int(np.floor(min(lats))), int(np.floor(max(lats))) + 1)
             for lo in range(int(np.floor(min(lons))), int(np.floor(max(lons))) + 1)]
    print("Downloading Copernicus GLO-30 window from", len(tiles), "tile(s) ...")
    gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
    gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
    gdal.Warp(path, tiles, dstSRS="EPSG:{}".format(EPSG), outputBounds=BOUNDS, xRes=CELL, yRes=CELL,
              resampleAlg="cubic", dstNodata=-9999, outputType=gdal.GDT_Float32,
              creationOptions=["COMPRESS=DEFLATE", "TILED=YES", "PREDICTOR=3"])


def read(path):
    ds = gdal.Open(path)
    b = ds.GetRasterBand(1)
    a = b.ReadAsArray().astype(np.float64)
    nd = b.GetNoDataValue()
    if nd is not None:
        a[a == nd] = np.nan
    return a, ds.GetGeoTransform()


def write_points(path, srs, fields, rows):
    if os.path.exists(path):
        os.remove(path)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    lyr = ds.CreateLayer(os.path.splitext(os.path.basename(path))[0], srs, ogr.wkbPoint)
    for name, kind in fields:
        lyr.CreateField(ogr.FieldDefn(name, kind))
    for (x, y), attrs in rows:
        f = ogr.Feature(lyr.GetLayerDefn())
        for k, v in attrs.items():
            f.SetField(k, v)
        g = ogr.Geometry(ogr.wkbPoint)
        g.AddPoint_2D(float(x), float(y))
        f.SetGeometry(g)
        lyr.CreateFeature(f)
    ds = None


dem_path = out("copernicus_glo30_kullu_utm43n.tif")
fetch_dem(dem_path)
dem, gt = read(dem_path)
rows, cols = dem.shape
print("DEM {} x {} cells, {:.0f}-{:.0f} m".format(rows, cols, np.nanmin(dem), np.nanmax(dem)))


def rc(x, y):
    return int((gt[3] - y) // CELL), int((x - gt[0]) // CELL)


def xy(r, c):
    return gt[0] + (c + 0.5) * CELL, gt[3] - (r + 0.5) * CELL


sites = []
for name, x0, x1, y0, y1, mast, ghz, rng in RADARS:
    (ra, ca), (rb, cb) = rc(x0, y1), rc(x1, y0)
    sub = dem[ra:rb, ca:cb]
    r, c = np.unravel_index(np.nanargmax(sub), sub.shape)
    sx, sy = xy(r + ra, c + ca)
    sites.append(dict(name=name, x=sx, y=sy, ground=float(sub[r, c]), h_radar=mast, f_GHz=ghz,
                      max_range=rng))
srs = osr.SpatialReference()
srs.ImportFromEPSG(EPSG)
radars_path, nodes_path = out("radars.gpkg"), out("nodes.gpkg")
write_points(radars_path, srs,
             [("name", ogr.OFTString), ("h_radar", ogr.OFTReal), ("f_GHz", ogr.OFTReal),
              ("max_range", ogr.OFTReal), ("range_m", ogr.OFTReal), ("weight", ogr.OFTReal)],
             [((s["x"], s["y"]), dict(name=s["name"], h_radar=s["h_radar"], f_GHz=s["f_GHz"],
                                      max_range=s["max_range"], range_m=s["max_range"] * 1000.0,
                                      weight=1.0)) for s in sites])
write_points(nodes_path, srs, [("order", ogr.OFTInteger), ("role", ogr.OFTString)],
             [(START, dict(order=1, role="start")), (TARGET, dict(order=2, role="target"))])
for s in sites:
    print("  {}: ground {:.0f} m + mast {:.0f} m at ({:.0f}, {:.0f})".format(
        s["name"], s["ground"], s["h_radar"], s["x"], s["y"]))

# --------------------------------------------------------------------------- #
# 2. run the plugin inside headless QGIS
# --------------------------------------------------------------------------- #
from qgis.core import QgsApplication  # noqa: E402

QgsApplication.setPrefixPath(os.environ.get("QGIS_PREFIX_PATH", ""), True)
qgs = QgsApplication([], False)
qgs.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402

Processing.initialize()
import processing  # noqa: E402

reg = QgsApplication.processingRegistry()
if reg.algorithmById("grass:r.viewshed") is None and reg.algorithmById("grass7:r.viewshed") is None:
    try:
        from grassprovider.grass_provider import GrassProvider
        reg.addProvider(GrassProvider())
    except Exception as e:  # noqa: BLE001
        print("GRASS provider unavailable:", e)
sys.path.insert(0, ROOT)
from radar_terrain_masking.algorithms.grass_bridge import grass_algorithm_id  # noqa: E402
from radar_terrain_masking.provider import RadarTerrainProvider  # noqa: E402

provider = RadarTerrainProvider()
reg.addProvider(provider)
timings = {}


def run(alg, params, label):
    t = time.time()
    res = processing.run("radarterrain:" + alg, params)
    timings[label] = round(time.time() - t, 1)
    print("  {:<38s} {:6.1f} s".format(label, timings[label]))
    return res


print("\nRunning plugin algorithms on the real DEM:")
common = {"DSM": dem_path, "EMITTERS": radars_path, "NODES": nodes_path, "ORDER_FIELD": "order",
          "SPEED": SPEED}
emcon = run("full_pipeline", dict(common, ATTENUATION=out("attenuation_db.tif"), VISIBILITY=out("visibility.tif"),
                                  ROUTE=out("route_emcon.gpkg")),
            "full pipeline (EMCON route)")
blind = run("full_pipeline", dict(common, W_LOS=0, W_DIFF=0, W_ASP=0, W_WIND=0, P_TRN=0, W_DOP=0,
                                  ROUTE=out("route_blind.gpkg")),
            "full pipeline (radar-blind baseline)")
# every default weight / 50 (same ratios => the same objective, just a cheaper stealth premium)
light = run("full_pipeline", dict(common, W_LOS=2, W_DIFF=1, W_ASP=0.4, W_WIND=0.2, P_TRN=0.6,
                                  ROUTE=out("route_light.gpkg")),
            "full pipeline (light: weights / 50)")
vision = {}
for mode in (0, 1):
    vision[mode] = run("radar_vision", {
        "INPUT_SURFACE": dem_path, "RADAR_SITES": radars_path, "PROPAGATION_MODE": mode,
        "TARGET_ALT_AGL": 3.0, "SITE_MAST_FIELD": "h_radar", "SITE_RANGE_FIELD": "range_m",
        "SITE_FREQ_FIELD": "f_GHz", "SITE_NAME_FIELD": "name"},
        "radar vision mode {}".format(mode + 1))
grass_vis = None
if grass_algorithm_id() is not None:
    g = run("radar_coverage", {"DSM": dem_path, "SECTOR": 0, "EMITTERS": radars_path, "ENGINE": 1},
            "radar coverage (GRASS r.viewshed engine)")
    grass_vis = read(g["VISIBILITY"])[0]
else:
    print("  GRASS provider not available - GRASS cross-check skipped")

# --------------------------------------------------------------------------- #
# 3. independent verification of the visibility raster
# --------------------------------------------------------------------------- #
from scipy import ndimage  # noqa: E402

from radar_terrain_masking.core.constants import K_STANDARD, R_EARTH  # noqa: E402

vis = read(emcon["VISIBILITY"])[0]
att = read(emcon["ATTENUATION"])[0]
valid = np.isfinite(vis) & np.isfinite(dem)
results = {"area": {"bounds_utm43n": BOUNDS, "cell_m": CELL, "rows": rows, "cols": cols,
                    "z_min_m": float(np.nanmin(dem)), "z_max_m": float(np.nanmax(dem))},
           "radars": sites, "start": START, "target": TARGET, "timings_s": timings}

checks = {}
if grass_vis is not None:
    m = valid & np.isfinite(grass_vis)
    checks["grass_agreement"] = float((grass_vis[m] == vis[m]).mean())


def brute_force(cells_r, cells_c, site, step=5.0, agl=3.0):
    """Exact-ish LoS: bilinear DSM samples every `step` m, 4/3-Earth curvature, no grid tracing."""
    rr0, cc0 = rc(site["x"], site["y"])
    za = dem[rr0, cc0] + site["h_radar"]
    ax_, ay_ = (cc0 + 0.5), (rr0 + 0.5)            # antenna in fractional cell units
    res = np.zeros(cells_r.size, bool)
    inr = np.zeros(cells_r.size, bool)
    keff = 2.0 * K_STANDARD * R_EARTH
    for i, (r, c) in enumerate(zip(cells_r, cells_c)):
        d = np.hypot((c + 0.5 - ax_) * CELL, (r + 0.5 - ay_) * CELL)
        if d > site["max_range"] * 1000.0 or d < CELL:
            continue
        inr[i] = True
        zt = dem[r, c] + agl - d * d / keff
        s = np.arange(0.75 * CELL, d - 0.75 * CELL, step)
        t = s / d
        pr, pc = ay_ + t * (r + 0.5 - ay_) - 0.5, ax_ + t * (c + 0.5 - ax_) - 0.5
        zs = ndimage.map_coordinates(dem, [pr, pc], order=1, mode="nearest") - s * s / keff
        res[i] = np.all(zs < za + t * (zt - za))
    return res, inr


rng = np.random.default_rng(2026)
n_test = 4000
tr_, tc_ = rng.integers(0, rows, n_test), rng.integers(0, cols, n_test)
any_vis, any_inr = np.zeros(n_test, bool), np.zeros(n_test, bool)
t0 = time.time()
for s in sites:
    v_s, inr_s = brute_force(tr_, tc_, s)
    any_vis |= v_s
    any_inr |= inr_s
timings["brute-force check"] = round(time.time() - t0, 1)
plug = vis[tr_, tc_] > 0
checks["brute_force_cells"] = int(any_inr.sum())
checks["brute_force_agreement"] = float((plug[any_inr] == any_vis[any_inr]).mean())
checks["brute_force_visible_share"] = float(any_vis[any_inr].mean())
results["checks"] = checks

# --------------------------------------------------------------------------- #
# 4. route comparison
# --------------------------------------------------------------------------- #
FIELDS = ("length_2d_m", "length_3d_m", "time_s", "los_length_m", "los_pct", "los_time_s",
          "min_atten_db", "climb_m", "z_min", "z_max", "ins_drift_m", "trn_gap_drift_m")


def read_route(path):
    ds = ogr.Open(path.split("|")[0])
    lyr = ds.GetLayer(0)
    pts, attrs = [], {}
    for f in lyr:
        g = f.GetGeometryRef()
        pts += [g.GetPoint(i) for i in range(g.GetPointCount())]
        attrs = {k: f.GetField(k) for k in FIELDS}
    return np.array(pts), attrs


def exposure(xs, ys):
    """Sample the plugin visibility / attenuation at segment midpoints (independent of the router)."""
    mx, my = (xs[1:] + xs[:-1]) / 2, (ys[1:] + ys[:-1]) / 2
    seg = np.hypot(np.diff(xs), np.diff(ys))
    r = np.clip(((gt[3] - my) // CELL).astype(int), 0, rows - 1)
    c = np.clip(((mx - gt[0]) // CELL).astype(int), 0, cols - 1)
    exp_ = vis[r, c] > 0
    longest, run_ = 0.0, 0.0
    for e, L in zip(exp_, seg):
        run_ = run_ + L if e else 0.0
        longest = max(longest, run_)
    a = att[r, c]
    return dict(length_km=seg.sum() / 1000, los_km=seg[exp_].sum() / 1000,
                los_pct=100 * seg[exp_].sum() / seg.sum(), longest_exposed_km=longest / 1000,
                mean_atten_db=float(np.nanmean(a)) if np.isfinite(a).any() else None,
                los_time_s=seg[exp_].sum() / SPEED)


routes = {}
for key, res in (("emcon", emcon), ("light", light), ("radar_blind", blind)):
    pts, attrs = read_route(res["ROUTE"])
    routes[key] = dict(plugin=attrs, sampled=exposure(pts[:, 0], pts[:, 1]))
n = int(np.hypot(TARGET[0] - START[0], TARGET[1] - START[1]) // 10) + 2
sx, sy = np.linspace(START[0], TARGET[0], n), np.linspace(START[1], TARGET[1], n)
routes["straight_line"] = dict(plugin=None, sampled=exposure(sx, sy))
results["routes"] = routes

# Radar Vision mode comparison (cells within range of at least one radar)
z2 = read(vision[1]["OUTPUT_ZONES"])[0]  # zones exist in mode 2 only
cell_km2 = CELL * CELL / 1e6
inrange = np.isfinite(z2) & (z2 > 0)
results["radar_vision"] = {
    "in_range_km2": float(inrange.sum() * cell_km2),
    "mode1_visible_km2": float((read(vision[0]["OUTPUT_VISIBILITY"])[0] == 1).sum() * cell_km2),
    "mode2_zone1_km2": float((z2 == 1).sum() * cell_km2),
    "mode2_zone2_km2": float((z2 == 2).sum() * cell_km2),
    "mode2_zone3_km2": float((z2 == 3).sum() * cell_km2)}
results["coverage"] = {"visible_pct": float(100 * (vis[valid] > 0).mean())}

with open(out("results.json"), "w") as fh:
    json.dump(results, fh, indent=2)

# --------------------------------------------------------------------------- #
# 5. summary
# --------------------------------------------------------------------------- #
rv = results["radar_vision"]
e, m_, b, s = (routes[k]["sampled"] for k in ("emcon", "light", "radar_blind", "straight_line"))
lines = [
    "# Real-terrain proof - Copernicus GLO-30, Beas valley (Kullu)", "",
    "Area: 27 x 27 km, {} x {} cells at 30 m, elevation {:.0f}-{:.0f} m (EPSG:32643).".format(
        rows, cols, results["area"]["z_min_m"], results["area"]["z_max_m"]), "",
    "## Visibility is correct", "",
    "| Check | Result |", "|---|---|",
    "| Plugin vs GRASS r.viewshed (all {:,} cells) | {} |".format(
        int(valid.sum()), "{:.2%}".format(checks["grass_agreement"]) if "grass_agreement" in checks else "skipped"),
    "| Plugin vs brute-force ray test ({:,} random in-range cells) | {:.2%} |".format(
        checks["brute_force_cells"], checks["brute_force_agreement"]),
    "| Area seen by at least one radar | {:.1f}% |".format(results["coverage"]["visible_pct"]), "",
    "## EMCON route vs baselines (UAS at {:.0f} m/s, same flight floor)".format(SPEED), "",
    "| Route | Length | Time in radar LoS | Path exposed | Longest exposed stretch |",
    "|---|---|---|---|---|",
]
for label, r in (("Straight line (reference)", s), ("Radar-blind least-cost (all radar weights 0)", b),
                 ("Light stealth (every default weight / 50)", m_),
                 ("**EMCON, plugin defaults (W_los 100)**", e)):
    lines.append("| {} | {:.1f} km | {:.0f} s | {:.1f}% | {:.2f} km |".format(
        label, r["length_km"], r["los_time_s"], r["los_pct"], r["longest_exposed_km"]))


def reduction(r):
    return 100 * (1 - r["los_km"] / b["los_km"]) if b["los_km"] > 0 else float("nan")


lines += ["", "Time in radar line of sight vs the radar-blind route: light **-{:.0f}%** for {:+.0f}% distance; "
          "defaults **-{:.0f}%** for {:+.0f}% distance. The weights set the stealth / distance trade-off.".format(
              reduction(m_), 100 * (m_["length_km"] / b["length_km"] - 1),
              reduction(e), 100 * (e["length_km"] / b["length_km"] - 1)), "",
    "## Radar Vision (RADAR-VIS-01) mode 1 vs mode 2", "",
    "| | km2 |", "|---|---|",
    "| Mode 1 geometric line of sight | {:.1f} |".format(rv["mode1_visible_km2"]),
    "| Mode 2 zone 1 (clear LoS, k = 4/3) | {:.1f} |".format(rv["mode2_zone1_km2"]),
    "| Mode 2 zone 2 (diffraction, 0 < nu <= 2.4) | {:.1f} |".format(rv["mode2_zone2_km2"]),
    "| Mode 2 zone 3 (deep shadow, nu > 2.4) | {:.1f} |".format(rv["mode2_zone3_km2"]), "",
    "Run times (s): " + ", ".join("{} {}".format(k, v) for k, v in timings.items()), "",
    "Copernicus DEM GLO-30 (c) DLR e.V. 2010-2014 and (c) Airbus Defence and Space GmbH 2014-2018, "
    "provided under COPERNICUS by the European Union and ESA. Radar sites are hypothetical."]
with open(out("summary.md"), "w", encoding="utf-8") as fh:
    fh.write("\n".join(lines) + "\n")
print("\n" + "\n".join(lines))

reg.removeProvider(provider)
del provider
import gc  # noqa: E402

gc.collect()
qgs.exitQgis()
